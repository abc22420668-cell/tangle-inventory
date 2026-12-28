"""把「名稱只有品項名」的 SKU 統整成「系列-品項」，並合併重複的 SKU。

用法：
    python scripts/cleanup_sku_names.py            # 只列出會做什麼（不動資料）
    python scripts/cleanup_sku_names.py --apply    # 真的合併／改名（會先備份 DB）
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tangle_app import sku_cleanup as SC  # noqa: E402
from tangle_app.store import Store  # noqa: E402


def default_db() -> str:
    return os.path.join(os.environ["LOCALAPPDATA"], "TangleInventory", "tangle.db")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=default_db())
    ap.add_argument("--apply", action="store_true", help="真的寫入（預設只預覽）")
    args = ap.parse_args()

    store = Store(args.db)
    plan = SC.plan_cleanup(store)
    print("SKU 數：", plan["summary"]["skus"],
          "｜要合併的重複：", plan["summary"]["merge_drops"],
          "｜要改名：", plan["summary"]["renames"])
    print("--- 合併（重複 → 保留）")
    for m in plan["merges"]:
        print(f"   {m['drop']['code']:<6} {m['drop']['name']:<24} → {m['keep']['code']:<6} {m['keep']['name']}")
    print("--- 改名")
    for r in plan["renames"]:
        print(f"   {r['code']:<6} {r['old']:<30} → {r['new']}")
    if not args.apply:
        print("\n（預覽模式，沒有改資料；要套用請加 --apply）")
        return 0
    if not plan["merges"] and not plan["renames"]:
        print("已經是統一寫法，不用處理。")
        return 0
    bak = args.db + f".before_cleanup_{time.strftime('%Y%m%d_%H%M%S')}.bak"
    shutil.copy(args.db, bak)
    print("備份：", bak)
    out = SC.apply_cleanup(store, plan)
    print("已合併", len(out["merged"]), "個、改名", len(out["renamed"]), "個")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
