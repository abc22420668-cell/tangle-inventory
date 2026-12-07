"""以「共用密碼」保護雲端存取憑證。

情境：員工不需要 GitHub 帳號，就能下載程式並同步資料。
所以程式必須自帶一組「只能讀寫資料庫 repo」的憑證（fine-grained PAT），
並用公司共用密碼加密後隨程式一起發佈（sync.key）。

安全邊界（請務必理解）：
- sync.key 是密文，`gAAAAA...` 開頭，公開在 repo 裡也看不到 token；
- 但**知道密碼的人就能解開**，也就能讀寫整個資料庫 → 密碼就是唯一防線，
  請用 16 字元以上、只發給員工、離職即換密碼（重新產生 sync.key 並重新發佈）。
- 憑證建議用 fine-grained PAT，只給 `tangle-inventory-data` 的 Contents: Read and write，
  絕不要用個人帳號的完整權杖。
"""
from __future__ import annotations

import base64
import json
import os

from cryptography.fernet import Fernet, InvalidToken  # type: ignore
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt  # type: ignore

KDF_N, KDF_R, KDF_P = 2 ** 15, 8, 1
BLOB_VERSION = 1
KEYFILE_NAME = "sync.key"


class KeyError_(Exception):
    """密碼錯誤或檔案損毀。"""


def _derive(password: str, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=KDF_N, r=KDF_R, p=KDF_P)
    return base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))


def make_blob(repo: str, branch: str, token: str, password: str, label: str = "") -> dict:
    """產生要隨程式發佈的密文（內容：repo / branch / token）。"""
    if len(password) < 8:
        raise ValueError("密碼至少 8 個字元（建議 16 字元以上）。")
    salt = os.urandom(16)
    fernet = Fernet(_derive(password, salt))
    payload = json.dumps({"repo": repo, "branch": branch or "main", "token": token},
                         ensure_ascii=False).encode("utf-8")
    return {
        "v": BLOB_VERSION,
        "kdf": {"name": "scrypt", "n": KDF_N, "r": KDF_R, "p": KDF_P,
                "salt": base64.b64encode(salt).decode("ascii")},
        "label": label,
        "payload": fernet.encrypt(payload).decode("ascii"),
    }


def open_blob(blob: dict, password: str) -> dict:
    """用密碼解開；密碼錯誤或檔案被改動都會丟 KeyError_。"""
    if not isinstance(blob, dict) or blob.get("v") != BLOB_VERSION:
        raise KeyError_("憑證檔格式不支援，請向管理員索取新版 sync.key。")
    try:
        salt = base64.b64decode(blob["kdf"]["salt"])
    except Exception as exc:
        raise KeyError_("憑證檔損毀。") from exc
    fernet = Fernet(_derive(password, salt))
    try:
        raw = fernet.decrypt(blob["payload"].encode("ascii"))
    except InvalidToken as exc:
        raise KeyError_("密碼不正確，請再試一次（區分大小寫）。") from exc
    except Exception as exc:
        raise KeyError_("憑證檔損毀。") from exc
    return json.loads(raw.decode("utf-8"))


def save_blob(path: str, blob: dict):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(blob, fh, ensure_ascii=False, indent=2)


def load_blob(path: str) -> dict | None:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def find_blob() -> tuple[str | None, dict | None]:
    """在程式資料夾附近找 sync.key（打包後與原始碼執行都要找得到）。"""
    import sys
    cands = []
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    cands.append(os.path.join(exe_dir, KEYFILE_NAME))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cands.append(os.path.join(meipass, KEYFILE_NAME))
    here = os.path.dirname(os.path.abspath(__file__))
    cands.append(os.path.join(os.path.dirname(here), KEYFILE_NAME))
    for c in cands:
        if os.path.exists(c):
            return c, load_blob(c)
    return None, None
