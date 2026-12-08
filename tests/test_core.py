"""核心邏輯測試（全部使用合成小檔，不依賴 Downloads 內的私人資料）。"""
from __future__ import annotations

import os

import openpyxl
import pytest

from tangle_app import excelio, normalize as nz
from tangle_app.store import Store


@pytest.fixture()
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


def make_xlsx(path, rows, sheet_name=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    if sheet_name:
        ws.title = sheet_name
    for r in rows:
        ws.append(r)
    wb.save(str(path))
    return str(path)


# ---------------------------------------------------------------- normalize
def test_norm_unifies_trad_simplified_and_decorations():
    assert nz.norm("tangle-金屬款-銀色") == nz.norm("金屬-銀")
    assert nz.norm("tangle-雲彩款-正版Tangle粉雪(拆封不退)") == nz.norm("雲彩-粉雪")
    assert nz.norm("tangle扭扭樂-光感泡泡糖-青蘋泡") == nz.norm("泡泡糖-青苹泡")


def test_norm_keeps_different_products_apart():
    assert nz.norm("金屬-銀") != nz.norm("金屬-玫金")
    assert nz.norm("城市漫步-上海") != nz.norm("城市漫步-京都")


def test_score_prefers_same_colour():
    cands = ["金屬-銀", "金屬-玫金", "金屬-酷黑"]
    best = max(cands, key=lambda c: nz.score("tangle-金屬款-玫金色", c))
    assert best == "金屬-玫金"


def test_series_of():
    assert nz.series_of("溫變-晚霞") == "溫變"
    assert nz.series_of("tangle扭扭樂-城市漫步 - 巴黎") == "城市漫步"


# ---------------------------------------------------------------- Excel 解析
def test_read_sheet_detects_order_columns(tmp_path):
    p = make_xlsx(tmp_path / "o.xlsx", [
        ["订单号", "商品SKU", "数量", "图片链接"],
        ["A1", "tangle-金屬款-銀色", "2", "http://x/1.jpg"],
    ])
    sheet = excelio.read_sheet(p)
    assert sheet["kind"] == "orders"
    assert sheet["columns"]["order_no"] == 0
    assert sheet["rows"][0]["qty"] == "2"


def test_read_sheet_finds_header_below_titles(tmp_path):
    p = make_xlsx(tmp_path / "i.xlsx", [
        ["", "", "", "Tangle現貨數量"],
        ["", "", "", ""],
        ["", "", "", "品名SKU", "初始現貨數量"],
        ["", "", "", "舒心-粉", "8"],
    ])
    sheet = excelio.read_sheet(p)
    assert sheet["kind"] == "inventory"
    assert len(sheet["rows"]) == 1
    assert sheet["rows"][0]["qty"] == "8"


# ---------------------------------------------------------------- 庫存流程
def test_inventory_allocated_preorder_flow(store, tmp_path):
    inv = make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"],
        ["舒心-粉", 10],
        ["金屬-銀", 3],
    ])
    store.import_inventory(inv)
    alloc = make_xlsx(tmp_path / "alloc.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["O1", "tangle-金屬款-銀色", 2],
    ])
    store.import_orders(alloc, "ALLOCATED")
    pre = make_xlsx(tmp_path / "pre.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["P1", "tangle-金属款-银色", 5],
        ["P2", "tangle-8807 舒心-粉色", 4],
    ])
    store.import_orders(pre, "PREORDER")

    ov = {r["name"]: r for r in store.overview()}
    assert ov["金屬-銀"]["init_qty"] == 3
    assert ov["金屬-銀"]["alloc_qty"] == -2
    assert ov["金屬-銀"]["stock"] == 3          # 現有庫存（貨還在倉）
    # 訂單已鎖 = 已安排 2（預購不算進已鎖，另計「預購需求」）
    assert ov["金屬-銀"]["locked"] == 2
    assert ov["金屬-銀"]["locked_allocated"] == 2
    assert ov["金屬-銀"]["locked_preorder"] == 5
    # 整倉可用 = 現有庫存 3 − 已鎖 2 − 已出貨(未歸零) 0 = 1
    assert ov["金屬-銀"]["available"] == 1
    assert ov["金屬-銀"]["preorder_demand"] == 5
    # 建議採購 = 預購需求 5 − 整倉可用 1 − 在途 0 = 4
    assert ov["金屬-銀"]["need_order"] == 4
    assert ov["舒心-粉"]["preorder_demand"] == 4
    assert ov["舒心-粉"]["need_order"] == 0


def test_reimport_orders_is_idempotent(store, tmp_path):
    inv = make_xlsx(tmp_path / "inv.xlsx", [["品名SKU", "初始現貨數量"], ["舒心-粉", 10]])
    store.import_inventory(inv)
    alloc = make_xlsx(tmp_path / "alloc.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "tangle-8807 舒心-粉色", 2]])
    store.import_orders(alloc, "ALLOCATED")
    first = store.stats()
    rep = store.import_orders(alloc, "ALLOCATED")
    assert rep["new"] == 0 and rep["dup"] == 1
    assert store.stats() == first
    row = [r for r in store.overview() if r["name"] == "舒心-粉"][0]
    assert row["stock"] == 10 and row["locked"] == 2 and row["available"] == 8


def test_new_sku_created_with_image(store, tmp_path):
    pre = make_xlsx(tmp_path / "pre.xlsx", [
        ["订单号", "图片链接", "商品SKU", "数量"],
        ["P9", "http://img/9.jpg", "tangle扭扭樂-全新系列-螢光橘", 3],
    ])
    rep = store.import_orders(pre, "PREORDER")
    assert rep["new"] == 1
    row = [r for r in store.overview() if "螢光橘" in r["name"]][0]
    assert row["image_url"] == "http://img/9.jpg"
    assert row["is_tangle"] is True
    assert row["preorder_demand"] == 3


def test_non_tangle_sku_ignored_on_import(store, tmp_path):
    """非 Tangle／扭扭樂 商品預設在忽略清單，匯入時直接跳過、不建立 SKU。"""
    pre = make_xlsx(tmp_path / "pre.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["P1", "迷你迴力車（顏色隨機）", 5],
        ["P1", "tangle-8807 舒心-粉色", 2],
    ])
    rep = store.import_orders(pre, "PREORDER")
    assert rep["new"] == 1 and rep["ignored"] == 1
    assert not [r for r in store.overview() if "迴力車" in r["name"]]
    assert all("迴力車" not in r["name"] for r in store.purchase_need())


def test_purchase_order_and_receive(store, tmp_path):
    inv = make_xlsx(tmp_path / "inv.xlsx", [["品名SKU", "初始現貨數量"], ["舒心-粉", 1]])
    store.import_inventory(inv)
    sku = [r for r in store.overview() if r["name"] == "舒心-粉"][0]
    store.add_purchase("JY001", [(sku["id"], 6)])
    store.add_purchase("JY001", [(sku["id"], 4)])  # 同集運單號同 SKU 應合併
    rows = store.purchase_rows("JY001")
    assert len(rows) == 1 and rows[0]["qty"] == 10
    assert store.overview()[0]["in_transit"] == 10
    got = store.receive_purchase("JY001")
    assert got["qty"] == 10
    after = [r for r in store.overview() if r["name"] == "舒心-粉"][0]
    assert after["stock"] == 11 and after["in_transit"] == 0
    # 再次到貨不應重複入庫
    assert store.receive_purchase("JY001")["qty"] == 0
    assert [r for r in store.overview() if r["name"] == "舒心-粉"][0]["stock"] == 11


def test_stocktake_overrides_book_and_records_diff(store, tmp_path):
    inv = make_xlsx(tmp_path / "inv.xlsx", [["品名SKU", "初始現貨數量"], ["舒心-粉", 10]])
    store.import_inventory(inv)
    sku = [r for r in store.overview() if r["name"] == "舒心-粉"][0]
    rep = store.apply_stocktake("2026-12-01 23:00:00", [(sku["id"], 7)], "第一週")
    assert rep["changed"] == 1
    assert store.balance_of(sku["id"]) == 7
    hist = store.stocktake_history()[0]
    assert hist["book"] == 10 and hist["counted"] == 7 and hist["diff"] == -3
    # 盤點後再鎖定訂單：現有庫存仍以盤點數為準，鎖定只影響整倉可用
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O2", "tangle-8807 舒心-粉色", 2]]), "ALLOCATED")
    row = [r for r in store.overview() if r["name"] == "舒心-粉"][0]
    assert row["stock"] == 7 and row["locked"] == 2 and row["available"] == 5


def test_import_stocktake_excel_with_timestamp(store, tmp_path):
    inv = make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["舒心-粉", 10], ["金屬-銀", 4]])
    store.import_inventory(inv)
    st = make_xlsx(tmp_path / "st.xlsx", [
        ["盤點時間", "SKU", "盤點數量"],
        ["2026/12/06 23:00", "tangle-8807 舒心-粉色", 9],
        ["2026/12/06 23:00", "tangle-金屬款-銀色", 6],
    ])
    rep = store.import_stocktake(st, label="每週盤點")
    assert rep["lines"] == 2 and rep["changed"] == 2
    ov = {r["name"]: r for r in store.overview()}
    assert ov["舒心-粉"]["stock"] == 9 and ov["金屬-銀"]["stock"] == 6
    assert ov["舒心-粉"]["stocktake_adj"] == -1
    assert ov["金屬-銀"]["stocktake_adj"] == 2
    hist = store.stocktake_history()
    assert all(h["label"] == "每週盤點" for h in hist)


def test_export_workbook_has_six_sheets(store, tmp_path):
    inv = make_xlsx(tmp_path / "inv.xlsx", [["品名SKU", "初始現貨數量"], ["舒心-粉", 3]])
    store.import_inventory(inv)
    out = str(tmp_path / "report.xlsx")
    excelio.export_workbook(out, store)
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames == ["SKU庫存總覽", "採購需求", "每日出貨", "採購單", "盤點差異",
                             "訂單明細", "匯入批次"]


def test_merge_sku_moves_records(store, tmp_path):
    a = store.create_sku("測試-A色")
    b = store.create_sku("測試-B色")
    store.set_alias("外部字串-A", a)
    store.manual_adjust(a, 5, "測試")
    store.merge_sku(a, b)
    assert store.balance_of(b) == 5
    assert store.conn.execute("SELECT COUNT(*) c FROM sku WHERE id=?", (a,)).fetchone()["c"] == 0


# ---------------------------------------------------------------- 品牌
def test_brand_controls_purchase_need(store, tmp_path):
    a = store.create_sku("他牌-紅", brand="OtherBrand")
    b = store.create_sku("無牌-藍", brand="")
    store.import_orders(make_xlsx(tmp_path / "p.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["P1", "他牌-紅", 3],
        ["P1", "無牌-藍", 4],
    ]), "PREORDER")
    need = {r["name"]: r for r in store.purchase_need()}
    assert need["他牌-紅"]["demand"] == 3 and need["他牌-紅"]["brand"] == "OtherBrand"
    assert "無牌-藍" not in need


# ---------------------------------------------------------------- 每日出貨表
def _alloc_setup(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 10], ["舒心-粉", 5]]))
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["O1", "tangle-金屬款-銀色", 3],
        ["O2", "tangle-金屬款-銀色", 2],
        ["O3", "tangle-8807 舒心-粉色", 1],
    ]), "ALLOCATED")


def test_shipment_matches_and_deducts(store, tmp_path):
    _alloc_setup(store, tmp_path)
    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["O1", "tangle-金屬款-銀色", 3],
        ["O2", "tangle-金屬款-銀色", 2],
    ]))
    assert rep["ok"] == 2 and rep["qty"] == 5 and not rep["errors"]
    ov = {r["name"]: r for r in store.overview()}
    assert ov["金屬-銀"]["stock"] == 5       # 10 − 5 已出貨
    assert ov["金屬-銀"]["locked"] == 0      # 出貨後解除鎖定
    # 已出貨已反映到現有庫存並歸零 → 整倉可用 = 5 − 0 − 0 = 5
    assert ov["金屬-銀"]["available"] == 5
    assert ov["金屬-銀"]["shipped_pending"] == 0   # 未歸零出貨量（匯入後歸零）
    assert ov["金屬-銀"]["shipped"] == 5           # 累計出貨仍保留供查詢
    assert ov["舒心-粉"]["stock"] == 5 and ov["舒心-粉"]["locked"] == 1


def test_shipment_duplicate_not_deducted_twice(store, tmp_path):
    _alloc_setup(store, tmp_path)
    f = make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "tangle-金屬款-銀色", 3]])
    first = store.import_shipments(f)
    second = store.import_shipments(f)
    assert first["ok"] == 1 and second["ok"] == 0 and second["dup"] == 1
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 7          # 只扣一次
    assert row["shipped"] == 3


def test_shipment_unknown_order_rejected(store, tmp_path):
    _alloc_setup(store, tmp_path)
    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["NOT-EXIST", "tangle-金屬款-銀色", 2]]))
    # v1.3.0：已出貨是獨立快照，訂單不在未出貨清單也要照扣，但列在「未匹配」
    assert rep["ok"] == 1 and rep["qty"] == 2 and len(rep["unmatched"]) == 1
    assert "訂單不在系統中" in rep["unmatched"][0]["reason"]
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 8          # 10 − 2
    assert row["locked"] == 5         # 沒動到別的訂單的鎖定（O1 3 件 + O3 2 件）


def test_shipment_sku_mismatch_rejected(store, tmp_path):
    _alloc_setup(store, tmp_path)
    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "tangle-8807 舒心-粉色", 1]]))
    assert rep["ok"] == 1 and len(rep["unmatched"]) == 1
    assert "SKU 與原訂單不同" in rep["unmatched"][0]["reason"]
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 10         # 扣的是舒心-粉，不是金屬-銀
    pink = [r for r in store.overview() if r["name"] == "舒心-粉"][0]
    assert pink["stock"] == 4         # 5 − 1


def test_shipment_over_quantity_deducts_with_flag(store, tmp_path):
    _alloc_setup(store, tmp_path)
    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "tangle-金屬款-銀色", 5]]))
    assert rep["ok"] == 1 and len(rep["overs"]) == 1
    assert rep["overs"][0]["over"] == 2
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 5          # 10 − 5，超出仍照扣
    assert row["locked"] == 2         # 另一張 O2 仍鎖定 2 件
    ships = store.shipment_rows()
    assert ships[0]["status"] == "OVER" and ships[0]["over_qty"] == 2


def test_shipment_unknown_sku_not_created(store, tmp_path):
    _alloc_setup(store, tmp_path)
    before = len(store.overview())
    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "Tangle扭扭樂-從未見過的顏色", 1]]))
    # v1.3.0：已出貨遇到新 SKU 會自動建立（帶圖片連結），避免貨扣不到
    assert rep["ok"] == 1
    assert len(store.overview()) == before + 1
    assert "Tangle扭扭樂-從未見過的顏色" in rep["new_skus"]


# ---------------------------------------------------------------- 移除 SKU / 忽略清單
def test_purge_non_tangle_removes_records_and_ignores(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 5]]))
    extra = store.create_sku("刮畫-測試款", brand="")
    store.import_orders(make_xlsx(tmp_path / "p.xlsx", [
        ["订单号", "商品SKU", "数量"], ["P1", "刮畫-測試款", 2]]), "PREORDER")

    assert store.non_tangle_skus() and len(store.non_tangle_skus()) == 1
    rep = store.purge_non_tangle()
    assert rep["count"] == 1 and rep["orders"] == 1

    ov = store.overview()
    assert all(r["name"] != "刮畫-測試款" for r in ov)
    assert all(r["brand"] for r in ov)                    # 已無無品牌 SKU
    assert store.conn.execute("SELECT COUNT(*) c FROM sku WHERE id=?", (extra,)).fetchone()["c"] == 0
    assert store.is_ignored("刮畫-測試款")

    # 再匯入同一檔：直接跳過，不會復活
    rep2 = store.import_orders(make_xlsx(tmp_path / "p2.xlsx", [
        ["订单号", "商品SKU", "数量"], ["P2", "刮畫-測試款", 3]]), "PREORDER")
    assert rep2["new"] == 0 and rep2["ignored"] == 1
    assert all(r["name"] != "刮畫-測試款" for r in store.overview())


def test_purge_keeps_other_skus_balance(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 5], ["舒心-粉", 4]]))
    tangle = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    junk = store.create_sku("塗鴉本-測試", brand="")
    store.manual_adjust(junk, 3, "測試")
    store.purge_sku(junk)
    assert store.balance_of(tangle["id"]) == 5
    assert store.stats()["stock_total"] == 9


def test_restore_ignore_allows_import_again(store, tmp_path):
    store.add_ignore("刮畫-大號（刮畫+竹筆）")
    f = make_xlsx(tmp_path / "p.xlsx", [
        ["订单号", "商品SKU", "数量"], ["P1", "刮畫-大號（刮畫+竹筆）", 1]])
    assert store.import_orders(f, "PREORDER")["ignored"] == 1
    store.remove_ignore("刮畫-大號（刮畫+竹筆）")
    rep = store.import_orders(f, "PREORDER")
    assert rep["new"] == 1 and rep["ignored"] == 0


# ---------------------------------------------------------------- 到貨（分批／超出／無採購單）
def _purchase_setup(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 5]]))
    sku = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    store.add_purchase("JY100", [(sku["id"], 10)])
    return sku


def test_arrival_partial_then_full(store, tmp_path):
    sku = _purchase_setup(store, tmp_path)
    r1 = store.import_arrivals(make_xlsx(tmp_path / "a1.xlsx", [
        ["集运单号", "商品SKU", "数量"], ["JY100", "tangle-金屬款-銀色", 4]]))
    assert r1["ok"] == 1 and r1["qty"] == 4
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 9            # 5 + 4
    assert row["in_transit"] == 6       # 10 − 4
    assert row["locked"] == 0

    r2 = store.import_arrivals(make_xlsx(tmp_path / "a2.xlsx", [
        ["集运单号", "商品SKU", "数量"], ["JY100", "tangle-金屬款-銀色", 6]]))
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert r2["ok"] == 1 and row["stock"] == 15 and row["in_transit"] == 0
    assert store.purchase_rows("JY100")[0]["status"] == "RECEIVED"


def test_arrival_over_quantity_received_and_flagged(store, tmp_path):
    _purchase_setup(store, tmp_path)
    rep = store.import_arrivals(make_xlsx(tmp_path / "a.xlsx", [
        ["集运单号", "商品SKU", "数量"], ["JY100", "tangle-金屬款-銀色", 12]]))
    assert rep["ok"] == 1 and rep["overs"][0]["over"] == 2
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 17 and row["in_transit"] == 0


def test_arrival_unknown_purchase_not_counted(store, tmp_path):
    _purchase_setup(store, tmp_path)
    rep = store.import_arrivals(make_xlsx(tmp_path / "a.xlsx", [
        ["集运单号", "商品SKU", "数量"], ["NOPE", "tangle-金屬款-銀色", 3]]))
    assert rep["ok"] == 0 and len(rep["errors"]) == 1
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 5 and row["in_transit"] == 10


def test_arrival_allow_unordered(store, tmp_path):
    _purchase_setup(store, tmp_path)
    rep = store.import_arrivals(make_xlsx(tmp_path / "a.xlsx", [
        ["集运单号", "商品SKU", "数量"], ["NOPE", "tangle-金屬款-銀色", 3]]), allow_unordered=True)
    assert rep["ok"] == 1 and rep["qty"] == 3
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 8            # 5 + 3
    assert row["in_transit"] == 10      # 沒有對應採購單，在途不變


def test_shipment_and_arrival_same_day(store, tmp_path):
    """同一天：出貨 −(現有庫存/訂單已鎖)，到貨 +(現有庫存) −(在途)。"""
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 20]]))
    store.import_orders(make_xlsx(tmp_path / "o.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "tangle-金屬款-銀色", 5]]), "ALLOCATED")
    sku = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    store.add_purchase("JY200", [(sku["id"], 8)])

    before = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    ship = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O1", "tangle-金屬款-銀色", 5]]))
    arr = store.import_arrivals(make_xlsx(tmp_path / "a.xlsx", [
        ["集运单号", "商品SKU", "数量"], ["JY200", "tangle-金屬款-銀色", 8]]))
    after = [r for r in store.overview() if r["name"] == "金屬-銀"][0]

    assert ship["ok"] == 1 and arr["ok"] == 1
    assert after["stock"] == before["stock"] - 5 + 8      # 20 − 5 + 8 = 23
    assert after["locked"] == 0                            # 已出貨解除鎖定
    assert after["in_transit"] == 0                        # 到貨清掉在途
    # 已出貨歸零 → 整倉可用 = 現有 23 − 已鎖 0 − 0 = 23
    assert after["available"] == 23


# ---------------------------------------------------------------- 三類訂單鎖定（v1.2.0）
def test_unallocated_split_preorder_by_days(store, tmp_path):
    """未安排訂單：過期 − 成立 > 3 天 → 預購；<= 3 天 → 未安排；缺日期 → 未安排（標記）。"""
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 20]]))
    rep = store.import_unallocated(make_xlsx(tmp_path / "un.xlsx", [
        ["订单号", "商品SKU", "数量", "订单成立时间", "订单过期时间"],
        ["U-PRE", "tangle-金屬款-銀色", 2, "2026-12-01 10:00:00", "2026-12-09 10:00:00"],   # 8 天 → 預購
        ["U-NOW", "tangle-金屬款-銀色", 3, "2026-12-05 10:00:00", "2026-12-07 10:00:00"],   # 2 天 → 未安排
        ["U-NOD", "tangle-金屬款-銀色", 1, "", ""],                                          # 無日期
    ]))
    assert rep["new"] == 3 and rep["preorder"] == 1 and rep["pending"] == 2 and rep["no_date"] == 1
    kinds = {r["order_no"]: r["kind"] for r in store.order_rows()}
    assert kinds["U-PRE"] == "PREORDER"
    assert kinds["U-NOW"] == "PENDING"
    assert kinds["U-NOD"] == "PENDING"


def test_locked_includes_three_kinds_with_breakdown(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 20]]))
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"], ["A1", "tangle-金屬款-銀色", 4]]), "ALLOCATED")
    store.import_unallocated(make_xlsx(tmp_path / "u.xlsx", [
        ["订单号", "商品SKU", "数量", "订单成立时间", "订单过期时间"],
        ["U1", "tangle-金屬款-銀色", 3, "2026-12-01 10:00:00", "2026-12-02 10:00:00"],
        ["P1", "tangle-金屬款-銀色", 5, "2026-12-01 10:00:00", "2026-12-11 10:00:00"],
    ]))
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["locked"] == 7                       # 已安排 4 + 未安排 3（預購不含）
    assert row["locked_all"] == 12                  # 畫面「訂單已鎖」欄＝三類總和
    assert row["preorder_demand"] == 5
    assert row["locked_allocated"] == 4
    assert row["locked_pending"] == 3
    assert row["locked_preorder"] == 5
    assert row["stock"] == 20
    assert row["available"] == 13                   # 20 − 7 − 0
    info = store.locked_breakdown(row["id"])
    assert info["allocated"] == 4 and info["pending"] == 3 and info["preorder"] == 5
    assert info["total"] == 12 and len(info["lines"]) == 3    # 明細仍列出預購供查詢


def test_shipment_clears_lock_and_reduces_both_columns(store, tmp_path):
    """出貨：現有庫存 −實際、該筆鎖定解除；同訂單其他 SKU 的鎖不受影響。"""
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 10], ["舒心-粉", 10]]))
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"],
        ["O9", "tangle-金屬款-銀色", 4],
        ["O9", "tangle-8807 舒心-粉色", 2],
    ]), "ALLOCATED")
    before = {r["name"]: r for r in store.overview()}
    assert before["金屬-銀"]["locked"] == 4 and before["舒心-粉"]["locked"] == 2

    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["O9", "tangle-金屬款-銀色", 4]]))
    assert rep["ok"] == 1 and rep["qty"] == 4
    after = {r["name"]: r for r in store.overview()}

    assert after["金屬-銀"]["stock"] == 6           # 10 − 4
    assert after["金屬-銀"]["shipped"] == 4
    assert after["金屬-銀"]["locked"] == 0          # 該筆鎖定解除
    assert after["金屬-銀"]["available"] == 6       # 6 − 0 − 0（出貨已歸零）
    assert after["金屬-銀"]["shipped_pending"] == 0  # 未歸零出貨量歸零
    assert after["金屬-銀"]["shipped"] == 4          # 累計出貨 4 件
    # 同一張訂單的另一個 SKU 仍鎖著
    assert after["舒心-粉"]["locked"] == 2
    assert after["舒心-粉"]["stock"] == 10
    info = store.locked_breakdown(after["金屬-銀"]["id"])
    assert info["lines"] == []                      # 已出貨，不再列在鎖定明細


# ---------------------------------------------------------------- 水花＝夜海（同一商品）
def test_shuihua_and_yehai_are_same_sku(store):
    """藝術家-水花 與 藝術家-夜海 是同一商品 → 任何寫法都歸到同一個 SKU。"""
    a, _ = store.resolve_sku("tangle扭扭樂-藝術家-水花", None, auto_create=True)
    b, _ = store.resolve_sku("藝術家-夜海", None, auto_create=True)
    c, _ = store.resolve_sku("Tangle扭扭樂-藝術家系列-水花", None, auto_create=True)
    assert a is not None and a == b == c
    name = store.conn.execute("SELECT name FROM sku WHERE id=?", (a,)).fetchone()["name"]
    assert name == "藝術家-夜海"


def test_shuihua_shipped_lands_on_yehai(store, tmp_path):
    """已出貨表寫「水花」→ 扣的是「夜海」的庫存，不會另建 SKU。"""
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["藝術家-夜海", 5]]))
    before = len(store.overview())
    rep = store.import_shipments(make_xlsx(tmp_path / "s.xlsx", [
        ["订单号", "商品SKU", "数量"], ["SH-1", "tangle扭扭樂-藝術家-水花", 2]]))
    assert rep["ok"] == 1 and not rep["new_skus"]
    assert len(store.overview()) == before
    row = [r for r in store.overview() if r["name"] == "藝術家-夜海"][0]
    assert row["stock"] == 3


# ---------------------------------------------------------------- 合併 SKU（v1.4.0）
def test_merge_sku_moves_records_and_keeps_permanent_alias(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["測試-甲", 5], ["測試-乙", 3]]))
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"], ["M1", "測試-甲", 2], ["M2", "測試-乙", 2]]), "ALLOCATED")
    before = {r["name"]: r for r in store.overview()}
    rep = store.merge_sku(before["測試-甲"]["id"], before["測試-乙"]["id"])

    after = {r["name"]: r for r in store.overview()}
    assert "測試-甲" not in after                      # 來源 SKU 已刪除
    assert after["測試-乙"]["stock"] == 8              # 5 + 3
    assert after["測試-乙"]["locked"] == 4             # 2 + 2
    assert rep["moved"]["orders"] == 1                 # M1 搬到目標
    assert store.conn.execute("SELECT COUNT(*) c FROM merge_log").fetchone()["c"] == 1

    # 之後再匯入舊名稱 → 自動歸到目標 SKU，不會再分裂
    store.import_orders(make_xlsx(tmp_path / "b.xlsx", [
        ["订单号", "商品SKU", "数量"], ["M3", "測試-甲", 1]]), "ALLOCATED")
    row = [r for r in store.overview() if r["name"] == "測試-乙"][0]
    assert row["locked"] == 5
    assert store.conn.execute(
        "SELECT COUNT(*) c FROM sku WHERE name='測試-甲'").fetchone()["c"] == 0


def test_merge_sku_rejects_same_or_missing(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["測試-甲", 1]]))
    sid = [r for r in store.overview() if r["name"] == "測試-甲"][0]["id"]
    for args in ((sid, sid), (sid, 999999), (999999, sid)):
        try:
            store.merge_sku(*args)
            raise AssertionError("應該要拒絕")
        except ValueError:
            pass


# ---------------------------------------------------------------- 手動採購 → 集運單 → 到貨（v1.5.0）
def _sku_id(store, name):
    return [r for r in store.overview() if r["name"] == name][0]["id"]


def test_manual_purchase_line_is_in_transit(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 10]]))
    sid = _sku_id(store, "金屬-銀")
    store.add_purchase_line("蝦皮", "PO-1", sid, 5)
    store.add_purchase_line("蝦皮", "PO-1", sid, 3)      # 同採購單+SKU → 累加
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["in_transit"] == 8
    assert row["stock"] == 10                            # 在途不進庫存
    assert len(store.purchase_pending_orders()) == 1     # 一張採購訂單
    with pytest.raises(ValueError):
        store.add_purchase_line("蝦皮", "", sid, 1)      # 沒訂單號不行


def test_consolidation_and_receive_archives_then_clears(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 10]]))
    sid = _sku_id(store, "金屬-銀")
    store.add_purchase_line("蝦皮", "PO-1", sid, 5)
    store.add_purchase_line("淘寶", "PO-2", sid, 3)

    rep = store.assign_consolidation("JY-100", ["PO-1", "PO-2"])
    assert rep["po_count"] == 2 and rep["lines"] == 2
    groups = store.consolidation_groups()
    assert len(groups) == 1 and groups[0]["consolidation_no"] == "JY-100"
    assert groups[0]["qty"] == 8 and groups[0]["po_count"] == 2
    assert store.purchase_pending_orders() == []          # 都已分配

    got = store.receive_consolidation("JY-100")
    assert got["qty"] == 8 and got["lines"] == 2
    row = [r for r in store.overview() if r["name"] == "金屬-銀"][0]
    assert row["stock"] == 18 and row["in_transit"] == 0
    assert store.consolidation_groups() == []             # 到貨後在途清空

    arch = store.purchase_archive_rows()
    assert len(arch) == 2
    assert {a["po_no"] for a in arch} == {"PO-1", "PO-2"}
    assert {a["platform"] for a in arch} == {"蝦皮", "淘寶"}
    assert all(a["consolidation_no"] == "JY-100" and a["sku_name"] == "金屬-銀" for a in arch)
    assert sum(a["qty"] for a in arch) == 8

    with pytest.raises(ValueError):
        store.receive_consolidation("JY-100")             # 已清空，不能重複到貨


# ---------------------------------------------------------------- 訂單時間／排序／燈號
def _orders_xlsx(path, rows):
    """rows: [(订单号, 订单成立时间, 订单过期时间, 商品SKU, 数量)]"""
    return make_xlsx(path, [["订单号", "订单成立时间", "订单过期时间", "商品SKU", "数量"], *rows])


def test_date_from_order_no_matches_shopee_prefix(store):
    assert store.date_from_order_no("261207A4DEWR08") == "2026-12-07"
    assert store.date_from_order_no("261231XYZ") == "2026-12-31"
    assert store.date_from_order_no("ABC123") is None          # 非日期
    assert store.date_from_order_no("261332ABC") is None       # 13 月


def test_backfill_dates_from_order_no_marks_estimated(store, tmp_path):
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"], ["261206AAAAA", "tangle-金屬款-銀色", 1]]), "ALLOCATED")
    assert store.conn.execute("SELECT placed_at FROM orders").fetchone()["placed_at"] is None
    rep = store.backfill_dates_from_order_no()
    assert rep["filled"] == 1
    row = store.conn.execute("SELECT placed_at, dates_estimated FROM orders").fetchone()
    assert row["placed_at"] == "2026-12-06" and row["dates_estimated"] == 1


def test_backfill_order_dates_does_not_overwrite(store, tmp_path):
    store.import_unallocated(_orders_xlsx(tmp_path / "u.xlsx", [
        ["261201AAAAA", "2026-12-01 10:00", "2026-12-02 23:59", "tangle-金屬款-銀色", 1]]))
    store.import_orders(make_xlsx(tmp_path / "b.xlsx", [
        ["订单号", "商品SKU", "数量"], ["261206BBBBB", "tangle-金屬款-銀色", 1]]), "ALLOCATED")
    before = store.conn.execute(
        "SELECT placed_at FROM orders WHERE order_no='261201AAAAA'").fetchone()["placed_at"]
    store.backfill_order_dates({"261201AAAAA": ("2099-01-01 00:00", "2099-01-02 00:00"),
                                "261206BBBBB": ("2026-12-06 09:30", "2026-12-20 23:59")})
    after = store.conn.execute(
        "SELECT placed_at FROM orders WHERE order_no='261201AAAAA'").fetchone()["placed_at"]
    new = store.conn.execute(
        "SELECT placed_at, due_at FROM orders WHERE order_no='261206BBBBB'").fetchone()
    assert after == before                                     # 已有值不覆蓋
    assert new["placed_at"] == "2026-12-06 09:30" and new["due_at"] == "2026-12-20 23:59"


def test_dup_import_fills_missing_dates(store, tmp_path):
    """舊資料缺時間 → 再匯入含時間的同一檔時要補上（不新增列）。"""
    store.import_orders(make_xlsx(tmp_path / "a.xlsx", [
        ["订单号", "商品SKU", "数量"], ["261206CCCCC", "tangle-金屬款-銀色", 2]]), "ALLOCATED")
    rep = store.import_unallocated(_orders_xlsx(tmp_path / "u.xlsx", [
        ["261206CCCCC", "2026-12-06 08:00", "2026-12-07 23:59", "tangle-金屬款-銀色", 2]]))
    assert rep["new"] == 0 and rep["dup"] == 1 and rep["dates_filled"] == 1
    row = store.conn.execute("SELECT kind, placed_at, due_at FROM orders").fetchone()
    assert row["kind"] == "ALLOCATED"                          # 不會被降級
    assert row["placed_at"] == "2026-12-06 08:00" and row["due_at"] == "2026-12-07 23:59"


def test_locked_breakdown_sorted_by_nearest_due(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 50]]))
    store.import_unallocated(_orders_xlsx(tmp_path / "u.xlsx", [
        ["261201LATE1", "2026-12-01 09:00", "2026-12-30 23:59", "tangle-金屬款-銀色", 1],
        ["261202SOON1", "2026-12-02 09:00", "2026-12-05 19:00", "tangle-金屬款-銀色", 1],
        ["261203MID01", "2026-12-03 09:00", "2026-12-10 23:59", "tangle-金屬款-銀色", 1],
    ]))
    sid = _sku_id(store, "金屬-銀")
    lines = store.locked_breakdown(sid)["lines"]
    assert [ln["order_no"] for ln in lines] == ["261202SOON1", "261203MID01", "261201LATE1"]


def test_order_detail_traffic_lights(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 5], ["城市漫步-上海", 0], ["城市漫步-京都", 0]]))
    store.import_unallocated(_orders_xlsx(tmp_path / "u.xlsx", [
        ["261201ORDER1", "2026-12-01 09:00", "2026-12-20 23:59", "tangle-金屬款-銀色", 3],
        ["261201ORDER1", "2026-12-01 09:00", "2026-12-20 23:59", "城市漫步 - 上海", 2],
        ["261201ORDER1", "2026-12-01 09:00", "2026-12-20 23:59", "城市漫步 - 京都", 4],
    ]))
    # 上海：缺 2 件，但放 2 件在途 → 黃燈；京都：缺 4 件且無在途 → 紅燈；金屬：5≥3 → 綠燈
    store.add_purchase_line("蝦皮", "PO-9", _sku_id(store, "城市漫步-上海"), 2)
    d = store.order_detail("261201ORDER1")
    lights = {ln["name"]: ln["light"] for ln in d["lines"]}
    assert lights["金屬-銀"] == "green"
    assert lights["城市漫步-上海"] == "yellow"
    assert lights["城市漫步-京都"] == "red"
    assert d["light"] == "red"                                  # 整張訂單取最差
    sh = [ln for ln in d["lines"] if ln["name"] == "城市漫步-上海"][0]
    assert sh["need"] == 2 and sh["stock"] == 0 and sh["in_transit"] == 2


def test_order_summary_groups_all_skus_into_one_row(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 3], ["城市漫步-上海", 5], ["城市漫步-京都", 0]]))
    store.import_unallocated(_orders_xlsx(tmp_path / "u.xlsx", [
        ["261201AAA111", "2026-12-01 09:00", "2026-12-20 23:59", "tangle-金屬款-銀色", 2],
        ["261201AAA111", "2026-12-01 09:00", "2026-12-20 23:59", "城市漫步 - 上海", 1],
        ["261201AAA111", "2026-12-01 09:00", "2026-12-20 23:59", "城市漫步 - 京都", 1],
        ["261202BBB222", "2026-12-02 09:00", "2026-12-05 23:59", "tangle-金屬款-銀色", 1],
    ]))
    rows = store.order_summary_rows()
    by = {r["order_no"]: r for r in rows}
    assert len(rows) == 2                                  # 三列 SKU 併成一張訂單
    one = by["261201AAA111"]
    assert one["sku_count"] == 3 and one["total_qty"] == 4
    assert one["light"] == "red" and one["shortage"] == 1    # 京都 0 庫存 → 缺 1 且無在途
    assert one["light_text"] == "缺貨"
    assert one["due_at"] == "2026-12-20 23:59"
    # 過期最近的排最前面
    assert rows[0]["order_no"] == "261202BBB222"
    # 有在途 → 黃燈
    store.add_purchase_line("蝦皮", "PO-77", _sku_id(store, "城市漫步-京都"), 1)
    one = {r["order_no"]: r for r in store.order_summary_rows()}["261201AAA111"]
    assert one["light"] == "yellow" and one["light_text"] == "等途補"


def test_order_summary_all_sufficient_is_green(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 10]]))
    store.import_unallocated(_orders_xlsx(tmp_path / "u.xlsx", [
        ["261203CCC333", "2026-12-03 09:00", "2026-12-25 23:59", "tangle-金屬款-銀色", 3]]))
    row = store.order_summary_rows()[0]
    assert row["light"] == "green" and row["light_text"] == "可出貨" and row["shortage"] == 0


# ---------------------------------------------------------------- 新增 SKU（採購時）
def test_create_sku_with_explicit_series(store):
    sid = store.create_sku("城市漫步-大阪", brand="Tangle", series="城市漫步")
    row = store.conn.execute("SELECT code, name, series, brand FROM sku WHERE id=?", (sid,)).fetchone()
    assert row["name"] == "城市漫步-大阪" and row["series"] == "城市漫步"
    assert row["brand"] == "Tangle" and row["code"].startswith("T")
    # 同名（含裝飾字）不會重複建立
    sid2 = store.create_sku("tangle扭扭樂-城市漫步-大阪", brand="Tangle")
    assert sid2 == sid


def test_new_sku_can_be_purchased_and_received(store, tmp_path):
    store.import_inventory(make_xlsx(tmp_path / "inv.xlsx", [
        ["品名SKU", "初始現貨數量"], ["金屬-銀", 10]]))
    new_id = store.create_sku("全新-測試款", brand="Tangle", series="全新")
    store.add_purchase_line("淘寶", "PO-NEW", new_id, 6)

    row = [r for r in store.overview() if r["id"] == new_id][0]
    assert row["stock"] == 0 and row["in_transit"] == 6        # 新品項：庫存 0、在途 6

    store.assign_consolidation("JY-NEW", ["PO-NEW"])
    store.receive_consolidation("JY-NEW")
    row = [r for r in store.overview() if r["id"] == new_id][0]
    assert row["stock"] == 6 and row["in_transit"] == 0


def test_discard_sku_if_unused(store, tmp_path):
    sid = store.create_sku("取消用-測試", brand="Tangle")
    assert store.discard_sku_if_unused(sid) is True            # 沒任何紀錄 → 收回
    assert store.conn.execute("SELECT COUNT(*) FROM sku WHERE id=?", (sid,)).fetchone()[0] == 0

    sid2 = store.create_sku("保留用-測試", brand="Tangle")
    store.add_purchase_line("蝦皮", "PO-KEEP", sid2, 1)
    assert store.discard_sku_if_unused(sid2) is False           # 已有採購紀錄 → 保留
    assert store.conn.execute("SELECT COUNT(*) FROM sku WHERE id=?", (sid2,)).fetchone()[0] == 1
