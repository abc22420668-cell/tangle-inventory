"""SKU 配圖表（Excel）配對測試：前綴／新款／括號備註／系列重複／尾端顏色／只有品項名／近似匹配。"""
from __future__ import annotations

import openpyxl
import pytest

from tangle_app import sku_images as SI
from tangle_app.store import Store

IMG = "https://example.test/img/{}.jpg"


@pytest.fixture()
def store(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    for t in ("alias", "ignore_sku", "sku_barcode", "ledger", "sku", "mobile_line"):
        st.conn.execute(f"DELETE FROM {t}")
    st.conn.commit()
    return st


def _sku(store, name, series=None, image_url=None, brand="Tangle", keep_name=False):
    """keep_name=True：模擬舊資料（名稱只有品項名，不經 create_sku 自動補系列前綴）。"""
    sid = store.create_sku(name, brand=brand, series=series or name.split("-")[0],
                           image_url=image_url)
    if keep_name:
        from tangle_app import normalize as nz
        store.conn.execute("UPDATE sku SET name=?, norm_name=? WHERE id=?",
                           (name, nz.norm(name), sid))
        store.conn.commit()
    code = store.conn.execute("SELECT code FROM sku WHERE id=?", (sid,)).fetchone()["code"]
    return sid, code


def _xlsx(tmp_path, rows, header=("Image URL", "SKU编号")):
    p = tmp_path / "img.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    wb.save(p)
    return str(p)


def test_read_image_excel_detects_columns_either_order(tmp_path):
    p = _xlsx(tmp_path, [("a-name", IMG.format("x"))], header=("SKU编号", "Image URL"))
    rows = SI.read_image_excel(p)
    assert len(rows) == 1
    assert rows[0]["name"] == "a-name" and rows[0]["url"] == IMG.format("x")
    # 多餘欄位、空列、非 http 的列要忽略
    p2 = tmp_path / "img2.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["項次", "圖片", "商品SKU名稱"])
    ws.append([1, IMG.format("b"), "b-name"])
    ws.append([2, "", "沒有圖"])
    ws.append([3, "not-a-url", "壞網址"])
    ws.append([4, IMG.format("c"), ""])
    wb.save(p2)
    rows2 = SI.read_image_excel(str(p2))
    assert [(r["name"], r["url"]) for r in rows2] == [("b-name", IMG.format("b"))]


@pytest.fixture()
def data(store):
    ids = {
        "metal": _sku(store, "金屬-銀")[0],
        "kiwi": _sku(store, "夜光-奇異果")[0],
        "diamond": _sku(store, "寶石-粉鑽5")[0],
        "mixa": _sku(store, "幻石-蜜霞")[0],
        "cloud": _sku(store, "雲彩-密雲")[0],
        "forest": _sku(store, "大理石-森林", image_url=IMG.format("old"))[0],
        "kyoto": _sku(store, "城市漫步-京都")[0],
        "lemon": _sku(store, "紋理-青檸泡")[0],
        "grape": _sku(store, "舒心-紫（葡萄）")[0],     # 不能被「水果系列-葡萄」誤配
        "bubble": _sku(store, "泡泡糖-青苹泡")[0],
        "candy": _sku(store, "泡泡糖-奶糖橘")[0],
    }
    codes = {k: store.conn.execute("SELECT code FROM sku WHERE id=?", (v,)).fetchone()["code"]
             for k, v in ids.items()}
    return {"ids": ids, "codes": codes}


def test_match_prefix_new_flag_brackets_series_and_color(store, data):
    rows = [
        {"row": 2, "name": "tangle-金屬款-銀色", "url": IMG.format("metal")},
        {"row": 3, "name": "Tangle扭扭樂-夜光系列-奇異果綠", "url": IMG.format("kiwi")},
        {"row": 4, "name": "tangle扭扭樂-城市漫步 - 京都（外盒輕微裂開）", "url": IMG.format("kyoto")},
        {"row": 5, "name": "tangle-紋理系列-紋理系列-青檸泡", "url": IMG.format("lemon")},
        {"row": 6, "name": "tangle-紋理系列-幻石系列-蜜霞", "url": IMG.format("mixa")},
        {"row": 7, "name": "tangle扭扭樂-粉鑽", "url": IMG.format("diamond")},      # 只有品項名
        {"row": 8, "name": "Tangle扭扭樂-大理石系列-森林-綠", "url": IMG.format("forest")},
        {"row": 9, "name": "Tangle扭扭樂-新款光感泡泡糖-青蘋果", "url": IMG.format("apple")},  # 新 SKU
    ]
    rep = SI.match_image_rows(store, rows)
    got = {i["row"]: i for i in rep["items"]}
    assert got[2]["code"] == data["codes"]["metal"]
    assert got[3]["code"] == data["codes"]["kiwi"]
    assert got[4]["code"] == data["codes"]["kyoto"]
    assert got[5]["code"] == data["codes"]["lemon"]
    assert got[6]["code"] == data["codes"]["mixa"]
    assert got[7]["code"] == data["codes"]["diamond"] and "品項名" in got[7]["how"]
    assert got[8]["code"] == data["codes"]["forest"]
    assert got[9]["status"] == "unmatched"          # 青蘋果 不是 青苹泡
    # 大理石-森林 標成「已有圖片」，其他 matched 是空的
    assert got[8]["image_url"] == IMG.format("old")
    assert not got[2]["image_url"]


def test_series_row_does_not_fall_back_to_other_series_item(store, data):
    """「水果系列-葡萄」不能配到 舒心-紫（葡萄）。"""
    rep = SI.match_image_rows(store, [
        {"row": 2, "name": "Tangle扭扭樂-水果系列-葡萄", "url": IMG.format("grape")}])
    assert rep["items"][0]["status"] == "unmatched"
    assert rep["items"][0]["sku_id"] is None


def test_guess_when_only_one_sku_left_in_series(store, data):
    """云彩-蜜云 ≈ 雲彩-密雲（同系列唯一沒對到的 → 近似匹配，不當成一般 matched）。"""
    rows = [
        {"row": 2, "name": "Tangle扭扭樂-云彩系列-蜜云", "url": IMG.format("yun1")},
        {"row": 3, "name": "tangle-雲彩款-正版Tangle蜜雲(拆封不退)", "url": IMG.format("yun1")},
    ]
    rep = SI.match_image_rows(store, rows)
    for it in rep["items"]:
        assert it["status"] == "guess"
        assert it["code"] == data["codes"]["cloud"]
        assert "近似" in it["note"] and "重複" in it["note"]
    sm = SI.summarize(rep)
    assert sm["guess_rows"] == 2 and sm["guess_skus"] == 1 and sm["matched_skus"] == 0


def test_no_guess_when_two_different_names_unmatched_in_series(store, data):
    _sku(store, "心動-彩虹")
    rows = [
        {"row": 2, "name": "tangle-心動系列-星河【拆開不包換】", "url": IMG.format("a")},
        {"row": 3, "name": "tangle-心動系列-冰雪【拆開不包換】", "url": IMG.format("b")},
    ]
    rep = SI.match_image_rows(store, rows)
    assert [i["status"] for i in rep["items"]] == ["unmatched", "unmatched"]


def test_duplicate_rows_same_sku(store, data):
    rows = [
        {"row": 2, "name": "tangle扭扭樂-光感泡泡糖-奶糖橘", "url": IMG.format("candy")},
        {"row": 3, "name": "tangle扭扭樂-光感泡泡糖-奶糖橘", "url": IMG.format("candy")},
    ]
    rep = SI.match_image_rows(store, rows)
    assert all("重複" in i["note"] and "圖片相同" in i["note"] for i in rep["items"])
    assert SI.summarize(rep)["dup_skus"] == 1


def test_apply_fills_missing_and_skips_existing(store, data):
    rows = [
        {"row": 2, "name": "tangle-金屬款-銀色", "url": IMG.format("metal")},
        {"row": 3, "name": "Tangle扭扭樂-大理石系列-森林-綠", "url": IMG.format("forest_new")},
        {"row": 4, "name": "Tangle扭扭樂-云彩系列-蜜云", "url": IMG.format("cloud")},
        {"row": 5, "name": "Tangle扭扭樂-水果系列-桃子", "url": IMG.format("peach")},
    ]
    rep = SI.match_image_rows(store, rows)
    out = SI.apply_matches(store, rep)             # 預設：只補沒圖的 + 套用近似
    assert [u["code"] for u in out["updated"]] == [data["codes"]["metal"], data["codes"]["cloud"]]
    assert [s["code"] for s in out["skipped"]] == [data["codes"]["forest"]]
    assert store.conn.execute("SELECT image_url FROM sku WHERE id=?",
                              (data["ids"]["metal"],)).fetchone()["image_url"] == IMG.format("metal")
    assert store.conn.execute("SELECT image_url FROM sku WHERE id=?",
                              (data["ids"]["cloud"],)).fetchone()["image_url"] == IMG.format("cloud")
    assert store.conn.execute("SELECT image_url FROM sku WHERE id=?",
                              (data["ids"]["forest"],)).fetchone()["image_url"] == IMG.format("old")
    # 再次套用：全部變「圖片一樣」
    out2 = SI.apply_matches(store, rep)
    assert out2["updated"] == [] and len(out2["same"]) == 2


def test_apply_overwrite_and_no_guess(store, data):
    rows = [
        {"row": 2, "name": "tangle-金屬款-銀色", "url": IMG.format("metal")},
        {"row": 3, "name": "Tangle扭扭樂-大理石系列-森林-綠", "url": IMG.format("forest_new")},
        {"row": 4, "name": "Tangle扭扭樂-云彩系列-蜜云", "url": IMG.format("cloud")},
    ]
    rep = SI.match_image_rows(store, rows)
    out = SI.apply_matches(store, rep, overwrite=True, include_guess=False)
    assert sorted(u["code"] for u in out["updated"]) == sorted(
        [data["codes"]["metal"], data["codes"]["forest"]])
    assert store.conn.execute("SELECT image_url FROM sku WHERE id=?",
                              (data["ids"]["forest"],)).fetchone()["image_url"] == IMG.format("forest_new")
    assert store.conn.execute("SELECT image_url FROM sku WHERE id=?",
                              (data["ids"]["cloud"],)).fetchone()["image_url"] is None


def test_set_sku_image(store, data):
    r = store.set_sku_image(data["ids"]["metal"], IMG.format("x"))
    assert r["changed"] is True and r["old"] == ""
    r2 = store.set_sku_image(data["ids"]["metal"], IMG.format("x"))
    assert r2["changed"] is False
    with pytest.raises(ValueError):
        store.set_sku_image(999999, IMG.format("y"))


def test_auto_pick_prefers_clean_photo_and_avoids_defect_note(store, data, monkeypatch):
    """同 SKU 多列圖片不同 → 選白底產品圖（促銷圖／瑕疵說明圖不選）。"""
    _sku(store, "藝術家-炫紋")
    rows = [
        {"row": 2, "name": "tangle扭扭樂-藝術家-炫紋", "url": IMG.format("promo")},
        {"row": 3, "name": "Tangle扭扭樂-藝術家系列-炫紋", "url": IMG.format("clean")},
        {"row": 4, "name": "tangle扭扭樂-城市漫步 - 京都（外盒輕微裂開）", "url": IMG.format("crack")},
        {"row": 5, "name": "tangle扭扭樂-城市漫步 - 京都", "url": IMG.format("kyoto")},
    ]
    rep = SI.match_image_rows(store, rows)
    metrics = {IMG.format("promo"): (0.20, 0.30), IMG.format("clean"): (0.70, 1.0),
               IMG.format("crack"): (0.05, 0.05), IMG.format("kyoto"): (0.05, 0.05)}
    monkeypatch.setattr(SI, "image_metrics", lambda url, timeout=20: metrics.get(url))
    picked = SI.auto_pick(rep)
    by_row = {i["row"]: i for i in rep["items"]}
    assert by_row[3]["pick"] is True and by_row[2]["pick"] is False
    assert by_row[5]["pick"] is True and by_row[4]["pick"] is False   # 兩張都非白底 → 避開「裂開」那張
    assert len(picked) == 2
    out = SI.apply_matches(store, rep)
    urls = {r["code"]: r["image_url"] for r in store.conn.execute("SELECT code, image_url FROM sku")}
    assert IMG.format("clean") in urls.values() and IMG.format("kyoto") in urls.values()
    assert IMG.format("promo") not in urls.values() and IMG.format("crack") not in urls.values()
    assert len(out["updated"]) == 2


def test_apply_without_auto_pick_uses_first_row(store, data):
    rows = [
        {"row": 2, "name": "tangle-金屬款-銀色", "url": IMG.format("first")},
        {"row": 3, "name": "Tangle扭扭樂-金屬系列-銀色", "url": IMG.format("second")},
    ]
    rep = SI.match_image_rows(store, rows)
    SI.apply_matches(store, rep)                       # 沒呼叫 auto_pick → 用第一列
    got = store.conn.execute("SELECT image_url FROM sku WHERE id=?", (data["ids"]["metal"],)).fetchone()[0]
    assert got == IMG.format("first")


def test_swirlz_series_in_series_column_and_unknown_series_plain_item_fallback(store):
    """Swirlz 配圖表：SKU 名稱沒有系列（系列記在 series 欄）；系列寫法不同（璀璨晶鑽 vs 璀璨星鑽）時，
    只接受「名稱就只有品項名」的 SKU。"""
    bihai, _ = _sku(store, "碧海", series="玉見光變", keep_name=True)
    ice, _ = _sku(store, "冰川", series="璀璨星鑽", keep_name=True)
    grape, _ = _sku(store, "舒心-葡萄", series="舒心")
    rows = [
        {"row": 2, "name": "原裝 Swirlz正版扭扭樂-玉見光變-碧海", "url": IMG.format("bihai")},
        {"row": 3, "name": "原裝Swirlz扭扭樂-璀璨晶鑽-冰川", "url": IMG.format("ice")},
        {"row": 4, "name": "原裝Swirlz扭扭樂-水果系列-葡萄", "url": IMG.format("grape")},
    ]
    rep = SI.match_image_rows(store, rows)
    got = {i["row"]: i for i in rep["items"]}
    assert got[2]["sku_id"] == bihai and got[2]["how"].startswith("玉见光变")
    assert got[3]["sku_id"] == ice and "系列「璀璨晶钻」對不到" in got[3]["how"]
    assert got[4]["status"] == "unmatched"            # 名稱含系列的 SKU 不能只憑品項名硬配
    out = SI.apply_matches(store, rep)
    assert sorted(u["name"] for u in out["updated"]) == ["冰川", "碧海"]
