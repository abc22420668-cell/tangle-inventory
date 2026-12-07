"""Tangle 庫存／採購管理系統 啟動入口。

用法：
    python run.py                  # 使用預設資料庫 %LOCALAPPDATA%\\TangleInventory\\tangle.db
    python run.py --db D:\\x.db     # 指定資料庫
    python run.py --smoke out.json # 無視窗自我檢查（會建立視窗並輸出各頁筆數）
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tangle_app.paths import app_dir, default_db_path  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tangle 庫存／採購管理系統")
    parser.add_argument("--db", default=None, help="資料庫檔案路徑")
    parser.add_argument("--smoke", default=None, metavar="REPORT",
                        help="啟動後自我檢查，把各頁筆數寫成 JSON 後結束")
    parser.add_argument("--tab", type=int, default=None,
                        help="啟動時切換到第 N 個頁籤（0 起算，供驗證截圖用）")
    parser.add_argument("--mapping-ignore", action="store_true",
                        help="啟動時切到『忽略清單』子頁（供驗證截圖用）")
    parser.add_argument("--order-filter", default=None,
                        help="訂單明細頁的預設篩選（全部／已安排／預購／每日出貨）")
    args = parser.parse_args(argv)

    db_path = args.db or default_db_path()

    from tangle_app.ui import MainWindow

    win = MainWindow(db_path, os.path.dirname(os.path.abspath(db_path)) or app_dir())
    if args.tab is not None:
        tabs = win.nb.tabs()
        if 0 <= args.tab < len(tabs):
            win.nb.select(tabs[args.tab])
    if args.mapping_ignore:
        win.mapping_sub.select(1)
    if args.order_filter:
        win.order_kind_var.set(args.order_filter)
        win.refresh_orders()
    if args.smoke:
        win.update()
        report = {
            "db": db_path,
            "sku_rows": len(win.inv_table.tree.get_children()),
            "need_rows": len(win.need_table.tree.get_children()),
            "purchase_rows": len(win.purchase_table.tree.get_children()),
            "stocktake_rows": len(win.stocktake_table.tree.get_children()),
            "order_rows": len(win.order_table.tree.get_children()),
            "alias_rows": len(win.alias_table.tree.get_children()),
            "batch_rows": len(win.batch_table.tree.get_children()),
            "stats": win.store.stats(),
            "tabs": [win.nb.tab(i, "text") for i in range(len(win.nb.tabs()))],
        }
        with open(args.smoke, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        try:  # 打包成視窗程式後 stdout 可能不存在
            print(json.dumps(report, ensure_ascii=False, indent=2))
        except Exception:
            pass
        win.destroy()
        return 0
    win.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
