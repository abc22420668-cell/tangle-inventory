"""條形碼 + 手機掃碼（到貨入庫／庫存盤點）測試。

全部用合成資料，不打真的 GitHub。
Store 建立時會載入種子 SKU（T0001… 已被佔用），所以測試用 _sku() 回傳的 (id, code)。
"""
from __future__ import annotations

import openpyxl
import pytest

from tangle_app.store import Store


@pytest.fixture()
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


def _code(store, sid):
    return store.conn.execute("SELECT code FROM sku WHERE id=?", (sid,)).fetchone()["code"]


def _sku(store, name, series=None, stock=0):
    sid = store.create_sku(name, brand="Tangle", series=series or name.split("-")[0])
    if stock:
        store.conn.execute(
            "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,note,created_at)"
            " VALUES('2026-12-01 09:00:00',?,'INIT',?,0,'初始','', '2026-12-01 09:00:00')",
            (sid, stock))
        store.conn.commit()
    return sid, _code(store, sid)


def _session(sid, kind, lines, operator="Reggie", ts="2026-12-18 10:00:00"):
    return {"id": sid, "kind": kind, "operator": operator, "device": "Pixel 7 / Chrome",
            "started_at": ts, "lines": lines}


# ---------------------------------------------------------------- 條形碼
def test_set_barcode_and_lookup(store):
    sid, code = _sku(store, "金屬-銀", stock=5)
    res = store.set_barcode("6901234567890", sid)
    assert res["code"] == code and res["moved_from"] is None
    got = store.sku_by_barcode(" 690-1234 567890 ")
    assert got["id"] == sid and got["name"] == "金屬-銀"
    assert store.sku_by_barcode("6901234567890.0")["id"] == sid      # Excel 數字寫法
    assert store.sku_by_barcode("9999999999999") is None
    assert store.barcodes_of(sid) == ["6901234567890"]


def test_barcode_one_code_one_sku_and_moved_from(store):
    a, code_a = _sku(store, "金屬-銀")
    b, _ = _sku(store, "金屬-玫金")
    store.set_barcode("1111222233334", a)
    res = store.set_barcode("1111222233334", b)     # 改綁到另一個 SKU
    assert res["moved_from"] == code_a
    assert store.sku_by_barcode("1111222233334")["id"] == b
    assert store.barcodes_of(a) == []


def test_multiple_barcodes_per_sku(store):
    sid, _ = _sku(store, "雲彩-甜莓")
    store.set_barcode("1111222233334", sid)
    store.set_barcode("5555666677778", sid)
    assert store.barcodes_of(sid) == ["1111222233334", "5555666677778"]


def test_barcode_too_short_rejected(store):
    sid, _ = _sku(store, "金屬-銀")
    with pytest.raises(ValueError):
        store.set_barcode("12", sid)


def test_import_barcodes_excel(store, tmp_path):
    sid, code = _sku(store, "金屬-銀")
    berry_id, _ = _sku(store, "雲彩-甜莓")
    path = tmp_path / "barcodes.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["sku", "條碼"])
    ws.append([code, "6901234567890"])
    ws.append(["雲彩-甜莓", "6909876543210"])         # 用品名對
    ws.append(["不存在的商品", "6900000000000"])       # 找不到 → unmatched
    ws.append([code, "12"])                           # 太短 → skipped
    wb.save(str(path))
    rep = store.import_barcodes(str(path))
    assert rep["added"] == 2
    assert store.sku_by_barcode("6901234567890")["id"] == sid
    assert store.sku_by_barcode("6909876543210")["id"] == berry_id
    assert len(rep["unmatched"]) == 1 and len(rep["skipped"]) == 1


# ---------------------------------------------------------------- 手機：到貨入庫
def test_mobile_receive_adds_stock_and_logs(store):
    sid, code = _sku(store, "金屬-銀", stock=5)
    store.set_barcode("6901234567890", sid)
    payload = _session("sess-001", "RECEIVE", [
        {"barcode": "6901234567890", "qty": 7, "ts": "2026-12-18 10:01:00"},
    ])
    rep = store.apply_mobile_session(payload)
    assert rep["applied"] == 1 and rep["duplicate"] is False
    assert store.balance_of(sid) == 12                 # 5 + 7
    ov = [r for r in store.overview() if r["id"] == sid][0]
    assert ov["stock"] == 12 and ov["mobile_in"] == 7
    log = store.mobile_log("2026-12-18")
    assert len(log) == 1 and log[0]["qty"] == 7 and log[0]["kind"] == "RECEIVE"
    assert log[0]["code"] == code and log[0]["series"] == "金屬"


def test_mobile_receive_twice_is_idempotent(store):
    sid, _ = _sku(store, "金屬-銀", stock=5)
    store.set_barcode("6901234567890", sid)
    payload = _session("sess-001", "RECEIVE", [{"barcode": "6901234567890", "qty": 7}])
    store.apply_mobile_session(payload)
    again = store.apply_mobile_session(payload)
    assert again["duplicate"] is True and again["applied"] == 0
    assert store.balance_of(sid) == 12                 # 沒有重複加
    assert len(store.mobile_log("2026-12-18")) == 1


def test_mobile_unknown_barcode_is_reported_not_applied(store):
    rep = store.apply_mobile_session(_session("sess-x", "RECEIVE", [
        {"barcode": "0000000000000", "qty": 3}]))
    assert rep["applied"] == 0 and len(rep["unknown"]) == 1
    assert store.mobile_log("2026-12-18") == []


def test_mobile_first_scan_binds_barcode(store):
    sid, code = _sku(store, "夜光-星空", stock=2)
    payload = _session("sess-bind", "RECEIVE", [
        {"barcode": "6907777777777", "code": code, "qty": 4, "bind": True}])
    rep = store.apply_mobile_session(payload)
    assert rep["applied"] == 1
    assert len(rep["bindings"]) == 1 and rep["bindings"][0]["barcode"] == "6907777777777"
    assert store.sku_by_barcode("6907777777777")["id"] == sid
    assert store.balance_of(sid) == 6


# ---------------------------------------------------------------- 手機：庫存盤點
def test_mobile_stocktake_sets_count_and_diff(store):
    sid, _ = _sku(store, "金屬-銀", stock=10)
    store.set_barcode("6901234567890", sid)
    rep = store.apply_mobile_session(_session("sess-st-1", "STOCKTAKE", [
        {"barcode": "6901234567890", "qty": 8, "ts": "2026-12-18 14:00:00"}]))
    line = rep["lines"][0]
    assert line["book"] == 10 and line["diff"] == -2
    assert store.balance_of(sid) == 8                  # 盤點後庫存＝盤點實數
    hist = store.stocktake_history()
    assert len(hist) == 1 and hist[0]["counted"] == 8 and hist[0]["diff"] == -2
    assert hist[0]["label"].startswith("手機盤點 2026-12-18")


def test_mobile_stocktake_then_receive_keeps_math(store):
    sid, _ = _sku(store, "金屬-銀", stock=10)
    store.set_barcode("6901234567890", sid)
    store.apply_mobile_session(_session("s1", "STOCKTAKE", [{"barcode": "6901234567890", "qty": 7}]))
    store.apply_mobile_session(_session("s2", "RECEIVE",
                                        [{"barcode": "6901234567890", "qty": 3}]))
    assert store.balance_of(sid) == 10                 # 盤點 7 → 入庫 +3


# ---------------------------------------------------------------- 匯總／目錄
def test_mobile_summary_groups_by_series_sorted(store):
    a, _ = _sku(store, "雲彩-甜莓", stock=1)
    b, _ = _sku(store, "金屬-銀", stock=1)
    c, _ = _sku(store, "金屬-玫金", stock=1)
    for sid, bc in ((a, "1111111111111"), (b, "2222222222222"), (c, "3333333333333")):
        store.set_barcode(bc, sid)
    store.apply_mobile_session(_session("s-r1", "RECEIVE", [
        {"barcode": "2222222222222", "qty": 10, "ts": "2026-12-18 09:00:00"},
        {"barcode": "3333333333333", "qty": 5, "ts": "2026-12-18 09:00:00"},
        {"barcode": "1111111111111", "qty": 2, "ts": "2026-12-18 09:00:00"},
    ]))
    store.apply_mobile_session(_session("s-t2", "STOCKTAKE", [
        {"barcode": "2222222222222", "qty": 9, "ts": "2026-12-18 15:00:00"},
    ]))
    summ = store.mobile_summary("2026-12-18")
    assert [r["series"] for r in summ] == sorted(r["series"] for r in summ)   # 依系列排序
    by = {r["series"]: r for r in summ}
    assert by["金屬"]["receive_qty"] == 15 and by["金屬"]["receive_skus"] == 2
    assert by["金屬"]["stocktake_skus"] == 1 and by["金屬"]["stocktake_diff"] == -2
    assert by["雲彩"]["receive_qty"] == 2 and by["雲彩"]["stocktake_skus"] == 0
    assert store.mobile_summary("2026-12-19") == []                          # 別天沒有


def test_catalog_payload_for_phone(store):
    sid, code = _sku(store, "金屬-銀", stock=6)
    store.set_barcode("6901234567890", sid)
    store.conn.execute("UPDATE sku SET image_url='https://img/x.jpg' WHERE id=?", (sid,))
    store.conn.commit()
    cat = store.catalog_payload()
    assert cat["version"] == 1 and "generated_at" in cat
    item = [s for s in cat["skus"] if s["code"] == code][0]
    assert item["name"] == "金屬-銀" and item["series"] == "金屬"
    assert item["barcodes"] == ["6901234567890"] and item["stock"] == 6
    assert item["image_url"] == "https://img/x.jpg"


# ---------------------------------------------------------------- 手機上「新增 SKU」
def test_mobile_new_sku_created_bound_and_stocked(store):
    sid, code0 = _sku(store, "金屬-銀", stock=5)
    store.set_barcode("6901234567890", sid)
    payload = _session("s-new-1", "RECEIVE", [
        {"barcode": "6901234567890", "qty": 3, "ts": "2026-12-18 10:01:00"},
        # 掃到新條碼 → 馬上新增 SKU（new_sku）→ 入庫 4 件
        {"barcode": "723459018999", "qty": 4, "ts": "2026-12-18 10:02:00", "bind": True,
         "new_sku": {"name": "城市漫步-首爾", "series": "城市漫步", "brand": "Tangle"}},
    ])
    rep = store.apply_mobile_session(payload)
    assert rep["applied"] == 2 and rep["unknown"] == []
    assert len(rep["created"]) == 1
    new = rep["created"][0]
    assert new["name"] == "城市漫步-首爾" and new["series"] == "城市漫步" and new["brand"] == "Tangle"
    assert new["barcode"] == "723459018999"
    row = store.sku_by_barcode("723459018999")
    assert row is not None and row["name"] == "城市漫步-首爾"
    assert row["is_tangle"] == 1 and row["brand"] == "Tangle"
    ov = {r["code"]: r for r in store.overview()}
    assert ov[row["code"]]["stock"] == 4            # 新 SKU 庫存 = 入庫數量
    assert ov[code0]["stock"] == 8                  # 舊 SKU +3
    assert [b for b in rep["bindings"] if b["barcode"] == "723459018999"][0]["code"] == row["code"]


def test_mobile_new_sku_stocktake_and_same_name_reused(store):
    # 同名 SKU 已存在 → 不重複建立，直接綁條碼並套用盤點
    sid, code = _sku(store, "夜光-星空", stock=2)
    # 第一次：新名稱 → 建立 + 盤點 9
    rep = store.apply_mobile_session(_session("s-new-2", "STOCKTAKE", [
        {"barcode": "723459010001", "qty": 9, "ts": "2026-12-18 11:00:00", "bind": True,
         "new_sku": {"name": "水果-柑橘", "series": "水果", "brand": "Tangle"}},
    ]))
    assert len(rep["created"]) == 1 and rep["applied"] == 1
    new_row = store.sku_by_barcode("723459010001")
    assert store.balance_of(new_row["id"]) == 9
    assert rep["lines"][0]["diff"] == 9 and rep["lines"][0]["book"] == 0
    # 第二次：同名（夜光-星空）＋新條碼 → 併到既有 SKU
    rep2 = store.apply_mobile_session(_session("s-new-3", "RECEIVE", [
        {"barcode": "723459010002", "qty": 5, "ts": "2026-12-18 11:10:00", "bind": True,
         "new_sku": {"name": "夜光-星空", "series": "夜光", "brand": "Tangle"}},
    ]))
    assert rep2["created"] == []
    assert store.sku_by_barcode("723459010002")["id"] == sid
    assert store.balance_of(sid) == 7
    used = store.conn.execute("SELECT COUNT(*) c FROM sku WHERE name='夜光-星空'").fetchone()["c"]
    assert used == 1


def test_mobile_new_sku_without_name_is_reported(store):
    rep = store.apply_mobile_session(_session("s-new-4", "RECEIVE", [
        {"barcode": "723459010003", "qty": 2, "ts": "2026-12-18 12:00:00", "new_sku": {"name": "  "}},
    ]))
    assert rep["applied"] == 0 and len(rep["unknown"]) == 1
    assert store.sku_by_barcode("723459010003") is None
