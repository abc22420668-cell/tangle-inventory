"""合併重複 SKU：藝術家-水花 → 藝術家-夜海（同一商品）。"""
import os, sys, shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tangle_app.paths import default_db_path
from tangle_app.store import Store
from tangle_app.db import now_str

DB = default_db_path()
bak_dir = os.path.join(os.path.dirname(DB), "backups")
os.makedirs(bak_dir, exist_ok=True)
bak = os.path.join(bak_dir, now_str().replace(":", "").replace("-", "").replace(" ", "_")
                   + "_before_merge_shuihua.db")
shutil.copy(DB, bak)
print("備份:", bak)

s = Store(DB)
c = s.conn
src = c.execute("SELECT * FROM sku WHERE name='藝術家-水花'").fetchone()
dst = c.execute("SELECT * FROM sku WHERE name='藝術家-夜海'").fetchone()
assert dst is not None, "找不到 藝術家-夜海"
if src is None:
    print("藝術家-水花 已不存在，只補對照")
    src_id = None
else:
    src_id = src["id"]
    dst_id = dst["id"]
    print(f"合併 {src['code']} 藝術家-水花 (id={src_id}) → {dst['code']} 藝術家-夜海 (id={dst_id})")
    # 搬移任何可能的紀錄（目前為 0 筆，仍照規矩搬，避免漏）
    for table in ("orders", "shipment", "ledger", "purchase"):
        n = c.execute(f"UPDATE {table} SET sku_id=? WHERE sku_id=?", (dst_id, src_id)).rowcount
        if n:
            print(f"  {table}: 搬移 {n} 筆")
    c.execute("UPDATE alias SET sku_id=? WHERE sku_id=?", (dst_id, src_id))
    # 別名若與既有重複（norm_raw 唯一）先刪掉重複的
    c.execute("DELETE FROM alias WHERE sku_id=?", (src_id,))
    c.execute("DELETE FROM sku WHERE id=?", (src_id,))
    c.commit()
    print("  已刪除重複 SKU 資料列")

dst = c.execute("SELECT * FROM sku WHERE name='藝術家-夜海'").fetchone()
dst_id = dst["id"]
# 讓「水花」的各種寫法都指向夜海
variants = [
    "tangle扭扭樂-藝術家-水花",
    "Tangle扭扭樂-藝術家系列-水花",
    "tangle扭扭樂-藝術家系列-水花",
    "藝術家-水花",
    "tangle扭扭樂-藝術家-水花(拆封不退)",
]
for raw in variants:
    try:
        s._add_alias(raw, dst_id, "manual", 1.0)
    except Exception as exc:
        print("  別名略過:", raw, exc)
c.commit()

print("\n驗證別名解析：")
for raw in ["tangle扭扭樂-藝術家-水花", "Tangle扭扭樂-藝術家系列-水花", "藝術家-水花",
            "tangle扭扭樂-藝術家-夜海", "藝術家-夜海"]:
    sid, status = s.resolve_sku(raw, None, auto_create=False)
    row = c.execute("SELECT code,name FROM sku WHERE id=?", (sid,)).fetchone() if sid else None
    print(f"  {raw:34} → {status:8} {row['code'] + ' ' + row['name'] if row else 'None'}")
print("\nSKU 總數:", c.execute("SELECT COUNT(*) c FROM sku").fetchone()["c"])
s.close()
