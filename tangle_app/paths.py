"""路徑設定：程式資料一律放在使用者本機 AppData，不寫回程式資料夾。"""
from __future__ import annotations

import os
import sys

APP_NAME = "TangleInventory"


def app_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def default_db_path() -> str:
    return os.environ.get("TANGLE_DB") or os.path.join(app_dir(), "tangle.db")


def resource_path(rel: str) -> str:
    """PyInstaller 打包後仍能取得隨附資源。"""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)
