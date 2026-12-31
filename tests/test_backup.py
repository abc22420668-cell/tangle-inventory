"""每日自動備份：一天一份、內容更新、只留最近 N 天。"""
from __future__ import annotations

import os
import sqlite3
import time

from tangle_app import backup as B
from tangle_app.store import Store


def _mk(tmp_path):
    st = Store(str(tmp_path / "tangle.db"))
    st.conn.execute("DELETE FROM sku")
    st.create_sku("金屬-銀", brand="Tangle", series="金屬")
    st.conn.commit()
    return st


def test_daily_backup_creates_once_per_day_and_updates_when_db_changes(tmp_path):
    st = _mk(tmp_path)
    dest = tmp_path / "daily"
    rep = B.daily_backup(st.db_path, str(dest), keep=10, today="20261231")
    assert rep["created"] is True
    assert os.path.basename(rep["path"]) == "tangle_20261231.db"
    c = sqlite3.connect(rep["path"])
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("SELECT COUNT(*) FROM sku").fetchone()[0] == 1
    c.close()
    # 同一天再跑 → 資料庫沒變 → 不重做
    assert B.daily_backup(st.db_path, str(dest), keep=10, today="20261231")["created"] is False
    # 資料庫有變（比備份檔新）→ 把當天那份更新成最新
    time.sleep(1.1)
    st.create_sku("雲彩-粉雪", brand="Tangle", series="雲彩")
    st.conn.commit()
    rep2 = B.daily_backup(st.db_path, str(dest), keep=10, today="20261231")
    assert rep2["created"] is True
    c = sqlite3.connect(rep2["path"])
    assert c.execute("SELECT COUNT(*) FROM sku").fetchone()[0] == 2
    c.close()


def test_daily_backup_keeps_only_last_n_days(tmp_path):
    st = _mk(tmp_path)
    dest = tmp_path / "daily"
    dest.mkdir()
    for d in range(1, 13):                       # 先放 12 天的舊檔
        (dest / f"tangle_202612{d:02d}.db").write_bytes(b"old")
    rep = B.daily_backup(st.db_path, str(dest), keep=10, today="20261231")
    kept = B.list_backups(str(dest))
    assert len(kept) == 10
    assert kept[0] == "tangle_20261204.db"        # 12/01~12/03 被刪，留 12/04~12/12 ＋ 今天
    assert kept[-1] == "tangle_20261231.db"
    assert sorted(rep["removed"]) == ["tangle_20261201.db", "tangle_20261202.db", "tangle_20261203.db"]


def test_daily_backup_dir_from_env(tmp_path, monkeypatch):
    st = _mk(tmp_path)
    custom = tmp_path / "envdir"
    monkeypatch.setenv("TANGLE_BACKUP_DIR", str(custom))
    rep = B.daily_backup(st.db_path, None, keep=10, today="20261231")
    assert rep["dir"] == str(custom) and os.path.exists(rep["path"])
