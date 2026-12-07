"""SKU 圖片下載與縮圖快取。

圖片連結來自蝦皮匯出的 Excel（圖片鏈接欄）。程式只在使用者匯入後快取圖片，
不會自行生成或補圖；下載失敗時介面顯示「無圖」並保留原始連結。
"""
from __future__ import annotations

import hashlib
import os
import urllib.request

CACHE_SUBDIR = "images"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class ImageStore:
    def __init__(self, base_dir: str):
        self.dir = os.path.join(base_dir, CACHE_SUBDIR)
        os.makedirs(self.dir, exist_ok=True)

    def path_for(self, url: str) -> str:
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return os.path.join(self.dir, digest + ".img")

    def cached(self, url: str | None) -> str | None:
        if not url:
            return None
        p = self.path_for(url)
        return p if os.path.exists(p) and os.path.getsize(p) > 0 else None

    def fetch(self, url: str, timeout: int = 10) -> str | None:
        if not url:
            return None
        cached = self.cached(url)
        if cached:
            return cached
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if not data:
                return None
            p = self.path_for(url)
            tmp = p + ".part"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, p)
            return p
        except Exception:
            return None
