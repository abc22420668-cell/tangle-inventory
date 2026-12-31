"""每日自動備份資料庫：一天一份（tangle_YYYYMMDD.db），只保留最近 N 天。

* 用 SQLite 的線上備份 API（唯讀連線）複製 → 程式開著、正在寫入也能安全備份（WAL 也支援）。
* 同一天只留一份；若資料庫之後又有變動（比備份檔新），會把當天那份更新成最新內容。
* 檔案放 `Documents\\Tangle備份\\每日自動備份\\`（可用環境變數 TANGLE_BACKUP_DIR 改位置）。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime

DEFAULT_KEEP = 10


def backup_dir(base: str | None = None) -> str:
    if base:
        return base
    env = os.environ.get("TANGLE_BACKUP_DIR")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), "Documents", "Tangle備份", "每日自動備份")


def list_backups(dest_dir: str | None = None) -> list[str]:
    d = backup_dir(dest_dir)
    if not os.path.isdir(d):
        return []
    return sorted(f for f in os.listdir(d) if f.startswith("tangle_") and f.endswith(".db"))


def _copy_db(src_path: str, dst_path: str) -> None:
    tmp = dst_path + ".tmp"
    try:
        os.remove(tmp)
    except OSError:
        pass
    s = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    d = sqlite3.connect(tmp)
    try:
        with d:
            s.backup(d)
    finally:
        d.close()
        s.close()
    os.replace(tmp, dst_path)


def _src_mtime(db_path: str) -> float:
    """資料庫最後變動時間：WAL 模式下寫入會先進 -wal，所以兩個檔案取新的。"""
    m = 0.0
    for p in (db_path, db_path + "-wal"):
        try:
            m = max(m, os.path.getmtime(p))
        except OSError:
            pass
    return m


def _prune(d: str, keep: int) -> list[str]:
    files = list_backups(d)
    if keep <= 0:
        return []
    removed = []
    for f in files[:-keep]:
        try:
            os.remove(os.path.join(d, f))
            removed.append(f)
        except OSError:
            pass
    return removed


def daily_backup(db_path: str, dest_dir: str | None = None, keep: int = DEFAULT_KEEP,
                 today: str | None = None, force: bool = False) -> dict:
    """做今天的備份（已存在且不比資料庫舊就跳過），再清掉超過 keep 天的舊檔。"""
    d = backup_dir(dest_dir)
    os.makedirs(d, exist_ok=True)
    day = (str(today) if today else datetime.now().strftime("%Y%m%d"))[:8].replace("-", "")
    dst = os.path.join(d, f"tangle_{day}.db")
    created = False
    src_m = _src_mtime(db_path) if os.path.exists(db_path) else 0
    if force or not os.path.exists(dst) or os.path.getmtime(dst) < src_m - 1:
        _copy_db(db_path, dst)
        created = True
    removed = _prune(d, keep)
    return {"created": created, "path": dst, "dir": d, "removed": removed,
            "kept": list_backups(d)}
