"""雲端同步測試：用本機 mock GitHub Contents API 驗證上傳／下載／衝突／編輯鎖。

不打真的 GitHub，也不使用任何憑證。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tangle_app import cloud
from tangle_app.store import Store

TOKEN = "test-token"


class FakeGitHub:
    """最小可用的 Contents API 模擬：GET/PUT + sha 樂觀鎖。"""

    def __init__(self):
        self.files: dict[str, tuple[bytes, str]] = {}
        self.commits = 0
        self._counter = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _auth(self):
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"message":"Bad credentials"}')
                    return False
                return True

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self._auth():
                    return
                path = self.path.split("?")[0]
                if path.count("/") == 3 and path.startswith("/repos/"):
                    return self._send(200, {"full_name": "acme/tangle-data", "private": True,
                                            "permissions": {"push": True}, "default_branch": "main"})
                if "/contents/" in path:
                    key = path.split("/contents/", 1)[1].rstrip("/")
                    if key not in fake.files:
                        # 目錄：回傳該前綴下的檔案清單（GitHub 的目錄列表）
                        pref = key + "/"
                        listing = [{"type": "file", "name": k[len(pref):], "path": k,
                                    "sha": v[1], "size": len(v[0])}
                                   for k, v in sorted(fake.files.items())
                                   if k.startswith(pref) and "/" not in k[len(pref):]]
                        if listing:
                            return self._send(200, listing)
                        return self._send(404, {"message": "Not Found"})
                    data, sha = fake.files[key]
                    return self._send(200, {"sha": sha, "size": len(data),
                                            "content": base64.b64encode(data).decode()})
                return self._send(404, {"message": "Not Found"})

            def do_DELETE(self):
                if not self._auth():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                key = self.path.split("/contents/", 1)[1].rstrip("/")
                cur = fake.files.get(key)
                if not cur:
                    return self._send(404, {"message": "Not Found"})
                if body.get("sha") and body["sha"] != cur[1]:
                    return self._send(409, {"message": "sha does not match"})
                fake.files.pop(key, None)
                return self._send(200, {"commit": {"sha": "d" * 40}})

            def do_PUT(self):
                if not self._auth():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                key = self.path.split("/contents/", 1)[1]
                cur = fake.files.get(key)
                want_sha = body.get("sha")
                if cur and want_sha != cur[1]:
                    return self._send(409, {"message": "sha does not match"})
                if cur is None and want_sha:
                    return self._send(422, {"message": "sha given but file missing"})
                data = base64.b64decode(body["content"])
                fake._counter += 1
                sha = hashlib.sha1(data + str(fake._counter).encode()).hexdigest()
                fake.files[key] = (data, sha)
                if key == "tangle.db":       # 只計資料庫的 commit（catalog.json 等不算）
                    fake.commits += 1
                return self._send(200, {"content": {"sha": sha}, "commit": {"sha": "c" * 40}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()


@pytest.fixture()
def gh():
    fake = FakeGitHub()
    yield fake
    fake.stop()


@pytest.fixture()
def sync_factory(tmp_path, gh, monkeypatch):
    """建立指向 mock GitHub 的 CloudSync（可模擬不同機器）。"""
    def make(name="office_a", machine="PC-A", db_name="t.db"):
        monkeypatch.setattr(cloud, "MACHINE", machine)
        db = tmp_path / f"{name}_{db_name}"
        store = Store(str(db))
        cfg = tmp_path / f"{name}_cloud.json"
        cfg.write_text(json.dumps({"enabled": True, "repo": "acme/tangle-data",
                                   "branch": "main", "token": TOKEN,
                                   "db_path": "tangle.db"}), encoding="utf-8")
        sync = cloud.CloudSync(store, str(cfg))
        sync.api = gh.url
        sync.client = cloud.GitHubClient("acme/tangle-data", TOKEN, "main", api=gh.url)
        return sync
    return make


def test_connection(gh, sync_factory):
    sync = sync_factory()
    info = sync.client.test()
    assert info["full_name"] == "acme/tangle-data" and info["can_push"] is True


def test_push_then_other_office_pulls(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    a.store.create_sku("測試-紅", brand="Tangle")
    rep = a.push("A 上傳")
    assert rep["action"] == "pushed" and gh.commits == 1

    b = sync_factory("b", "PC-B")
    pulled = b.pull()
    assert pulled["action"] == "pulled"
    names = [r["name"] for r in b.store.overview()]
    assert "測試-紅" in names          # B 拿到 A 的資料


def test_lock_blocks_second_office(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    assert a.acquire_lock() is True
    assert a.readonly is False

    b = sync_factory("b", "PC-B")
    assert b.acquire_lock() is False
    assert b.readonly is True
    assert "PC-A" in b.status_text() or "PC-A" in (b.lock_holder or "")

    # 唯讀時不能上傳
    blocked = b.push("B 不該上傳")
    assert blocked["action"] == "blocked"


def test_lock_expires_and_can_be_taken(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    a.acquire_lock()
    # 讓鎖過期
    data, sha = a._lock_info()
    data["expires"] = "2000-01-01T00:00:00+08:00"
    a.client.put(cloud.LOCK_PATH, json.dumps(data).encode(), "expire", sha)

    b = sync_factory("b", "PC-B")
    assert b.acquire_lock() is True and b.readonly is False


def test_push_conflict_when_remote_changed(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    a.store.create_sku("A-商品")
    assert a.push("first")["action"] == "pushed"

    # B 也同步同一個遠端版本，然後改了東西先上傳
    b = sync_factory("b", "PC-B")
    assert b.pull()["action"] == "pulled"
    b.store.create_sku("B-商品")
    assert b.push("B 先上傳")["action"] == "pushed"

    # A 還沒拉就再上傳 → 必須被擋下（不能覆蓋 B）
    a.store.create_sku("A-第二個")
    rep = a.push("A 後上傳")
    assert rep["action"] == "conflict"
    assert rep["conflict_copy"] and rep["conflict_copy"].endswith(".db")
    assert gh.commits == 2          # A 的第二次上傳沒有產生 commit


def test_pull_conflict_when_local_changed(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    a.store.create_sku("A-商品")
    a.push("first")

    b = sync_factory("b", "PC-B")
    b.pull()
    b.store.create_sku("B-本地新資料")     # B 本機改了但沒上傳

    a.store.create_sku("A-遠端新資料")
    a.push("A 上傳第二版")

    rep = b.pull()
    assert rep["action"] == "conflict"
    # 本機資料沒有被覆蓋
    assert "B-本地新資料" in [r["name"] for r in b.store.overview()]


def test_pull_replaces_local_when_clean(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    a.store.create_sku("A-商品")
    a.push("first")

    b = sync_factory("b", "PC-B")
    assert b.pull()["action"] == "pulled"
    a.store.create_sku("A-第二版")
    a.push("second")
    assert b.pull()["action"] == "pulled"
    assert "A-第二版" in [r["name"] for r in b.store.overview()]


def test_rejects_non_database_remote(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    gh.files["tangle.db"] = (b"not a sqlite file", "deadbeef")
    rep = a.pull()
    assert rep["action"] == "error" or rep.get("reason")
    # 本機資料庫仍可用
    assert a.store.overview() is not None


# ---------------------------------------------------------------- 共用密碼（sync.key）
def test_keyblob_roundtrip_and_wrong_password():
    from tangle_app import keyblob
    blob = keyblob.make_blob("acme/tangle-inventory-data", "main", "ghp_example", "SharedPass!2345")
    assert blob["payload"] and "ghp_example" not in json.dumps(blob)   # 明文不得出現
    ok = keyblob.open_blob(blob, "SharedPass!2345")
    assert ok["repo"] == "acme/tangle-inventory-data" and ok["token"] == "ghp_example"
    with pytest.raises(keyblob.KeyError_):
        keyblob.open_blob(blob, "wrong-password")


def test_keyblob_rejects_tampered_or_short():
    from tangle_app import keyblob
    with pytest.raises(ValueError):
        keyblob.make_blob("a/b", "main", "t", "1234")      # 太短的密碼
    blob = keyblob.make_blob("a/b", "main", "t", "LongEnoughPass")
    blob["payload"] = blob["payload"][:-4] + "AAAA"
    with pytest.raises(keyblob.KeyError_):
        keyblob.open_blob(blob, "LongEnoughPass")


def test_keyblob_file_roundtrip(tmp_path):
    from tangle_app import keyblob
    p = tmp_path / "sync.key"
    keyblob.save_blob(str(p), keyblob.make_blob("a/b", "main", "tok", "Passw0rdLong"))
    blob = keyblob.load_blob(str(p))
    assert keyblob.open_blob(blob, "Passw0rdLong")["token"] == "tok"


# ---------------------------------------------------------------- 手機 App 上傳（inbox）
def test_publish_catalog_written_after_push(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    sid = a.store.create_sku("測試-條碼款A", brand="Tangle")
    a.store.set_barcode("6901234567890", sid)
    rep = a.push("A 上傳")
    assert rep["action"] == "pushed"
    assert "catalog.json" in gh.files                       # 手機目錄已同步
    cat = json.loads(gh.files["catalog.json"][0].decode("utf-8"))
    item = [s for s in cat["skus"] if s["name"] == "測試-條碼款A"][0]
    assert item["barcodes"] == ["6901234567890"]


def test_pull_inbox_applies_and_archives(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    sid = a.store.create_sku("測試-手機入庫款", brand="Tangle")
    a.store.set_barcode("6901234567890", sid)
    a.push("初始上傳")
    a.acquire_lock()

    payload = {"id": "phone-001", "kind": "RECEIVE", "operator": "員工A",
               "device": "Pixel 7", "started_at": "2026-12-18 10:00:00",
               "lines": [{"barcode": "6901234567890", "qty": 5,
                          "ts": "2026-12-18 10:00:00"}]}
    a.client.put("inbox/20261218_100000_phone-001.json",
                 json.dumps(payload).encode("utf-8"), "手機上傳")

    rep = a.sync_mobile()                       # 套用 → 上傳 → 成功才歸檔
    assert rep["processed"] == 1 and not rep["errors"]
    assert rep["push"]["action"] == "pushed"
    assert a.store.balance_of(sid) == 5
    assert "inbox/20261218_100000_phone-001.json" not in gh.files
    assert "inbox_done/20261218_100000_phone-001.json" in gh.files
    # 再收一次：inbox 已空 → 不會重複套用
    again = a.sync_mobile()
    assert again["processed"] == 0
    assert a.store.balance_of(sid) == 5


def test_mobile_upload_conflict_keeps_file_in_inbox_and_retries(gh, sync_factory):
    """上傳衝突時不能先把檔案歸檔（否則盤點結果只留在當時那台電腦、雲端看不到）。"""
    a = sync_factory("a", "PC-A")
    sid = a.store.create_sku("測試-手機盤點款", brand="Tangle")
    a.store.set_barcode("6901234567890", sid)
    a.push("初始上傳")
    a.acquire_lock()

    payload = {"id": "phone-777", "kind": "STOCKTAKE", "operator": "員工C",
               "started_at": "2026-12-28 16:16:32",
               "lines": [{"barcode": "6901234567890", "qty": 12, "ts": "2026-12-28 16:16:32"}]}
    a.client.put("inbox/st_phone-777.json", json.dumps(payload).encode("utf-8"), "手機盤點")

    # 另一台也在用，先上傳了 → 遠端資料庫被改過
    b = sync_factory("b", "PC-B", db_name="b.db")
    b.pull()
    b.store.create_sku("b台-新增", brand="Tangle")
    b.push("B 更新")

    rep = a.sync_mobile()
    assert rep["processed"] == 1 and rep["push"]["action"] == "conflict"
    assert rep["pending"] == ["st_phone-777.json"]
    assert "inbox/st_phone-777.json" in gh.files                     # 檔案還在，等重試
    assert "inbox_done/st_phone-777.json" not in gh.files
    assert a.store.balance_of(sid) == 12                            # 本機已套用

    # 使用者採用遠端版本後（force pull）→ 再同步一次：重新套用 + 上傳成功 + 歸檔
    a.pull(force=True)
    rep2 = a.sync_mobile()
    assert rep2["processed"] == 1 and rep2["push"]["action"] == "pushed"
    assert "inbox/st_phone-777.json" not in gh.files
    assert "inbox_done/st_phone-777.json" in gh.files
    assert a.store.balance_of(sid) == 12
    c = sync_factory("c", "PC-C", db_name="c.db")
    assert c.pull()["action"] == "pulled"
    row = [r for r in c.store.overview() if r["name"] == "測試-手機盤點款"][0]
    assert row["stock"] == 12                                        # 第三台也看得到


def test_pull_inbox_bad_payload_moves_to_error(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    a.acquire_lock()
    a.client.put("inbox/broken.json", b"{not json", "壞檔")
    rep = a.pull_inbox()
    assert rep["processed"] == 0 and len(rep["errors"]) == 1
    assert "inbox/broken.json" not in gh.files
    assert "inbox_error/broken.json" in gh.files


def test_startup_sync_processes_inbox_then_pushes(gh, sync_factory):
    a = sync_factory("a", "PC-A")
    sid = a.store.create_sku("測試-手機盤點款", brand="Tangle")
    a.store.set_barcode("6909876543210", sid)
    a.push("初始上傳")
    gh.files.pop("lock.json", None)

    payload = {"id": "phone-002", "kind": "STOCKTAKE", "operator": "員工B",
               "started_at": "2026-12-18 15:00:00",
               "lines": [{"barcode": "6909876543210", "qty": 3, "ts": "2026-12-18 15:00:00"}]}
    a.client.put("inbox/st.json", json.dumps(payload).encode("utf-8"), "手機盤點")

    rep = a.startup_sync()
    assert rep["lock"] is True
    assert rep["inbox"]["processed"] == 1
    assert rep["push"]["action"] == "pushed"
    assert a.store.balance_of(sid) == 3
    # 雲端資料庫已是套用後的版本 → 另一台下載也看得到
    b = sync_factory("b", "PC-B", db_name="b.db")
    assert b.pull()["action"] == "pulled"
    row = [r for r in b.store.overview() if r["name"] == "測試-手機盤點款"][0]
    assert row["stock"] == 3


def test_startup_sync_always_takes_cloud_latest_without_asking(gh, sync_factory):
    """開程式時預設直接下載雲端最新（本機有未上傳變更也一樣，舊版本會先備份）。"""
    a = sync_factory("a", "PC-A")
    a.store.create_sku("A-商品")
    a.push("first")

    b = sync_factory("b", "PC-B", db_name="b.db")
    b.pull()
    b.store.create_sku("B-本機未上傳")
    a.store.create_sku("A-雲端最新")
    a.push("A 再上傳")

    rep = b.startup_sync()                      # 不帶參數 → 預設 force_pull
    assert rep["pull"]["action"] == "pulled"
    names = [r["name"] for r in b.store.overview()]
    assert "A-雲端最新" in names and "B-本機未上傳" not in names
    # 舊的本機版本有先備份（backups/*_before_pull.db）
    bdir = os.path.join(os.path.dirname(os.path.abspath(b.store.db_path)), "backups")
    assert any("before_pull" in f for f in os.listdir(bdir))
