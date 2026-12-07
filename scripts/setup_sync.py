"""管理員用：把「只能讀寫資料庫 repo」的 token 加密成 sync.key。

用法（在你自己的終端機執行，token 與密碼都不會顯示在畫面上）：

    .venv\\Scripts\\python scripts\\setup_sync.py

流程：
1. 貼上 fine-grained PAT（輸入時不會顯示）
2. 設定公司共用密碼（輸入兩次，至少 8 碼，建議 16 碼以上）
3. 程式會先驗證這組 token 真的能讀寫 repo，通過才產生 sync.key
4. 把產生的 sync.key 放進程式資料夾（與 TangleInventory.exe 同層）並重新打包發佈

換密碼／換 token 時：重跑本腳本產生新的 sync.key，重新發佈即可。
舊版的 sync.key 會失效（因為 token 已更換或密碼已改，記得通知員工新密碼）。
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tangle_app import keyblob  # noqa: E402
from tangle_app.cloud import CloudError, GitHubClient  # noqa: E402

DEFAULT_REPO = "abc22420668-cell/tangle-inventory-data"


def ask(prompt: str, secret: bool = True) -> str:
    return (getpass.getpass(prompt) if secret else input(prompt)).strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="產生 sync.key（加密的雲端憑證）")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="資料庫 repo（owner/name）")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--out", default=os.path.join(ROOT, "sync.key"))
    ap.add_argument("--token-file", help="從檔案讀 token（預設互動輸入）")
    ap.add_argument("--password-file", help="從檔案讀密碼（預設互動輸入）")
    ap.add_argument("--skip-verify", action="store_true", help="不驗證 token（僅測試用）")
    args = ap.parse_args(argv)

    token = (open(args.token_file, encoding="utf-8").read().strip()
             if args.token_file else ask("貼上 fine-grained PAT（只給 %s 的 Contents: R/W）：" % args.repo))
    if not token:
        print("✗ 沒有輸入 token")
        return 2

    if args.password_file:
        password = open(args.password_file, encoding="utf-8").read().strip()
    else:
        password = ask("設定公司共用密碼（至少 8 碼，建議 16 碼以上）：")
        again = ask("再輸入一次確認：")
        if password != again:
            print("✗ 兩次密碼不同")
            return 2
    if len(password) < 8:
        print("✗ 密碼至少 8 個字元")
        return 2

    if not args.skip_verify:
        print("驗證 token …")
        try:
            info = GitHubClient(args.repo, token, args.branch).test()
        except CloudError as exc:
            print(f"✗ 驗證失敗：{exc}")
            return 1
        if not info.get("can_push"):
            print("✗ 這組 token 沒有寫入權限（Contents: Read and write）")
            return 1
        print(f"✓ {info['full_name']}（私有：{'是' if info['private'] else '否'}）可讀寫")

    blob = keyblob.make_blob(args.repo, args.branch, token, password, label=args.repo)
    keyblob.save_blob(args.out, blob)
    print(f"✓ 已產生 {args.out}")
    print("  請把這個檔案放到程式資料夾（與 TangleInventory.exe 同層），並一併發佈給員工。")
    print("  別忘了把共用密碼用安全的方式（當面／公司內部系統）通知各辦公室。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
