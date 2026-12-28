"""SKU 名稱統整：名稱補上系列前綴、同名重複合併、系列寫法統一。"""
from __future__ import annotations

import pytest

from tangle_app import normalize as nz
from tangle_app import sku_cleanup as SC
from tangle_app.store import Store


@pytest.fixture()
def store(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    for t in ("alias", "ignore_sku", "sku_barcode", "ledger", "sku", "mobile_line", "merge_log"):
        st.conn.execute(f"DELETE FROM {t}")
    st.conn.commit()
    return st


def _sku(store, name, series=None, brand="Tangle"):
    sid = store.create_sku(name, brand=brand, series=series if series is not None else name.split("-")[0])
    code = store.conn.execute("SELECT code FROM sku WHERE id=?", (sid,)).fetchone()["code"]
    return sid, code


def _legacy_sku(store, name, series=None, brand="Tangle"):
    """模擬舊資料：直接寫一列 SKU（名稱只有品項名，不經 create_sku 自動補系列前綴）。"""
    ts = "2026-12-01 00:00:00"
    code = store._next_code()
    cur = store.conn.execute(
        "INSERT INTO sku(code,name,norm_name,series,brand,is_tangle,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (code, name, nz.norm(name), series, brand, 1 if brand else 0, ts, ts))
    store.conn.commit()
    return cur.lastrowid, code


def _name(store, code):
    r = store.conn.execute("SELECT name, series FROM sku WHERE code=?", (code,)).fetchone()
    return (r["name"], r["series"]) if r else None


def test_rename_second_form_to_series_item(store):
    _legacy_sku(store, "粉雪", series="雲彩")
    _legacy_sku(store, "碧海", series="玉見光變", brand="Swirlz")
    plan = SC.plan_cleanup(store)
    assert sorted(r["new"] for r in plan["renames"]) == ["玉見光變-碧海", "雲彩-粉雪"]
    SC.apply_cleanup(store, plan)
    names = sorted(r["name"] for r in store.conn.execute("SELECT name FROM sku"))
    assert names == ["玉見光變-碧海", "雲彩-粉雪"]


def test_merge_duplicate_pair_keeps_series_item_and_moves_barcode(store):
    keep, kc = _sku(store, "雲彩-粉雪", series="雲彩")
    dup, dc = _legacy_sku(store, "粉雪", series="雲彩")
    store.set_barcode("1111111111111", dup)
    store.set_barcode("2222222222222", keep)
    store.conn.execute(
        "INSERT INTO ledger(sku_id,ts,kind,qty,note,created_at) VALUES(?,?,?,?,?,?)",
        (dup, "2026-12-01 10:00:00", "ADJUST", 3, "test", "2026-12-01 10:00:00"))
    store.conn.commit()
    plan = SC.plan_cleanup(store)
    assert [(m["drop"]["code"], m["keep"]["code"]) for m in plan["merges"]] == [(dc, kc)]
    out = SC.apply_cleanup(store, plan)
    assert out["merged"][0]["moved"]["barcode"] == 1
    assert store.conn.execute("SELECT COUNT(*) FROM sku").fetchone()[0] == 1
    assert _name(store, kc) == ("雲彩-粉雪", "雲彩")
    barcodes = sorted(r["code"] for r in store.conn.execute("SELECT code FROM sku_barcode WHERE sku_id=?", (keep,)))
    assert barcodes == ["1111111111111", "2222222222222"]
    assert store.conn.execute("SELECT COUNT(*) FROM ledger WHERE sku_id=?", (keep,)).fetchone()[0] == 1


def test_series_label_and_spaces_and_junk_prefix_are_unified(store):
    _sku(store, "紋理系列-橙紫", series="紋理系列")
    _sku(store, "金屬- 芋紫", series="金屬")
    _sku(store, "tangle扭扭樂-藝術家-水仙", series="藝術家")
    _sku(store, "艺术家-青花瓷", series="艺术家")
    _sku(store, "金屬-蓝", series="金屬")
    SC.apply_cleanup(store)
    names = sorted(r["name"] for r in store.conn.execute("SELECT name FROM sku"))
    assert names == sorted(["金屬-芋紫", "金屬-藍", "藝術家-水仙", "藝術家-青花瓷", "紋理-橙紫"])
    ser = {r["name"]: r["series"] for r in store.conn.execute("SELECT name, series FROM sku")}
    assert ser["紋理-橙紫"] == "紋理" and ser["藝術家-青花瓷"] == "藝術家"


def test_reversed_and_homophone_items_merge(store):
    a, ac = _sku(store, "紋理-橙紫", series="紋理")
    b, bc = _sku(store, "紋理-紫橙", series="紋理")
    c, cc = _sku(store, "雲彩-密雲", series="雲彩")
    d, dc = _sku(store, "蜜雲", series="雲彩")
    plan = SC.plan_cleanup(store)
    assert sorted(m["drop"]["code"] for m in plan["merges"]) == sorted([bc, dc])
    SC.apply_cleanup(store, plan)
    assert store.conn.execute("SELECT COUNT(*) FROM sku").fetchone()[0] == 2
    assert _name(store, ac)[0] == "紋理-橙紫" and _name(store, cc)[0] == "雲彩-密雲"


def test_plan_is_idempotent(store):
    _sku(store, "雲彩-粉雪", series="雲彩")
    _legacy_sku(store, "粉雪", series="雲彩")
    _legacy_sku(store, "碧海", series="玉見光變", brand="Swirlz")
    SC.apply_cleanup(store)
    plan2 = SC.plan_cleanup(store)
    assert plan2["merges"] == [] and plan2["renames"] == []


def test_create_and_update_always_use_series_item_form(store):
    """新增／改名時就統一成「系列-品項」，不會再產生第二種寫法。"""
    sid = store.create_sku("粉雪", brand="Tangle", series="雲彩系列")
    r = store.conn.execute("SELECT name, series FROM sku WHERE id=?", (sid,)).fetchone()
    assert (r["name"], r["series"]) == ("雲彩-粉雪", "雲彩")
    # 同名再新增（帶前綴）→ 認得是同一個，不會多一筆
    assert store.create_sku("雲彩-粉雪", brand="Tangle", series="雲彩") == sid
    assert store.conn.execute("SELECT COUNT(*) FROM sku").fetchone()[0] == 1
    # 改名只輸入品項名 → 自動補回系列
    store.update_sku(sid, name="粉雪")
    r = store.conn.execute("SELECT name, series FROM sku WHERE id=?", (sid,)).fetchone()
    assert (r["name"], r["series"]) == ("雲彩-粉雪", "雲彩")
    # 系列改寫法（紋理系列）→ 名稱前綴也跟著換
    sid2 = store.create_sku("紋理系列-橙紫", brand="Tangle", series="紋理系列")
    r = store.conn.execute("SELECT name, series FROM sku WHERE id=?", (sid2,)).fetchone()
    assert (r["name"], r["series"]) == ("紋理-橙紫", "紋理")
