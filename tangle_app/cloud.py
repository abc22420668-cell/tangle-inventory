"""GitHub 雲端同步：資料庫放在私有 repo，各辦公室開啟程式時自動同步。

為什麼不是「直接把 db 丟上去、大家自由上傳」：
GitHub 只是檔案儲存 + 版本紀錄，沒有交易與鎖定。兩個辦公室同時匯入，
後上傳的會整檔覆蓋前一個人的資料（訂單重複或消失），而且 SQLite 是二進位檔，
git 無法合併。所以本模組加上三層保護：

1. **編輯鎖**（lock.json）：開程式時取得；拿不到就進入唯讀模式（可查不能改）。
   鎖有 TTL 與心跳，程式當掉超過 45 分鐘會自動過期，別台可接手。
2. **版本比對**（app_meta.cloud_sha）：上傳前確認 GitHub 上的檔案 sha 仍等於
   自己上次同步的版本；被別人改過就停止上傳並提示，絕不盲目覆蓋。
3. **備份與衝突紀錄**：每次上傳／下載前都先在本機 backups/ 留一份；
   發生衝突時把本機版另存 conflict_*.db，兩邊資料都留著可以人工比對。

注意：token 存在本機 %LOCALAPPDATA%\\TangleInventory\\cloud.json，不會進 git。
建議用 fine-grained PAT，只給該資料庫 repo 的 Contents: Read and write。
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from .db import TZ, now_str

API = "https://api.github.com"
LOCK_PATH = "lock.json"
DB_PATH = "tangle.db"
CATALOG_PATH = "catalog.json"      # 手機 App 目錄（SKU／條碼／圖片／現有庫存）
INBOX_DIR = "inbox"                # 手機上傳待處理
INBOX_DONE = "inbox_done"          # 已套用的手機上傳（歸檔）
INBOX_ERROR = "inbox_error"        # 無法解析的手機上傳
LOCK_TTL_MIN = 45
MACHINE = socket.gethostname()


class CloudError(Exception):
    pass


class CloudConflict(CloudError):
    pass


class AuthError(CloudError):
    pass


class GitHubClient:
    """最小可用的 GitHub Contents API 客戶端。"""

    def __init__(self, repo: str, token: str, branch: str = "main", api: str = API):
        self.repo = repo.strip()
        self.token = token.strip()
        self.branch = branch.strip() or "main"
        self.api = api.rstrip("/")

    # ---------------------------------------------------------------- HTTP
    def _request(self, method: str, url: str, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "TangleInventory/1.2",
        }
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            if exc.code in (401, 403) and "rate limit" not in body.lower():
                raise AuthError(f"GitHub 授權失敗（{exc.code}）：請確認 token 與 repo 權限。") from exc
            if exc.code == 404:
                return None
            if exc.code in (409, 422):
                raise CloudConflict(f"遠端檔案已被其他人更新（{exc.code}），已停止上傳以免覆蓋。") from exc
            raise CloudError(f"GitHub API 錯誤 {exc.code}：{body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise CloudError(f"連不上 GitHub：{exc.reason}") from exc

    def _contents_url(self, path: str) -> str:
        return f"{self.api}/repos/{self.repo}/contents/{path}"

    def get(self, path: str) -> dict | None:
        """回傳 {sha, content(bytes)} 或 None（檔案不存在）。"""
        url = f"{self._contents_url(path)}?ref={self.branch}"
        info = self._request("GET", url)
        if info is None or "content" not in info:
            return None
        return {"sha": info["sha"],
                "content": base64.b64decode(info["content"]),
                "size": info.get("size", 0)}

    def get_sha(self, path: str) -> str | None:
        url = f"{self._contents_url(path)}?ref={self.branch}"
        info = self._request("GET", url)
        return info["sha"] if info else None

    def list_dir(self, path: str) -> list[dict]:
        """列出目錄內容；不存在或空目錄回傳 []。"""
        url = f"{self._contents_url(path)}?ref={self.branch}"
        info = self._request("GET", url)
        return [x for x in info if isinstance(x, dict)] if isinstance(info, list) else []

    def delete(self, path: str, sha: str, message: str) -> dict:
        payload = {"message": message, "branch": self.branch, "sha": sha}
        return self._request("DELETE", self._contents_url(path), payload)

    def put(self, path: str, content: bytes, message: str, sha: str | None = None) -> dict:
        payload = {"message": message, "branch": self.branch,
                   "content": base64.b64encode(content).decode("ascii")}
        if sha:
            payload["sha"] = sha
        result = self._request("PUT", self._contents_url(path), payload)
        if not result or "commit" not in result:
            raise CloudError("上傳失敗：GitHub 未回傳 commit 資訊。")
        return result

    def test(self) -> dict:
        info = self._request("GET", f"{self.api}/repos/{self.repo}")
        if not info:
            raise CloudError(f"找不到 repo：{self.repo}")
        perms = info.get("permissions") or {}
        return {"full_name": info.get("full_name"), "private": info.get("private"),
                "can_push": perms.get("push"), "default_branch": info.get("default_branch")}


class CloudSync:
    """把 Store 的資料庫與 GitHub repo 同步。"""

    def __init__(self, store, config_path: str):
        self.store = store
        self.config_path = config_path
        self.cfg = self._load_config()
        self.api = API
        self.client = None
        self.readonly = False
        self.lock_holder = None
        self.last_error = None
        self._lock_heartbeat = None
        self._push_lock = threading.Lock()
        if self.enabled:
            self.client = GitHubClient(self.cfg["repo"], self.cfg["token"],
                                       self.cfg.get("branch", "main"), api=self.api)

    # ---------------------------------------------------------------- 設定
    def _load_config(self) -> dict:
        default = {"enabled": False, "repo": "", "branch": "main", "token": "",
                   "db_path": DB_PATH, "last_sha": ""}
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, encoding="utf-8") as fh:
                    default.update(json.load(fh))
            except Exception:
                pass
        # 環境變數可作為備援（例如整批部署）
        env_repo = os.environ.get("TANGLE_CLOUD_REPO")
        env_token = os.environ.get("TANGLE_CLOUD_TOKEN")
        if env_repo and not default["repo"]:
            default["repo"] = env_repo
            default["enabled"] = True
        if env_token and not default["token"]:
            default["token"] = env_token
            default["enabled"] = True
        return default

    def save_config(self, **kw):
        self.cfg.update({k: v for k, v in kw.items() if k in self.cfg})
        os.makedirs(os.path.dirname(os.path.abspath(self.config_path)), exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh, ensure_ascii=False, indent=2)
        try:
            os.chmod(self.config_path, 0o600)
        except Exception:
            pass
        self.client = (GitHubClient(self.cfg["repo"], self.cfg["token"],
                                    self.cfg.get("branch") or "main", api=self.api)
                       if self.cfg["repo"] and self.cfg["token"] else None)

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled") and self.cfg.get("repo") and self.cfg.get("token"))

    def status_text(self) -> str:
        if not self.enabled:
            return "本機模式（未設定雲端同步）"
        if self.readonly:
            return f"唯讀：{self.lock_holder or '其他辦公室'} 正在作業"
        if self.last_error:
            return f"雲端同步異常：{self.last_error}"
        return f"雲端同步中：{self.cfg['repo']}（{self.cfg.get('branch', 'main')}）"

    # ---------------------------------------------------------------- 本機工具
    def _backup_dir(self) -> str:
        d = os.path.join(os.path.dirname(os.path.abspath(self.store.db_path)), "backups")
        os.makedirs(d, exist_ok=True)
        return d

    def _backup_local(self, tag: str) -> str | None:
        src = self.store.db_path
        if not os.path.exists(src):
            return None
        dst = os.path.join(self._backup_dir(),
                          f"{datetime.now(TZ).strftime('%Y%m%d_%H%M%S')}_{tag}.db")
        try:
            con = sqlite3.connect(src)
            out = sqlite3.connect(dst)
            with out:
                con.backup(out)
            con.close()
            out.close()
            return dst
        except Exception:
            return None

    def _snapshot_bytes(self) -> bytes:
        """用 SQLite backup API 產生一致的快照，避免上傳到寫入中的檔案。"""
        tmp = os.path.join(self._backup_dir(), ".upload_snapshot.db")
        src = sqlite3.connect(self.store.db_path)
        dst = sqlite3.connect(tmp)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        with open(tmp, "rb") as fh:
            data = fh.read()
        os.remove(tmp)
        return data

    @staticmethod
    def _safe_remove(path: str):
        for _ in range(5):
            try:
                if os.path.exists(path):
                    os.remove(path)
                return
            except PermissionError:
                time.sleep(0.1)

    def _replace_db(self, data: bytes):
        """以遠端內容取代本機資料庫（會先備份、驗證是 SQLite）。"""
        self._backup_local("before_pull")
        tmp = self.store.db_path + ".remote.tmp"
        self._safe_remove(tmp)
        with open(tmp, "wb") as fh:
            fh.write(data)
        # 驗證：必須是可用、含預期資料表的 SQLite
        names: set[str] = set()
        err = None
        con = None
        try:
            con = sqlite3.connect(tmp)
            names = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        except Exception as exc:
            err = exc
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
        if err is not None:
            self._safe_remove(tmp)
            raise CloudError(f"遠端資料庫檔損毀，未套用：{err}")
        if not {"sku", "ledger", "orders", "app_meta"} <= names:
            self._safe_remove(tmp)
            raise CloudError("遠端檔案不是本系統的資料庫，已中止。")
        self.store.close()
        for suffix in ("-wal", "-shm"):
            p = self.store.db_path + suffix
            if os.path.exists(p):
                self._safe_remove(p)
        self._safe_remove(self.store.db_path)
        last = None
        for _ in range(10):
            try:
                os.replace(tmp, self.store.db_path)
                last = None
                break
            except PermissionError as exc:  # Windows 檔案暫時被鎖
                last = exc
                time.sleep(0.3)
        if last is not None:
            self._safe_remove(tmp)
            raise CloudError(f"無法取代本機資料庫（可能被其他程式或防毒鎖住）：{last}")
        self.store.reopen()

    def _fingerprint(self) -> str:
        """目前資料庫內容的指紋（用 snapshot 算，WAL 不影響）。"""
        import hashlib
        return hashlib.sha256(self._snapshot_bytes()).hexdigest()

    def _local_changed(self) -> bool:
        return self._fingerprint() != (self.cfg.get("local_fp") or "")

    # ---------------------------------------------------------------- 鎖
    def _lock_info(self):
        info = self.client.get(LOCK_PATH)
        if not info:
            return None, None
        try:
            data = json.loads(info["content"].decode("utf-8"))
        except Exception:
            data = {}
        return data, info["sha"]

    def acquire_lock(self) -> bool:
        data, sha = self._lock_info()
        now = datetime.now(TZ)
        if data and data.get("holder") and data.get("machine") != MACHINE:
            try:
                exp = datetime.fromisoformat(data["expires"])
            except Exception:
                exp = now - timedelta(minutes=1)
            if exp > now:
                self.readonly = True
                self.lock_holder = f"{data.get('holder')}（{data.get('machine')}）"
                return False
        payload = {"holder": os.environ.get("USERNAME") or os.environ.get("USER", "user"),
                   "machine": MACHINE, "acquired_at": now.isoformat(),
                   "expires": (now + timedelta(minutes=LOCK_TTL_MIN)).isoformat()}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.client.put(LOCK_PATH, body, f"lock: {payload['holder']} 取得編輯鎖", sha)
        except CloudConflict:
            self.readonly = True
            self.lock_holder = (data or {}).get("holder", "其他辦公室")
            return False
        self.readonly = False
        self._start_heartbeat()
        return True

    def _start_heartbeat(self):
        if self._lock_heartbeat:
            return

        def beat():
            while self.enabled and not self.readonly:
                time.sleep(LOCK_TTL_MIN * 60 / 3)
                if self.readonly:
                    return
                try:
                    data, sha = self._lock_info()
                    if not data or data.get("machine") != MACHINE:
                        return
                    now = datetime.now(TZ)
                    data["expires"] = (now + timedelta(minutes=LOCK_TTL_MIN)).isoformat()
                    self.client.put(LOCK_PATH, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                                    "lock: 心跳", sha)
                except Exception:
                    return

        self._lock_heartbeat = threading.Thread(target=beat, daemon=True)
        self._lock_heartbeat.start()

    def release_lock(self):
        if not self.enabled or not self.client or self.readonly:
            return
        try:
            data, sha = self._lock_info()
            if data and data.get("machine") == MACHINE:
                self.client.put(LOCK_PATH, json.dumps(
                    {"holder": data.get("holder"), "machine": MACHINE, "released_at": now_str(),
                     "expires": (datetime.now(TZ) - timedelta(minutes=1)).isoformat()},
                    ensure_ascii=False).encode("utf-8"), "lock: 釋放編輯鎖", sha)
        except Exception:
            pass

    # ---------------------------------------------------------------- 同步
    def pull(self, force: bool = False) -> dict:
        """下載遠端資料庫（若比本機新）。force=True 時即使本機有變更也採用遠端（會先備份）。"""
        if not self.enabled:
            return {"action": "none", "reason": "未啟用同步"}
        remote = self.client.get(self.cfg["db_path"])
        if not remote:
            return {"action": "none", "reason": "遠端尚無資料庫"}
        remote_sha = remote["sha"]
        if remote_sha == (self.cfg.get("last_sha") or ""):
            return {"action": "none", "reason": "已是最新", "sha": remote_sha}
        if (not force) and self._local_changed() and (self.cfg.get("local_fp") or self.cfg.get("last_sha")):
            return {"action": "conflict",
                    "reason": "本機有尚未上傳的變更，請先上傳或選擇採用遠端",
                    "remote_sha": remote_sha}
        try:
            self._replace_db(remote["content"])
        except CloudError as exc:
            self.last_error = str(exc)
            return {"action": "error", "reason": str(exc), "sha": remote_sha}
        except Exception as exc:  # 檔案被其他程式鎖住等系統性錯誤
            self.last_error = f"套用遠端資料庫失敗：{exc}"
            return {"action": "error", "reason": self.last_error, "sha": remote_sha}
        self.cfg["last_sha"] = remote_sha
        self.cfg["local_fp"] = self._fingerprint()
        self.save_config(last_sha=remote_sha, local_fp=self.cfg["local_fp"])
        return {"action": "pulled", "sha": remote_sha, "bytes": len(remote["content"])}

    def push(self, message: str = "sync: 更新資料庫") -> dict:
        if not self.enabled:
            return {"action": "none", "reason": "未啟用同步"}
        if self.readonly:
            return {"action": "blocked", "reason": "唯讀模式（其他辦公室正在作業）"}
        with self._push_lock:
            remote_sha = self.client.get_sha(self.cfg["db_path"])
            local_sha = self.cfg.get("last_sha") or ""
            if remote_sha and remote_sha != local_sha:
                # 別人改過：先把本機存一份，回報衝突，不上傳
                conflict = self._backup_local("conflict_not_pushed")
                self.last_error = "遠端已被其他人更新，本機變更未上傳"
                return {"action": "conflict", "reason": self.last_error,
                        "conflict_copy": conflict, "remote_sha": remote_sha}
            data = self._snapshot_bytes()
            self._backup_local("before_push")
            result = self.client.put(self.cfg["db_path"], data, message, remote_sha)
            new_sha = result["content"]["sha"]
            self.cfg["last_sha"] = new_sha
            self.cfg["local_fp"] = self._fingerprint()
            self.save_config(last_sha=new_sha, local_fp=self.cfg["local_fp"])
            self.last_error = None
            try:                      # 順便把庫存／條碼目錄給手機 App
                self.publish_catalog()
            except Exception:
                pass
            return {"action": "pushed", "sha": new_sha, "bytes": len(data),
                    "commit": result["commit"]["sha"][:8]}

    def push_async(self, message: str = "sync: 更新資料庫", on_done=None):
        if not self.enabled or self.readonly:
            return

        def work():
            try:
                rep = self.push(message)
            except Exception as exc:  # 背景上傳失敗不能讓程式掛掉
                self.last_error = str(exc)
                rep = {"action": "error", "reason": str(exc)}
            if on_done:
                try:
                    on_done(rep)
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- 手機 App 同步
    def publish_catalog(self) -> dict:
        """把「手機 App 目錄」（SKU／條碼／圖片／現有庫存）寫到資料 repo。

        手機端只需要這一個檔就能掃碼查 SKU；資料庫本身仍只有辦公室端可寫。
        """
        if not self.enabled or self.readonly or not self.client:
            return {"action": "none"}
        data = json.dumps(self.store.catalog_payload(), ensure_ascii=False).encode("utf-8")
        try:
            sha = self.client.get_sha(CATALOG_PATH)
            self.client.put(CATALOG_PATH, data, "catalog: 更新手機 App 目錄（SKU／條碼／庫存）", sha)
            return {"action": "published", "bytes": len(data)}
        except Exception as exc:  # noqa: BLE001
            return {"action": "error", "reason": str(exc)}

    def pull_inbox(self) -> dict:
        """收取手機 App 上傳的作業檔（inbox/*.json）→ 套用到庫存。

        手機端不改資料庫（SQLite 無法合併兩個寫入端），只把「一次入庫／盤點」寫成一個
        JSON 檔放進 inbox/；這裡逐檔套用（以 session id 去重）。

        注意：**套用不等於完成** —— 檔案要等資料庫成功上傳（push）之後才歸檔
        （見 sync_mobile()／archive_inbox()）。以前一收到就歸檔，遇到上傳衝突時
        盤點結果就只留在當時那台電腦、雲端與其他台都看不到，檔案也已被搬走無法重試。
        """
        if not self.enabled or not self.client:
            return {"action": "none", "processed": 0, "files": []}
        if self.readonly:
            return {"action": "blocked", "processed": 0, "files": []}
        items = self.client.list_dir(INBOX_DIR)
        files = sorted((x for x in items
                        if x.get("type") == "file" and str(x.get("name", "")).endswith(".json")),
                       key=lambda x: x.get("name", ""))
        out = {"action": "ok", "processed": 0, "sessions": [], "errors": [], "files": []}
        for it in files:
            name = it["name"]
            try:
                info = self.client.get(f"{INBOX_DIR}/{name}")
                if not info:
                    continue
                payload = json.loads(info["content"].decode("utf-8"))
                rep = self.store.apply_mobile_session(payload)
                out["processed"] += 1
                out["sessions"].append(rep)
                out["files"].append({"name": name, "duplicate": bool(rep.get("duplicate"))})
            except Exception as exc:  # noqa: BLE001
                out["errors"].append({"file": name, "error": str(exc)})
                try:                  # 壞檔移到 inbox_error/，避免卡住後面的上傳
                    info = self.client.get(f"{INBOX_DIR}/{name}")
                    if info:
                        self.client.put(f"{INBOX_ERROR}/{name}", info["content"],
                                        f"mobile: 無法套用，移到錯誤區 {name}")
                        self.client.delete(f"{INBOX_DIR}/{name}", info["sha"],
                                           f"mobile: 移至錯誤區 {name}")
                except Exception:
                    pass
        return out

    def archive_inbox(self, names) -> int:
        """把已套用的上傳檔歸檔到 inbox_done/ 並從 inbox/ 刪除（只在資料庫成功上傳後呼叫）。"""
        done = 0
        for name in names or []:
            try:
                info = self.client.get(f"{INBOX_DIR}/{name}")
                if not info:
                    continue
                self.client.put(f"{INBOX_DONE}/{name}", info["content"],
                                f"mobile: 歸檔手機上傳 {name}")
                self.client.delete(f"{INBOX_DIR}/{name}", info["sha"], f"mobile: 已套用 {name}")
                done += 1
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"歸檔 {name} 失敗：{exc}"
        return done

    def sync_mobile(self) -> dict:
        """收手機上傳 → 套用 → 上傳資料庫 → **成功後才歸檔**（同步版）。"""
        rep = self.pull_inbox()
        if not rep.get("processed"):
            return rep
        try:
            rep["push"] = self.push("mobile: 手機掃碼入庫／盤點")
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            rep["push"] = {"action": "error", "reason": str(exc)}
        if (rep.get("push") or {}).get("action") == "pushed":
            rep["archived"] = self.archive_inbox([f["name"] for f in rep.get("files", [])])
            self.publish_catalog()
        else:
            # 上傳失敗（衝突／離線）→ 檔案留在 inbox，下一分鐘再試（id 去重，不會重複套用）
            rep["pending"] = [f["name"] for f in rep.get("files", [])]
        return rep

    def sync_mobile_async(self, on_done=None) -> bool:
        """（背景）檢查手機上傳：有新檔就套用 → 上傳資料庫 → 成功才歸檔。"""
        if not self.enabled or self.readonly:
            return False

        def work():
            try:
                rep = self.sync_mobile()
            except Exception as exc:  # noqa: BLE001
                rep = {"action": "error", "reason": str(exc), "processed": 0}
            if on_done:
                try:
                    on_done(rep)
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()
        return True

    def startup_sync(self, force_pull: bool = True) -> dict:
        """開程式時：先下載遠端最新，再取得編輯鎖。

        force_pull=True（預設）：一開啟就直接用雲端最新版，不詢問（本機舊版會先備份到 backups/）。
        """
        if not self.enabled:
            return {"action": "disabled"}
        out = {}
        try:
            out["pull"] = self.pull(force=force_pull)
        except Exception as exc:
            self.last_error = str(exc)
            out["pull"] = {"action": "error", "reason": str(exc)}
        try:
            out["lock"] = self.acquire_lock()
        except Exception as exc:
            self.last_error = str(exc)
            out["lock"] = False
        if out.get("lock") and not self.readonly:
            try:
                mb = self.sync_mobile()
                out["inbox"] = mb
                if mb.get("push"):
                    out["push"] = mb["push"]
                else:
                    self.publish_catalog()
            except Exception as exc:  # noqa: BLE001
                out["inbox"] = {"action": "error", "reason": str(exc), "processed": 0}
        return out

    def close(self):
        try:
            self.release_lock()
        except Exception:
            pass
