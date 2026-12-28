"""簡易版 2.0 邏輯：出庫單（佔用可用庫存）→ 出庫總單 → 確定寄出（扣現有庫存、留出貨記錄）。合成資料。"""
from __future__ import annotations

import pytest

from tangle_app import quick as Q
from tangle_app.store import Store


@pytest.fixture()
def store(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    for t in ("alias", "ignore_sku", "sku_barcode", "ledger", "sku",
              "quick_order_line", "quick_order"):
        st.conn.execute(f"DELETE FROM {t}")
    st.conn.commit()
    return st


def _sku(store, name, stock=0):
    sid = store.create_sku(name, brand="Tangle", series=name.split("-")[0])
    if stock:
        store.conn.execute(
            "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,note,created_at)"
            " VALUES('2026-12-01 09:00:00',?,'INIT',?,0,'初始','','2026-12-01 09:00:00')", (sid, stock))
        store.conn.commit()
    return sid


def test_stock_rows_list_zero_and_available(store):
    a = _sku(store, "金屬-銀", 5)
    b = _sku(store, "雲彩-粉雪", 0)          # 庫存 0 也要列出
    rows = {r["id"]: r for r in Q.stock_rows(store)}
    assert len(rows) == 2
    assert rows[a]["stock"] == 5 and rows[a]["pending"] == 0 and rows[a]["available"] == 5
    assert rows[b]["stock"] == 0 and rows[b]["stocktake_date"] == "未盤點" and rows[b]["counted"] is False
    # 加了出庫單（未寄出）→ 待出庫、可用庫存就跟著變
    o = Q.add_order(store, "ORD-001")
    Q.add_line(store, o["id"], a, 3)
    rows = {r["id"]: r for r in Q.stock_rows(store)}
    assert rows[a]["stock"] == 5 and rows[a]["pending"] == 3 and rows[a]["available"] == 2


def test_add_line_merges_same_sku_and_validates(store):
    a = _sku(store, "金屬-銀", 10)
    o = Q.add_order(store, "ORD-002")
    Q.add_line(store, o["id"], a, 2)
    Q.add_line(store, o["id"], a, 3)
    lines = Q.pending_lines(store)
    assert len(lines) == 1 and lines[0]["qty"] == 5
    with pytest.raises(ValueError):
        Q.add_line(store, o["id"], a, 0)
    with pytest.raises(ValueError):
        Q.add_order(store, "   ")
    assert Q.add_order(store, "ORD-002")["id"] == o["id"]        # 同號不再建一張


def test_edit_delete_order_and_lines(store):
    a = _sku(store, "金屬-銀", 10)
    o = Q.add_order(store, "ORD-003")
    ln = Q.add_line(store, o["id"], a, 4)
    Q.set_line_qty(store, ln["line_id"], 6)
    assert Q.pending_lines(store)[0]["qty"] == 6
    Q.rename_order(store, o["id"], "ORD-003B")
    assert Q.pending_orders(store)[0]["order_no"] == "ORD-003B"
    Q.delete_line(store, ln["line_id"])
    assert Q.pending_lines(store) == []
    Q.add_line(store, o["id"], a, 1)
    assert Q.delete_order(store, o["id"]) == 1
    assert Q.pending_orders(store) == []


def test_ship_summary_grouping_and_shortage(store):
    a = _sku(store, "金屬-銀", 5)
    b = _sku(store, "雲彩-粉雪", 2)
    o1 = Q.add_order(store, "ORD-A")
    Q.add_line(store, o1["id"], a, 3)
    Q.add_line(store, o1["id"], b, 1)
    o2 = Q.add_order(store, "ORD-B")
    Q.add_line(store, o2["id"], a, 4)            # 現有 5 → 合計 7 → 會變負
    s = Q.ship_summary(store)
    assert s["orders"] == 2 and s["lines"] == 3 and s["total_qty"] == 8
    assert s["date"] == s["date"][:10] and len(s["date"]) == 10
    by = {r["name"]: r for r in s["by_sku"]}
    assert by["金屬-銀"]["qty"] == 7 and by["金屬-銀"]["after"] == -2 and by["金屬-銀"]["short"] is True
    assert by["雲彩-粉雪"]["qty"] == 1 and by["雲彩-粉雪"]["after"] == 1 and by["雲彩-粉雪"]["short"] is False
    assert [r["name"] for r in s["short"]] == ["金屬-銀"]
    assert s["order_nos"] == ["ORD-A", "ORD-B"]


def test_ship_deducts_stock_and_keeps_history(store):
    a = _sku(store, "金屬-銀", 10)
    b = _sku(store, "雲彩-粉雪", 4)
    o1 = Q.add_order(store, "ORD-101")
    Q.add_line(store, o1["id"], a, 3)
    Q.add_line(store, o1["id"], b, 4)
    o2 = Q.add_order(store, "ORD-102")
    Q.add_line(store, o2["id"], a, 2)
    rep = Q.ship(store)
    assert rep["orders"] == 2 and rep["lines"] == 3 and rep["total_qty"] == 9
    assert rep["ship_no"].startswith("S") and rep["ship_no"].endswith("-01")
    # 現有庫存扣掉了
    assert store.balance_of(a) == 10 - 3 - 2
    assert store.balance_of(b) == 0
    assert Q.pending_orders(store) == [] and Q.ship_summary(store)["orders"] == 0
    # ledger 有 SHIP（負數）
    rows = store.conn.execute("SELECT ref, qty FROM ledger WHERE kind='SHIP' ORDER BY id").fetchall()
    assert [(r["ref"], r["qty"]) for r in rows] == [("ORD-101", -3), ("ORD-101", -4), ("ORD-102", -2)]
    # 出貨記錄保留
    hist = Q.shipments(store)
    assert len(hist) == 1 and hist[0]["qty"] == 9 and hist[0]["orders"] == 2
    assert sorted(hist[0]["order_nos"]) == ["ORD-101", "ORD-102"]
    lines = Q.shipment_lines(store, rep["ship_no"])
    assert [(l["order_no"], l["name"], l["qty"]) for l in lines] == [
        ("ORD-101", "金屬-銀", 3), ("ORD-101", "雲彩-粉雪", 4), ("ORD-102", "金屬-銀", 2)]
    # 寄出後不能再改／刪／重複用同一訂單號
    with pytest.raises(ValueError):
        Q.add_order(store, "ORD-101")
    with pytest.raises(ValueError):
        Q.delete_order(store, o1["id"])
    with pytest.raises(ValueError):
        Q.rename_order(store, o1["id"], "ORD-999")
    with pytest.raises(ValueError):
        Q.add_line(store, o1["id"], a, 1)
    with pytest.raises(ValueError):
        Q.ship(store)                                    # 沒有待寄出 → 不能寄
    # 第二次寄出 → 出貨單號流水 -02
    o3 = Q.add_order(store, "ORD-103")
    Q.add_line(store, o3["id"], a, 1)
    rep2 = Q.ship(store)
    assert rep2["ship_no"].endswith("-02")
    assert len(Q.shipments(store)) == 2


def test_adjust_stock_records_ledger(store):
    a = _sku(store, "大理石-森林", 0)
    rep = Q.adjust_stock(store, a, 7, "未盤點，先手動調整")
    assert rep["changed"] is True and rep["before"] == 0 and rep["after"] == 7 and rep["delta"] == 7
    assert store.balance_of(a) == 7
    row = store.conn.execute("SELECT kind, qty, note FROM ledger WHERE kind='ADJUST'").fetchone()
    assert row["qty"] == 7 and "簡易版手動調整" in row["note"] and "未盤點" in row["note"]
    # 再調整成 4 → 記 -3
    rep2 = Q.adjust_stock(store, a, 4, "")
    assert rep2["delta"] == -3 and store.balance_of(a) == 4
    # 沒變 → 不寫記錄
    rep3 = Q.adjust_stock(store, a, 4, "")
    assert rep3["changed"] is False
    log = Q.adjust_log(store)
    assert [r["qty"] for r in log] == [-3, 7]
    assert log[0]["name"] == "大理石-森林"
