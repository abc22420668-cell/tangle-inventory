"""自動更新：從 GitHub Releases 抓最新版、下載、替換程式並重開。

設計重點
--------
- 只下載本專案 Release 的 zip，其它一律拒絕。
- 資料庫在 %LOCALAPPDATA%\\TangleInventory，不在程式資料夾，更新不會動到資料。
- Windows 正在執行的 exe 不能覆蓋 → 產生一個 .cmd，等程式結束後再覆蓋並重開。
- cloud.json（各電腦自己的雲端設定）不會被覆蓋。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .version import APP_VERSION, EXE_NAME, REPO

API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
_UA = {"User-Agent": "TangleInventory-Updater"}


# ----------------------------------------------------------------- 版本比較
def parse_version(text: str) -> tuple[int, ...]:
    """'v1.7.0' / '1.7' → (1, 7, 0)。"""
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in nums[:4]) or (0,)


def is_newer(latest: str, current: str = APP_VERSION) -> bool:
    a, b = parse_version(latest), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


# ----------------------------------------------------------------- 檢查更新
def check_latest(current: str = APP_VERSION, timeout: float = 10.0) -> dict:
    """回傳 {latest, url, size, notes, published, newer}；失敗丟例外。"""
    req = urllib.request.Request(API_URL, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = str(data.get("tag_name") or data.get("name") or "")
    asset = None
    for a in data.get("assets") or []:
        name = str(a.get("name") or "")
        if name.lower().endswith(".zip") and "tangleinventory" in name.lower():
            asset = a
            break
    if asset is None:
        raise RuntimeError("這個版本沒有找到可下載的 zip 檔。")
    url = str(asset.get("browser_download_url") or "")
    if not url.startswith(f"https://github.com/{REPO}/releases/download/"):
        raise RuntimeError("下載位置不是本專案的 Release，已中止。")
    return {
        "latest": tag,
        "url": url,
        "size": int(asset.get("size") or 0),
        "notes": str(data.get("body") or ""),
        "published": str(data.get("published_at") or ""),
        "name": str(asset.get("name") or ""),
        "newer": is_newer(tag, current),
        "current": current,
    }


# ----------------------------------------------------------------- 下載
def download(url: str, dest: str, progress=None, timeout: float = 30.0) -> str:
    """下載到 dest，progress(已下載bytes, 總bytes)。"""
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    return dest


def verify_zip(path: str, min_mb: float = 1.0) -> bool:
    """確認下載到的是完整、含執行檔的 zip。"""
    try:
        if os.path.getsize(path) < min_mb * 1024 * 1024:
            return False
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
        return any(n.endswith(EXE_NAME) for n in names)
    except Exception:
        return False


# ----------------------------------------------------------------- 套用更新
def install_dir() -> str | None:
    """目前程式所在資料夾（打包成 exe 才有意義）。"""
    if not getattr(sys, "frozen", False):
        return None
    return os.path.dirname(os.path.abspath(sys.executable))


def stage(zip_path: str, version: str) -> str:
    """解壓到暫存資料夾，回傳「內含 TangleInventory.exe 的那個資料夾」。"""
    work = os.path.join(tempfile.gettempdir(), f"tangle_update_{parse_version(version)[0]}_"
                                               f"{'.'.join(map(str, parse_version(version)))}")
    if os.path.isdir(work):
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(work)
    root = Path(work) / "TangleInventory"
    if (root / EXE_NAME).exists():
        return str(root)
    for p in Path(work).rglob(EXE_NAME):
        return str(p.parent)
    raise RuntimeError("下載的檔案裡找不到 TangleInventory.exe。")


def write_apply_script(src_dir: str, target_dir: str, pid: int | None = None) -> str:
    """產生 .cmd：等程式結束 → 覆蓋檔案 → 重新啟動。"""
    pid = pid or os.getpid()
    exe = os.path.join(target_dir, EXE_NAME)
    script = os.path.join(tempfile.gettempdir(), f"tangle_apply_update_{pid}.cmd")
    body = f"""@echo off
chcp 65001 >nul
title Tangle 庫存系統 — 更新中
setlocal
set "SRC={src_dir}"
set "DST={target_dir}"
set "PID={pid}"
set "EXE={exe}"
echo 正在等待程式關閉…
set /a N=0
:wait
tasklist /FI "PID eq %PID%" 2>nul | findstr /C:"%PID%" >nul
if errorlevel 1 goto copy
set /a N+=1
if %N% GEQ 90 goto copy
timeout /t 1 /nobreak >nul
goto wait
:copy
echo 正在更新程式檔案…
robocopy "%SRC%" "%DST%" /E /NFL /NDL /NJH /NJS /NP /R:5 /W:2 /XF cloud.json cloud.json.lock >nul
if errorlevel 8 (
  echo 更新失敗：無法覆寫檔案（請確認程式已關閉）。
  echo 請按任意鍵結束，稍後再試一次。
  pause >nul
  exit /b 1
)
echo 更新完成，正在重新啟動程式…
start "" "%EXE%"
timeout /t 2 /nobreak >nul
(goto) 2>nul & del "%~f0"
"""
    with open(script, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write(body)
    return script


def run_apply_script(script: str) -> None:
    """啟動更新腳本：完全獨立於本程式（關掉程式後仍會繼續執行）。

    注意：程式是 --windowed（沒有主控台），子程序若用 CREATE_NO_WINDOW 會連虛擬主控台都沒有，
    批次檔裡的 start 會失敗；因此改用 DETACHED_PROCESS，批次檔內再用 PowerShell 重開程式。
    """
    if os.name == "nt":
        # os.startfile = ShellExecute：由系統啟動，完全獨立於本程式的主控台／工作物件
        #（--windowed 的程式沒有主控台，用 subprocess 啟動 cmd 會失敗）
        os.startfile(script)          # noqa: S606
        return
    subprocess.Popen(["cmd", "/c", script], close_fds=True)


def cleanup_scripts(keep_pid: int | None = None) -> None:
    """清掉不再使用的更新腳本（更新成功後腳本會自刪，失敗時可能留下）。"""
    base = tempfile.gettempdir()
    try:
        for name in os.listdir(base):
            if name.startswith("tangle_apply_update_") and name.endswith(".cmd"):
                if keep_pid and name == f"tangle_apply_update_{keep_pid}.cmd":
                    continue
                try:
                    os.remove(os.path.join(base, name))
                except OSError:
                    pass
    except OSError:
        pass


def cleanup_downloads() -> None:
    """清掉舊的下載暫存（不影響更新中的資料夾）。"""
    base = tempfile.gettempdir()
    try:
        for name in os.listdir(base):
            if name.startswith("tangle_update_dl_"):
                try:
                    os.remove(os.path.join(base, name))
                except OSError:
                    pass
    except OSError:
        pass
