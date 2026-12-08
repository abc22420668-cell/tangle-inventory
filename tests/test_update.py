"""更新功能的單元測試（不連網，全部用假的 API 回應）。"""
from __future__ import annotations

import io
import json
import os
import zipfile

import pytest

from tangle_app import update as upd
from tangle_app.version import REPO


# ----------------------------------------------------------------- 版本比較
@pytest.mark.parametrize("latest,current,expect", [
    ("v1.7.0", "1.6.2", True),
    ("1.7", "1.6.2", True),
    ("v1.6.2", "1.6.2", False),
    ("v1.6.1", "1.6.2", False),
    ("v2.0.0", "1.9.9", True),
    ("v1.10.0", "1.9.0", True),      # 數值比較，不是字串比較
])
def test_is_newer(latest, current, expect):
    assert upd.is_newer(latest, current) is expect


def test_parse_version_handles_junk():
    assert upd.parse_version("v1.7.0") == (1, 7, 0)
    assert upd.parse_version("release-2.3") == (2, 3)
    assert upd.parse_version("") == (0,)


# ----------------------------------------------------------------- 檢查更新
class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def headers(self):
        return {}


def _patch_api(monkeypatch, payload):
    def fake_urlopen(req, timeout=None):
        return _FakeResp(json.dumps(payload).encode())
    monkeypatch.setattr(upd.urllib.request, "urlopen", fake_urlopen)


def _payload(tag="v1.9.0", url=None, name="TangleInventory-v1.9.0-Windows-x64.zip"):
    url = url or f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    return {"tag_name": tag, "body": "更新內容", "published_at": "2026-12-08T00:00:00Z",
            "assets": [{"name": name, "size": 23668436, "browser_download_url": url}]}


def test_check_latest_reads_asset_and_flags_newer(monkeypatch):
    _patch_api(monkeypatch, _payload())
    info = upd.check_latest("1.6.2")
    assert info["latest"] == "v1.9.0" and info["newer"] is True
    assert info["size"] == 23668436 and info["notes"] == "更新內容"
    assert info["url"].startswith(f"https://github.com/{REPO}/releases/download/")


def test_check_latest_rejects_foreign_download_url(monkeypatch):
    _patch_api(monkeypatch, _payload(url="https://evil.example.com/x.zip"))
    with pytest.raises(RuntimeError):
        upd.check_latest("1.6.2")


def test_check_latest_requires_zip_asset(monkeypatch):
    payload = _payload()
    payload["assets"][0]["name"] = "notes.txt"
    _patch_api(monkeypatch, payload)
    with pytest.raises(RuntimeError):
        upd.check_latest("1.6.2")


# ----------------------------------------------------------------- zip 驗證
def _make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return str(path)


def test_verify_zip_needs_exe(tmp_path):
    good = _make_zip(tmp_path / "a.zip", {"TangleInventory/TangleInventory.exe": b"x" * 100})
    bad = _make_zip(tmp_path / "b.zip", {"TangleInventory/README.md": "hi"})
    assert upd.verify_zip(good, min_mb=0) is True
    assert upd.verify_zip(bad, min_mb=0) is False
    assert upd.verify_zip(str(tmp_path / "missing.zip"), min_mb=0) is False


def test_stage_extracts_to_folder_with_exe(tmp_path):
    z = _make_zip(tmp_path / "u.zip", {"TangleInventory/TangleInventory.exe": b"exe",
                                       "TangleInventory/_internal/x.txt": "data"})
    src = upd.stage(z, "v9.9.9")
    assert os.path.basename(src) == "TangleInventory"
    assert os.path.exists(os.path.join(src, "TangleInventory.exe"))


# ----------------------------------------------------------------- 更新腳本
def test_apply_script_waits_for_pid_and_keeps_cloud_json(tmp_path):
    target = str(tmp_path / "install")
    os.makedirs(target, exist_ok=True)
    script = upd.write_apply_script(str(tmp_path / "src"), target, pid=4321)
    body = io.open(script, encoding="utf-8").read()
    assert "PID=4321" in body
    assert "tasklist /FI \"PID eq %PID%\"" in body            # 會等程式結束
    assert "robocopy" in body and "/XF cloud.json" in body      # 不覆蓋各機設定
    assert f'set "EXE={os.path.join(target, "TangleInventory.exe")}"' in body
    assert 'start "" "%EXE%"' in body                      # 更新後自動重開
    assert "正在更新程式檔案" in body and "pause" in body    # 失敗時會停住讓人看訊息
    assert script.endswith(".cmd")
    os.remove(script)


def test_install_dir_is_none_when_not_frozen(monkeypatch):
    monkeypatch.delattr(upd.sys, "frozen", raising=False)
    assert upd.install_dir() is None
