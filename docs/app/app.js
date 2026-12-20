/* Tangle 掃碼 App（到貨入庫／庫存盤點）— 前端控制器
 *
 * 資料流：
 *   手機（本 App）→ 讀資料 repo 的 catalog.json（SKU／條碼／圖片／庫存快照）
 *                → 掃碼建立「一次入庫／盤點」清單 → 上傳 inbox/<時間>_<id>.json
 *   電腦端程式（每分鐘）→ 收取 inbox → 套用庫存（ledger）→ 上傳資料庫 → 更新 catalog.json
 * 手機不直接改資料庫，避免 SQLite 被兩邊同時寫入。
 */
(function () {
  'use strict';
  var L = window.TangleLogic;
  var APP_VERSION = '1.8.1';
  var DEFAULT_REPO = 'abc22420668-cell/tangle-inventory-data';
  var K = { cfg: 'tangle_scan_cfg_v1', cat: 'tangle_scan_catalog_v1',
            draft: 'tangle_scan_draft_v1', sessions: 'tangle_scan_sessions_v1' };
  var DEMO = /[?&]demo=1/.test(location.search);
  var DEMO_CATALOG = {
    version: 1, generated_at: '2026-12-18 09:00:00', skus: [
      { code: 'T0008', name: '金屬-銀', series: '金屬', brand: 'Tangle', barcodes: ['6901234567890'], image_url: '', stock: 6 },
      { code: 'T0005', name: '雲彩-甜莓', series: '雲彩', brand: 'Tangle', barcodes: ['6909876543210'], image_url: '', stock: 9 },
      { code: 'T0012', name: '城市漫步-上海', series: '城市漫步', brand: 'Tangle', barcodes: ['6901111111111'], image_url: '', stock: 3 },
      { code: 'T0020', name: '夜光-星空', series: '夜光', brand: 'Tangle', barcodes: ['6902222222222'], image_url: '', stock: 0 }
    ]
  };
  var PLACEHOLDER = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120"><rect width="120" height="120" fill="#e5ebf0"/>' +
    '<text x="60" y="70" font-size="34" text-anchor="middle" fill="#8a9aab" font-family="sans-serif">?</text></svg>');

  var S = {
    cfg: load(K.cfg, { repo: DEFAULT_REPO, branch: 'main', token: '', operator: '' }),
    catalog: null, idx: null, catalogAt: '',
    draft: null, uploaded: null, pending: null,
    scanning: false, stream: null, detector: null, zxingReader: null,
    lastCode: '', lastAt: 0, screen: 'home', busy: false
  };

  // ------------------------------------------------------------------ 工具
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function load(key, dflt) {
    try { var v = localStorage.getItem(key); return v ? JSON.parse(v) : dflt; } catch (e) { return dflt; }
  }
  function save(key, val) {
    try { localStorage.setItem(key, JSON.stringify(val)); } catch (e) { /* 空間滿就忽略 */ }
  }
  function kindName(k) { return k === 'STOCKTAKE' ? '庫存盤點' : '到貨入庫'; }
  var toastTimer = null;
  function toast(msg, bad) {
    var t = $('toast');
    t.textContent = msg;
    t.className = 'show' + (bad ? ' bad' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.className = ''; }, 2200);
  }
  function b64encodeUtf8(str) {
    var bytes = new TextEncoder().encode(str), bin = '';
    for (var i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
  }
  function b64decodeUtf8(b64) {
    var bin = atob(String(b64).replace(/\s+/g, ''));
    var bytes = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new TextDecoder('utf-8').decode(bytes);
  }
  function deviceName() {
    var ua = navigator.userAgent || '';
    var m = ua.match(/Android[^;)]*|iPhone|iPad|Windows|Macintosh/);
    return (m ? m[0] : 'Web').slice(0, 60);
  }
  function saveDraft() { if (S.draft) save(K.draft, S.draft); else localStorage.removeItem(K.draft); }

  // ------------------------------------------------------------------ 畫面切換
  var TITLES = { home: 'Tangle 掃碼', scan: '掃碼', list: '清單', history: '今日紀錄', settings: '設定' };
  function show(name) {
    S.screen = name;
    ['home', 'scan', 'list', 'history', 'settings'].forEach(function (n) {
      $('screen-' + n).classList.toggle('active', n === name);
    });
    $('btnBack').hidden = (name === 'home');
    $('title').textContent = TITLES[name] || 'Tangle 掃碼';
    if (name !== 'scan') stopScan();
    if (name === 'home') renderHome();
    if (name === 'list') renderList();
    if (name === 'history') renderHistory();
    if (name === 'settings') fillSettings();
    if (name === 'scan') { updateScanHeader(); updateScanCount(); }
    window.scrollTo(0, 0);
  }

  // ------------------------------------------------------------------ 目錄
  async function loadCatalog() {
    if (DEMO) {
      S.catalog = DEMO_CATALOG; S.idx = L.buildIndex(DEMO_CATALOG);
      S.catalogAt = DEMO_CATALOG.generated_at; save(K.cat, DEMO_CATALOG);
      return DEMO_CATALOG;
    }
    if (!S.cfg.token) throw new Error('尚未在設定填 Token');
    var url = 'https://api.github.com/repos/' + S.cfg.repo + '/contents/catalog.json?ref=' +
      encodeURIComponent(S.cfg.branch || 'main');
    var resp = await ghFetch(url, { headers: apiHeaders() });
    var info = await resp.json();
    var data = JSON.parse(b64decodeUtf8(info.content || ''));
    if (!data || !data.skus) throw new Error('目錄格式不正確');
    S.catalog = data; S.idx = L.buildIndex(data); S.catalogAt = data.generated_at || '';
    save(K.cat, data);
    return data;
  }
  function restoreCatalog() {
    var cat = load(K.cat, null);
    if (cat && cat.skus) {
      S.catalog = cat; S.idx = L.buildIndex(cat); S.catalogAt = cat.generated_at || '';
    }
  }
  function apiHeaders() {
    return { 'Authorization': 'Bearer ' + S.cfg.token, 'Accept': 'application/vnd.github+json',
             'X-GitHub-Api-Version': '2022-11-28' };
  }
  async function ghFetch(url, opts) {
    var resp;
    try { resp = await fetch(url, opts); }
    catch (e) { throw new Error('連不上網路（' + e.message + '）'); }
    if (resp.status === 401 || resp.status === 403) {
      var t = ''; try { t = await resp.text(); } catch (e2) {}
      if (/rate limit/i.test(t)) throw new Error('GitHub 暫時限制請求，請稍後再試');
      throw new Error('Token 無效或沒有權限（' + resp.status + '）');
    }
    if (!resp.ok) {
      var body = ''; try { body = await resp.text(); } catch (e3) {}
      throw new Error('GitHub 回應 ' + resp.status + (body ? '：' + body.slice(0, 140) : ''));
    }
    return resp;
  }

  // ------------------------------------------------------------------ 首頁
  function fmtAgg(agg) {
    if (!agg.length) return '';
    var recv = 0, st = 0, stSku = 0;
    agg.forEach(function (r) { recv += r.receive_qty; st += r.stocktake_qty; stSku += r.stocktake_skus; });
    return '入庫 ' + recv + ' 件／盤點 ' + st + ' 件（' + stSku + ' SKU）';
  }
  function renderHome() {
    var st = $('syncStatus');
    if (S.idx) {
      st.className = 'status';
      st.textContent = '商品目錄：' + S.idx.skus.length + ' 個 SKU（更新於 ' + (S.catalogAt || '—') + '）' +
        (S.cfg.operator ? '｜操作人：' + S.cfg.operator : '') + (DEMO ? '｜示範模式' : '');
    } else if (DEMO) {
      st.className = 'status warn'; st.textContent = '示範模式：按任一模式開始（資料不會上傳）';
    } else {
      st.className = 'status warn';
      st.textContent = S.cfg.token ? '尚未下載商品目錄，請點右上 ⚙ 下載' : '請先點右上 ⚙ 貼上 Token 並下載商品目錄';
    }
    var d = S.draft;
    if (d && d.lines && d.lines.length) {
      $('draftCard').hidden = false;
      var t = L.totals(d.lines);
      $('draftInfo').textContent = kindName(d.kind) + '・' + t.lines + ' 筆・' + t.qty + ' 件';
      $('btnResumeDraft').onclick = function () { show('scan'); startScan(); };
      $('btnDropDraft').onclick = function () {
        if (!confirm('丟掉這張未完成的清單？')) return;
        S.draft = null; saveDraft(); renderHome();
      };
    } else {
      $('draftCard').hidden = true;
    }
    // 今日紀錄
    $('todayDate').textContent = L.todayStr();
    var today = todaySessions();
    var body = $('todayBody');
    if (!today.length) { body.className = 'muted'; body.textContent = '今天還沒有掃碼紀錄'; return; }
    var agg = L.aggregateBySeries(today);
    body.className = '';
    body.innerHTML = '<div style="font-weight:600;margin-bottom:6px">' + esc(fmtAgg(agg)) + '</div>' +
      '<table class="sumtable"><tr><th>系列</th><th>入庫件數</th><th>盤點 SKU</th></tr>' +
      agg.map(function (r) {
        return '<tr><td>' + esc(r.series) + '</td><td>' + r.receive_qty + '</td><td>' + r.stocktake_skus + '</td></tr>';
      }).join('') + '</table>';
  }

  // ------------------------------------------------------------------ 開始作業
  async function startMode(mode) {
    try {
      if (!S.idx) await loadCatalog();
    } catch (e) {
      toast('需要先下載商品目錄：' + e.message, true);
      show('settings');
      return;
    }
    if (S.draft && S.draft.lines && S.draft.lines.length && S.draft.kind !== mode) {
      if (!confirm('有一張未完成的「' + kindName(S.draft.kind) + '」清單。\n要改成「' + kindName(mode) +
        '」嗎？未完成的清單會被丟掉。')) return;
      S.draft = null;
    }
    if (!S.draft || !S.draft.kind) {
      S.draft = { id: L.uuid(), kind: mode, startedAt: L.nowStr(), lines: [] };
    }
    S.draft.kind = mode;
    S.uploaded = null;
    saveDraft();
    show('scan');
    startScan();
  }

  // ------------------------------------------------------------------ 相機與掃描
  function updateScanHeader() {
    var chip = $('scanModeChip');
    var k = S.draft ? S.draft.kind : 'RECEIVE';
    chip.textContent = kindName(k);
    chip.className = 'mode-chip ' + k;
  }
  function updateScanCount() {
    var t = L.totals(S.draft ? S.draft.lines : []);
    $('scanCount').textContent = '已掃 ' + t.lines + ' 筆／' + t.qty + ' 件';
    $('btnOpenList').textContent = '看清單（' + t.lines + '）';
  }
  async function startScan() {
    updateScanHeader();
    updateScanCount();
    if (S.scanning) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      $('camMsg').textContent = '這個瀏覽器不能開相機（請用 Chrome），可以手動輸入條形碼。';
      return;
    }
    $('camMsg').textContent = '正在開啟相機…';
    try {
      S.stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false
      });
    } catch (e) {
      $('camMsg').textContent = '無法開啟相機：' + (e && e.message ? e.message : e) + '（可手動輸入條形碼）';
      return;
    }
    var v = $('video');
    v.srcObject = S.stream;
    try { await v.play(); } catch (e) { /* 忽略 */ }
    S.scanning = true;
    $('camMsg').textContent = '請對準商品條形碼';
    if (await initBarcodeDetector()) startDetectorLoop(); else startZXingLoop();
  }
  async function initBarcodeDetector() {
    if (!('BarcodeDetector' in window)) return false;
    try {
      var fmts = await window.BarcodeDetector.getSupportedFormats();
      var want = ['ean_13', 'ean_8', 'code_128', 'code_39', 'upc_a', 'upc_e', 'itf']
        .filter(function (f) { return fmts.indexOf(f) >= 0; });
      if (!want.length) return false;
      S.detector = new window.BarcodeDetector({ formats: want });
      return true;
    } catch (e) { return false; }
  }
  function startDetectorLoop() {
    var v = $('video');
    var tick = async function () {
      if (!S.scanning) return;
      try {
        if (v.readyState >= 2) {
          var codes = await S.detector.detect(v);
          if (codes && codes.length) handleDetected(codes[0].rawValue);
        }
      } catch (e) { /* 單次失敗不重要 */ }
      setTimeout(tick, 220);
    };
    tick();
  }
  function startZXingLoop() {
    if (!window.ZXing) { $('camMsg').textContent = '沒有掃描元件，請手動輸入條形碼。'; return; }
    try {
      var Z = window.ZXing;
      var hints = new Map();
      hints.set(Z.DecodeHintType.POSSIBLE_FORMATS, [
        Z.BarcodeFormat.EAN_13, Z.BarcodeFormat.EAN_8, Z.BarcodeFormat.CODE_128,
        Z.BarcodeFormat.CODE_39, Z.BarcodeFormat.UPC_A, Z.BarcodeFormat.UPC_E, Z.BarcodeFormat.ITF]);
      hints.set(Z.DecodeHintType.TRY_HARDER, true);
      S.zxingReader = new Z.BrowserMultiFormatReader(hints, { delayBetweenScanAttempts: 200 });
      S.zxingReader.decodeFromStream(S.stream, $('video'), function (result) {
        if (result) handleDetected(result.getText());
      });
    } catch (e) {
      $('camMsg').textContent = '掃描器啟動失敗：' + e.message + '（可手動輸入條形碼）';
    }
  }
  function stopScan() {
    S.scanning = false;
    if (S.zxingReader) { try { S.zxingReader.reset(); } catch (e) {} S.zxingReader = null; }
    if (S.stream) {
      S.stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      S.stream = null;
    }
    try { $('video').srcObject = null; } catch (e) {}
  }
  function buzz(p) { try { if (navigator.vibrate) navigator.vibrate(p); } catch (e) {} }

  function handleDetected(raw) {
    var code = L.normalizeBarcode(raw);
    if (!code) return;
    var now = Date.now();
    if (code === S.lastCode && now - S.lastAt < 1500) return;
    S.lastCode = code; S.lastAt = now;
    handleCode(code, 'scan');
  }
  function handleCode(code, src) {
    code = L.normalizeBarcode(code);
    if (!code) return;
    if (!S.idx) { toast('尚未下載商品目錄', true); return; }
    var sku = L.findByBarcode(S.idx, code);
    if (sku) {
      buzz(40);
      showResult({ sku: sku, barcode: code, bind: false });
      return;
    }
    if (src === 'manual' && S.idx.byCode[code]) {
      showResult({ sku: S.idx.byCode[code], barcode: '', bind: false });
      return;
    }
    buzz([30, 60, 30]);
    showBind(code);
  }

  // ------------------------------------------------------------------ 掃到商品 → 輸入數量
  function showResult(p) {
    S.pending = p;
    var sku = p.sku;
    $('bindPanel').hidden = true;
    $('resultCard').hidden = false;
    var img = $('resImg');
    img.referrerPolicy = 'no-referrer';       // 蝦皮圖床會擋外站 Referer
    img.onerror = function () { img.onerror = null; img.src = PLACEHOLDER; };
    img.src = sku.image_url || PLACEHOLDER;
    $('resName').textContent = sku.name;
    var st = S.draft.kind === 'STOCKTAKE';
    var stock = Number(sku.stock) || 0;
    if (p.new_sku) {
      $('resMeta').textContent = '新 SKU（還沒建檔）' + (sku.series ? '｜' + sku.series : '') + (sku.brand ? '｜' + sku.brand : '');
      $('resStock').innerHTML = '新 SKU：庫存從 <span class="stock-now">0</span> 起，加入清單後由電腦端建立';
    } else {
      $('resMeta').textContent = sku.code + '｜' + (sku.series || '—') + (sku.brand ? '｜' + sku.brand : '');
      $('resStock').innerHTML = '現有庫存 <span class="stock-now">' + stock + '</span> 件（目錄快照）' +
        (st ? '｜盤點數量預設帶入現有庫存' : '');
    }
    var input = $('qtyInput');
    input.value = st ? String(stock) : '1';
    var existing = findLine(p);
    if (existing) input.value = String(existing.qty);
    if (p.new_sku) {
      $('resNote').textContent = '加入清單後，電腦端會建立新 SKU「' + p.new_sku.name + '」並把條形碼 ' + p.barcode +
        ' 綁定給它（存檔後自動同步雲端與其他手機）。';
    } else {
      $('resNote').textContent = p.bind
        ? '第一次掃到這條碼：' + p.barcode + ' → ' + (p.sku.code || '') + '（加入清單時會建立對應並同步回電腦）'
        : (existing ? '這張清單已經有這個 SKU，加入會' + (st ? '更新數量' : '累加數量') : '');
    }
    $('addBtn').textContent = existing ? (st ? '更新數量' : '累加數量') : '加入清單';
    try { input.focus(); input.select(); } catch (e) {}
  }
  function findLine(p) {
    if (!S.draft) return null;
    var bc = L.normalizeBarcode(p.barcode || '');
    for (var i = 0; i < S.draft.lines.length; i++) {
      var l = S.draft.lines[i];
      if (bc && L.normalizeBarcode(l.barcode || '') === bc) return l;
      if (!bc && l.code === p.sku.code) return l;
    }
    return null;
  }
  function confirmAdd() {
    if (!S.pending) return;
    var st = S.draft.kind === 'STOCKTAKE';
    var raw = String($('qtyInput').value || '').replace(/[^\d-]/g, '');
    var qty = parseInt(raw, 10);
    if (isNaN(qty) || qty < 0 || (!st && qty <= 0)) { toast('請輸入正確的數量', true); return; }
    var sku = S.pending.sku;
    var line = {
      barcode: S.pending.barcode || '', code: sku.code || '', name: sku.name, series: sku.series || '',
      image_url: sku.image_url || '', stock: Number(sku.stock) || 0, qty: qty, ts: L.nowStr()
    };
    if (S.pending.bind) line.bind = true;
    if (S.pending.new_sku) line.new_sku = S.pending.new_sku;
    var res = L.addLine(S.draft.lines, line, S.draft.kind);
    saveDraft();
    toast((res.merged ? '已更新：' : '已加入：') + sku.name + ' × ' + res.line.qty);
    $('resultCard').hidden = true;
    S.pending = null;
    S.lastCode = '';
    updateScanCount();
  }

  // ------------------------------------------------------------------ 未知條碼 → 綁定 SKU
  function showBind(code) {
    S.pending = { sku: null, barcode: code, bind: true };
    $('resultCard').hidden = true;
    $('bindPanel').hidden = false;
    $('bindCode').textContent = code;
    $('bindSearch').value = '';
    $('newSkuForm').hidden = true;
    $('btnBindNew').hidden = false;
    $('bindSearch').hidden = false;
    $('bindList').hidden = false;
    $('bindHint').hidden = false;
    $('nsName').value = ''; $('nsSeries').value = ''; $('nsBrand').value = 'Tangle';
    renderBindList('');
    try { $('bindSearch').focus(); } catch (e) {}
  }

  /* 未知條碼 → 馬上新增一個 SKU（加入清單後由電腦端建立並綁定條碼） */
  function createNewSkuFromScan() {
    var name = ($('nsName').value || '').trim();
    if (!name) { toast('請填 SKU 名稱', true); return; }
    var series = ($('nsSeries').value || '').trim();
    var brand = ($('nsBrand').value || '').trim();
    var bc = (S.pending && S.pending.barcode) || '';
    var sku = { code: '', name: name, series: series, brand: brand, image_url: '', stock: 0, barcodes: [bc], __new: true };
    $('bindPanel').hidden = true;
    toast('新 SKU：' + name);
    showResult({ sku: sku, barcode: bc, bind: true, new_sku: { name: name, series: series, brand: brand } });
  }
  function renderBindList(q) {
    var list = L.searchSkus(S.idx, q || '');
    var el = $('bindList');
    if (!list.length) {
      el.innerHTML = '<div class="muted" style="padding:8px 0">' +
        (q ? '找不到符合的 SKU' : '輸入關鍵字找 SKU（例：金屬、T0008、城市漫步）') + '</div>';
      return;
    }
    el.innerHTML = list.map(function (s) {
      return '<div class="bind-item" data-code="' + esc(s.code) + '">' +
        '<img src="' + esc(s.image_url || PLACEHOLDER) + '" referrerpolicy="no-referrer" onerror="this.src=\'' + PLACEHOLDER + '\'">' +
        '<div><div class="bi-name">' + esc(s.name) + '</div>' +
        '<div class="bi-meta">' + esc(s.code) + '｜' + esc(s.series || '—') + '｜庫存 ' + (Number(s.stock) || 0) + '</div></div></div>';
    }).join('');
    Array.prototype.forEach.call(el.querySelectorAll('.bind-item'), function (item) {
      item.onclick = function () {
        var sku = S.idx.byCode[item.getAttribute('data-code')];
        if (!sku) return;
        $('bindPanel').hidden = true;
        showResult({ sku: sku, barcode: S.pending.barcode, bind: true });
      };
    });
  }

  // ------------------------------------------------------------------ 清單／上傳
  function renderList() {
    var lines = S.uploaded ? S.uploadedLines() : (S.draft ? S.draft.lines : []);
    var done = S.uploaded;
    var kind = done ? done.kind : (S.draft ? S.draft.kind : 'RECEIVE');
    var st = kind === 'STOCKTAKE';
    $('listTitle').textContent = (done ? '已完成的' : '') + (st ? '庫存盤點清單' : '入庫清單');
    var res = $('uploadResult');
    if (done) {
      var t0 = L.totals(lines);
      res.innerHTML = '<div class="done-box">✓ 已上傳到雲端（' + t0.lines + ' 筆／' + t0.qty + ' 件）<br>' +
        '<span style="font-weight:400">電腦端下次同步（每分鐘自動）就會套用並更新庫存；這張清單已存入「今日紀錄」。</span></div>';
    } else res.innerHTML = '';
    var body = $('listBody');
    if (!lines || !lines.length) {
      body.innerHTML = '<div class="muted" style="padding:16px 0">清單是空的</div>';
    } else {
      body.innerHTML = '<div class="card">' + lines.map(function (l, i) {
        var img = l.image_url || PLACEHOLDER;
        var meta = esc(l.code) + '｜' + esc(l.series || '—') + (l.barcode ? '｜' + esc(l.barcode) : '');
        var extra = '';
        if (st && l.stock !== undefined && l.stock !== null) {
          var diff = (Number(l.qty) || 0) - (Number(l.stock) || 0);
          extra = ' <span class="' + (diff < 0 ? 'diff-neg' : (diff > 0 ? 'diff-pos' : '')) + '">' +
            (diff > 0 ? '+' : '') + diff + '</span>';
        }
        return '<div class="line-item">' +
          '<img src="' + esc(img) + '" referrerpolicy="no-referrer" onerror="this.src=\'' + PLACEHOLDER + '\'">' +
          '<div class="li-main"><div class="li-name">' + esc(l.name) + '</div>' +
          '<div class="li-meta">' + meta + (extra ? '｜差異' + extra : '') + '</div></div>' +
          '<div class="li-qty">' + (Number(l.qty) || 0) + '</div>' +
          (done ? '' : '<button class="li-del" data-i="' + i + '">✕</button>') +
          '</div>';
      }).join('') + '</div>';
      if (!done) {
        Array.prototype.forEach.call(body.querySelectorAll('.li-del'), function (b) {
          b.onclick = function () {
            var i = parseInt(b.getAttribute('data-i'), 10);
            S.draft.lines.splice(i, 1); saveDraft(); renderList(); updateScanCount();
          };
        });
      }
    }
    var t = L.totals(lines || []);
    $('listTotal').textContent = lines && lines.length
      ? '合計：' + t.lines + ' 筆 SKU／' + t.qty + ' 件' + (st ? '（盤點數量）' : '')
      : '';
    $('btnUpload').hidden = !!done;
    $('btnUpload').disabled = !lines || !lines.length;
    $('btnBackScan').textContent = done ? '回首頁' : '繼續掃碼';
  }
  S.uploadedLines = function () { return (S.uploaded && S.uploaded.__lines) || []; };

  async function upload() {
    if (S.busy) return;
    if (!S.draft || !S.draft.lines.length) { toast('清單是空的', true); return; }
    var payload = L.buildPayload({
      id: S.draft.id, kind: S.draft.kind, operator: S.cfg.operator, device: deviceName(),
      startedAt: S.draft.startedAt, finishedAt: L.nowStr(), lines: S.draft.lines, appVersion: APP_VERSION
    });
    if (!payload.lines.length) { toast('沒有可上傳的數量', true); return; }
    S.busy = true;
    var btn = $('btnUpload'); btn.disabled = true; btn.textContent = '上傳中…';
    try {
      if (DEMO) {
        window.__lastUpload = payload;
        var demoQs = load('tangle_demo_uploads', []); demoQs.push(payload); save('tangle_demo_uploads', demoQs);
      } else {
        await uploadToCloud(payload);
      }
      var lines = S.draft.lines.slice();
      saveSession({ id: payload.id, kind: payload.kind, started_at: payload.started_at,
                    finished_at: payload.finished_at, operator: payload.operator, lines: lines,
                    uploaded_at: L.nowStr() });
      payload.__lines = lines;
      S.uploaded = payload;
      S.draft = null; saveDraft();
      renderList();
      toast('已上傳 ✓');
    } catch (e) {
      $('uploadResult').innerHTML = '<div class="done-box bad">上傳失敗：' + esc(e.message) +
        '<br>清單還留著，可以再按一次「完成並上傳到雲端」。</div>';
    } finally {
      S.busy = false;
      btn.disabled = false; btn.textContent = '完成並上傳到雲端';
    }
  }
  async function uploadToCloud(payload) {
    if (!S.cfg.token) throw new Error('尚未在設定填 Token');
    var name = L.inboxName(payload);
    var url = 'https://api.github.com/repos/' + S.cfg.repo + '/contents/inbox/' + encodeURIComponent(name);
    var body = JSON.stringify({
      message: '手機上傳：' + (payload.kind === 'RECEIVE' ? '到貨入庫' : '庫存盤點') + ' ' +
        payload.lines.length + ' 筆（' + (payload.operator || '員工') + '）',
      branch: S.cfg.branch || 'main',
      content: b64encodeUtf8(JSON.stringify(payload))
    });
    var lastErr = null;
    for (var i = 0; i < 3; i++) {
      try {
        await ghFetch(url, {
          method: 'PUT',
          headers: Object.assign({ 'Content-Type': 'application/json' }, apiHeaders()),
          body: body
        });
        return true;
      } catch (e) { lastErr = e; }
    }
    throw lastErr || new Error('上傳失敗');
  }

  // ------------------------------------------------------------------ 今日紀錄
  function allSessions() { return load(K.sessions, []); }
  function todaySessions() {
    var day = L.todayStr();
    return allSessions().filter(function (s) { return String(s.started_at || '').slice(0, 10) === day; });
  }
  function saveSession(s) {
    var arr = allSessions();
    arr.unshift(s);
    save(K.sessions, arr.slice(0, 200));
  }
  function renderHistory() {
    var today = todaySessions();
    var sumEl = $('histSummary');
    if (!today.length) {
      sumEl.className = 'muted';
      sumEl.textContent = '今天還沒有紀錄';
    } else {
      var agg = L.aggregateBySeries(today);
      sumEl.className = '';
      sumEl.innerHTML = '<div style="margin-bottom:6px;font-weight:600">' + esc(fmtAgg(agg)) + '</div>' +
        '<table class="sumtable"><tr><th>系列</th><th>入庫件數</th><th>入庫SKU</th><th>盤點SKU</th><th>盤點件數</th></tr>' +
        agg.map(function (r) {
          return '<tr><td>' + esc(r.series) + '</td><td>' + r.receive_qty + '</td><td>' + r.receive_skus +
            '</td><td>' + r.stocktake_skus + '</td><td>' + r.stocktake_qty + '</td></tr>';
        }).join('') + '</table>';
    }
    var list = $('histList');
    if (!today.length) { list.innerHTML = ''; return; }
    list.innerHTML = today.map(function (s) {
      var t = L.totals(s.lines);
      var rows = (s.lines || []).map(function (l) {
        return '<div class="line-item"><div class="li-main"><div class="li-name">' + esc(l.name) + '</div>' +
          '<div class="li-meta">' + esc(l.code) + '｜' + esc(l.series || '—') + '｜' + esc(String(l.ts || '').slice(11, 16)) + '</div></div>' +
          '<div class="li-qty">' + (Number(l.qty) || 0) + '</div></div>';
      }).join('');
      return '<div class="card"><div class="sess-h"><span><span class="tag ' + esc(s.kind) + '">' + kindName(s.kind) +
        '</span> ' + esc(s.operator || '') + '</span><span class="muted">' + esc(String(s.started_at || '').slice(11, 16)) + '</span></div>' +
        '<div class="muted" style="margin:4px 0">' + t.lines + ' 筆／' + t.qty + ' 件' +
        (s.uploaded_at ? '・已上傳 ' + esc(String(s.uploaded_at).slice(11, 16)) : '') + '</div>' + rows + '</div>';
    }).join('');
  }

  // ------------------------------------------------------------------ 設定
  function fillSettings() {
    $('cfgRepo').value = S.cfg.repo || '';
    $('cfgBranch').value = S.cfg.branch || 'main';
    $('cfgToken').value = S.cfg.token || '';
    $('cfgOperator').value = S.cfg.operator || '';
    $('cfgStatus').textContent = '';
    if (DEMO) $('cfgStatus').textContent = '示範模式：設定不會用到（可用 ?demo=1 練習）';
  }
  function readSettings() {
    S.cfg = {
      repo: ($('cfgRepo').value || '').trim() || DEFAULT_REPO,
      branch: ($('cfgBranch').value || '').trim() || 'main',
      token: ($('cfgToken').value || '').trim(),
      operator: ($('cfgOperator').value || '').trim()
    };
    save(K.cfg, S.cfg);
  }
  function saveSettings() {
    readSettings();
    toast('設定已儲存');
    show('home');
  }
  async function testSettings() {
    readSettings();
    $('cfgStatus').textContent = '正在連線下載目錄…';
    try {
      var cat = await loadCatalog();
      $('cfgStatus').textContent = '✓ 連線成功：目錄 ' + cat.skus.length + ' 個 SKU（' + (cat.generated_at || '') + '）';
      toast('商品目錄已更新');
    } catch (e) {
      $('cfgStatus').textContent = '✗ ' + e.message;
      toast('連線失敗', true);
    }
  }

  // ------------------------------------------------------------------ 事件綁定
  function bindEvents() {
    $('btnBack').onclick = function () {
      if (S.screen === 'list' && S.draft && S.draft.lines && S.draft.lines.length &&
          (!S.uploaded || S.uploaded === null)) {
        // 清單尚未上傳 → 回首頁（清單會留著）
        show('home'); return;
      }
      show('home');
    };
    $('btnSettings').onclick = function () {
      if (S.screen === 'settings') { show('home'); return; }
      // 要離開掃碼畫面時先把相機停掉
      stopScan();
      show('settings');
    };
    $('btnHistory').onclick = function () {
      if (S.screen === 'history') { show('home'); return; }
      stopScan();
      show('history');
    };
    Array.prototype.forEach.call(document.querySelectorAll('.mode-btn'), function (b) {
      b.onclick = function () { startMode(b.getAttribute('data-mode')); };
    });
    $('manualBtn').onclick = function () {
      var v = $('manualInput').value;
      if (!v) return;
      $('manualInput').value = '';
      handleCode(v, 'manual');
    };
    $('manualInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); $('manualBtn').click(); }
    });
    $('qtyMinus').onclick = function () { stepQty(-1); };
    $('qtyPlus').onclick = function () { stepQty(1); };
    $('addBtn').onclick = confirmAdd;
    $('qtyInput').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); confirmAdd(); }
    });
    $('bindSearch').addEventListener('input', function () { renderBindList($('bindSearch').value); });
    $('btnBindNew').onclick = function () {
      $('newSkuForm').hidden = false;
      $('btnBindNew').hidden = true;
      $('bindSearch').hidden = true;
      $('bindList').hidden = true;
      $('bindHint').hidden = true;
      $('nsBarcode').textContent = (S.pending && S.pending.barcode) || '';
      try { $('newSkuForm').scrollIntoView({ block: 'center' }); } catch (e) {}
      try { $('nsName').focus(); } catch (e) {}
    };
    $('nsCreate').onclick = createNewSkuFromScan;
    $('nsCancel').onclick = function () {
      $('newSkuForm').hidden = true;
      $('btnBindNew').hidden = false;
      $('bindSearch').hidden = false;
      $('bindList').hidden = false;
      $('bindHint').hidden = false;
      try { $('bindSearch').focus(); } catch (e) {}
    };
    $('btnOpenList').onclick = function () { show('list'); };
    $('btnBackScan').onclick = function () {
      if (S.uploaded) { S.uploaded = null; show('home'); return; }
      show('scan'); startScan();
    };
    $('btnUpload').onclick = upload;
    $('btnSaveCfg').onclick = saveSettings;
    $('btnTestCfg').onclick = testSettings;
  }
  function stepQty(d) {
    var el = $('qtyInput');
    var v = parseInt(String(el.value || '0').replace(/[^\d-]/g, ''), 10);
    if (isNaN(v)) v = 0;
    v = Math.max(0, v + d);
    el.value = String(v);
  }

  // ------------------------------------------------------------------ 啟動
  function boot() {
    restoreCatalog();
    S.draft = load(K.draft, null);
    if (S.draft && !S.draft.kind) S.draft = null;
    bindEvents();
    show('home');
    if (navigator.serviceWorker && location.protocol === 'https:') {
      navigator.serviceWorker.register('sw.js').catch(function () {});
    }
    if (DEMO) return;
    if (S.cfg.token) {
      // 有 Token：背景更新目錄（失敗不吵）
      loadCatalog().then(function () {
        if (S.screen === 'home') renderHome();
      }).catch(function () { /* 離線時用快取 */ });
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
