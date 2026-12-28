"""盤點後現有庫存：查詢列 + Excel 匯出（可選欄位）。全部合成資料。"""
from __future__ import annotations

import openpyxl
import pytest

from tangle_app.excelio import export_stocktake_day, export_stocktake_inventory
from tangle_app.store import Store


@pytest.fixture()
def store(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    for t in ("alias", "ignore_sku", "sku_barcode", "ledger", "sku"):
        st.conn.execute(f"DELETE FROM {t}")
    st.conn.commit()
    return st


def _sku(store, name, series=None, stock=0):
    sid = store.create_sku(name, brand="Tangle", series=series or name.split("-")[0])
    if stock:
        store.conn.execute(
            "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,note,created_at)"
            " VALUES('2026-12-01 09:00:00',?,'INIT',?,0,'初始','','2026-12-01 09:00:00')",
            (sid, stock))
        store.conn.commit()
    return sid


def _session(sid, kind, lines, operator="秋", ts="2026-12-18 10:00:00"):
    return {"id": sid, "kind": kind, "operator": operator, "device": "Pixel",
            "started_at": ts, "lines": lines}


@pytest.fixture()
def data(store):
    a = _sku(store, "金屬-銀", stock=5)          # 系列：金屬
    b = _sku(store, "雲彩-甜莓", stock=8)        # 系列：雲彩
    c = _sku(store, "金屬-玫金", stock=3)        # 沒盤點過
    store.set_barcode("6901234567890", a)
    store.set_barcode("6909876543210", b)
    # 手機盤點：金屬-銀 盤到 7（帳面 5 → 差 +2）；雲彩-甜莓 盤到 6（帳面 8 → 差 -2）
    rep = store.apply_mobile_session(_session("s-1", "STOCKTAKE", [
        {"barcode": "6901234567890", "qty": 7, "ts": "2026-12-18 10:01:00"},
        {"barcode": "6909876543210", "qty": 6, "ts": "2026-12-18 10:02:00"},
    ]))
    assert rep["applied"] == 2
    # 之後又入庫 4 件到 金屬-銀 → 現有庫存 11，但「最近盤點數量」仍是 7（盤點日期 2026-12-18）
    store.apply_mobile_session(_session("s-2", "RECEIVE", [
        {"barcode": "6901234567890", "qty": 4, "ts": "2026-12-19 09:00:00"},
    ], ts="2026-12-19 09:00:00"))
    return {"metal": a, "cloud": b, "unstocktaken": c}


def test_stocktake_inventory_rows_fields(store, data):
    rows = {r["code"]: r for r in store.stocktake_inventory_rows()}
    # 三個 SKU（含沒盤點過的）
    assert len(rows) == 3
    metal = rows[store.conn.execute("SELECT code FROM sku WHERE id=?", (data["metal"],)).fetchone()["code"]]
    assert metal["last_stocktake_date"] == "2026-12-18"
    assert metal["last_stocktake_at"] == "2026-12-18 10:01:00"
    assert metal["last_counted"] == 7 and metal["last_book"] == 5 and metal["last_diff"] == 2
    assert metal["last_operator"] == "秋"
    assert metal["stocktake_count"] == 1
    assert metal["stock"] == 11          # 盤點 7 + 之後入庫 4
    assert metal["barcodes"] == "6901234567890"
    assert metal["series"] == "金屬" and metal["brand"] == "Tangle"
    cloud = rows[store.conn.execute("SELECT code FROM sku WHERE id=?", (data["cloud"],)).fetchone()["code"]]
    assert cloud["last_diff"] == -2 and cloud["stock"] == 6 and cloud["last_counted"] == 6
    un = rows[store.conn.execute("SELECT code FROM sku WHERE id=?", (data["unstocktaken"],)).fetchone()["code"]]
    assert un["last_stocktake_date"] == "" and un["last_counted"] is None and un["stocktake_count"] == 0
    assert un["stock"] == 3


def test_stocktake_inventory_rows_only_stocktaken(store, data):
    rows = store.stocktake_inventory_rows(only_stocktaken=True)
    assert len(rows) == 2
    assert all(r["last_stocktake_date"] for r in rows)


def test_latest_stocktake_wins(store, data):
    store.set_barcode("6901234567891", data["metal"])
    store.apply_mobile_session(_session("s-3", "STOCKTAKE", [
        {"barcode": "6901234567891", "qty": 12, "ts": "2026-12-20 08:30:00"},
    ], operator="秋", ts="2026-12-20 08:30:00"))
    row = [r for r in store.stocktake_inventory_rows() if r["id"] == data["metal"]][0]
    assert row["last_stocktake_date"] == "2026-12-20"
    assert row["last_counted"] == 12 and row["last_diff"] == 1   # 帳面 11 → 差 +1
    assert row["stocktake_count"] == 2
    assert row["stock"] == 12


def test_export_stocktake_inventory_selected_fields(store, data, tmp_path):
    path = tmp_path / "out.xlsx"
    rep = export_stocktake_inventory(
        str(path), store,
        fields=["last_stocktake_date", "code", "name", "stock", "last_counted", "last_diff"],
        only_stocktaken=True, sort_key="series")
    assert rep["rows"] == 2 and rep["fields"] == ["last_stocktake_date", "code", "name", "stock",
                                                  "last_counted", "last_diff"]
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["盤點後現有庫存", "匯出資訊"]
    ws = wb["盤點後現有庫存"]
    assert [c.value for c in ws[1]] == ["盤點日期", "SKU代碼", "SKU名稱", "現有庫存", "最近盤點數量", "最近盤點差異"]
    body = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
    # 依系列排序：金屬 在 雲彩 之前
    assert [r[2] for r in body] == ["金屬-銀", "雲彩-甜莓"]
    assert body[0] == ["2026-12-18", body[0][1], "金屬-銀", 11, 7, 2]
    assert body[1][3:] == [6, 6, -2]
    info = {r[0].value: r[1].value for r in wb["匯出資訊"].iter_rows()}
    assert info["筆數"] == 2 and info["範圍"] == "只含盤點過的 SKU"
    assert "盤點日期" in info["欄位"]
    wb.close()


def test_export_sort_by_diff_and_all_skus(store, data, tmp_path):
    path = tmp_path / "all.xlsx"
    rep = export_stocktake_inventory(str(path), store, fields=store.STOCKTAKE_EXPORT_DEFAULT,
                                     only_stocktaken=False, sort_key="diff")
    assert rep["rows"] == 3
    ws = openpyxl.load_workbook(path)["盤點後現有庫存"]
    body = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
    # 依最近盤點差異：負的在前（雲彩 -2）、再來 +2（金屬）、沒盤點過的排最後（None）
    assert [r[2] for r in body] == ["雲彩-甜莓", "金屬-銀", "金屬-玫金"]
    assert body[2][0] in ("", None)      # 沒盤點過 → 盤點日期留空


def test_export_requires_fields(store, data, tmp_path):
    with pytest.raises(ValueError):
        export_stocktake_inventory(str(tmp_path / "x.xlsx"), store, fields=[])


def test_stocktake_day_rows_groups_counted_then_missing(store, data):
    """當日盤點清單：今天盤點過的排前面，沒盤點的排後面並標「未盤點」。"""
    rows = store.stocktake_day_rows("2026-12-18")
    assert [r["counted_today"] for r in rows] == [True, True, False]
    assert all(r["counted_date"] == "2026-12-18" and r["remark"] == "" for r in rows[:2])
    last = rows[-1]
    assert last["remark"] == "未盤點" and last["counted_date"] == ""
    assert last["last_stocktake_date"] == ""            # 從沒盤點過
    # 別的一天（沒人盤點）→ 全部都是未盤點
    other = store.stocktake_day_rows("2026-12-25")
    assert all(not r["counted_today"] and r["remark"] == "未盤點" for r in other)


def test_export_stocktake_day_excel_layout(store, data, tmp_path):
    out = tmp_path / "盤點清單.xlsx"
    rep = export_stocktake_day(str(out), store, day="2026-12-18")
    assert rep["day"] == "2026-12-18" and rep["rows"] == 3
    assert rep["counted"] == 2 and rep["missing"] == 1
    assert rep["counted_qty"] == 11 + 6                 # 金屬-銀 11（盤點後又入庫 4）、雲彩-甜莓 6
    wb = openpyxl.load_workbook(out)
    ws = wb["盤點清單 2026-12-18"]
    assert [c.value for c in ws[1]] == ["SKU代碼", "SKU", "系列", "數量", "盤點日期", "備註"]
    body = [[c.value for c in row] for row in ws.iter_rows(min_row=2)]
    assert [r[1] for r in body] == ["金屬-銀", "雲彩-甜莓", "金屬-玫金"]
    assert body[0][3] == 11 and body[0][4] == "2026-12-18" and body[0][5] in (None, "")
    assert body[2][4] in (None, "") and body[2][5] == "未盤點"
    # 未盤點那列灰底
    assert ws.cell(row=4, column=6).fill.fgColor.rgb.endswith("F2F2F2")
    info = {r[0]: r[1] for r in wb["匯出資訊"].iter_rows(values_only=True)}
    assert info["盤點日期"] == "2026-12-18"
    assert "已盤點" in info and "2 個 SKU" in info["已盤點"]


def test_export_stocktake_day_custom_fields_and_validation(store, data, tmp_path):
    with pytest.raises(ValueError):
        export_stocktake_day(str(tmp_path / "x.xlsx"), store, day="2026-12-18", fields=[])
    out = tmp_path / "min.xlsx"
    rep = export_stocktake_day(str(out), store, day="2026-12-18", fields=["name", "stock"])
    assert rep["fields"] == ["SKU", "數量"]
    ws = openpyxl.load_workbook(out).worksheets[0]
    assert [c.value for c in ws[1]] == ["SKU", "數量"]
