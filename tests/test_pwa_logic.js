// node 測試 logic.js（純邏輯）
const L = require('../docs/app/logic.js');
const assert = require('assert');

// normalizeBarcode
assert.strictEqual(L.normalizeBarcode(' 690-1234 567890 '), '6901234567890');
assert.strictEqual(L.normalizeBarcode('6901234567890.0'), '6901234567890');
assert.strictEqual(L.normalizeBarcode('abc-123'), 'ABC123');
assert.strictEqual(L.normalizeBarcode(''), '');

const catalog = { version: 1, skus: [
  { code: 'T0008', name: '金屬-銀', series: '金屬', barcodes: ['6901234567890'], stock: 6 },
  { code: 'T0005', name: '雲彩-甜莓', series: '雲彩', barcodes: ['6909876543210', '6909876543211'], stock: 9 },
  { code: 'T0020', name: '夜光-星空', series: '夜光', barcodes: [], stock: 0 },
]};
const idx = L.buildIndex(catalog);
assert.strictEqual(L.findByBarcode(idx, '6901234567890').code, 'T0008');
assert.strictEqual(L.findByBarcode(idx, '690-9876-543211').code, 'T0005');
assert.strictEqual(L.findByBarcode(idx, '0000'), null);
assert.strictEqual(L.searchSkus(idx, '雲彩').length, 1);
assert.strictEqual(L.searchSkus(idx, 'T0020')[0].name, '夜光-星空');

// addLine: RECEIVE 累加、STOCKTAKE 覆蓋
let lines = [];
L.addLine(lines, { barcode: '6901234567890', code: 'T0008', name: '金屬-銀', series: '金屬', qty: 5, ts: 't1' }, 'RECEIVE');
let r = L.addLine(lines, { barcode: '6901234567890', code: 'T0008', name: '金屬-銀', series: '金屬', qty: 7, ts: 't2' }, 'RECEIVE');
assert.strictEqual(r.merged, true);
assert.strictEqual(lines.length, 1);
assert.strictEqual(lines[0].qty, 12);

let st = [];
L.addLine(st, { barcode: '6901234567890', qty: 5 }, 'STOCKTAKE');
r = L.addLine(st, { barcode: '6901234567890', qty: 8 }, 'STOCKTAKE');
assert.strictEqual(st.length, 1);
assert.strictEqual(st[0].qty, 8);

assert.deepStrictEqual(L.totals([{ qty: 3 }, { qty: 4 }]), { lines: 2, qty: 7 });

// buildPayload：入庫 0 會被剔除、盤點 0 保留
const p = L.buildPayload({
  id: 'u-1', kind: 'RECEIVE', operator: '員工A', device: 'Pixel', startedAt: '2026-12-18 10:00:00',
  finishedAt: '2026-12-18 10:05:00', appVersion: '1.8.0',
  lines: [
    { barcode: '6901234567890', qty: 12, ts: '2026-12-18 10:01:00', code: 'T0008' },
    { barcode: '6901111111111', qty: 0 },
    { barcode: '6902222222222', qty: 3, bind: true, code: 'T0020' },
  ],
});
assert.strictEqual(p.id, 'u-1');
assert.strictEqual(p.kind, 'RECEIVE');
assert.strictEqual(p.lines.length, 2);
assert.strictEqual(p.lines[0].barcode, '6901234567890');
assert.strictEqual(p.lines[1].bind, true);
const p2 = L.buildPayload({ id: 'u-2', kind: 'STOCKTAKE', startedAt: 's', lines: [{ barcode: '6901234567890', qty: 0 }] });
assert.strictEqual(p2.lines.length, 1);
assert.strictEqual(p2.lines[0].qty, 0);

// inboxName
const name = L.inboxName(p);
assert.match(name, /^20261218100000_u-1\.json$/);

// aggregateBySeries（依系列排序）
const agg = L.aggregateBySeries([
  { kind: 'RECEIVE', lines: [
    { code: 'T0012', series: '雲彩', qty: 2 }, { code: 'T0008', series: '金屬', qty: 10 },
    { code: 'T0009', series: '金屬', qty: 5 },
  ]},
  { kind: 'STOCKTAKE', lines: [{ code: 'T0008', series: '金屬', qty: 9 }] },
]);
assert.deepStrictEqual(agg.map((x) => x.series), ['金屬', '雲彩']);
const metal = agg[0];
assert.strictEqual(metal.receive_qty, 15);
assert.strictEqual(metal.receive_skus, 2);
assert.strictEqual(metal.stocktake_skus, 1);
assert.strictEqual(metal.stocktake_qty, 9);

// uid
assert.match(L.uuid(), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
assert.strictEqual(L.todayStr(new Date(2026, 11, 18, 9, 5, 7)), '2026-12-18');
assert.strictEqual(L.nowStr(new Date(2026, 11, 18, 9, 5, 7)), '2026-12-18 09:05:07');

console.log('logic.js: all assertions passed');

// 手機上「未知條碼 → 馬上新增 SKU」：new_sku 要原樣帶進 payload
const pNew = L.buildPayload({
  id: 'u-3', kind: 'RECEIVE', operator: '秋', device: 'Android', startedAt: '2026-12-18 10:00:00',
  lines: [
    { barcode: '723459018999', qty: 4, ts: '2026-12-18 10:01:00', bind: true, code: '',
      new_sku: { name: '城市漫步-首爾', series: '城市漫步', brand: 'Tangle' } },
    { barcode: '6901234567890', qty: 2, ts: '2026-12-18 10:02:00' },
  ],
});
assert.strictEqual(pNew.lines.length, 2);
assert.strictEqual(pNew.lines[0].bind, true);
assert.deepStrictEqual(pNew.lines[0].new_sku, { name: '城市漫步-首爾', series: '城市漫步', brand: 'Tangle' });
assert.strictEqual(pNew.lines[1].new_sku, undefined);
console.log('logic.js: new_sku payload assertions passed');
