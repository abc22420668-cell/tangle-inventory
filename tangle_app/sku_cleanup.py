"""SKU 名稱統整：「品牌／系列／SKU 名稱」要一致成「系列-品項」那一種寫法。

問題：條碼管理新增 SKU 時若只輸入品項名（例：系列「雲彩」、名稱「粉雪」），
會和原本的「雲彩-粉雪」變成兩個 SKU（重複）。這裡負責：

1. 把名稱解析成 (系列, 品項)：容忍「tangle扭扭樂-」「原裝／正版／Swirlz／新款」等前綴、
   「XX系列-」「XX款-」、以及多余空白。
2. 同一（品牌、系列、品項）的 SKU 視為同一個 → 用 store.merge_sku 合併（保留第一種寫法的那個）。
3. 剩下只有品項名的 SKU → 改名成「系列-品項」；系列欄的寫法也一併統一（紋理系列 → 紋理）。
4. 中文異體／順序顛倒（蜜雲=密雲、紫橙=橙紫）也視為同一個品項。

`plan_cleanup()` 只算不動資料；`apply_cleanup()` 才真的合併／改名。
"""
from __future__ import annotations

import re
from collections import defaultdict

from . import normalize as nz

try:  # 顯示用：簡體轉繁體（名稱統一用繁體，像「金屬-藍」「藝術家-櫻花」）
    from opencc import OpenCC

    _S2T = OpenCC("s2t")
except Exception:  # pragma: no cover
    _S2T = None

# 前綴雜訊（開頭連續剝）
_PREFIX_RE = re.compile(
    r"^(?:tangle|Tangle|TANGLE|扭扭樂|扭扭乐|Swirlz|swirlz|原裝正版|原裝|原装|正版|新款|新裝|光感)"
    r"\s*[-－—_:：\s]*")
_TRAIL_DIGITS = re.compile(r"\d+$")

# 同義／異體品項（正規化後）：蜜雲 = 密雲（雲彩系列只有 5 個顏色）
ITEM_SYNONYMS = {"蜜云": "密云"}

SERIES_SUFFIXES = ("系列", "款")


def _trad(text: str) -> str:
    if not text or _S2T is None:
        return text
    try:
        return _S2T.convert(text)
    except Exception:  # pragma: no cover
        return text


def _strip_prefix(text: str) -> str:
    s = str(text or "").strip()
    while True:
        m = _PREFIX_RE.match(s)
        if not m or not m.group(0):
            return s
        s = s[m.end():]


def series_display(series: str, name: str) -> str:
    """系列的顯示字：先取系列欄，沒有就從名稱推。去掉「系列／款」尾巴與多餘空白。"""
    s = str(series or "").strip()
    if not s:
        s = nz.series_of(name) if name else ""
    s = re.sub(r"\s+", " ", s).strip()
    for suf in SERIES_SUFFIXES:
        if len(s) > len(suf) and s.endswith(suf):
            s = s[: -len(suf)].strip()
    return s


def split_name(name: str, series: str = "") -> tuple[str, str]:
    """名稱 → (系列, 品項)。品項保留原樣（只收掉「-」兩側的空白）。"""
    s = _strip_prefix(name)
    ser = series_display(series, name)
    cands: list[str] = []
    if ser:
        for suf in ("",) + SERIES_SUFFIXES:
            cands.append(ser + suf)
    for c in sorted({c for c in cands if c}, key=len, reverse=True):
        m = re.match(r"^" + re.escape(c) + r"\s*[-－—_:：\s]*", s)
        if m and m.group(0).strip():
            s = s[m.end():]
            break
    item = re.sub(r"\s*[-－—]\s*", "-", s.strip()).strip()
    if not item:                       # 名稱就只有系列（例：「雲彩」）→ 品項留空
        item = ""
    return ser, item


def _item_core(text: str) -> str:
    core = nz.norm(text).replace("-", "")
    for a, b in ITEM_SYNONYMS.items():
        if core == a:
            core = b
    return _TRAIL_DIGITS.sub("", core) or core


def _lenient(core: str) -> str:
    """順序顛倒視為同一個（紫橙 = 橙紫）。"""
    return "".join(sorted(core))


def _activity(store, sku_id: int) -> tuple:
    q = lambda sql: store.conn.execute(sql, (sku_id,)).fetchone()[0]  # noqa: E731
    return (q("SELECT COUNT(*) FROM sku_barcode WHERE sku_id=?"),
            q("SELECT COUNT(*) FROM ledger WHERE sku_id=?"),
            q("SELECT COUNT(*) FROM orders WHERE sku_id=?"),
            q("SELECT COUNT(*) FROM shipment WHERE sku_id=?"))


def plan_cleanup(store) -> dict:
    """算出統整計畫（不改資料）。"""
    rows = [dict(r) for r in store.conn.execute(
        "SELECT id, code, name, brand, series, COALESCE(image_url,'') AS image_url, note FROM sku ORDER BY id")]
    info = {}
    for r in rows:
        ser, item = split_name(r["name"], r["series"] or "")
        r["_series"] = ser
        r["_item"] = item
        r["_key_series"] = nz.norm(ser)
        r["_key_item"] = _item_core(item)
        r["_has_prefix"] = bool(ser and item and nz.norm(r["name"]).startswith(nz.norm(ser) + "-"))
        info[r["id"]] = r

    # 系列顯示字：同一個（品牌）系列裡出現最多次的寫法
    series_votes: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        if r["_key_series"]:
            series_votes[(nz.norm(r["brand"]), r["_key_series"])][r["_series"]] += 1
    series_canon: dict[tuple[str, str], str] = {
        k: max(v.items(), key=lambda kv: (kv[1], len(kv[0])))[0] for k, v in series_votes.items()}

    # 分組（品牌, 系列, 品項core）+ 寬鬆鍵（字元順序不拘）
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        if not r["_key_item"]:
            continue
        groups[(nz.norm(r["brand"]), r["_key_series"], r["_key_item"])].append(r)
    lenient: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        if r["_key_item"]:
            lenient[(nz.norm(r["brand"]), r["_key_series"], _lenient(r["_key_item"]))].append(r)

    merges: list[dict] = []
    dropped_ids: set[int] = set()
    for cand in list(groups.values()) + list(lenient.values()):
        if len(cand) < 2:
            continue
        live = [r for r in cand if r["id"] not in dropped_ids]
        if len(live) < 2:
            continue
        # 保留：第一種寫法（名稱 = 系列-品項）優先，其次活動量多，再其次代碼小
        live.sort(key=lambda r: (0 if r["_has_prefix"] else 1,
                                 -sum(_activity(store, r["id"])),
                                 r["code"]))
        keep = live[0]
        for other in live[1:]:
            merges.append({"keep": keep, "drop": other})
            dropped_ids.add(other["id"])

    renames: list[dict] = []
    for r in rows:
        if r["id"] in dropped_ids:
            continue
        key = (nz.norm(r["brand"]), r["_key_series"])
        canon_ser = series_canon.get(key, r["_series"])
        item_disp = _trad(r["_item"])
        if not item_disp:
            target = canon_ser or r["name"]
        elif canon_ser:
            target = f"{canon_ser}-{item_disp}"
        else:
            target = item_disp
        if target != r["name"]:
            renames.append({"id": r["id"], "code": r["code"], "old": r["name"],
                            "new": target, "old_series": r["series"], "new_series": canon_ser,
                            "why": ("名稱補上系列前綴" if not r["_has_prefix"] else "系列寫法／空白統一")})
    return {"merges": merges, "renames": renames,
            "summary": {"skus": len(rows), "merge_groups": len({m["keep"]["id"] for m in merges}),
                        "merge_drops": len(merges), "renames": len(renames)}}


def apply_cleanup(store, plan: dict | None = None) -> dict:
    """執行：先合併（用 merge_sku），再把剩下的改名。"""
    plan = plan or plan_cleanup(store)
    merged = []
    for m in plan["merges"]:
        src, dst = m["drop"]["id"], m["keep"]["id"]
        res = store.merge_sku(src, dst)
        merged.append({"src": m["drop"]["code"], "src_name": m["drop"]["name"],
                       "dst": m["keep"]["code"], "dst_name": m["keep"]["name"],
                       "moved": res["moved"]})
    renamed = []
    for r in plan["renames"]:
        row = store.conn.execute("SELECT id, name FROM sku WHERE id=?", (r["id"],)).fetchone()
        if row is None or row["name"] != r["old"]:
            continue
        fields = {"name": r["new"]}
        if r.get("new_series"):
            fields["series"] = r["new_series"]
        store.update_sku(r["id"], **fields)
        renamed.append(r)
    return {"merged": merged, "renamed": renamed}
