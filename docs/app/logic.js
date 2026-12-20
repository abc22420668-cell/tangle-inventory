/* Tangle 掃碼 App 的純邏輯（瀏覽器與 Node 測試共用） */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TangleLogic = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function normalizeBarcode(v) {
    if (v === null || v === undefined) return '';
    var s = String(v).trim();
    if (!s) return '';
    if (/^\d+\.0+$/.test(s)) s = s.split('.')[0];
    s = s.replace(/[\s\u3000\-_]/g, '');
    return s.toUpperCase();
  }

  function two(n) { return (n < 10 ? '0' : '') + n; }

  function nowStr(d) {
    d = d || new Date();
    return d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()) + ' ' +
      two(d.getHours()) + ':' + two(d.getMinutes()) + ':' + two(d.getSeconds());
  }

  function todayStr(d) { return nowStr(d).slice(0, 10); }

  function uuid() {
    if (typeof crypto !== 'undefined' && crypto.randomUUID) {
      try { return crypto.randomUUID(); } catch (e) { /* fall through */ }
    }
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
      var r = Math.random() * 16 | 0, v = c === 'x' ? r : (r & 0x3 | 0x8);
      return v.toString(16);
    });
  }

  /* 目錄索引：{byBarcode:{條碼:sku}, byCode:{代碼:sku}, skus:[...]} */
  function buildIndex(catalog) {
    var idx = { byBarcode: {}, byCode: {}, skus: [] };
    var skus = (catalog && catalog.skus) || [];
    for (var i = 0; i < skus.length; i++) {
      var s = skus[i];
      idx.skus.push(s);
      idx.byCode[s.code] = s;
      var bcs = s.barcodes || [];
      for (var j = 0; j < bcs.length; j++) idx.byBarcode[normalizeBarcode(bcs[j])] = s;
    }
    return idx;
  }

  function findByBarcode(idx, barcode) {
    if (!idx) return null;
    return idx.byBarcode[normalizeBarcode(barcode)] || null;
  }

  function searchSkus(idx, q) {
    q = String(q || '').trim().toLowerCase();
    if (!q || !idx) return [];
    var out = [];
    for (var i = 0; i < idx.skus.length; i++) {
      var s = idx.skus[i];
      var hay = (s.code + ' ' + s.name + ' ' + s.series).toLowerCase();
      if (hay.indexOf(q) >= 0) out.push(s);
      if (out.length >= 40) break;
    }
    return out;
  }

  /* 加入清單：同一條碼（或同一 SKU）已存在 → 入庫累加、盤點以最後輸入為準 */
  function addLine(lines, line, mode) {
    var bc = normalizeBarcode(line.barcode || '');
    var key = bc || ('code:' + (line.code || ''));
    for (var i = 0; i < lines.length; i++) {
      var L = lines[i];
      var lk = normalizeBarcode(L.barcode || '') || ('code:' + (L.code || ''));
      if (lk === key) {
        if (mode === 'STOCKTAKE') L.qty = Number(line.qty) || 0;
        else L.qty = (Number(L.qty) || 0) + (Number(line.qty) || 0);
        if (line.code && !L.code) L.code = line.code;
        if (line.bind) L.bind = true;
        L.ts = line.ts;
        return { merged: true, index: i, line: L };
      }
    }
    lines.push(line);
    return { merged: false, index: lines.length - 1, line: line };
  }

  function totals(lines) {
    var qty = 0;
    for (var i = 0; i < (lines || []).length; i++) qty += Number(lines[i].qty) || 0;
    return { lines: (lines || []).length, qty: qty };
  }

  function buildPayload(opts) {
    var out = [];
    var lines = opts.lines || [];
    for (var i = 0; i < lines.length; i++) {
      var l = lines[i];
      if (!l) continue;
      var qty = Number(l.qty) || 0;
      if (opts.kind === 'RECEIVE' && qty <= 0) continue;
      if (opts.kind === 'STOCKTAKE' && qty < 0) continue;
      var o = { barcode: normalizeBarcode(l.barcode || ''), qty: qty, ts: l.ts || opts.startedAt };
      if (l.code) o.code = l.code;
      if (l.bind) o.bind = true;
      if (l.new_sku && l.new_sku.name) {
        o.new_sku = { name: String(l.new_sku.name) };
        if (l.new_sku.series) o.new_sku.series = String(l.new_sku.series);
        if (l.new_sku.brand) o.new_sku.brand = String(l.new_sku.brand);
      }
      out.push(o);
    }
    return {
      id: opts.id, kind: opts.kind, operator: opts.operator || '', device: opts.device || '',
      started_at: opts.startedAt, finished_at: opts.finishedAt || opts.startedAt,
      app_version: opts.appVersion || '', lines: out
    };
  }

  /* 依系列匯總：{series, receive_qty, receive_skus, stocktake_skus, stocktake_qty}，系列排序 */
  function aggregateBySeries(sessions) {
    var map = {};
    (sessions || []).forEach(function (s) {
      (s.lines || []).forEach(function (L) {
        var key = L.series || '（未分類）';
        var g = map[key] || (map[key] = {
          series: key, receive_qty: 0, stocktake_qty: 0,
          _recv: {}, _st: {}
        });
        if (s.kind === 'RECEIVE') {
          g.receive_qty += Number(L.qty) || 0;
          g._recv[L.code || L.name || L.barcode] = 1;
        } else {
          g.stocktake_qty += Number(L.qty) || 0;
          g._st[L.code || L.name || L.barcode] = 1;
        }
      });
    });
    return Object.keys(map).map(function (k) {
      var g = map[k];
      return {
        series: k, receive_qty: g.receive_qty, receive_skus: Object.keys(g._recv).length,
        stocktake_skus: Object.keys(g._st).length, stocktake_qty: g.stocktake_qty
      };
    }).sort(function (a, b) {
      if (a.series === '（未分類）') return 1;
      if (b.series === '（未分類）') return -1;
      return a.series < b.series ? -1 : (a.series > b.series ? 1 : 0);
    });
  }

  function inboxName(payload) {
    var ts = String(payload.started_at || nowStr()).replace(/[^0-9]/g, '');
    return ts + '_' + String(payload.id || uuid()).slice(0, 8) + '.json';
  }

  return {
    normalizeBarcode: normalizeBarcode, nowStr: nowStr, todayStr: todayStr, uuid: uuid,
    buildIndex: buildIndex, findByBarcode: findByBarcode, searchSkus: searchSkus,
    addLine: addLine, totals: totals, buildPayload: buildPayload,
    aggregateBySeries: aggregateBySeries, inboxName: inboxName
  };
});
