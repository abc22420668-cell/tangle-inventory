"""SKU 名稱正規化與相似度比對。

庫存表（人工維護）與蝦皮訂單匯出的 SKU 字串差異很大：
    「金屬-銀」        vs  「tangle-金屬款-銀色」
    「泡泡糖-青苹泡」  vs  「tangle扭扭樂-光感泡泡糖-青蘋泡」
    「寶石-水晶11」    vs  「Tangle扭扭樂-寶石系列-水晶」
因此需要：
1. norm()   —— 正規化（全半形、大小寫、繁簡、裝飾字、分隔符、顏色尾字）
2. score()  —— token 級相似度，只作為「建議候選」，不作為最終事實
最終對應一律以 alias 表（人工核對後的對照表）為準。
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

try:  # opencc 為選用依賴，缺少時仍可用（僅繁簡不統一）
    from opencc import OpenCC

    _CC = OpenCC("t2s")
except Exception:  # pragma: no cover
    _CC = None

# 商品名稱中不具識別力的裝飾字（移除後不影響 SKU 判定）
DROP_TOKENS = {
    "tangle",
    "扭扭乐",
    "正版",
    "拆封不退",
    "拆封不退不换",
    "拆封后不退不换",
    "感温变色",
    "现货",
    "预购",
    "袋装",
    "颜色随机",
}

_SEP = re.compile(r"[\s\u3000\-_/\\,，、·.。:：()\[\]{}<>《》~～—–+＊*]+")
_TRAIL_DIGITS = re.compile(r"\d+$")
_BRACKETS = re.compile(r"[()\[\]{}<>《》【】]")
# 會黏在色名前的裝飾字（例：正版Tangle粉雪 → 粉雪）
_DECOR_INLINE = ("拆封不退不换", "拆封不退", "拆封后不退不换", "感温变色", "正版", "tangle", "扭扭乐",
                 "现货", "预购", "光感")


def norm(s: object) -> str:
    """回傳可用於比對與索引的正規化字串。"""
    text = unicodedata.normalize("NFKC", str(s or "")).strip().lower()
    if _CC is not None:
        text = _CC.convert(text)
    text = text.replace("系列", "").replace("款", "")
    text = _BRACKETS.sub("-", text)
    text = _SEP.sub("-", text)
    out = []
    for tok in text.split("-"):
        for dec in _DECOR_INLINE:
            tok = tok.replace(dec, "")
        if not tok or tok in DROP_TOKENS:
            continue
        if len(tok) > 1 and tok.endswith("色"):
            tok = tok[:-1]
        if len(tok) > 1 and tok.endswith("子"):
            tok = tok[:-1]
        out.append(tok)
    return "-".join(out)


def tokens(s: object) -> list[str]:
    return [t for t in norm(s).split("-") if t]


def _core(tok: str) -> str:
    """比對用：去掉 token 尾端數字（庫存表有「寶石-水晶11」「寶石-粉鑽5」這類手誤）。"""
    return _TRAIL_DIGITS.sub("", tok) or tok


def _tok_score(a: str, b: str) -> float:
    a, b = _core(a), _core(b)
    if a == b:
        return 1.0
    if a and b and (a in b or b in a):
        return 0.92 * min(len(a), len(b)) / max(len(a), len(b))
    return SequenceMatcher(None, a, b).ratio()


def score(query: object, candidate: object) -> float:
    """0.0 ~ 1.0 的相似度；僅用於排序建議候選。"""
    tq, tc = tokens(query), tokens(candidate)
    if not tq or not tc:
        return 0.0
    if norm(query) == norm(candidate):
        return 1.0

    def one_way(x, y):
        return sum(max(_tok_score(t, u) for u in y) for t in x) / len(x)

    return round(0.6 * one_way(tq, tc) + 0.4 * one_way(tc, tq), 4)


def series_of(name: str) -> str:
    """「溫變-晚霞」→「溫變」；「金屬- 芋紫」→「金屬」。"""
    base = unicodedata.normalize("NFKC", str(name or "")).strip()
    base = re.sub(r"^(tangle|Tangle|TANGLE)", "", base).strip()
    base = re.sub(r"^扭扭樂[-\s]*", "", base)
    for sep in ("-", "－", "—", " - ", " "):
        if sep in base:
            return base.split(sep)[0].strip()
    return base


def guess_is_tangle(name: str) -> bool:
    """Tangle 判定規則：名稱含 tangle / 扭扭樂 視為 Tangle 商品。"""
    n = unicodedata.normalize("NFKC", str(name or "")).lower()
    if _CC is not None:
        n = _CC.convert(n)
    return ("tangle" in n) or ("扭扭乐" in n)

_BARCODE_STRIP = re.compile(r"[\s　\-_]")


def normalize_barcode(value: object) -> str:
    """條形碼正規化：只留英數（大寫）。

    Excel 的條碼常被存成數字（6901234567890.0）或帶空白／連字號，
    這裡一併處理，避免同一個條碼因寫法不同而對不上。
    """
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if re.fullmatch(r"\d+\.0+", text):          # Excel 的 6901234567890.0
        text = text.split(".")[0]
    text = _BARCODE_STRIP.sub("", text)
    return text.upper()
