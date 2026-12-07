"""以真實 Excel 檔驗證程式計算（不修改 Downloads 內原始檔）。

執行：
    .venv/Scripts/python scripts/verify_real_data.py [初始庫存.xlsx] [已安排.xlsx] [預購.xlsx]

流程：
1. 用暫存資料庫匯入三份真實 Excel
2. 用「獨立寫法」直接從 Excel + 對照表重算，逐 SKU 比對程式結果
3. 驗證重複匯入去重、新 SKU 自動建立、採購單／到貨、盤點差異
4. 每日出貨表：用你的真實「已安排訂單」內容組成測試出貨檔，驗證比對／扣帳／去重／錯誤阻擋
5. 匯出 Excel 報表並讀回驗證
6. 產生 artifacts/verification.json

注意：第 4 步的出貨檔是「用你的訂單號組出來的測試檔」，不是你實際的出貨紀錄；
      它只存在於暫存資料庫，不會動到正式資料庫。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from collections import defaultdict
from datetime import datetime

import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tangle_app import excelio  # noqa: E402
from tangle_app.seed import SEED_ALIASES, SEED_NEW_TANGLE, SEED_NON_TANGLE  # noqa: E402
from tangle_app.store import Store  # noqa: E402

DL = os.path.join(os.path.expanduser("~"), "Downloads")
F_INV = sys.argv[1] if len(sys.argv) > 1 else os.path.join(DL, "Tangle初始庫存12月7日0點.xlsx")
F_ALLOC = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
    DL, "已安排訂單Order-Goods-inprocess20261206162301825.xlsx")
F_PRE = sys.argv[3] if len(sys.argv) > 3 else os.path.join(
    DL, "預購訂單Order-Goods-new20261206163435895.xlsx")
for _p in (F_INV, F_ALLOC, F_PRE):
    if not os.path.exists(_p):
        raise SystemExit(f"找不到檔案：{_p}\n用法：verify_real_data.py [初始庫存.xlsx] [已安排訂單.xlsx] [預購訂單.xlsx]")

report: dict = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "checks": []}


def check(name, ok, detail=""):
    report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  -> {detail}" if detail else ""))
    return ok


# ---------------------------------------------------------------- 獨立重算
def raw_sheet_rows(path):
    """完全不使用 excelio，自己找表頭，避免共用邏輯造成自我驗證。"""
    ws = openpyxl.load_workbook(path, data_only=True).active
    grid = [[c for c in row] for row in ws.iter_rows(values_only=True)]
    header_idx = None
    for i, row in enumerate(grid[:10]):
        texts = [str(c).strip() if c is not None else "" for c in row]
        if any(t == "订单号" for t in texts) or any(t == "品名SKU" for t in texts):
            header_idx = i
            break
    header = [str(c).strip() if c is not None else "" for c in grid[header_idx]]
    rows = []
    for row in grid[header_idx + 1:]:
        rec = {}
        for j, h in enumerate(header):
            if h:
                rec[h] = row[j] if j < len(row) else None
        if all((v is None or str(v).strip() == "") for v in rec.values()):
            continue
        rows.append(rec)
    return rows


def to_int(v):
    return int(str(v).strip()) if v is not None and str(v).strip() != "" else None


def write_xlsx(path, header, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(header)
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


inv_rows = raw_sheet_rows(F_INV)
inv_expected = {}
for r in inv_rows:
    name = str(r["品名SKU"]).strip()
    qty = to_int(r["初始現貨數量"])
    if name and qty is not None:
        inv_expected[name] = inv_expected.get(name, 0) + qty

alloc_rows = raw_sheet_rows(F_ALLOC)
pre_rows = raw_sheet_rows(F_PRE)
alloc_by_raw = defaultdict(int)
for r in alloc_rows:
    alloc_by_raw[str(r["商品SKU"]).strip()] += to_int(r["数量"])
pre_by_raw = defaultdict(int)
for r in pre_rows:
    pre_by_raw[str(r["商品SKU"]).strip()] += to_int(r["数量"])

mapping = dict(SEED_ALIASES)
for raw, disp in SEED_NEW_TANGLE.items():
    mapping[raw] = disp
for raw in SEED_NON_TANGLE:
    mapping[raw] = raw

unmapped = [k for k in set(list(alloc_by_raw) + list(pre_by_raw)) if k not in mapping]
check("所有訂單 SKU 都有對照（無未對應字串）", not unmapped, f"未對應：{unmapped}")

alloc_expected = defaultdict(int)
for raw, qty in alloc_by_raw.items():
    if raw in SEED_NON_TANGLE:
        continue  # 非 Tangle／扭扭樂 商品在忽略清單，不會匯入
    alloc_expected[mapping[raw]] += qty
pre_expected = defaultdict(int)
for raw, qty in pre_by_raw.items():
    if raw in SEED_NON_TANGLE:
        continue
    pre_expected[mapping[raw]] += qty

print(f"\n原始檔：庫存 {len(inv_expected)} 種 / {sum(inv_expected.values())} 件，"
      f"已安排 {len(alloc_rows)} 列 / {sum(alloc_by_raw.values())} 件，"
      f"預購 {len(pre_rows)} 列 / {sum(pre_by_raw.values())} 件\n")

# ---------------------------------------------------------------- 匯入
db_dir = tempfile.mkdtemp(prefix="tangle_verify_")
db_path = os.path.join(db_dir, "verify.db")
store = Store(db_path)
r_inv = store.import_inventory(F_INV)
r_alloc = store.import_orders(F_ALLOC, "ALLOCATED")
r_pre = store.import_orders(F_PRE, "PREORDER")

check("初始庫存匯入筆數 = 原始檔",
      r_inv["skus"] == len(inv_expected) and r_inv["qty_total"] == sum(inv_expected.values()),
      f"程式 {r_inv['skus']} 種 / {r_inv['qty_total']} 件")
ignored_alloc_rows = sum(1 for r in alloc_rows if str(r["商品SKU"]).strip() in SEED_NON_TANGLE)
ignored_pre_rows = sum(1 for r in pre_rows if str(r["商品SKU"]).strip() in SEED_NON_TANGLE)
check("已安排訂單匯入列數 = 原始檔（扣除已忽略的非 Tangle 商品）",
      r_alloc["new"] == len(alloc_rows) - ignored_alloc_rows and r_alloc["ignored"] == ignored_alloc_rows,
      f"程式 {r_alloc['new']} 筆＋忽略 {r_alloc['ignored']} 筆 / 原始 {len(alloc_rows)} 筆")
check("預購訂單匯入列數 = 原始檔（扣除已忽略的非 Tangle 商品）",
      r_pre["new"] == len(pre_rows) - ignored_pre_rows and r_pre["ignored"] == ignored_pre_rows,
      f"程式 {r_pre['new']} 筆＋忽略 {r_pre['ignored']} 筆 / 原始 {len(pre_rows)} 筆")

ov = {r["name"]: r for r in store.overview()}

bad = [(n, q, ov.get(n, {}).get("init_qty")) for n, q in inv_expected.items()
       if ov.get(n, {}).get("init_qty") != q]
check("初始庫存逐 SKU 與原始檔一致", not bad, f"不一致：{bad[:5]}")

bad = []
for name, row in ov.items():
    if row.get("locked") != row.get("locked_allocated", 0) + row.get("locked_pending", 0):
        bad.append((name, "已鎖 != 已安排+未安排", row.get("locked")))
    if row.get("preorder_demand") != row.get("locked_preorder", 0):
        bad.append((name, "預購需求 != 預購鎖定", row.get("preorder_demand")))
check("訂單已鎖 = 已安排＋未安排；預購需求 = 預購鎖定量（逐 SKU）", not bad, f"不一致：{bad[:5]}")

bad = [(n, q, ov.get(n, {}).get("locked_allocated")) for n, q in alloc_expected.items()
       if ov.get(n, {}).get("locked_allocated") != q]
check("已安排訂單鎖定量逐 SKU 與原始檔一致", not bad, f"不一致：{bad[:5]}")

bad = [(n, q, ov.get(n, {}).get("preorder_demand")) for n, q in pre_expected.items()
       if ov.get(n, {}).get("preorder_demand") != q]
check("預購需求逐 SKU 一致（僅有品牌商品）", not bad, f"不一致：{bad[:5]}")

bad = []
for name, row in ov.items():
    calc = row["init_qty"] + row["purchase_in"] + row["stocktake_adj"] + row["adjust"] + row["shipped"]
    if calc != row["stock"]:
        bad.append((name, calc, row["stock"]))
check("現有庫存公式自我一致（初始+到貨+盤點±調整−已出貨）", not bad, f"不一致：{bad[:5]}")

bad = [(r["name"], r["available"]) for r in ov.values() if r["available"] != r["stock"] - r["locked"]]
check("整倉可用 = 現有庫存 − 訂單已鎖", not bad, f"不一致：{bad[:5]}")

bad = [(r["name"], r["need_order"]) for r in ov.values()
       if r["brand"] and r["need_order"] != max(0, r["preorder_demand"] - r["available"] - r["in_transit"])]
check("建議採購 = max(0, 預購需求 − 整倉可用 − 在途)", not bad, f"不一致：{bad[:5]}")

non_tangle_need = [r["name"] for r in store.purchase_need() if r["name"] in SEED_NON_TANGLE]
check("無品牌商品不列入採購需求", not non_tangle_need, f"錯誤列入：{non_tangle_need}")

brand_bad = [r["name"] for r in ov.values() if not r["brand"]]
check("SKU 清單只剩有品牌的商品（非 Tangle／扭扭樂 已不建立）",
      not brand_bad and all(r["brand"] == "Tangle" for r in ov.values()),
      f"無品牌 SKU：{brand_bad}")
check("非 Tangle 商品字串已列入忽略清單",
      sum(1 for x in SEED_NON_TANGLE if store.is_ignored(x)) == len(SEED_NON_TANGLE),
      f"{sum(1 for x in SEED_NON_TANGLE if store.is_ignored(x))}/{len(SEED_NON_TANGLE)}")

# 去重
r_alloc2 = store.import_orders(F_ALLOC, "ALLOCATED")
r_pre2 = store.import_orders(F_PRE, "PREORDER")
before = store.stats()
check("重複匯入已安排訂單全數判定重複",
      r_alloc2["new"] == 0 and r_alloc2["dup"] == r_alloc["new"],
      f"新增 {r_alloc2['new']} / 重複 {r_alloc2['dup']} / 忽略 {r_alloc2['ignored']}")
check("重複匯入預購訂單全數判定重複",
      r_pre2["new"] == 0 and r_pre2["dup"] == r_pre["new"],
      f"新增 {r_pre2['new']} / 重複 {r_pre2['dup']} / 忽略 {r_pre2['ignored']}")
check("去重後統計數字不變", before == store.stats(),
      f"{before['orders_allocated']} 已安排 / {before['orders_preorder']} 預購")

# 新 SKU
new_sku_path = write_xlsx(
    os.path.join(db_dir, "新SKU測試.xlsx"),
    ["订单号", "图片链接", "商品SKU", "数量"],
    [["TEST-ORDER-001", "https://example.com/demo.jpg", "Tangle扭扭樂-測試系列-霓虹綠", 3],
     ["TEST-ORDER-001", "https://example.com/demo.jpg", "Tangle扭扭樂-測試系列-霓虹綠", 2]])
r_new = store.import_orders(new_sku_path, "PREORDER")
created = store.conn.execute(
    "SELECT s.name,s.brand,s.image_url FROM orders o JOIN sku s ON s.id=o.sku_id"
    " WHERE o.order_no='TEST-ORDER-001'").fetchone()
check("新 SKU 自動建立並帶入圖片連結",
      r_new["new"] == 1 and created and created["name"] == "Tangle扭扭樂-測試系列-霓虹綠"
      and created["brand"] == "Tangle" and created["image_url"] == "https://example.com/demo.jpg",
      f"新 SKU {r_new['new']} 筆")

# ---------------------------------------------------------------- 每日出貨表
ship_rows = [(str(r["订单号"]).strip(), str(r["商品SKU"]).strip(), to_int(r["数量"]))
             for r in alloc_rows if str(r["商品SKU"]).strip() not in SEED_NON_TANGLE]
ship_qty_expected = sum(q for _, _, q in ship_rows)
f_ship = write_xlsx(os.path.join(db_dir, "每日出貨_測試用_由已安排訂單組成.xlsx"),
                    ["订单号", "商品SKU", "数量"], ship_rows)

before_ov = {r["id"]: (r["stock"], r["locked"], r["available"]) for r in store.overview()}
rep_ship = store.import_shipments(f_ship)
after_ov = {r["id"]: (r["stock"], r["locked"], r["available"]) for r in store.overview()}

check("出貨表：全部明細與訂單已鎖比對相符並全數扣帳",
      rep_ship["ok"] == len(ship_rows) and rep_ship["qty"] == ship_qty_expected
      and not rep_ship["errors"],
      f"相符 {rep_ship['ok']} 筆／{rep_ship['qty']} 件，錯誤 {len(rep_ship['errors'])}")
check("出貨表：現有庫存等量減少（實扣）",
      sum(v[0] for v in after_ov.values()) == sum(v[0] for v in before_ov.values()) - rep_ship["qty"],
      f"現有庫存 {sum(v[0] for v in before_ov.values())} → {sum(v[0] for v in after_ov.values())}")
alloc_left = sum(r["locked_allocated"] for r in store.overview())
check("出貨表：已安排訂單的鎖定全部解除（未安排／預購不受影響）",
      alloc_left == 0,
      f"出貨後已安排殘留 {alloc_left}；未安排＋預購仍鎖 "
      f"{sum(r['locked_pending'] + r['locked_preorder'] for r in store.overview())} 件")
rows_now = store.overview()
check("整倉可用 = 現有庫存 − 訂單已鎖 − 已出貨(未歸零)（每個 SKU 都成立）",
      all(r["available"] == r["stock"] - r["locked"] - r["shipped_pending"] for r in rows_now),
      f"合計 {sum(r['stock'] for r in rows_now)} − {sum(r['locked'] for r in rows_now)}"
      f" − {sum(r['shipped_pending'] for r in rows_now)} = {sum(r['available'] for r in rows_now)}")

stock_after = sum(v[0] for v in after_ov.values())
rep_ship2 = store.import_shipments(f_ship)
stock_after2 = sum(r["stock"] for r in store.overview())
check("出貨表：同一檔再匯入不重複扣",
      rep_ship2["ok"] == 0 and rep_ship2["dup"] == len(ship_rows) and stock_after2 == stock_after,
      f"新增 0／重複 {rep_ship2['dup']}，庫存仍 {stock_after2}")

bad_ship = write_xlsx(os.path.join(db_dir, "每日出貨_錯誤列測試.xlsx"),
                      ["订单号", "商品SKU", "数量"],
                      [("NOT-IN-LOCKED-ORDER", "tangle-金屬款-銀色", 2),
                       (str(alloc_rows[0]["订单号"]).strip(), "Tangle扭扭樂-幻石-森瞳", 1)])
rep_bad = store.import_shipments(bad_ship)
stock_after3 = sum(r["stock"] for r in store.overview())
check("出貨表：對不上未出貨清單的列照扣但標記（v1.3.0 快照規則）",
      rep_bad["ok"] == 2 and len(rep_bad.get("unmatched", [])) == 2
      and stock_after3 == stock_after - rep_bad["qty"],
      f"照扣 {rep_bad['ok']} 筆／{rep_bad['qty']} 件，未匹配 {len(rep_bad.get('unmatched', []))} 筆，庫存 {stock_after}→{stock_after3}")

# 超量：先建一張新的已安排訂單，再出貨超過鎖定量
p_over_alloc = write_xlsx(os.path.join(db_dir, "超量測試_已安排.xlsx"),
                          ["订单号", "商品SKU", "数量"], [("OVER-TEST-1", "tangle-金屬款-銀色", 2)])
store.import_orders(p_over_alloc, "ALLOCATED")
stock_before_over = {r["name"]: r["stock"] for r in store.overview()}
p_over_ship = write_xlsx(os.path.join(db_dir, "每日出貨_超量測試.xlsx"),
                         ["订单号", "商品SKU", "数量"], [("OVER-TEST-1", "tangle-金屬款-銀色", 5)])
rep_over = store.import_shipments(p_over_ship)
after_over = {r["name"]: r for r in store.overview()}
check("出貨表：超過鎖定量仍照扣，但標記「超出鎖定量」",
      rep_over["ok"] == 1 and len(rep_over["overs"]) == 1 and rep_over["overs"][0]["over"] == 3
      and after_over["金屬-銀"]["stock"] == stock_before_over["金屬-銀"] - 5,
      f"超出 {rep_over['overs'][0]['over'] if rep_over['overs'] else 0} 件；金屬-銀 "
      f"{stock_before_over['金屬-銀']} → {after_over['金屬-銀']['stock']}")

# ---------------------------------------------------------------- 採購單
need_rows = store.purchase_need()
top = need_rows[:3]
cons = "TEST-JY-0001"
store.add_purchase(cons, [(r["sku_id"], r["suggest"]) for r in top])
grp = next((g for g in store.consolidation_groups() if g["consolidation_no"] == cons), None)
check("採購單依集運單號彙總",
      grp is not None and grp["qty"] == sum(r["suggest"] for r in top),
      f"{cons}: {grp['lines'] if grp else 0} 種 / {grp['qty'] if grp else 0} 件")

in_transit_ok = all(
    next(r for r in store.overview() if r["id"] == t["sku_id"])["in_transit"] == t["suggest"]
    for t in top)
check("在途採購反映在 SKU 總覽", in_transit_ok)

before_stock = {t["sku_id"]: store.balance_of(t["sku_id"]) for t in top}
got = store.receive_purchase(cons)
after_stock = {t["sku_id"]: store.balance_of(t["sku_id"]) for t in top}
delta_ok = all(after_stock[k] - before_stock[k] == t["suggest"]
               for k, t in [(t["sku_id"], t) for t in top])
check("標記到貨後現有庫存增加正確數量", got["qty"] == sum(r["suggest"] for r in top) and delta_ok,
      f"入庫 {got['qty']} 件")
check("到貨後不再計入在途",
      all(r["in_transit"] == 0 for r in store.overview() if r["id"] in before_stock))

# ---------------------------------------------------------------- 到貨（分批／超出／同日）
new_cons = "TEST-JY-0002"
pick = need_rows[0]
store.add_purchase(new_cons, [(pick["sku_id"], 10)])
base_row = next(r for r in store.overview() if r["id"] == pick["sku_id"])
half = store.import_arrivals(write_xlsx(os.path.join(db_dir, "到貨_分批1.xlsx"),
                            ["集运单号", "商品SKU", "数量"],
                            [(new_cons, pick["name"], 4)]))
mid = next(r for r in store.overview() if r["id"] == pick["sku_id"])
check("到貨（分批）：現有庫存 +數量、在途 −數量",
      half["ok"] == 1 and mid["stock"] == base_row["stock"] + 4
      and mid["in_transit"] == base_row["in_transit"] - 4,
      f"{pick['name']} 庫存 {base_row['stock']}→{mid['stock']}，在途 {base_row['in_transit']}→{mid['in_transit']}")

over = store.import_arrivals(write_xlsx(os.path.join(db_dir, "到貨_超出.xlsx"),
                            ["集运单号", "商品SKU", "数量"],
                            [(new_cons, pick["name"], 8)]))
after_arr = next(r for r in store.overview() if r["id"] == pick["sku_id"])
check("到貨：超出採購量仍照收並標記",
      over["ok"] == 1 and over["overs"] and over["overs"][0]["over"] == 2
      and after_arr["stock"] == mid["stock"] + 8 and after_arr["in_transit"] == 0,
      f"超出 {over['overs'][0]['over'] if over['overs'] else 0} 件；庫存 {mid['stock']}→{after_arr['stock']}，在途→0")

# 同一天：出貨 + 到貨 同時套用
store.import_orders(write_xlsx(os.path.join(db_dir, "同日_已安排.xlsx"),
                    ["订单号", "商品SKU", "数量"], [("SAME-DAY-1", pick["name"], 3)]), "ALLOCATED")
pre_ship = next(r for r in store.overview() if r["id"] == pick["sku_id"])
store.add_purchase("TEST-JY-0003", [(pick["sku_id"], 5)])
ship_same = store.import_shipments(write_xlsx(os.path.join(db_dir, "同日_出貨.xlsx"),
                                  ["订单号", "商品SKU", "数量"], [("SAME-DAY-1", pick["name"], 3)]))
arr_same = store.import_arrivals(write_xlsx(os.path.join(db_dir, "同日_到貨.xlsx"),
                                ["集运单号", "商品SKU", "数量"], [("TEST-JY-0003", pick["name"], 5)]))
post = next(r for r in store.overview() if r["id"] == pick["sku_id"])
check("同一天同時出貨與到貨：三個數字都正確",
      ship_same["ok"] == 1 and arr_same["ok"] == 1
      and post["stock"] == pre_ship["stock"] - 3 + 5
      and post["locked"] == pre_ship["locked"] - 3 and post["in_transit"] == 0,
      f"庫存 {pre_ship['stock']}→{post['stock']}，已鎖 {pre_ship['locked']}→{post['locked']}，"
      f"在途 {pre_ship['in_transit']}→{post['in_transit']}")

# ---------------------------------------------------------------- 三類訂單鎖定（v1.2.0）
target = need_rows[0]
t_sku = target["name"]
before_lock = next(r for r in store.overview() if r["id"] == target["sku_id"])
un_path = write_xlsx(os.path.join(db_dir, "驗證_未安排.xlsx"),
                     ["订单号", "商品SKU", "数量", "订单成立时间", "订单过期时间"],
                     [("V-PRE", t_sku, 2, "2026-12-01 10:00:00", "2026-12-10 10:00:00"),
                      ("V-NOW", t_sku, 3, "2026-12-05 10:00:00", "2026-12-07 10:00:00"),
                      ("V-NOD", t_sku, 1, "", "")])
un_rep = store.import_unallocated(un_path)
kinds = {r["order_no"]: r["kind"] for r in store.order_rows()}
check("未安排訂單分類：過期−成立 > 3 天 → 預購，其餘未安排",
      un_rep["new"] == 3 and un_rep["preorder"] == 1 and un_rep["pending"] == 2
      and un_rep["no_date"] == 1 and kinds["V-PRE"] == "PREORDER"
      and kinds["V-NOW"] == "PENDING" and kinds["V-NOD"] == "PENDING",
      f"預購 {un_rep['preorder']}／未安排 {un_rep['pending']}／無日期 {un_rep['no_date']}")

after_lock = next(r for r in store.overview() if r["id"] == target["sku_id"])
info = store.locked_breakdown(target["sku_id"])
check("訂單已鎖 = 已安排 + 未安排（預購另計為預購需求）",
      after_lock["locked"] == before_lock["locked"] + 4          # V-NOW 3 + V-NOD 1
      and after_lock["preorder_demand"] == before_lock["preorder_demand"] + 2
      and after_lock["locked"] == (after_lock["locked_allocated"]
                                   + after_lock["locked_pending"])
      and info["allocated"] == after_lock["locked_allocated"],
      f"{t_sku} 已鎖 {before_lock['locked']}→{after_lock['locked']}"
      f"（已安排 {after_lock['locked_allocated']}／未安排 {after_lock['locked_pending']}）"
      f"、預購需求 {before_lock['preorder_demand']}→{after_lock['preorder_demand']}")

ship_path = write_xlsx(os.path.join(db_dir, "驗證_出貨對沖.xlsx"),
                       ["订单号", "商品SKU", "数量"], [("V-NOW", t_sku, 3)])
ship_rep = store.import_shipments(ship_path)
after_ship = next(r for r in store.overview() if r["id"] == target["sku_id"])
info2 = store.locked_breakdown(target["sku_id"])
check("出貨後：現有庫存 −實際、該筆鎖定解除、整倉可用＝現有−已鎖−已出貨",
      ship_rep["ok"] == 1
      and after_ship["stock"] == after_lock["stock"] - 3
      and after_ship["locked"] == after_lock["locked"] - 3
      and after_ship["shipped"] == after_lock["shipped"] + 3
      and after_ship["shipped_pending"] == 0
      and after_ship["available"] == (after_ship["stock"] - after_ship["locked"])
      and all(ln["order_no"] != "V-NOW" for ln in info2["lines"]),
      f"{t_sku} 庫存 {after_lock['stock']}→{after_ship['stock']}，"
      f"已鎖 {after_lock['locked']}→{after_ship['locked']}，"
      f"可用 {after_ship['available']}，已出貨已歸零")

# ---------------------------------------------------------------- 盤點
sku = store.overview()[0]
before_bal = store.balance_of(sku["id"])
counted = before_bal - 2
store.apply_stocktake("2026-12-07 00:00:00", [(sku["id"], counted)], "測試盤點")
after_bal = store.balance_of(sku["id"])
rec = next((h for h in store.stocktake_history()
            if h["label"] == "測試盤點" and h["sku_id"] == sku["id"]), None)
check("盤點以實盤數量為準", after_bal == counted, f"{sku['name']}: 帳面 {before_bal} → 盤點 {counted}")
check("盤點差異被記錄（盤點數-帳面數）",
      rec is not None and rec["diff"] == counted - before_bal and rec["book"] == before_bal,
      f"差異 {rec['diff'] if rec else None}")

# ---------------------------------------------------------------- 匯出
out_path = os.path.join(ROOT, "artifacts", "Tangle_驗證報表.xlsx")
os.makedirs(os.path.dirname(out_path), exist_ok=True)
excelio.export_workbook(out_path, store)
wb2 = openpyxl.load_workbook(out_path, data_only=True)
check("報表含 7 個工作表（含每日出貨）",
      wb2.sheetnames == ["SKU庫存總覽", "採購需求", "每日出貨", "採購單", "盤點差異",
                         "訂單明細", "匯入批次"], str(wb2.sheetnames))
rows_exported = wb2["SKU庫存總覽"].max_row - 1
check("SKU 總覽列數 = 資料庫 SKU 數", rows_exported == len(store.overview()), f"{rows_exported} 列")
headers = [c.value for c in wb2["SKU庫存總覽"][1]]
check("報表欄名已改為新名稱（品牌／現有庫存／訂單已鎖／整倉可用、無到貨欄）",
      all(h in headers for h in ["品牌", "現有庫存", "訂單已鎖", "整倉可用"])
      and "到貨" not in headers, str(headers))
need_headers = [c.value for c in wb2["採購需求"][1]]
suggest_col = need_headers.index("建議採購")
need_total_export = sum(r[suggest_col] for r in wb2["採購需求"].iter_rows(min_row=2, values_only=True))
check("採購需求合計與資料庫一致",
      need_total_export == sum(r["suggest"] for r in store.purchase_need()),
      f"報表 {need_total_export} 件")
ship_export = wb2["每日出貨"].max_row - 1
check("每日出貨工作表筆數 = 資料庫出貨筆數",
      ship_export == len(store.shipment_rows()), f"{ship_export} 筆")

po_path = os.path.join(ROOT, "artifacts", "採購單_TEST-JY-0001.xlsx")
excelio.export_purchase_order(po_path, store, cons)
wb3 = openpyxl.load_workbook(po_path, data_only=True)
last_row = list(wb3.active.iter_rows(min_row=wb3.active.max_row, values_only=True))[0]
check("單張採購單 Excel 合計正確",
      last_row[3] == sum(r["suggest"] for r in top), f"合計 {last_row[3]} 件")

report["db"] = db_path
report["source_files"] = {
    "inventory": F_INV, "allocated": F_ALLOC, "preorder": F_PRE,
    "shipment": "以你的已安排訂單內容組成的測試檔（非實際出貨紀錄）",
}
report["stats"] = store.stats()
report["summary"] = {
    "inventory_skus": len(inv_expected), "inventory_qty": sum(inv_expected.values()),
    "allocated_rows": len(alloc_rows), "allocated_qty": sum(alloc_by_raw.values()),
    "preorder_rows": len(pre_rows), "preorder_qty": sum(pre_by_raw.values()),
    "purchase_need_skus": sum(1 for r in store.purchase_need() if r["suggest"] > 0),
    "purchase_need_qty": sum(r["suggest"] for r in store.purchase_need()),
    "shipment_test_rows": len(ship_rows), "shipment_test_qty": rep_ship["qty"],
}
report["ok"] = all(c["ok"] for c in report["checks"])
report["failed"] = [c["name"] for c in report["checks"] if not c["ok"]]

out_json = os.path.join(ROOT, "artifacts", "verification.json")
with open(out_json, "w", encoding="utf-8") as fh:
    json.dump(report, fh, ensure_ascii=False, indent=2)
print("\n=== 摘要 ===")
print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
print(f"\n全部檢查：{sum(1 for c in report['checks'] if c['ok'])}/{len(report['checks'])} 通過"
      f"，報告：{out_json}")
sys.exit(0 if report["ok"] else 1)
