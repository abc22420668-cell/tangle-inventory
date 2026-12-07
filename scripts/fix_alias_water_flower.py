"""修正正式資料庫的錯誤對照：藝術家-水花 被誤指向 藝術家-夜海。"""
import os, sys, shutil, openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tangle_app.store import Store
from tangle_app.paths import default_db_path

DB = default_db_path()
RAW = "tangle扭扭樂-藝術家-水花"

# 先備份
base = os.path.dirname(DB)
bs = os.path.join(base, "backups")
os.makedirs(bs, exist_ok=True)
from tangle_app.db import now_str
bak = os.path.join(bs, now_str().replace(":", "").replace("-", "").replace(" ", "_") + "_before_alias_fix.db")
shutil.copy(DB, bak)
print("備份:", bak)

s = Store(DB)
print("修正前：", dict(s.conn.execute(
    "SELECT a.raw_name, s.code, s.name FROM alias a JOIN sku s ON s.id=a.sku_id"
    " WHERE a.raw_name=?", (RAW,)).fetchone() or {}))

# 1) 移除誤判的忽略清單項目
s.conn.execute("DELETE FROM ignore_sku WHERE raw_name='藝術家-水花'")
s.conn.commit()

# 2) 建立真正的 SKU（帶已出貨表裡的圖片連結）
img = None
p = os.path.join(os.path.expanduser("~"), "Downloads", "Order-SKU-shipped20261207144450031.xlsx")
ws = openpyxl.load_workbook(p, data_only=True).active
for r in ws.iter_rows(min_row=2, values_only=True):
    if r[1] and str(r[1]).strip() == RAW:
        img = r[2]
        break
sku_id = s.create_sku("藝術家-水花", brand="Tangle", image_url=img,
                      note="由已出貨表自動補建（原本被誤對照到 藝術家-夜海）")
# 3) 把錯誤的別名改指向新 SKU
s.conn.execute("UPDATE alias SET sku_id=? WHERE raw_name=?", (sku_id, RAW))
s.conn.commit()
row = s.conn.execute(
    "SELECT a.raw_name, s.code, s.name, s.image_url FROM alias a JOIN sku s ON s.id=a.sku_id"
    " WHERE a.raw_name=?", (RAW,)).fetchone()
print("修正後：", dict(row))
print("✅ 已完成：新 SKU id =", sku_id)
s.close()
