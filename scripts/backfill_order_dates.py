"""補齊訂單的「成立時間／過期時間」。

做法：掃描指定資料夾裡所有 Excel，凡是表頭含「訂單成立時間／訂單過期時間」的檔案，
就把訂單號 → 時間建成對照表，補進資料庫中**缺時間**的訂單列（不覆蓋已有的值）。

用法：
    python scripts/backfill_order_dates.py                 # 掃 ~/Downloads，先看結果（dry-run）
    python scripts/backfill_order_dates.py --apply         # 實際寫入（會先備份 DB）
    python scripts/backfill_order_dates.py --dir D:/匯出 --apply
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tangle_app.excelio import read_sheet          # noqa: E402
from tangle_app.paths import default_db_path       # noqa: E402
from tangle_app.store import Store, now_str        # noqa: E402


def _norm(value) -> str | None:
    """把 Excel 的日期／字串統一成 'YYYY-MM-DD HH:MM'。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
                "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return text


def scan(folder: str, need: set[str]) -> tuple[dict, list[str]]:
    mapping: dict[str, dict] = {}
    files: list[str] = []
    for path in sorted(glob.glob(os.path.join(folder, "*.xlsx"))):
        try:
            sheet = read_sheet(path)
        except Exception:
            continue
        cols = sheet.get("columns") or {}
        if "placed_at" not in cols and "due_at" not in cols:
            continue
        hit = 0
        for row in sheet.get("rows", []):
            order_no = str(row.get("order_no") or "").strip()
            if not order_no or order_no not in need:
                continue
            placed, due = _norm(row.get("placed_at")), _norm(row.get("due_at"))
            if not (placed or due):
                continue
            prev = mapping.setdefault(order_no, {"placed_at": None, "due_at": None, "src": None})
            prev["placed_at"] = prev["placed_at"] or placed
            prev["due_at"] = prev["due_at"] or due
            prev["src"] = prev["src"] or os.path.basename(path)
            hit += 1
        if hit:
            files.append(f"{os.path.basename(path)}（命中 {hit} 列）")
    return mapping, files


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--dir", default=os.path.join(os.path.expanduser("~"), "Downloads"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--from-order-no", action="store_true",
                    help="最後一步：用訂單號前 6 碼（YYMMDD）補「下單日期」，標記為推定")
    args = ap.parse_args()

    db = args.db or default_db_path()
    store = Store(db)
    missing = store.conn.execute(
        "SELECT order_no FROM orders WHERE placed_at IS NULL OR placed_at=''"
        " OR due_at IS NULL OR due_at=''").fetchall()
    need = {r["order_no"] for r in missing}
    print(f"DB：{db}")
    print(f"缺時間的訂單：{len(need)} 張")
    if not need:
        print("沒有需要補的資料。")
        return 0

    mapping, files = scan(args.dir, need)
    print(f"掃描 {args.dir}：可用來源 {len(files)} 個")
    for f in files:
        print("   -", f)
    print(f"可補齊：{len(mapping)} 張訂單")
    still = sorted(need - set(mapping))
    print(f"仍缺：{len(still)} 張" + (f"，例：{still[:5]}" if still else ""))

    if not mapping:
        return 0
    if not args.apply:
        sample = list(mapping.items())[:3]
        for order_no, d in sample:
            print(f"   例：{order_no} → 成立 {d['placed_at']}／過期 {d['due_at']}（{d['src']}）")
        print("\n（未寫入；要寫入請加 --apply）")
        return 0

    backup_dir = os.path.join(os.path.dirname(db), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = now_str().replace("-", "").replace(":", "").replace(" ", "_")
    backup = os.path.join(backup_dir, f"{stamp}_before_backfill_dates.db")
    shutil.copy(db, backup)
    print(f"備份：{backup}")

    res = store.backfill_order_dates(
        {k: (v["placed_at"], v["due_at"]) for k, v in mapping.items()})
    est = {"filled": 0}
    if args.from_order_no:
        est = store.backfill_dates_from_order_no(only_missing=True)
        print(f"用訂單號推定下單日期：補了 {est['filled']} 列（標記 ＊）")
    left = store.conn.execute(
        "SELECT COUNT(*) FROM orders WHERE placed_at IS NULL OR placed_at=''"
        " OR due_at IS NULL OR due_at=''").fetchone()[0]
    print(f"已補 {res['filled']} 列｜仍缺 {left} 列")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
