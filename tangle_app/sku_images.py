"""從 Excel（Image URL ＋ SKU 字串）配對 SKU 圖片。

這份配圖表的 SKU 字串和庫存表的 SKU 名稱寫法差很多：
    「tangle扭扭樂-狂野-紫斑」            → 前綴 tangle扭扭樂-
    「Tangle扭扭樂-新款光感泡泡糖-青蘋果」 → 前綴＋「新款」「光感」
    「tangle扭扭樂-城市漫步 - 京都（外盒輕微裂開）」→ 括號裡的備註
    「tangle-紋理系列-紋理系列-青檸泡」     → 系列重複、「系列」字樣
    「Tangle扭扭樂-大理石系列-森林-綠」     → 尾端顏色字
    「tangle扭扭樂-蜜霞」                  → 只有品項名（沒有系列）
    「tangle-8811 舒心-葡萄」              → 平台編號
    「tangle-紋理系列-幻石系列-蜜霞」       → 貼錯系列（實際是幻石）
所以用多層候選鍵比對（見 candidate_keys），全部候選都對不到才列「找不到 SKU」；
同一個候選鍵對到多個 SKU 則列「待確認」，不自動套用。
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

import openpyxl

from . import normalize as nz

# 尾端顏色字（整段 token 就是顏色時可以去掉，例：大理石-森林-綠 → 大理石-森林）
COLOR_TOKENS = {
    "黑", "白", "红", "绿", "橙", "紫", "蓝", "黄", "粉", "灰", "金", "银", "棕", "青",
    "蓝白", "粉白", "黑白", "紫白", "绿白", "金白", "红白", "蓝绿", "黄白",
}
_COLOR_CHARS = "黑白红绿橙紫蓝黄粉灰金银棕青"
_BRACKET_RE = re.compile(r"[\(（\[【][^\)）\]】]*[\)）\]】]")


def strip_brackets(text: object) -> str:
    """去掉括號與裡面的備註（外盒輕微裂開、拆封不退不換、感溫變色…）。"""
    return _BRACKET_RE.sub(" ", str(text or ""))


def _dedupe(tokens: list[str]) -> list[str]:
    out: list[str] = []
    for t in tokens:
        if t and (not out or out[-1] != t):
            out.append(t)
    return out


def _tokens(text: object) -> list[str]:
    return _dedupe([t for t in nz.norm(text).split("-") if t])


def candidate_keys(raw: object) -> list[str]:
    """回傳比對用候選鍵（正規化字串，順序＝優先順序，越前面越可信）。"""
    keys: list[str] = []

    def add(k: str):
        if k and len(k) >= 2 and k not in keys:
            keys.append(k)

    add(nz.norm(raw))
    no_bracket = strip_brackets(raw)
    add(nz.norm(no_bracket))
    toks = _tokens(no_bracket)
    add("-".join(toks))

    # 去掉開頭多的系列 token（紋理-幻石-蜜霞 → 幻石-蜜霞）
    for i in range(1, max(len(toks) - 1, 0)):
        add("-".join(toks[i:]))
    # 去掉尾端顏色 token（大理石-森林-綠 → 大理石-森林）
    if len(toks) >= 3 and toks[-1] in COLOR_TOKENS:
        add("-".join(toks[:-1]))
        for i in range(1, len(toks) - 1):
            add("-".join(toks[i:-1]))
    # 最後一段尾字是顏色（夜光-奇異果綠 → 夜光-奇異果）
    if len(toks) >= 2 and len(toks[-1]) >= 3 and toks[-1][-1] in _COLOR_CHARS:
        add("-".join(toks[:-1] + [toks[-1][:-1]]))
    # 開頭 token 的「新」（新款光感泡泡糖→新泡泡糖）
    if toks and len(toks[0]) > 1 and toks[0].startswith("新") and len(toks[0]) >= 3:
        toks2 = [toks[0][1:]] + toks[1:]
        add("-".join(toks2))
    return keys


def item_of(raw: object) -> str:
    toks = _tokens(raw)
    return toks[-1] if toks else ""


_DIGITS = re.compile(r"\d+$")


def _item_keys(tok: str) -> list[str]:
    """品項名比對鍵：原樣 ＋ 去掉尾端數字（寶石-粉鑽5 → 粉钻5、粉钻）。"""
    out = []
    for k in (tok, _DIGITS.sub("", tok)):
        if len(k) >= 2 and k not in out:
            out.append(k)
    return out


# ---------------------------------------------------------------------- 讀 Excel
def read_image_excel(path: str) -> list[dict]:
    """讀「Image URL ／ SKU 字串」兩欄（欄位順序不拘，表頭自動辨識）。"""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    if not rows:
        return []
    hi, ic, sc = 0, None, None
    for i, r in enumerate(rows[:10]):
        cells = [str(c if c is not None else "").strip() for c in r]
        img = [j for j, c in enumerate(cells)
               if any(k in c.lower() for k in ("image", "url", "图片", "圖片", "图", "圖"))]
        sku = [j for j, c in enumerate(cells)
               if any(k in c.lower() for k in ("sku", "编号", "編號", "名称", "名稱", "品名"))]
        if img and sku:
            hi = i
            ic = img[0]
            sc = next((j for j in sku if j != ic), sku[0])
            break
    if ic is None or sc is None:
        raise ValueError("找不到「Image URL」與「SKU」兩欄（表頭需含 image/url 與 sku/編號）。")
    out: list[dict] = []
    for i, r in enumerate(rows[hi + 1:], hi + 2):
        if not r:
            continue
        url = str(r[ic] if ic < len(r) and r[ic] is not None else "").strip()
        name = str(r[sc] if sc < len(r) and r[sc] is not None else "").strip()
        if not name or not url:
            continue
        if not url.lower().startswith("http"):
            continue
        out.append({"row": i, "name": name, "url": url})
    return out


# ---------------------------------------------------------------------- 配對
def _index(store) -> dict:
    """建立候選鍵 → SKU 集合 的索引（DB 名稱、別名都算）。"""
    idx: dict[str, set] = defaultdict(set)
    skus = {r["id"]: dict(r) for r in store.conn.execute(
        "SELECT id, code, name, norm_name, series, brand, image_url FROM sku ORDER BY code")}
    for sid, s in skus.items():
        for k in candidate_keys(s["name"]):
            idx[k].add(sid)
        if s.get("norm_name"):
            idx[s["norm_name"]].add(sid)
        # SKU 名稱沒有系列時（例：名稱「碧海」、系列「玉見光變」）也要能用「系列-品項」對到
        ser = nz.norm(s.get("series") or "")
        if ser and nz.norm(s["name"]) != ser:
            for ik in _item_keys(item_of(s["name"])):
                idx[f"{ser}-{ik}"].add(sid)
    for r in store.conn.execute("SELECT raw_name, norm_raw, sku_id FROM alias"):
        if r["sku_id"] in skus and r["norm_raw"]:
            idx[r["norm_raw"]].add(r["sku_id"])
    items: dict[str, set] = defaultdict(set)
    for sid, s in skus.items():
        for k in _item_keys(item_of(s["name"])):
            items[k].add(sid)
    for r in store.conn.execute("SELECT raw_name, sku_id FROM alias"):
        if r["sku_id"] in skus:
            for k in _item_keys(item_of(r["raw_name"])):
                items[k].add(r["sku_id"])
    # 名稱「只有品項名」的 SKU（例：名稱「冰川」、系列「璀璨星鑽」）→ 系列寫法不同時還能對到
    plain: dict[str, set] = defaultdict(set)
    for sid, s in skus.items():
        nm = nz.norm(s["name"])
        for k in _item_keys(item_of(s["name"])):
            if nm == k:
                plain[k].add(sid)
    return {"skus": skus, "idx": idx, "items": items, "plain": plain}


def _series_known(series_tok: str, skus: dict) -> bool:
    """DB 裡有沒有這個系列（比對 sku.series 欄與 sku.name 的 token）。"""
    if not series_tok:
        return False
    for s in skus.values():
        if series_tok in nz.norm(s.get("series") or "") or series_tok in nz.norm(s["name"]):
            return True
    return False


def _suggest(name: str, skus: dict, want_series: str = "") -> dict | None:
    """模糊建議：同系列優先，分數 nz.score 最高者（僅供人工確認，不自動套用）。"""
    toks = _tokens(name)
    series = want_series or (toks[0] if len(toks) > 1 else "")
    best = None
    for sid, s in skus.items():
        sc = nz.score(strip_brackets(name), s["name"])
        if series and series in nz.norm(s["name"]):
            sc += 0.15
        if best is None or sc > best[1]:
            best = (sid, round(min(sc, 1.0), 3))
    if best and best[1] >= 0.62:
        s = skus[best[0]]
        return {"sku_id": s["id"], "code": s["code"], "sku_name": s["name"],
                "score": best[1], "image_url": s["image_url"] or ""}
    return None


def match_image_rows(store, rows: list[dict]) -> dict:
    """逐列配對，回傳報告。

    每列 item：{row, name, url, status, sku_id, code, sku_name, how, image_url, note}
      status：matched（可套用）／ambiguous（對到多個 SKU，待確認）／unmatched（找不到 SKU）
    """
    ix = _index(store)
    skus, idx, items, plain = ix["skus"], ix["idx"], ix["items"], ix["plain"]
    out: list[dict] = []
    for r in rows:
        name, url = r["name"], r["url"]
        item = {"row": r.get("row", 0), "name": name, "url": url, "status": "unmatched",
                "sku_id": None, "code": "", "sku_name": "", "how": "", "image_url": "",
                "note": "", "suggest": None}
        keys = candidate_keys(name)
        hit = None
        amb: set = set()
        for k in keys:
            ids = idx.get(k) or set()
            if len(ids) == 1:
                hit = (next(iter(ids)), k)
                break
            if len(ids) > 1:
                amb |= ids
        toks = _tokens(name)
        if hit is None and not amb and toks:
            it = item_of(name)
            keys_it = _item_keys(it)
            if len(toks) == 1:
                # 表上只有品項名（沒有系列）→ 用全庫品項名比對
                ids: set = set()
                for k in keys_it:
                    ids |= items.get(k, set())
                how_item = f"品項名「{it}」"
            elif not _series_known(toks[-2], skus):
                # 表上有系列、但 DB 完全沒有這個系列（例：璀璨晶鑽 vs 璀璨星鑽）→
                # 只接受「名稱本身就只寫品項名」的 SKU（例：名稱「冰川」），
                # 不能配到「舒心-紫（葡萄）」這種名稱含系列的 SKU。
                ids = set()
                for k in keys_it:
                    ids |= plain.get(k, set())
                how_item = f"品項名「{it}」（系列「{toks[-2]}」對不到）"
            else:
                ids, how_item = set(), ""
            if ids and how_item:
                if len(ids) == 1:
                    hit = (next(iter(ids)), how_item)
                else:
                    amb |= ids
        if hit is not None:
            sid, how = hit
            s = skus[sid]
            item.update(status="matched", sku_id=sid, code=s["code"], sku_name=s["name"],
                        how=how, image_url=s["image_url"] or "")
            if isinstance(how, str) and how == nz.norm(name):
                item["how"] = "完全相符"
        elif amb:
            names = "、".join(f"{skus[i]['code']} {skus[i]['name']}" for i in sorted(amb)[:4])
            item.update(status="ambiguous", note=f"對到多個 SKU：{names}")
            item["suggest"] = _suggest(name, skus)
            item["suggest_ids"] = sorted(amb)
        else:
            item["note"] = "找不到對應 SKU"
            item["suggest"] = _suggest(name, skus)
        out.append(item)
    # 同系列唯一未對到 → 近似匹配（guess，例：云彩-蜜云 ≈ 雲彩-密雲）
    matched_skus = {i["sku_id"] for i in out if i["status"] == "matched"}
    unmatched_rows: dict[str, list] = defaultdict(list)
    for it in out:
        if it["status"] != "unmatched":
            continue
        tk = _tokens(it["name"])
        if len(tk) >= 2:
            unmatched_rows[tk[0]].append(it)
    for s_tok, its in unmatched_rows.items():
        if len({nz.norm(strip_brackets(i["name"])) for i in its}) != 1:
            continue                      # 同系列有兩個以上不同品項未對到 → 不猜
        cand = [s for sid, s in skus.items()
                if sid not in matched_skus and _tokens(s["name"])[:1] == [s_tok]]
        if len(cand) != 1:
            continue
        s = cand[0]
        sc = nz.score(strip_brackets(its[0]["name"]), s["name"])
        if sc < 0.55:
            continue
        for i in its:
            i.update(status="guess", sku_id=s["id"], code=s["code"], sku_name=s["name"],
                     how="同系列唯一未對到（近似）", image_url=s["image_url"] or "",
                     note=f"近似匹配：建議 {s['code']} {s['name']}（相似度 {sc:.2f}）")

    # 重複列：同一個 SKU 被多列對到
    groups: dict[int, list] = defaultdict(list)
    for it in out:
        if it["status"] in ("matched", "guess"):
            groups[it["sku_id"]].append(it)
    for sid, its in groups.items():
        if len(its) == 1:
            continue
        urls = {i["url"] for i in its}
        for i in its:
            dupnote = (f"重複：這 SKU 在表中出現 {len(its)} 次（第 "
                       + "、".join(str(x["row"]) for x in its) + " 列）"
                       + ("，圖片網址不同 → 用第一列" if len(urls) > 1 else "，圖片相同"))
            i["note"] = (i["note"] + "；" + dupnote) if i.get("note") else dupnote
    return {"items": out, "skus": skus}


def summarize(report: dict) -> dict:
    its = report["items"]
    matched = [i for i in its if i["status"] == "matched"]
    guess = [i for i in its if i["status"] == "guess"]
    skus = {i["sku_id"] for i in matched}
    skus_all = skus | {i["sku_id"] for i in guess}
    noimg = {i["sku_id"] for i in matched if not i["image_url"]}
    dup = defaultdict(int)
    for i in matched + guess:
        dup[i["sku_id"]] += 1
    fill = {i["sku_id"] for i in matched + guess if not i["image_url"]}
    return {
        "rows": len(its),
        "matched_rows": len(matched),
        "matched_skus": len(skus),
        "guess_rows": len(guess),
        "guess_skus": len({i["sku_id"] for i in guess}),
        "all_skus": len(skus_all),
        "fill": len(fill),
        "has_img": len(skus_all) - len(fill),
        "dup_skus": sum(1 for v in dup.values() if v > 1),
        "ambiguous": sum(1 for i in its if i["status"] == "ambiguous"),
        "unmatched": sum(1 for i in its if i["status"] == "unmatched"),
        "total_skus": len(report.get("skus") or {}),
    }


def apply_matches(store, report: dict, overwrite: bool = False,
                  include_guess: bool = True) -> dict:
    """套用配對結果：預設只補「還沒有圖片」的 SKU；overwrite=True 才覆蓋既有圖片。

    同一個 SKU 多列時用第一列（表格順序）；若第一列圖片已存在且不覆蓋，改用該 SKU 第一列的網址與現有相同與否都算「已存在」。
    """
    updated, skipped, same, failed = [], [], [], []
    seen: set[int] = set()
    ok = ("matched", "guess") if include_guess else ("matched",)
    for it in report["items"]:
        if it["status"] not in ok or it["sku_id"] in seen:
            continue
        if it.get("pick") is False:          # 同 SKU 多列 → 只用挑中的那列
            continue
        seen.add(it["sku_id"])
        row = store.conn.execute("SELECT image_url FROM sku WHERE id=?", (it["sku_id"],)).fetchone()
        cur = str((row["image_url"] if row else "") or "").strip()   # 用資料庫目前的值（可重複套用）
        new = (it.get("url") or "").strip()
        if not new:
            continue
        if cur == new:
            same.append({"code": it["code"], "name": it["sku_name"]})
            continue
        if cur and not overwrite:
            skipped.append({"code": it["code"], "name": it["sku_name"]})
            continue
        try:
            store.set_sku_image(it["sku_id"], new)
            updated.append({"code": it["code"], "name": it["sku_name"], "old": cur, "url": new})
        except Exception as exc:  # noqa: BLE001
            failed.append({"code": it["code"], "error": str(exc)})
    return {"updated": updated, "skipped": skipped, "same": same, "failed": failed}

# ---------------------------------------------------------------------- 重複列挑圖
# 同一個 SKU 在表裡出現多次、圖片又不一樣時，挑「白底產品圖」那張：
# 促銷／宣傳圖（有色背景、有大字）白底比例很低；瑕疵品／不退換的圖檔名帶警示字。
DEFECT_WORDS = ("裂開", "裂开", "拆封", "拆開", "拆开", "不退", "不包換", "不包换",
                "瑕疵", "現貨", "现货", "預購", "预购")


def _pick_score(it: dict, metrics: tuple[float, float] | None, sku_norm: str) -> float:
    white, edge = metrics if metrics else (0.0, 0.0)
    score = white + 0.5 * edge            # 白底比例 ＋ 四邊白（產品圖通常是白底）
    if any(w in it["name"] for w in DEFECT_WORDS):
        score -= 0.40                     # 有「外盒裂開／拆封不退」字樣的圖優先度降低
    if sku_norm and nz.norm(strip_brackets(it["name"])) == sku_norm:
        score += 0.05                     # 名稱與 SKU 完全相符的優先
    return round(score, 4)


def image_metrics(url: str, timeout: int = 20) -> tuple[float, float] | None:
    """(整張白底比例, 四邊白比例)；用來辨認白底產品圖 vs 促銷宣傳圖。下載失敗回 None。"""
    import io as _io
    import urllib.request

    from PIL import Image

    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            im = Image.open(_io.BytesIO(resp.read())).convert("RGB").resize((80, 80))
        px = list(im.getdata())
        n = len(px) or 1
        white = sum(1 for r, g, b in px if min(r, g, b) >= 225) / n
        edge = [im.getpixel((x, 2)) for x in range(im.width)] +                [im.getpixel((x, im.height - 3)) for x in range(im.width)]
        ewhite = sum(1 for r, g, b in edge if min(r, g, b) >= 225) / (len(edge) or 1)
        return round(white, 3), round(ewhite, 3)
    except Exception:  # noqa: BLE001
        return None


def auto_pick(report: dict, use_metrics: bool = True) -> dict:
    """同一個 SKU 多列（圖片網址不同）時挑一張；結果寫在每個 item 的 pick / pick_note。

    只有一張圖的 SKU → pick=True。回傳 {sku_id: 採用的 item}。
    """
    import warnings
    from concurrent.futures import ThreadPoolExecutor

    groups: dict[int, list] = defaultdict(list)
    for it in report["items"]:
        it.pop("pick", None)
        it.pop("pick_note", None)
        if it["status"] in ("matched", "guess") and it.get("sku_id"):
            groups[it["sku_id"]].append(it)
    skus = report.get("skus") or {}
    todo = [it for its in groups.values() if len({i["url"] for i in its}) > 1 for it in its]
    metrics: dict[str, tuple[float, float] | None] = {}
    if use_metrics and todo:
        urls = sorted({i["url"] for i in todo})
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with ThreadPoolExecutor(max_workers=8) as ex:
                    for u, m in zip(urls, ex.map(image_metrics, urls)):
                        metrics[u] = m
        except Exception:  # noqa: BLE001
            metrics = {}
    picked: dict[int, dict] = {}
    for sid, its in groups.items():
        if len({i["url"] for i in its}) == 1:
            for it in its:
                it["pick"] = True
                it["pick_note"] = ""
            picked[sid] = its[0]
            continue
        sku_norm = nz.norm((skus.get(sid) or {}).get("name", ""))
        best = None
        for it in its:
            sc = _pick_score(it, metrics.get(it["url"]), sku_norm)
            it["_pick_score"] = sc
            if best is None or sc > best[0] or (sc == best[0] and it["row"] < best[1]["row"]):
                best = (sc, it)
        assert best is not None
        for it in its:
            if it is best[1]:
                it["pick"] = True
                it["pick_note"] = f"採用第 {it['row']} 列（白底＋無警示字樣優先）"
            else:
                it["pick"] = False
                it["pick_note"] = f"重複列，未採用（分數 {it.get('_pick_score')}）"
        picked[sid] = best[1]
    report["picked"] = picked
    return picked
