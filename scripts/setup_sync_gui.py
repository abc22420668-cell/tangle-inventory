"""建立同步憑證的圖形介面（給管理員用：貼上 fine-grained PAT 即可）。

執行：.venv\\Scripts\\python scripts\\setup_sync_gui.py
產生：專案根目錄的 sync.key（加密後的雲端憑證）
"""
from __future__ import annotations

import os
import sys
import threading
import tkinter as tk
from tkinter import ttk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tangle_app import keyblob  # noqa: E402
from tangle_app.cloud import CloudError, GitHubClient  # noqa: E402

REPO = "abc22420668-cell/tangle-inventory-data"


class SetupApp(tk.Tk):
    def __init__(self, preset_password: str = ""):
        super().__init__()
        self.title("建立雲端同步憑證（sync.key）")
        self.geometry("680x420")
        self.resizable(False, False)
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        pad = {"padx": 16, "pady": 6}

        ttk.Label(self, text="Tangle 庫存／採購管理系統 — 雲端同步設定",
                  font=("Microsoft JhengHei UI", 13, "bold")).grid(row=0, column=0, columnspan=2,
                                                                   sticky="w", **pad)
        ttk.Label(self, justify="left", wraplength=620,
                  text=("請貼上你在 GitHub 建立的 fine-grained token"
                        "（權限只要 tangle-inventory-data 的 Contents: Read and write）。\n"
                        "這個視窗會：驗證 token → 用共用密碼加密 → 產生 sync.key。"),
                  foreground="#444").grid(row=1, column=0, columnspan=2, sticky="w", padx=16)

        ttk.Label(self, text="資料 repo").grid(row=2, column=0, sticky="w", **pad)
        self.repo_var = tk.StringVar(value=REPO)
        ttk.Entry(self, textvariable=self.repo_var, width=52).grid(row=2, column=1, sticky="w", **pad)

        ttk.Label(self, text="Token").grid(row=3, column=0, sticky="w", **pad)
        self.token_var = tk.StringVar()
        self.token_entry = ttk.Entry(self, textvariable=self.token_var, width=52, show="•")
        self.token_entry.grid(row=3, column=1, sticky="w", **pad)
        self.token_entry.focus_set()

        ttk.Label(self, text="共用密碼").grid(row=4, column=0, sticky="w", **pad)
        self.pwd_var = tk.StringVar(value=preset_password)
        self.pwd_entry = ttk.Entry(self, textvariable=self.pwd_var, width=52, show="•")
        self.pwd_entry.grid(row=4, column=1, sticky="w", **pad)
        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text="顯示", variable=self.show_var,
                        command=lambda: [w.configure(show="" if self.show_var.get() else "•")
                                         for w in (self.token_entry, self.pwd_entry)]
                        ).grid(row=5, column=1, sticky="w", padx=16)
        self.status_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status_var, wraplength=640).grid(
            row=6, column=0, columnspan=2, sticky="w", padx=16, pady=(10, 0))

        bar = ttk.Frame(self)
        bar.grid(row=7, column=0, columnspan=2, pady=16)
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        self.ok_btn = ttk.Button(bar, text="建立並驗證", command=self._go)
        self.ok_btn.pack(side="right", padx=10)
        self.bind("<Return>", lambda e: self._go())

    def _go(self):
        token = self.token_var.get().strip()
        pwd = self.pwd_var.get().strip()
        repo = self.repo_var.get().strip()
        if not token:
            self.status_var.set("✗ 請先貼上 token")
            return
        if len(pwd) < 8:
            self.status_var.set("✗ 共用密碼至少 8 個字元")
            return
        self.ok_btn.configure(state="disabled")
        self.status_var.set("正在驗證 token 並建立憑證…")

        def work():
            try:
                info = GitHubClient(repo, token).test()
            except CloudError as exc:
                self.after(0, lambda: self._fail(f"✗ 驗證失敗：{exc}"))
                return
            if not info.get("can_push"):
                self.after(0, lambda: self._fail("✗ 這個 token 沒有寫入權限（需要 Contents: Read and write）"))
                return
            try:
                blob = keyblob.make_blob(repo, "main", token, pwd, label=repo)
                out = os.path.join(ROOT, "sync.key")
                keyblob.save_blob(out, blob)
            except Exception as exc:
                self.after(0, lambda: self._fail(f"✗ 建立失敗：{exc}"))
                return
            self.after(0, lambda: self._ok(info, out))

        threading.Thread(target=work, daemon=True).start()

    def _fail(self, msg: str):
        self.status_var.set(msg)
        self.ok_btn.configure(state="normal")

    def _ok(self, info: dict, path: str):
        self.status_var.set(f"✓ 完成！{info['full_name']} 可讀寫，已產生 {os.path.basename(path)}")
        self.after(1200, self.destroy)


if __name__ == "__main__":
    preset = sys.argv[1] if len(sys.argv) > 1 else ""
    SetupApp(preset).mainloop()
