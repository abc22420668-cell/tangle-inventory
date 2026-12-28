"""商業邏輯層：匯入、對照、庫存計算、採購、盤點。

庫存計算規則（固定不變）：
    現有庫存 = Σ INIT + Σ ALLOC(負) + Σ PURCHASE_IN + Σ ADJUST + Σ STOCKTAKE.delta
其中 STOCKTAKE（盤點）以「盤點實數」為準，delta 記錄「盤點數 − 當時帳面數」供查詢。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict

from . import normalize as nz
from datetime import datetime

from .db import connect, now_str, parse_dt
from .excelio import parse_int, read_sheet, sha256_file
from .seed import SEED_ALIASES, SEED_NEW_TANGLE, SEED_NON_TANGLE

_SKU_PREFIX_RE = re.compile(
    r"^(?:tangle|Tangle|TANGLE|扭扭樂|扭扭乐|Swirlz|swirlz|原裝正版|原裝|原装|正版|新款)"
    r"\s*[-－—_:：\s]*")

KIND_TEXT = {
    "inventory": "初始庫存",
    "allocated": "已安排訂單",
    "preorder": "預購訂單",
    "purchase": "採購單",
    "stocktake": "盤點",
    "shipment": "每日出貨",
}
ORDER_KIND_TEXT = {"ALLOCATED": "已安排", "PENDING": "未安排", "PREORDER": "預購"}
STATUS_TEXT = {"ORDERED": "已下單未到貨", "RECEIVED": "已到貨"}

def _to_dt(text):
    """把 Excel／字串日期轉成 datetime；無法解析回傳 None（不猜、不補當下時間）。"""
    if text is None:
        return None
    if isinstance(text, datetime):
        return text
    raw = str(text).strip()
    if not raw:
        return None
    raw = raw.replace("T", " ").replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%Y%m%d %H%M%S", "%Y%m%d %H%M", "%Y%m%d", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


AUTO_MATCH_SCORE = 0.995   # 幾乎完全相同才自動認定，其餘留待人工確認
SUGGEST_SCORE = 0.85       # 待確認建議門檻


class Store:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.conn = connect(db_path)
        self._migrate()
        self._seed_aliases()

    # ------------------------------------------------------------ 內部工具
    def close(self):
        self.conn.close()

    def reopen(self):
        """雲端同步換檔後重新連線（不重新播種、不動既有資料）。"""
        try:
            self.conn.close()
        except Exception:
            pass
        self.conn = connect(self.db_path)

    def _migrate(self):
        """舊版資料庫升級：新增品牌欄位、出貨表、採購已到貨數量。不會刪除任何既有資料。"""
        pcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(purchase)").fetchall()}
        if pcols and "received_qty" not in pcols:
            self.conn.execute("ALTER TABLE purchase ADD COLUMN received_qty INTEGER NOT NULL DEFAULT 0")
            # 舊資料：已標記 RECEIVED 的視為全數到貨
            self.conn.execute("UPDATE purchase SET received_qty=qty WHERE status='RECEIVED'")
            self.conn.commit()
        pcols2 = {r["name"] for r in self.conn.execute("PRAGMA table_info(purchase)").fetchall()}
        if pcols2:
            if "platform" not in pcols2:
                self.conn.execute("ALTER TABLE purchase ADD COLUMN platform TEXT")
            if "po_no" not in pcols2:
                self.conn.execute("ALTER TABLE purchase ADD COLUMN po_no TEXT")
            # 舊資料沒有採購訂單號 → 先沿用集運單號，避免畫面空白
            self.conn.execute("UPDATE purchase SET po_no=consolidation_no"
                              " WHERE (po_no IS NULL OR TRIM(po_no)='')"
                              "   AND consolidation_no IS NOT NULL AND TRIM(consolidation_no)<>''")
            self.conn.commit()
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_purchase_po ON purchase(po_no)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_purchase_cons ON purchase(consolidation_no)")
            self.conn.commit()
            # 舊表 consolidation_no 是 NOT NULL 且有 UNIQUE(consolidation_no, sku_id)
            # → 重建表格，讓「還沒有集運單號」的在途採購可以存在
            info = {r["name"]: r for r in self.conn.execute("PRAGMA table_info(purchase)").fetchall()}
            if info.get("consolidation_no") is not None and info["consolidation_no"]["notnull"]:
                self.conn.executescript("""
                    CREATE TABLE purchase_new (
                        id               INTEGER PRIMARY KEY AUTOINCREMENT,
                        consolidation_no TEXT,
                        platform         TEXT,
                        po_no            TEXT,
                        sku_id           INTEGER NOT NULL REFERENCES sku(id),
                        qty              INTEGER NOT NULL,
                        received_qty     INTEGER NOT NULL DEFAULT 0,
                        status           TEXT NOT NULL DEFAULT 'ORDERED',
                        unit_note        TEXT,
                        created_at       TEXT NOT NULL,
                        received_at      TEXT,
                        batch_id         INTEGER REFERENCES batch(id)
                    );
                    INSERT INTO purchase_new (id,consolidation_no,platform,po_no,sku_id,qty,
                        received_qty,status,unit_note,created_at,received_at,batch_id)
                      SELECT id,consolidation_no,platform,po_no,sku_id,qty,
                        received_qty,status,unit_note,created_at,received_at,batch_id
                      FROM purchase;
                    DROP TABLE purchase;
                    ALTER TABLE purchase_new RENAME TO purchase;
                    CREATE INDEX IF NOT EXISTS idx_purchase_po ON purchase(po_no);
                    CREATE INDEX IF NOT EXISTS idx_purchase_cons ON purchase(consolidation_no);
                """)
                self.conn.commit()
        ocols = {r["name"] for r in self.conn.execute("PRAGMA table_info(orders)").fetchall()}
        if ocols and "placed_at" not in ocols:
            self.conn.execute("ALTER TABLE orders ADD COLUMN placed_at TEXT")
        if ocols and "due_at" not in ocols:
            self.conn.execute("ALTER TABLE orders ADD COLUMN due_at TEXT")
        if ocols and "dates_estimated" not in ocols:
            self.conn.execute(
                "ALTER TABLE orders ADD COLUMN dates_estimated INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()
        # 一次性：v1.3.0 之前已匯入的出貨都已反映在現有庫存 → 把「已出貨」計數歸零起點設在最後一筆
        if self.get_meta("shipped_reset_id") is None:
            last = self.conn.execute(
                "SELECT COALESCE(MAX(id),0) m FROM shipment").fetchone()["m"]
            self.set_meta("shipped_reset_id", str(last))
            self.set_meta("shipped_reset_at", now_str())
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(sku)").fetchall()}
        if "brand" not in cols:
            self.conn.execute("ALTER TABLE sku ADD COLUMN brand TEXT NOT NULL DEFAULT 'Tangle'")
            # 舊資料：非 Tangle 商品品牌留空，其餘給 Tangle
            self.conn.execute("UPDATE sku SET brand='' WHERE is_tangle=0")
            self.conn.execute("UPDATE sku SET brand='Tangle' WHERE is_tangle=1 AND (brand IS NULL OR brand='')")
            self.conn.commit()

    def _next_code(self) -> str:
        row = self.conn.execute("SELECT id FROM sku ORDER BY id DESC LIMIT 1").fetchone()
        return f"T{(row['id'] + 1) if row else 1:04d}"

    def merge_sku(self, src_id: int, dst_id: int) -> dict:
        """把來源 SKU 併入目標 SKU（同一商品不同名字時使用）。

        - 訂單／出貨／庫存流水／採購單全部搬到目標 SKU
        - 來源 SKU 的所有名稱與別名，改指向目標 SKU（永久對照，之後匯入自動歸位）
        - 來源 SKU 本身刪除，並留下 merge_log 供查詢
        """
        if int(src_id) == int(dst_id):
            raise ValueError("來源與目標是同一個 SKU。")
        src = self.conn.execute("SELECT * FROM sku WHERE id=?", (src_id,)).fetchone()
        dst = self.conn.execute("SELECT * FROM sku WHERE id=?", (dst_id,)).fetchone()
        if src is None or dst is None:
            raise ValueError("找不到指定的 SKU（可能已被合併）。")

        moved = {}
        # 1) 訂單：同一「訂單號＋原始字串」若兩邊都有 → 併數量，避免唯一鍵衝突
        clash = self.conn.execute(
            "SELECT s.id sid, d.id did FROM orders s JOIN orders d"
            "  ON d.order_no=s.order_no AND d.raw_sku=s.raw_sku AND d.sku_id=?"
            " WHERE s.sku_id=?", (dst_id, src_id)).fetchall()
        for row in clash:
            qty = self.conn.execute("SELECT qty FROM orders WHERE id=?", (row["sid"],)).fetchone()["qty"]
            self.conn.execute("UPDATE orders SET qty=qty+? WHERE id=?", (qty, row["did"]))
            self.conn.execute("DELETE FROM orders WHERE id=?", (row["sid"],))
        moved["orders"] = self.conn.execute(
            "UPDATE orders SET sku_id=? WHERE sku_id=?", (dst_id, src_id)).rowcount

        # 2) 出貨：同樣先解唯一鍵衝突（保留目標那筆，來源重複筆只記錄不重複計）
        clash = self.conn.execute(
            "SELECT s.id sid FROM shipment s JOIN shipment d"
            "  ON d.order_no=s.order_no AND d.raw_sku=s.raw_sku AND d.sku_id=?"
            " WHERE s.sku_id=?", (dst_id, src_id)).fetchall()
        dropped_ship = 0
        for row in clash:
            self.conn.execute("DELETE FROM shipment WHERE id=?", (row["sid"],))
            dropped_ship += 1
        moved["shipment"] = self.conn.execute(
            "UPDATE shipment SET sku_id=? WHERE sku_id=?", (dst_id, src_id)).rowcount
        moved["shipment_dropped"] = dropped_ship

        # 2b) 條形碼：搬到目標（同一條碼已在目標就丟掉來源那筆，避免重複）
        moved["barcode"] = 0
        for b in self.conn.execute("SELECT code FROM sku_barcode WHERE sku_id=?",
                                   (src_id,)).fetchall():
            dup = self.conn.execute("SELECT 1 FROM sku_barcode WHERE code=? AND sku_id=?",
                                    (b["code"], dst_id)).fetchone()
            if dup:
                self.conn.execute("DELETE FROM sku_barcode WHERE code=?", (b["code"],))
            else:
                self.conn.execute("UPDATE sku_barcode SET sku_id=? WHERE code=?", (dst_id, b["code"]))
                moved["barcode"] += 1

        # 3) 流水與採購：直接搬
        moved["ledger"] = self.conn.execute(
            "UPDATE ledger SET sku_id=? WHERE sku_id=?", (dst_id, src_id)).rowcount
        moved["mobile_line"] = self.conn.execute(
            "UPDATE mobile_line SET sku_id=? WHERE sku_id=?", (dst_id, src_id)).rowcount
        moved["purchase"] = self.conn.execute(
            "UPDATE purchase SET sku_id=? WHERE sku_id=?", (dst_id, src_id)).rowcount

        # 4) 對照：來源 SKU 的名稱、代碼、以及它原有的別名，全部指向目標（永久對照）
        raw_names = {src["name"], src["code"], src["name"].replace("-", " ")}
        for r in self.conn.execute("SELECT raw_name FROM alias WHERE sku_id=?", (src_id,)).fetchall():
            raw_names.add(r["raw_name"])
        self.conn.execute("DELETE FROM alias WHERE sku_id=?", (src_id,))
        added = 0
        for raw in sorted(n for n in raw_names if n):
            try:
                self._add_alias(raw, dst_id, "merge", 1.0)
                added += 1
            except Exception:
                pass
        moved["aliases"] = added

        # 5) 合併紀錄 + 刪除來源
        import json
        ts = now_str()
        self.conn.execute(
            "INSERT INTO merge_log(src_code,src_name,src_id,dst_code,dst_name,dst_id,moved,merged_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (src["code"], src["name"], src_id, dst["code"], dst["name"], dst_id,
             json.dumps(moved, ensure_ascii=False), ts))
        # 目標 SKU 若沒有圖片，接手來源的圖片
        if not (dst["image_url"] or "").strip() and (src["image_url"] or "").strip():
            self.conn.execute("UPDATE sku SET image_url=? WHERE id=?", (src["image_url"], dst_id))
        self.conn.execute("DELETE FROM sku WHERE id=?", (src_id,))
        self.conn.commit()
        return {"src": dict(src), "dst": dict(dst), "moved": moved, "merged_at": ts}

    def create_sku(self, name: str, is_tangle: bool | None = None,
                   image_url: str | None = None, note: str | None = None,
                   brand: str | None = None, series: str | None = None) -> int:
        name = str(name).strip()
        series = self._clean_series(series)
        name = self._full_sku_name(name, series)
        norm_name = nz.norm(name)
        row = self.conn.execute("SELECT id FROM sku WHERE norm_name = ?", (norm_name,)).fetchone()
        if row:
            return row["id"]
        if brand is None:
            if is_tangle is None:
                is_tangle = nz.guess_is_tangle(name)
            brand = "Tangle" if is_tangle else ""
        is_tangle = bool(str(brand).strip())
        ts = now_str()
        cur = self.conn.execute(
            "INSERT INTO sku(code,name,norm_name,series,brand,is_tangle,image_url,note,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (self._next_code(), name, norm_name,
             (str(series).strip() if series else nz.series_of(name)), brand,
             1 if is_tangle else 0, image_url, note, ts, ts),
        )
        self.conn.commit()
        return cur.lastrowid

    @staticmethod
    def _clean_series(series) -> str:
        """系列字樣統一：去空白、去尾巴的「系列／款」（紋理系列 → 紋理）。"""
        t = str(series or "").strip()
        if not t:
            return ""
        t = re.sub(r"\s+", " ", t).strip()
        for suf in ("系列", "款"):
            if len(t) > len(suf) and t.endswith(suf):
                t = t[: -len(suf)].strip()
        return t

    @classmethod
    def _full_sku_name(cls, name: str, series: str) -> str:
        """SKU 名稱一律用「系列-品項」（第一種寫法）：只給品項名時自動補上系列。

        「雲彩」＋「粉雪」→「雲彩-粉雪」；已經有前綴（雲彩-粉雪）則不變；
        名稱帶 tangle扭扭樂- 之類的平台前綴時先去掉再接。
        """
        name = str(name or "").strip()
        if not series or not name:
            return name
        bare = _SKU_PREFIX_RE.sub("", name).strip()
        # 名稱開頭就是這個系列（例如「紋理系列-橙紫」「雲彩-粉雪」）→ 換成統一寫法
        m = re.match(r"^" + re.escape(series) + r"(?:系列|款)?\s*[-－—_:：\s]+(.+)$", bare)
        if m:
            return f"{series}-{m.group(1).strip()}"
        if nz.norm(name).startswith(nz.norm(series) + "-"):
            return name
        if nz.norm(bare) == nz.norm(series):
            return series
        return f"{series}-{bare}"

    def _add_alias(self, raw: str, sku_id: int, source: str, confidence: float | None = None):
        try:
            self.conn.execute(
                "INSERT OR IGNORE INTO alias(raw_name,norm_raw,sku_id,source,confidence,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (raw, nz.norm(raw), sku_id, source, confidence, now_str()),
            )
        except Exception:
            pass

    def _seed_aliases(self):
        if self.conn.execute("SELECT 1 FROM app_meta WHERE key='seed_v1'").fetchone():
            return
        for raw, master in SEED_ALIASES.items():
            sku_id = self.create_sku(master, brand="Tangle")
            self._add_alias(raw, sku_id, "seed", 1.0)
        for raw, display in SEED_NEW_TANGLE.items():
            sku_id = self.create_sku(display, brand="Tangle", note="訂單出現、庫存表未列的新 SKU")
            self._add_alias(raw, sku_id, "seed", 1.0)
        # 非 Tangle／扭扭樂 商品不再建立 SKU，直接列入忽略清單（匯入時跳過）
        for raw in SEED_NON_TANGLE:
            self.add_ignore(raw, "非 Tangle／扭扭樂商品（預設忽略）")
        self.conn.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('seed_v1',?)",
                          (now_str(),))
        self.conn.commit()

    # ------------------------------------------------------------ 忽略清單
    def add_ignore(self, raw: str, reason: str = ""):
        raw = str(raw).strip()
        if not raw:
            return
        self.conn.execute(
            "INSERT OR IGNORE INTO ignore_sku(raw_name,norm,reason,created_at) VALUES(?,?,?,?)",
            (raw, nz.norm(raw), reason, now_str()))
        self.conn.commit()

    def remove_ignore(self, raw: str):
        self.conn.execute("DELETE FROM ignore_sku WHERE raw_name=?", (str(raw).strip(),))
        self.conn.commit()

    def is_ignored(self, raw: str) -> bool:
        return bool(self.conn.execute(
            "SELECT 1 FROM ignore_sku WHERE raw_name=? OR norm=?",
            (str(raw).strip(), nz.norm(raw))).fetchone())

    def ignore_list(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM ignore_sku ORDER BY raw_name").fetchall()]

    # ------------------------------------------------------------ 移除 SKU
    def non_tangle_skus(self):
        rows = self.conn.execute(
            "SELECT id,code,name FROM sku WHERE brand IS NULL OR TRIM(brand)='' ORDER BY code").fetchall()
        return [dict(r) for r in rows]

    def discard_sku_if_unused(self, sku_id: int) -> bool:
        """把「剛建立、還沒有任何訂單／採購／流水／出貨」的 SKU 收回（用於取消操作）。"""
        row = self.conn.execute("SELECT id FROM sku WHERE id=?", (sku_id,)).fetchone()
        if row is None:
            return False
        used = self.conn.execute(
            "SELECT (SELECT COUNT(*) FROM orders WHERE sku_id=?)"
            "     + (SELECT COUNT(*) FROM purchase WHERE sku_id=?)"
            "     + (SELECT COUNT(*) FROM ledger WHERE sku_id=?)"
            "     + (SELECT COUNT(*) FROM shipment WHERE sku_id=?)",
            (sku_id, sku_id, sku_id, sku_id)).fetchone()[0]
        if used:
            return False
        self.conn.execute("DELETE FROM alias WHERE sku_id=?", (sku_id,))
        self.conn.execute("DELETE FROM sku WHERE id=?", (sku_id,))
        self.conn.commit()
        return True

    def purge_sku(self, sku_id: int, add_ignore: bool = True) -> dict:
        """徹底移除一個 SKU 及其訂單／流水／採購／出貨紀錄，並把它的外部字串列入忽略清單。"""
        s = self.conn.execute("SELECT * FROM sku WHERE id=?", (sku_id,)).fetchone()
        if s is None:
            return {}
        raws = [r["raw_name"] for r in self.conn.execute(
            "SELECT raw_name FROM alias WHERE sku_id=?", (sku_id,)).fetchall()]
        counts = {
            "orders": self.conn.execute(
                "SELECT COUNT(*) c FROM orders WHERE sku_id=?", (sku_id,)).fetchone()["c"],
            "ledger": self.conn.execute(
                "SELECT COUNT(*) c FROM ledger WHERE sku_id=?", (sku_id,)).fetchone()["c"],
            "purchase": self.conn.execute(
                "SELECT COUNT(*) c FROM purchase WHERE sku_id=?", (sku_id,)).fetchone()["c"],
            "shipment": self.conn.execute(
                "SELECT COUNT(*) c FROM shipment WHERE sku_id=?", (sku_id,)).fetchone()["c"],
        }
        if add_ignore:
            for raw in set(raws + [s["name"]]):
                self.add_ignore(raw, f"已移除的 SKU（原 {s['code']}）")
        c = self.conn
        c.execute("DELETE FROM shipment WHERE sku_id=?", (sku_id,))
        c.execute("DELETE FROM purchase WHERE sku_id=?", (sku_id,))
        c.execute("DELETE FROM ledger WHERE sku_id=?", (sku_id,))
        c.execute("DELETE FROM orders WHERE sku_id=?", (sku_id,))
        c.execute("DELETE FROM alias WHERE sku_id=?", (sku_id,))
        c.execute("DELETE FROM sku WHERE id=?", (sku_id,))
        c.commit()
        return {"sku_id": sku_id, "name": s["name"], "code": s["code"], **counts}

    def purge_non_tangle(self) -> dict:
        removed = []
        for row in self.non_tangle_skus():
            removed.append(self.purge_sku(row["id"]))
        return {
            "count": len(removed),
            "names": [r["name"] for r in removed],
            "orders": sum(r["orders"] for r in removed),
            "ledger": sum(r["ledger"] for r in removed),
        }

    # ------------------------------------------------------------ 對照
    def resolve_sku(self, raw: str, image_url: str | None = None, auto_create: bool = True,
                    is_tangle_default: bool | None = None):
        """回傳 (sku_id, 狀態)。狀態：alias / exact / auto_new"""
        raw = str(raw).strip()
        row = self.conn.execute("SELECT sku_id FROM alias WHERE raw_name=?", (raw,)).fetchone()
        if row:
            if image_url:
                self._ensure_image(row["sku_id"], image_url)
            return row["sku_id"], "alias"
        n = nz.norm(raw)
        row = self.conn.execute("SELECT sku_id FROM alias WHERE norm_raw=?", (n,)).fetchone()
        if row:
            self._add_alias(raw, row["sku_id"], "auto", 1.0)
            if image_url:
                self._ensure_image(row["sku_id"], image_url)
            return row["sku_id"], "alias"
        row = self.conn.execute("SELECT id FROM sku WHERE norm_name=?", (n,)).fetchone()
        if row:
            self._add_alias(raw, row["id"], "auto", 1.0)
            if image_url:
                self._ensure_image(row["id"], image_url)
            return row["id"], "exact"
        if not auto_create:
            return None, "unmatched"
        best = self.suggest(raw, limit=1)
        if best and best[0][0] >= AUTO_MATCH_SCORE:
            self._add_alias(raw, best[0][2], "auto", best[0][0])
            if image_url:
                self._ensure_image(best[0][2], image_url)
            return best[0][2], "exact"
        if is_tangle_default is None:
            is_tangle_default = nz.guess_is_tangle(raw)
        sku_id = self.create_sku(raw, is_tangle=is_tangle_default, image_url=image_url)
        self._add_alias(raw, sku_id, "auto", best[0][0] if best else None)
        return sku_id, "auto_new"

    def _ensure_image(self, sku_id: int, image_url: str):
        self.conn.execute(
            "UPDATE sku SET image_url=?, updated_at=? WHERE id=? AND (image_url IS NULL OR image_url='')",
            (image_url, now_str(), sku_id),
        )
        self.conn.commit()

    def suggest(self, raw: str, limit: int = 3):
        """回傳 [(分數, 名稱, sku_id), ...]，僅為建議。"""
        out = []
        for row in self.conn.execute("SELECT id,name FROM sku").fetchall():
            sc = nz.score(raw, row["name"])
            out.append((sc, row["name"], row["id"]))
        out.sort(key=lambda x: -x[0])
        return out[:limit]

    def pending_aliases(self):
        """匯入時自動建立、但疑似其實是既有 SKU 的對照，供人工確認／合併。"""
        rows = self.conn.execute(
            "SELECT a.id,a.raw_name,a.sku_id,a.confidence,s.name FROM alias a"
            " JOIN sku s ON s.id=a.sku_id WHERE a.source='auto' ORDER BY a.id"
        ).fetchall()
        out = []
        for r in rows:
            cands = [c for c in self.suggest(r["raw_name"], limit=6) if c[2] != r["sku_id"]]
            if cands and cands[0][0] >= SUGGEST_SCORE:
                out.append({
                    "alias_id": r["id"], "raw_name": r["raw_name"], "sku_id": r["sku_id"],
                    "sku_name": r["name"], "cand_score": cands[0][0],
                    "cand_name": cands[0][1], "cand_id": cands[0][2],
                })
        return out

    def set_alias(self, raw: str, sku_id: int, source: str = "manual"):
        raw = str(raw).strip()
        exists = self.conn.execute("SELECT id FROM alias WHERE raw_name=?", (raw,)).fetchone()
        if exists:
            self.conn.execute("UPDATE alias SET sku_id=?,source=? WHERE id=?",
                              (sku_id, source, exists["id"]))
        else:
            self._add_alias(raw, sku_id, source, 1.0)
        self.conn.commit()

    def set_sku_image(self, sku_id: int, image_url: str | None) -> dict:
        """設定 SKU 的圖片連結（匯入配圖表用）。"""
        url = str(image_url or "").strip()
        row = self.conn.execute("SELECT code, name, image_url FROM sku WHERE id=?",
                                (sku_id,)).fetchone()
        if row is None:
            raise ValueError("找不到 SKU。")
        old = row["image_url"] or ""
        if old != url:
            self.conn.execute("UPDATE sku SET image_url=?, updated_at=? WHERE id=?",
                              (url, now_str(), sku_id))
            self.conn.commit()
        return {"sku_id": sku_id, "code": row["code"], "name": row["name"],
                "old": old, "image_url": url, "changed": old != url}

    def update_sku(self, sku_id: int, **fields):
        allowed = {"name", "is_tangle", "image_url", "note", "series", "brand"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if "name" in fields or "series" in fields:
            # 名稱一律「系列-品項」、系列字樣統一（改了名稱就不會再出現「粉雪」這種重複 SKU）
            cur = self.conn.execute("SELECT name, series FROM sku WHERE id=?", (sku_id,)).fetchone()
            if cur is not None:
                ser = self._clean_series(fields["series"]) if "series" in fields else (cur["series"] or "")
                nm = self._full_sku_name(fields.get("name", cur["name"]), ser)
                fields["name"], fields["series"] = nm, ser
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "name":
                sets.append("norm_name=?")
                vals.append(nz.norm(v))
                if "series" not in fields:      # 有明確指定系列時，不要被名稱推導覆蓋
                    sets.append("series=?")
                    vals.append(nz.series_of(v))
            if k == "brand":
                brand = str(v or "").strip()
                sets.append("brand=?")
                vals.append(brand)
                sets.append("is_tangle=?")
                vals.append(1 if brand else 0)
                continue
            sets.append(f"{k}=?")
            vals.append(1 if (k == "is_tangle" and v) else (0 if k == "is_tangle" else v))
        if not sets:
            return
        sets.append("updated_at=?")
        vals.append(now_str())
        vals.append(sku_id)
        self.conn.execute(f"UPDATE sku SET {','.join(sets)} WHERE id=?", vals)
        self.conn.commit()

    # ------------------------------------------------------------ 批次
    def _new_batch(self, kind: str, path: str, rows_total: int, note: str = "", fhash=None):
        cur = self.conn.execute(
            "INSERT INTO batch(kind,filename,file_hash,imported_at,rows_total,note)"
            " VALUES(?,?,?,?,?,?)",
            (kind, os.path.basename(path), fhash or sha256_file(path), now_str(), rows_total, note),
        )
        self.conn.commit()
        return cur.lastrowid

    def _finish_batch(self, batch_id: int, new: int, dup: int, skipped: int):
        self.conn.execute("UPDATE batch SET rows_new=?,rows_dup=?,rows_skipped=? WHERE id=?",
                          (new, dup, skipped, batch_id))
        self.conn.commit()

    def batches(self):
        rows = self.conn.execute("SELECT * FROM batch ORDER BY id DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["kind_text"] = KIND_TEXT.get(r["kind"], r["kind"])
            out.append(d)
        return out

    def delete_batch(self, batch_id: int):
        c = self.conn
        c.execute("DELETE FROM orders WHERE batch_id=?", (batch_id,))
        c.execute("DELETE FROM ledger WHERE batch_id=?", (batch_id,))
        c.execute("DELETE FROM purchase WHERE batch_id=?", (batch_id,))
        c.execute("DELETE FROM shipment WHERE batch_id=?", (batch_id,))
        c.execute("DELETE FROM batch WHERE id=?", (batch_id,))
        c.commit()

    # ------------------------------------------------------------ 匯入：初始庫存
    def import_inventory(self, path: str, reset: bool = False) -> dict:
        sheet = read_sheet(path)
        cols = sheet["columns"]
        name_field = "sku" if "sku" in cols else ("name" if "name" in cols else None)
        if not name_field:
            raise ValueError("初始庫存檔需有「品名SKU」或「SKU」欄位。")
        qty_field = "counted" if "counted" in cols else "qty"
        if qty_field not in cols:
            raise ValueError("初始庫存檔需有數量欄位（初始現貨數量／數量）。")

        batch_id = self._new_batch("inventory", path, len(sheet["rows"]),
                                   note="重設" if reset else "累加", fhash=sheet["file_hash"])
        if reset:
            self.conn.execute("DELETE FROM ledger WHERE kind='INIT'")
            self.conn.commit()

        merged: dict[int, int] = defaultdict(int)
        names: dict[int, str] = {}
        new_skus = []
        bad = 0
        ignored = 0
        for rec in sheet["rows"]:
            raw = rec.get(name_field)
            name = str(raw).strip() if raw is not None else ""
            qty = parse_int(rec.get(qty_field))
            if not name or qty is None:
                bad += 1
                continue
            if self.is_ignored(name):
                ignored += 1
                continue
            # 初始庫存表本身就只列 Tangle 現貨，故一律標為 Tangle（個別商品可事後在 UI 取消勾選）
            sku_id, status = self.resolve_sku(name, rec.get("image") if "image" in rec else None,
                                              is_tangle_default=True)
            if status == "auto_new":
                new_skus.append(name)
            merged[sku_id] += qty
            names[sku_id] = name
        ts = now_str()
        for sku_id, qty in merged.items():
            self.conn.execute(
                "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                " VALUES(?,?,'INIT',?,0,?,?,?,?)",
                (ts, sku_id, qty, "初始庫存", batch_id, names.get(sku_id), ts),
            )
        self.conn.commit()
        self._finish_batch(batch_id, len(merged), 0, bad + ignored)
        return {"batch_id": batch_id, "skus": len(merged), "qty_total": sum(merged.values()),
                "skipped": bad, "ignored": ignored, "new_skus": new_skus, "sheet": sheet}

    # ------------------------------------------------------------ 匯入：訂單
    def import_orders(self, path: str, kind: str) -> dict:
        """kind: ALLOCATED（已安排）／PENDING（未安排）／PREORDER（預購）。

        同一「訂單號＋SKU」只保留一筆；若原本是未安排／預購，之後在已安排訂單裡出現，
        會「升級」成已安排（不會重複計入鎖定量）。
        """
        kind = kind.upper()
        assert kind in ("ALLOCATED", "PENDING", "PREORDER")
        sheet = read_sheet(path)
        cols = sheet["columns"]
        sku_field = "sku" if "sku" in cols else "name"
        if "order_no" not in cols or sku_field not in cols:
            raise ValueError("訂單檔需有「訂單號」與「商品SKU」欄位。")

        batch_kind = {"ALLOCATED": "allocated", "PENDING": "pending", "PREORDER": "preorder"}[kind]
        batch_id = self._new_batch(batch_kind, path, len(sheet["rows"]),
                                   note=ORDER_KIND_TEXT[kind])
        new = dup = bad = 0
        upgraded = 0
        ignored = 0
        dates_filled = 0
        new_skus, auto_matched, dup_samples = [], [], []
        for rec in sheet["rows"]:
            order_no = str(rec.get("order_no") or "").strip()
            raw_sku = str(rec.get(sku_field) or "").strip()
            qty = parse_int(rec.get("qty"), default=1)
            if not order_no or not raw_sku or not qty:
                bad += 1
                continue
            if self.is_ignored(raw_sku):
                ignored += 1
                continue
            placed_at = str(rec.get("placed_at") or "").strip() or None
            due_at = str(rec.get("due_at") or "").strip() or None
            exists = self.conn.execute(
                "SELECT id,kind FROM orders WHERE order_no=? AND raw_sku=?", (order_no, raw_sku)
            ).fetchone()
            if exists:
                if kind == "ALLOCATED" and exists["kind"] != "ALLOCATED":
                    # 未安排／預購 → 已安排：升級，不重複計數
                    self.conn.execute(
                        "UPDATE orders SET kind='ALLOCATED', placed_at=COALESCE(?,placed_at),"
                        " due_at=COALESCE(?,due_at) WHERE id=?",
                        (placed_at, due_at, exists["id"]))
                    self.conn.execute(
                        "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                        " SELECT ?,sku_id,'ALLOC',-qty,0,?,order_no,?,? FROM orders WHERE id=?",
                        (now_str(), order_no, batch_id, raw_sku, now_str(), exists["id"]))
                    upgraded += 1
                else:
                    dup += 1
                    # 舊資料沒收到時間 → 用這次匯入的檔案補齊（不覆蓋已有的）
                    cur = self.conn.execute(
                        "SELECT placed_at,due_at FROM orders WHERE id=?", (exists["id"],)).fetchone()
                    if (placed_at and not cur["placed_at"]) or (due_at and not cur["due_at"]):
                        self.conn.execute(
                            "UPDATE orders SET placed_at=COALESCE(placed_at,?),"
                            " due_at=COALESCE(due_at,?) WHERE id=?",
                            (placed_at, due_at, exists["id"]))
                        dates_filled += 1
                    if len(dup_samples) < 20:
                        dup_samples.append(f"{order_no} / {raw_sku}")
                continue
            image = rec.get("image") if "image" in rec else None
            sku_id, status = self.resolve_sku(raw_sku, image)
            if status == "auto_new":
                new_skus.append(raw_sku)
            elif status == "exact":
                auto_matched.append(raw_sku)
            self.conn.execute(
                "INSERT INTO orders(order_no,kind,raw_sku,sku_id,qty,image_url,batch_id,"
                "imported_at,placed_at,due_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (order_no, kind, raw_sku, sku_id, qty, image, batch_id, now_str(),
                 placed_at, due_at),
            )
            if kind == "ALLOCATED":
                self.conn.execute(
                    "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                    " VALUES(?,?,'ALLOC',?,0,?,?,?,?)",
                    (now_str(), sku_id, -qty, order_no, batch_id, raw_sku, now_str()),
                )
            new += 1
        self.conn.commit()
        self._finish_batch(batch_id, new, dup, bad + ignored)
        return {"batch_id": batch_id, "kind": kind, "new": new, "dup": dup, "skipped": bad,
                "ignored": ignored, "upgraded": upgraded, "dates_filled": dates_filled,
                "new_skus": new_skus, "auto_matched": auto_matched, "dup_samples": dup_samples,
                "sheet": sheet}

    def import_unallocated(self, path: str, threshold_days: float = 3.0) -> dict:
        """未安排訂單（含預購）：出貨期限 − 成立時間 > 門檻天數 → 預購，否則未安排。

        兩個時間欄位都缺 → 一律當「未安排」，並在結果裡標記「無日期」。
        """
        sheet = read_sheet(path)
        cols = sheet["columns"]
        sku_field = "sku" if "sku" in cols else "name"
        if "order_no" not in cols or sku_field not in cols:
            raise ValueError("未安排訂單檔需有「訂單號」與「商品SKU」欄位。")
        if "placed_at" not in cols or "due_at" not in cols:
            raise ValueError(
                "未安排訂單檔需有「訂單成立時間」與「訂單過期時間」欄位（用來判斷是否預購）。")

        batch_id = self._new_batch("unallocated", path, len(sheet["rows"]),
                                   note=f"未安排訂單（預購門檻 {threshold_days:g} 天）")
        new = dup = bad = ignored = upgraded = 0
        n_pre = n_pending = no_date = dates_filled = 0
        new_skus, auto_matched, dup_samples = [], [], []
        for rec in sheet["rows"]:
            order_no = str(rec.get("order_no") or "").strip()
            raw_sku = str(rec.get(sku_field) or "").strip()
            qty = parse_int(rec.get("qty"), default=1)
            if not order_no or not raw_sku or not qty:
                bad += 1
                continue
            if self.is_ignored(raw_sku):
                ignored += 1
                continue
            placed_at = str(rec.get("placed_at") or "").strip() or None
            due_at = str(rec.get("due_at") or "").strip() or None
            kind = "PENDING"
            span_days = None
            p, d = _to_dt(placed_at), _to_dt(due_at)
            if p and d:
                span_days = (d - p).total_seconds() / 86400.0
                if span_days > threshold_days:
                    kind = "PREORDER"
            else:
                no_date += 1
            exists = self.conn.execute(
                "SELECT id,kind FROM orders WHERE order_no=? AND raw_sku=?", (order_no, raw_sku)
            ).fetchone()
            if exists:
                if exists["kind"] != kind and exists["kind"] != "ALLOCATED":
                    self.conn.execute(
                        "UPDATE orders SET kind=?, placed_at=COALESCE(?,placed_at),"
                        " due_at=COALESCE(?,due_at) WHERE id=?", (kind, placed_at, due_at, exists["id"]))
                    upgraded += 1
                else:
                    dup += 1
                    cur = self.conn.execute(
                        "SELECT placed_at,due_at FROM orders WHERE id=?", (exists["id"],)).fetchone()
                    if (placed_at and not cur["placed_at"]) or (due_at and not cur["due_at"]):
                        self.conn.execute(
                            "UPDATE orders SET placed_at=COALESCE(placed_at,?),"
                            " due_at=COALESCE(due_at,?) WHERE id=?",
                            (placed_at, due_at, exists["id"]))
                        dates_filled += 1
                    if len(dup_samples) < 20:
                        dup_samples.append(f"{order_no} / {raw_sku}")
                continue
            image = rec.get("image") if "image" in rec else None
            sku_id, status = self.resolve_sku(raw_sku, image)
            if status == "auto_new":
                new_skus.append(raw_sku)
            elif status == "exact":
                auto_matched.append(raw_sku)
            self.conn.execute(
                "INSERT INTO orders(order_no,kind,raw_sku,sku_id,qty,image_url,batch_id,"
                "imported_at,placed_at,due_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (order_no, kind, raw_sku, sku_id, qty, image, batch_id, now_str(),
                 placed_at, due_at),
            )
            new += 1
            if kind == "PREORDER":
                n_pre += 1
            else:
                n_pending += 1
        self.conn.commit()
        self._finish_batch(batch_id, new, dup, bad + ignored)
        return {"batch_id": batch_id, "new": new, "dup": dup, "skipped": bad, "ignored": ignored,
                "upgraded": upgraded, "dates_filled": dates_filled,
                "pending": n_pending, "preorder": n_pre,
                "no_date": no_date, "threshold_days": threshold_days,
                "new_skus": new_skus, "auto_matched": auto_matched, "dup_samples": dup_samples,
                "sheet": sheet}

    # ------------------------------------------------------------ 每日出貨表
    def import_shipments(self, path: str) -> dict:
        """已出貨表（訂單號, SKU, 數量／交運時間）→ 一律實扣現有庫存，並解除該筆鎖定。

        Shopee 的「已出貨」與「未出貨（inprocess）」是兩份不同的快照，
        已出貨的訂單通常已經不在未出貨清單裡，所以：

        1. 一律實扣現有庫存（同「訂單號＋SKU」只扣一次，重複匯入列為重複、不重扣）。
        2. 若該訂單仍在鎖定清單（已安排／未安排／預購）→ 同步解除該筆鎖定（剩餘鎖定歸 0）。
        3. 訂單不在系統中、或 SKU 與原訂單不同 → **照扣**，但在結果清單標記原因。
        4. 扣完之後「已出貨」計數歸零（現有庫存已反映）。
        """
        sheet = read_sheet(path)
        cols = sheet["columns"]
        sku_field = "sku" if "sku" in cols else "name"
        if "order_no" not in cols or sku_field not in cols:
            raise ValueError("已出貨表需有「訂單號」與「SKU」欄位。")
        batch_id = self._new_batch("shipment", path, len(sheet["rows"]), note="已出貨")
        ok = dup = 0
        qty_ok = 0
        matched = 0
        errors: list[dict] = []
        duplicates: list[dict] = []
        overs: list[dict] = []
        unmatched: list[dict] = []
        new_skus: list[str] = []

        for rec in sheet["rows"]:
            order_no = str(rec.get("order_no") or "").strip()
            raw_sku = str(rec.get(sku_field) or "").strip()
            qty = parse_int(rec.get("qty"))
            item = {"order_no": order_no, "raw_sku": raw_sku, "qty": qty}
            if not order_no or not raw_sku or not qty or qty <= 0:
                errors.append({**item, "reason": "欄位空白或數量不是正整數"})
                continue
            if self.is_ignored(raw_sku):
                errors.append({**item, "reason": "非 Tangle／扭扭樂商品，已在忽略清單中"})
                continue
            sku_id, sku_status = self.resolve_sku(raw_sku, rec.get("image"), auto_create=True)
            if sku_id is None:
                errors.append({**item, "reason": "SKU 無法對應到系統 SKU（請先在對照表指定）"})
                continue
            if sku_status == "auto_new":
                new_skus.append(raw_sku)

            already = self.conn.execute(
                "SELECT COALESCE(SUM(qty),0) q FROM shipment WHERE order_no=? AND sku_id=?",
                (order_no, sku_id)).fetchone()["q"]
            if already:
                dup += 1
                duplicates.append({**item, "reason": f"已扣過 {already} 件，不重複扣"})
                continue

            line = self.conn.execute(
                "SELECT * FROM orders WHERE order_no=? AND sku_id=?", (order_no, sku_id)).fetchone()
            locked_qty = int(line["qty"] or 0) if line else 0
            note_parts = []
            if line is None:
                any_line = self.conn.execute(
                    "SELECT GROUP_CONCAT(o.raw_sku, '、') n FROM orders o WHERE o.order_no=?",
                    (order_no,)).fetchone()["n"]
                if any_line:
                    note_parts.append(f"SKU 與原訂單不同（原：{any_line}）")
                else:
                    note_parts.append("訂單不在系統中（未匯入過未出貨清單）")
            over = max(0, qty - locked_qty) if line else 0
            status_txt = "MATCHED" if line else "NO_ORDER"
            if line and over:
                status_txt = "OVER"
                note_parts.append(f"超出鎖定量 {over} 件")
            ts = now_str()
            self.conn.execute(
                "INSERT INTO shipment(order_no,raw_sku,sku_id,qty,locked_qty,over_qty,status,"
                "batch_id,imported_at,note) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (order_no, raw_sku, sku_id, qty, locked_qty, over, status_txt, batch_id, ts,
                 "；".join(note_parts) or None))
            self.conn.execute(
                "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                " VALUES(?,?,'SHIP',?,0,?,?,?,?)",
                (ts, sku_id, -qty, order_no, batch_id, f"{raw_sku} 已出貨", ts))
            ok += 1
            qty_ok += qty
            if line:
                matched += 1
            else:
                unmatched.append({**item, "reason": "；".join(note_parts)})
            if over:
                overs.append({**item, "locked": locked_qty, "over": over})

        self.conn.commit()
        self._finish_batch(batch_id, ok, dup, len(errors))
        # 已出貨已反映到現有庫存 → 依規則把「已出貨」計數歸零
        if ok:
            last_id = self.conn.execute(
                "SELECT COALESCE(MAX(id),0) m FROM shipment").fetchone()["m"]
            self.set_meta("shipped_reset_id", str(last_id))
            self.set_meta("shipped_reset_at", now_str())
        return {"batch_id": batch_id, "ok": ok, "qty": qty_ok, "dup": dup,
                "matched": matched, "duplicates": duplicates, "errors": errors,
                "overs": overs, "unmatched": unmatched, "sheet": sheet,
                "new_skus": new_skus,
                "reset_at": self.get_meta("shipped_reset_at", "")}

    def shipment_rows(self, limit: int = 2000):
        rows = self.conn.execute(
            "SELECT sh.*, s.code, s.name FROM shipment sh JOIN sku s ON s.id=sh.sku_id"
            " ORDER BY sh.id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 採購單
    def add_purchase(self, consolidation_no: str, items: list[tuple[int, int]],
                     status: str = "ORDERED", note: str = "") -> dict:
        consolidation_no = str(consolidation_no).strip()
        if not consolidation_no:
            raise ValueError("集運單號不可空白。")
        for sku_id, qty in items:
            if qty <= 0:
                continue
            row = self.conn.execute(
                "SELECT id FROM purchase WHERE consolidation_no=? AND sku_id=?",
                (consolidation_no, sku_id)).fetchone()
            if row:
                self.conn.execute("UPDATE purchase SET qty=qty+? WHERE id=?", (qty, row["id"]))
            else:
                self.conn.execute(
                    "INSERT INTO purchase(consolidation_no,sku_id,qty,status,unit_note,created_at)"
                    " VALUES(?,?,?,?,?,?)",
                    (consolidation_no, sku_id, qty, status, note, now_str()))
        self.conn.commit()
        return {"consolidation_no": consolidation_no, "items": len(items)}

    # ---- 手動採購單（v1.5.0）------------------------------------------------
    def add_purchase_line(self, platform: str, po_no: str, sku_id: int, qty: int,
                          note: str = "") -> dict:
        """新增一筆採購明細（還沒有集運單號＝在途）。同一採購單＋SKU 會累加。"""
        po_no = str(po_no or "").strip()
        platform = str(platform or "").strip()
        if not po_no:
            raise ValueError("採購訂單號不可空白。")
        qty = int(qty)
        if qty <= 0:
            raise ValueError("採購數量要大於 0。")
        row = self.conn.execute(
            "SELECT id FROM purchase WHERE po_no=? AND sku_id=? AND status='ORDERED'"
            " AND (consolidation_no IS NULL OR TRIM(consolidation_no)='')",
            (po_no, sku_id)).fetchone()
        if row:
            self.conn.execute("UPDATE purchase SET qty=qty+?, platform=COALESCE(NULLIF(?,''),platform)"
                              " WHERE id=?", (qty, platform, row["id"]))
            pid = row["id"]
        else:
            cur = self.conn.execute(
                "INSERT INTO purchase(consolidation_no,platform,po_no,sku_id,qty,status,unit_note,"
                "created_at,received_qty) VALUES(NULL,?,?,?,?,'ORDERED',?,?,0)",
                (platform, po_no, sku_id, qty, note, now_str()))
            pid = cur.lastrowid
        self.conn.commit()
        return {"id": pid, "po_no": po_no, "sku_id": sku_id, "qty": qty}

    def purchase_pending(self):
        """在途、還沒分配集運單號的採購明細（給「在途」彈窗用）。"""
        rows = self.conn.execute(
            "SELECT p.*, s.code, s.name FROM purchase p JOIN sku s ON s.id=p.sku_id"
            " WHERE p.status='ORDERED'"
            "   AND (p.consolidation_no IS NULL OR TRIM(p.consolidation_no)='')"
            " ORDER BY p.po_no, s.code").fetchall()
        return [dict(r) for r in rows]

    def purchase_open_lines(self, consolidation_no: str | None = None):
        """所有在途（未到貨）的採購明細；可依集運單號過濾。"""
        sql = ("SELECT p.*, s.code, s.name FROM purchase p JOIN sku s ON s.id=p.sku_id"
               " WHERE p.status='ORDERED'")
        args: list = []
        if consolidation_no:
            sql += " AND p.consolidation_no=?"
            args.append(consolidation_no)
        sql += " ORDER BY COALESCE(p.consolidation_no,'~'), p.po_no, s.code"
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def purchase_pending_orders(self):
        """未分配集運單的採購訂單（依採購訂單號彙總，給彈窗勾選）。"""
        rows = self.conn.execute(
            "SELECT p.po_no, COALESCE(NULLIF(GROUP_CONCAT(DISTINCT p.platform),''),'—') platform,"
            " COUNT(*) lines, SUM(p.qty) qty, MIN(p.created_at) created_at"
            " FROM purchase p WHERE p.status='ORDERED'"
            "   AND (p.consolidation_no IS NULL OR TRIM(p.consolidation_no)='')"
            " GROUP BY p.po_no ORDER BY p.po_no").fetchall()
        return [dict(r) for r in rows]

    def assign_consolidation(self, consolidation_no: str, po_nos: list[str]) -> dict:
        """把選取的採購訂單掛到同一個集運單號底下（之後才能按「到貨」）。"""
        cons = str(consolidation_no or "").strip()
        if not cons:
            raise ValueError("集運單號不可空白。")
        po_nos = [str(p).strip() for p in po_nos if str(p).strip()]
        if not po_nos:
            raise ValueError("請至少選一張採購訂單。")
        total = 0
        for po in po_nos:
            cur = self.conn.execute(
                "UPDATE purchase SET consolidation_no=? WHERE po_no=? AND status='ORDERED'"
                " AND (consolidation_no IS NULL OR TRIM(consolidation_no)='')", (cons, po))
            total += cur.rowcount
        self.conn.commit()
        return {"consolidation_no": cons, "po_count": len(po_nos), "lines": total}

    def receive_consolidation(self, consolidation_no: str) -> dict:
        """到貨：+現有庫存 → 歸檔這張集運單 → 清空它在途資料。"""
        cons = str(consolidation_no or "").strip()
        if not cons:
            raise ValueError("集運單號不可空白。")
        rows = self.conn.execute(
            "SELECT p.*, s.code, s.name FROM purchase p JOIN sku s ON s.id=p.sku_id"
            " WHERE p.consolidation_no=? AND p.status='ORDERED'", (cons,)).fetchall()
        if not rows:
            raise ValueError("這張集運單沒有在途的採購明細（可能已經到貨）。")
        ts = now_str()
        qty_total = 0
        for r in rows:
            pending = int(r["qty"] or 0) - int(r["received_qty"] or 0)
            if pending <= 0:
                continue
            self.conn.execute(
                "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                " VALUES(?,?,'PURCHASE_IN',?,0,?,?,?,?)",
                (ts, r["sku_id"], pending, cons, r["batch_id"],
                 f"到貨 {cons}｜{r['po_no'] or ''}", ts))
            self.conn.execute(
                "INSERT INTO purchase_archive(platform,po_no,consolidation_no,sku_code,sku_name,"
                "qty,received_at,archived_at) VALUES(?,?,?,?,?,?,?,?)",
                (r["platform"] or "", r["po_no"] or "", cons, r["code"], r["name"],
                 pending, ts, ts))
            qty_total += pending
        self.conn.execute("DELETE FROM purchase WHERE consolidation_no=? AND status='ORDERED'", (cons,))
        self.conn.commit()
        return {"consolidation_no": cons, "lines": len(rows), "qty": qty_total, "at": ts}

    def purchase_archive_rows(self, limit: int = 500):
        rows = self.conn.execute(
            "SELECT * FROM purchase_archive ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def import_purchase(self, path: str, status: str = "ORDERED") -> dict:
        sheet = read_sheet(path)
        cols = sheet["columns"]
        if "consolidation" not in cols:
            raise ValueError("採購檔需有「集運單號」欄位。")
        sku_field = "sku" if "sku" in cols else "name"
        batch_id = self._new_batch("purchase", path, len(sheet["rows"]))
        new = dup = bad = 0
        ignored = 0
        for rec in sheet["rows"]:
            cons = str(rec.get("consolidation") or "").strip()
            raw_sku = str(rec.get(sku_field) or "").strip()
            qty = parse_int(rec.get("qty"))
            if not cons or not raw_sku or not qty:
                bad += 1
                continue
            if self.is_ignored(raw_sku):
                ignored += 1
                continue
            sku_id, _ = self.resolve_sku(raw_sku, rec.get("image") if "image" in rec else None)
            row = self.conn.execute(
                "SELECT id FROM purchase WHERE consolidation_no=? AND sku_id=?",
                (cons, sku_id)).fetchone()
            if row:
                dup += 1
                self.conn.execute("UPDATE purchase SET qty=qty+? WHERE id=?", (qty, row["id"]))
            else:
                self.conn.execute(
                    "INSERT INTO purchase(consolidation_no,sku_id,qty,status,created_at,batch_id)"
                    " VALUES(?,?,?,?,?,?)", (cons, sku_id, qty, status, now_str(), batch_id))
                new += 1
        self.conn.commit()
        self._finish_batch(batch_id, new, dup, bad + ignored)
        return {"batch_id": batch_id, "new": new, "dup": dup, "skipped": bad,
                "ignored": ignored, "sheet": sheet}

    def apply_arrival(self, consolidation_no: str, sku_id: int, qty: int) -> dict:
        """記錄一筆到貨：現有庫存 +qty、在途 −qty（支援分批；超出採購量照收但標記）。"""
        row = self.conn.execute(
            "SELECT * FROM purchase WHERE consolidation_no=? AND sku_id=?",
            (consolidation_no, sku_id)).fetchone()
        if row is None:
            return {"applied": 0, "over": 0, "reason": "找不到對應的採購明細"}
        remaining = int(row["qty"] or 0) - int(row["received_qty"] or 0)
        if remaining <= 0:
            return {"applied": 0, "over": max(0, qty), "reason": "這筆採購已全部到貨"}
        over = max(0, qty - remaining)
        new_received = int(row["received_qty"] or 0) + qty
        status = "RECEIVED" if new_received >= int(row["qty"] or 0) else "ORDERED"
        ts = now_str()
        self.conn.execute(
            "UPDATE purchase SET received_qty=?, status=?, received_at=? WHERE id=?",
            (new_received, status, ts if status == "RECEIVED" else row["received_at"], row["id"]))
        note = f"到貨 {consolidation_no}" + (f"（超出採購量 {over} 件）" if over else "")
        self.conn.execute(
            "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
            " VALUES(?,?,'PURCHASE_IN',?,0,?,?,?,?)",
            (ts, sku_id, qty, consolidation_no, row["batch_id"], note, ts))
        self.conn.commit()
        return {"applied": qty, "over": over, "reason": None, "status": status}

    def receive_purchase(self, consolidation_no: str, sku_id: int | None = None) -> dict:
        """把整張（或單一 SKU）尚未到貨的採購明細全部標記到貨。"""
        sql = "SELECT * FROM purchase WHERE consolidation_no=? AND status='ORDERED'"
        args: list = [consolidation_no]
        if sku_id is not None:
            sql += " AND sku_id=?"
            args.append(sku_id)
        rows = self.conn.execute(sql, args).fetchall()
        total = 0
        lines = 0
        for r in rows:
            remaining = int(r["qty"] or 0) - int(r["received_qty"] or 0)
            if remaining <= 0:
                continue
            rep = self.apply_arrival(consolidation_no, r["sku_id"], remaining)
            total += rep["applied"]
            lines += 1
        return {"consolidation_no": consolidation_no, "qty": total, "lines": lines}

    def import_arrivals(self, path: str, allow_unordered: bool = False) -> dict:
        """匯入到貨表（集運單號, SKU, 數量）→ 現有庫存 +、在途 −。

        規則（不重複計、不編造）：
        1. 集運單號 + SKU 必須對得上採購單；對不上列為錯誤、不計入（除非勾選「允許無採購單到貨」）。
        2. 同一筆採購可以分批到貨，累計已到貨數量不會超過採購量（超出部分照收但標記）。
        3. 對到貨已經收滿的明細再匯入 → 列為重複／不計入。
        """
        sheet = read_sheet(path)
        cols = sheet["columns"]
        sku_field = "sku" if "sku" in cols else "name"
        if "consolidation" not in cols or sku_field not in cols:
            raise ValueError("到貨表需有「集運單號」與「SKU」欄位。")
        batch_id = self._new_batch("purchase_in", path, len(sheet["rows"]), note="到貨")
        ok = dup = 0
        qty_ok = 0
        errors: list[dict] = []
        overs: list[dict] = []
        for rec in sheet["rows"]:
            cons = str(rec.get("consolidation") or "").strip()
            raw_sku = str(rec.get(sku_field) or "").strip()
            qty = parse_int(rec.get("qty"))
            item = {"consolidation_no": cons, "raw_sku": raw_sku, "qty": qty}
            if not cons or not raw_sku or not qty or qty <= 0:
                errors.append({**item, "reason": "欄位空白或數量不是正整數"})
                continue
            sku_id, _st = self.resolve_sku(raw_sku, auto_create=False)
            if sku_id is None:
                errors.append({**item, "reason": "SKU 無法對應到系統 SKU"})
                continue
            row = self.conn.execute(
                "SELECT * FROM purchase WHERE consolidation_no=? AND sku_id=?",
                (cons, sku_id)).fetchone()
            if row is None:
                if not allow_unordered:
                    errors.append({**item, "reason": "集運單號＋SKU 不在採購單中"})
                    continue
                ts = now_str()
                self.conn.execute(
                    "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                    " VALUES(?,?,'PURCHASE_IN',?,0,?,?,?,?)",
                    (ts, sku_id, qty, cons, batch_id, f"無採購單到貨 {cons}", ts))
                self.conn.commit()
                ok += 1
                qty_ok += qty
                continue
            rep = self.apply_arrival(cons, sku_id, qty)
            if rep["reason"]:
                dup += 1
                continue
            ok += 1
            qty_ok += qty
            if rep["over"]:
                overs.append({**item, "over": rep["over"]})
        self.conn.commit()
        self._finish_batch(batch_id, ok, dup, len(errors))
        return {"batch_id": batch_id, "ok": ok, "qty": qty_ok, "dup": dup,
                "errors": errors, "overs": overs, "sheet": sheet}

    def purchase_rows(self, consolidation_no: str | None = None):
        sql = ("SELECT p.*, s.code, s.name FROM purchase p JOIN sku s ON s.id=p.sku_id")
        args: list = []
        if consolidation_no:
            sql += " WHERE p.consolidation_no=?"
            args.append(consolidation_no)
        sql += " ORDER BY p.consolidation_no, s.code"
        out = []
        for r in self.conn.execute(sql, args).fetchall():
            d = dict(r)
            d["status_text"] = STATUS_TEXT.get(r["status"], r["status"])
            out.append(d)
        return out

    def consolidation_groups(self):
        rows = self.conn.execute(
            "SELECT consolidation_no, COUNT(*) lines, SUM(qty) qty,"
            " COUNT(DISTINCT po_no) po_count, COUNT(DISTINCT sku_id) sku_count,"
            " SUM(CASE WHEN status='RECEIVED' THEN 1 ELSE 0 END) received_lines,"
            " MIN(created_at) created_at FROM purchase"
            " WHERE consolidation_no IS NOT NULL AND TRIM(consolidation_no)<>''"
            " GROUP BY consolidation_no ORDER BY consolidation_no DESC").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ 盤點
    def apply_stocktake(self, ts: str, items: list[tuple[int, int]], label: str,
                        batch_id: int | None = None) -> dict:
        ts = parse_dt(ts)
        diffs = []
        for sku_id, counted in items:
            book = self.balance_of(sku_id)
            diff = counted - book
            self.conn.execute(
                "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                " VALUES(?,?,'STOCKTAKE',?,?,?,?,?,?)",
                (ts, sku_id, counted, diff, label, batch_id, f"盤點 {label}", now_str()))
            diffs.append({"sku_id": sku_id, "book": book, "counted": counted, "diff": diff})
        self.conn.commit()
        return {"label": label, "ts": ts, "lines": len(items),
                "changed": sum(1 for d in diffs if d["diff"] != 0), "diffs": diffs}

    def import_stocktake(self, path: str, label: str | None = None) -> dict:
        sheet = read_sheet(path)
        cols = sheet["columns"]
        sku_field = "sku" if "sku" in cols else "name"
        counted_field = "counted" if "counted" in cols else ("qty" if "qty" in cols else None)
        if counted_field is None:
            raise ValueError("盤點檔需有「盤點數量」欄位。")
        label = label or os.path.splitext(os.path.basename(path))[0]
        batch_id = self._new_batch("stocktake", path, len(sheet["rows"]), note=label,
                                   fhash=sheet["file_hash"])
        items = []
        skipped = []
        for rec in sheet["rows"]:
            raw_sku = str(rec.get(sku_field) or "").strip()
            counted = parse_int(rec.get(counted_field))
            if not raw_sku or counted is None:
                skipped.append(raw_sku or "(空白)")
                continue
            sku_id, status = self.resolve_sku(raw_sku, rec.get("image") if "image" in rec else None)
            ts = parse_dt(rec.get("ts")) if "ts" in cols else now_str()
            items.append((ts, sku_id, counted, raw_sku))
        # 依時間先後套用，確保「盤點當下帳面」正確
        items.sort(key=lambda x: x[0])
        diffs = []
        for ts, sku_id, counted, raw_sku in items:
            book = self.balance_of(sku_id)
            diff = counted - book
            self.conn.execute(
                "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                " VALUES(?,?,'STOCKTAKE',?,?,?,?,?,?)",
                (ts, sku_id, counted, diff, label, batch_id, f"{raw_sku} 盤點", now_str()))
            diffs.append({"sku_id": sku_id, "book": book, "counted": counted, "diff": diff})
        self.conn.commit()
        self._finish_batch(batch_id, len(diffs), 0, len(skipped))
        return {"batch_id": batch_id, "label": label, "lines": len(diffs),
                "changed": sum(1 for d in diffs if d["diff"] != 0), "skipped": skipped,
                "diffs": diffs, "sheet": sheet}

    def stocktake_history(self, limit: int = 500):
        rows = self.conn.execute(
            "SELECT l.ts,l.ref label,l.qty counted,l.delta diff,s.code,s.name,s.id sku_id"
            " FROM ledger l JOIN sku s ON s.id=l.sku_id WHERE l.kind='STOCKTAKE'"
            " ORDER BY l.ts DESC, l.id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["book"] = r["counted"] - r["diff"]
            out.append(d)
        return out

    # ------------------------------------------------------------ 盤點後現有庫存（匯出用）
    STOCKTAKE_EXPORT_FIELDS: list[tuple[str, str]] = [
        ("last_stocktake_date", "盤點日期"),
        ("last_counted", "最近盤點數量"),
        ("last_book", "最近盤點帳面"),
        ("last_diff", "最近盤點差異"),
        ("last_stocktake_at", "最近盤點時間"),
        ("last_operator", "盤點操作人"),
        ("stocktake_count", "盤點次數"),
        ("code", "SKU代碼"),
        ("name", "SKU名稱"),
        ("series", "系列"),
        ("brand", "品牌"),
        ("barcodes", "條形碼"),
        ("stock", "現有庫存"),
        ("stocktake_adj", "盤點調整"),
        ("init_qty", "初始庫存"),
        ("purchase_in", "採購到貨"),
        ("mobile_in", "手機入庫"),
        ("shipped_pending", "已出貨"),
        ("locked", "訂單已鎖"),
        ("available", "整倉可用"),
        ("preorder_demand", "預購需求"),
        ("in_transit", "在途採購"),
        ("need_order", "建議採購"),
        ("image_url", "圖片連結"),
        ("note", "備註"),
    ]
    STOCKTAKE_EXPORT_DEFAULT = [
        "last_stocktake_date", "code", "name", "series", "brand", "barcodes",
        "stock", "last_counted", "last_book", "last_diff", "stocktake_adj",
        "available", "note",
    ]

    STOCKTAKE_DAY_FIELDS: list[tuple[str, str]] = [
        ("code", "SKU代碼"),
        ("name", "SKU"),
        ("series", "系列"),
        ("barcodes", "條形碼"),
        ("stock", "數量"),
        ("counted_date", "盤點日期"),
        ("remark", "備註"),
        ("last_stocktake_date", "最近盤點日期"),
        ("last_counted", "最近盤點數量"),
        ("last_diff", "最近盤點差異"),
        ("stocktake_count", "盤點次數"),
        ("available", "整倉可用"),
        ("locked", "訂單已鎖"),
    ]
    STOCKTAKE_DAY_DEFAULT = ["code", "name", "series", "stock", "counted_date", "remark"]

    def stocktake_day_rows(self, day: str = "") -> list[dict]:
        """某一天的盤點清單：那天（預設今天）盤點過的排前面，沒盤點的排後面並在備註標「未盤點」。

        「數量」＝現有庫存（今天盤點過的＝今天的盤點數，除非之後又出貨）。
        「盤點日期」只有那天盤點過的才有值；沒盤點的請看「最近盤點日期」。
        """
        day = (str(day or "").strip() or now_str())[:10]
        rows = self.stocktake_inventory_rows(only_stocktaken=False)
        for r in rows:
            counted = (r["last_stocktake_date"] == day)
            r["counted_today"] = counted
            r["counted_date"] = day if counted else ""
            r["remark"] = "" if counted else "未盤點"
        rows.sort(key=lambda r: (0 if r["counted_today"] else 1,
                                 (r["series"] or "") == "", r["series"] or "", r["code"]))
        return rows

    def stocktake_inventory_rows(self, only_stocktaken: bool = False) -> list[dict]:
        """盤點後的現有庫存：一個 SKU 一列（最近一次盤點的日期／數量／差異 ＋ 目前庫存現況）。"""
        last: dict[int, dict] = {}
        for r in self.conn.execute(
                "SELECT sku_id, ts, qty, delta, ref, note FROM ledger"
                " WHERE kind='STOCKTAKE' ORDER BY ts, id"):
            last[r["sku_id"]] = dict(r)
        counts = {r["sku_id"]: r["n"] for r in self.conn.execute(
            "SELECT sku_id, COUNT(*) n FROM ledger WHERE kind='STOCKTAKE' GROUP BY sku_id")}
        ops: dict[tuple[int, str], str] = {}
        for r in self.conn.execute(
                "SELECT sku_id, ts, operator FROM mobile_line WHERE kind='STOCKTAKE'"
                " ORDER BY ts, id"):
            if r["operator"]:
                ops[(r["sku_id"], r["ts"])] = r["operator"]
        bars: dict[int, list[str]] = defaultdict(list)
        for r in self.conn.execute("SELECT sku_id, code FROM sku_barcode ORDER BY code"):
            bars[r["sku_id"]].append(r["code"])
        out = []
        for s in self.overview():
            lt = last.get(s["id"])
            if only_stocktaken and not lt:
                continue
            lt = lt or {}
            has = bool(lt)
            out.append({
                "id": s["id"], "code": s["code"], "name": s["name"],
                "series": s["series"] or "", "brand": s["brand"] or "",
                "barcodes": ", ".join(bars.get(s["id"], [])),
                "stock": s["stock"], "init_qty": s["init_qty"], "purchase_in": s["purchase_in"],
                "mobile_in": s.get("mobile_in", 0), "stocktake_adj": s["stocktake_adj"],
                "shipped_pending": s["shipped_pending"], "locked": s["locked_all"],
                "available": s["available"], "preorder_demand": s["preorder_demand"],
                "in_transit": s["in_transit"], "need_order": s["need_order"],
                "image_url": s["image_url"] or "", "note": s["note"] or "",
                "last_stocktake_at": lt.get("ts", "") if has else "",
                "last_stocktake_date": (lt.get("ts", "") or "")[:10] if has else "",
                "last_counted": lt.get("qty") if has else None,
                "last_book": (lt["qty"] - lt["delta"]) if has else None,
                "last_diff": lt.get("delta") if has else None,
                "last_label": lt.get("ref", "") if has else "",
                "last_operator": ops.get((s["id"], lt.get("ts", "")), "") if has else "",
                "stocktake_count": int(counts.get(s["id"], 0)),
            })
        return out

    # ------------------------------------------------------------ 計算
    def balance_of(self, sku_id: int) -> int:
        """現有庫存（實體在倉）：初始 + 到貨 + 盤點差異 ± 調整 − 已出貨。

        ALLOC（訂單已鎖）不列入：貨還在倉庫，只是被訂單鎖住，從「整倉可用」扣除。
        """
        row = self.conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind IN ('STOCKTAKE','ALLOC') THEN 0 ELSE qty END),0)"
            " + COALESCE(SUM(delta),0) AS bal FROM ledger WHERE sku_id=?", (sku_id,)).fetchone()
        return int(row["bal"] or 0)

    def balances(self) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT sku_id, COALESCE(SUM(CASE WHEN kind IN ('STOCKTAKE','ALLOC') THEN 0 ELSE qty END),0)"
            " + COALESCE(SUM(delta),0) AS bal FROM ledger GROUP BY sku_id").fetchall()
        return {r["sku_id"]: int(r["bal"] or 0) for r in rows}

    def _ledger_sums(self) -> dict[int, dict]:
        out: dict[int, dict] = defaultdict(lambda: {"init_qty": 0, "alloc_qty": 0, "purchase_in": 0,
                                                    "mobile_in": 0,
                                                    "stocktake_adj": 0, "adjust": 0, "shipped": 0})
        rows = self.conn.execute(
            "SELECT sku_id, kind, SUM(qty) q, SUM(delta) d FROM ledger GROUP BY sku_id, kind")
        for r in rows.fetchall():
            d = out[r["sku_id"]]
            if r["kind"] == "INIT":
                d["init_qty"] = int(r["q"] or 0)
            elif r["kind"] == "ALLOC":
                d["alloc_qty"] = int(r["q"] or 0)
            elif r["kind"] == "PURCHASE_IN":
                d["purchase_in"] = int(r["q"] or 0)
            elif r["kind"] == "MOBILE_IN":
                d["mobile_in"] = int(r["q"] or 0)
            elif r["kind"] == "STOCKTAKE":
                d["stocktake_adj"] = int(r["d"] or 0)
            elif r["kind"] == "ADJUST":
                d["adjust"] = int(r["q"] or 0)
            elif r["kind"] == "SHIP":
                d["shipped"] = int(r["q"] or 0)
        return out

    def _demand(self) -> dict[int, dict]:
        out = {}
        rows = self.conn.execute(
            "SELECT sku_id, SUM(qty) q, COUNT(DISTINCT order_no) n FROM orders"
            " WHERE kind='PREORDER' GROUP BY sku_id")
        for r in rows.fetchall():
            out[r["sku_id"]] = {"demand": int(r["q"] or 0), "order_count": int(r["n"] or 0)}
        return out

    def _in_transit(self) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT sku_id, SUM(MAX(qty - received_qty, 0)) q FROM purchase"
            " WHERE status='ORDERED' GROUP BY sku_id")
        return {r["sku_id"]: int(r["q"] or 0) for r in rows.fetchall()}

    def _allocated_and_shipped(self):
        # 訂單已鎖 = 已安排（ALLOCATED）＋ 未安排（PENDING）「還沒出貨」的數量。
        # 預購（PREORDER）不算進「訂單已鎖」，另立「預購需求」。
        locked: dict[int, int] = {}
        preorder: dict[int, int] = {}
        self._locked_by_kind: dict[int, dict[str, int]] = {}
        rows = self.conn.execute(
            "SELECT o.sku_id, o.kind,"
            " SUM(CASE WHEN o.qty - COALESCE(sh.q,0) > 0 THEN o.qty - COALESCE(sh.q,0) ELSE 0 END)"
            " AS locked"
            " FROM orders o"
            " LEFT JOIN (SELECT order_no, sku_id, SUM(qty) q FROM shipment"
            "            GROUP BY order_no, sku_id) sh"
            "   ON sh.order_no=o.order_no AND sh.sku_id=o.sku_id"
            " WHERE o.kind IN ('ALLOCATED','PENDING','PREORDER')"
            " GROUP BY o.sku_id, o.kind").fetchall()
        for r in rows:
            sid = r["sku_id"]
            q = int(r["locked"] or 0)
            self._locked_by_kind.setdefault(sid, {})[r["kind"]] = q
            if r["kind"] == "PREORDER":
                preorder[sid] = q
            else:
                locked[sid] = locked.get(sid, 0) + q
        # 已出貨：cum = 歷史累計；pending = 上次歸零之後（＝還沒反映到現有庫存的）
        reset_id = int(self.get_meta("shipped_reset_id", "0") or 0)
        cum, pending = {}, {}
        for r in self.conn.execute(
                "SELECT sku_id, SUM(qty) q, SUM(CASE WHEN id>? THEN qty ELSE 0 END) p"
                " FROM shipment GROUP BY sku_id", (reset_id,)):
            cum[r["sku_id"]] = int(r["q"] or 0)
            pending[r["sku_id"]] = int(r["p"] or 0)
        self._shipped_pending_reset_id = reset_id
        return locked, cum, preorder, pending

    def get_meta(self, key: str, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value):
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        self.conn.commit()

    def locked_breakdown(self, sku_id: int) -> dict:
        """單一 SKU 的鎖定明細：已安排／未安排／預購各幾件、以及對應訂單清單。"""
        if not hasattr(self, "_locked_by_kind"):
            self._allocated_and_shipped()
        parts = self._locked_by_kind.get(sku_id, {})
        rows = self.conn.execute(
            "SELECT o.order_no, o.kind, o.qty, o.raw_sku, o.placed_at, o.due_at,"
            "       o.dates_estimated,"
            " COALESCE(sh.q,0) AS shipped"
            " FROM orders o"
            " LEFT JOIN (SELECT order_no, sku_id, SUM(qty) q FROM shipment"
            "            GROUP BY order_no, sku_id) sh"
            "   ON sh.order_no=o.order_no AND sh.sku_id=o.sku_id"
            " WHERE o.sku_id=? AND o.kind IN ('ALLOCATED','PENDING','PREORDER')"
            " ORDER BY (o.due_at IS NULL OR o.due_at=''), o.due_at,"
            "          (o.placed_at IS NULL OR o.placed_at=''), o.placed_at, o.order_no",
            (sku_id,)).fetchall()
        lines = []
        for r in rows:
            rest = int(r["qty"] or 0) - int(r["shipped"] or 0)
            if rest <= 0:
                continue
            lines.append({"order_no": r["order_no"], "kind": r["kind"], "raw_sku": r["raw_sku"],
                          "qty": int(r["qty"] or 0), "shipped": int(r["shipped"] or 0),
                          "locked": rest, "placed_at": r["placed_at"] or "",
                          "due_at": r["due_at"] or "",
                          "placed_est": bool(r["dates_estimated"]),
                          "dates_estimated": bool(r["dates_estimated"])})
        return {"allocated": int(parts.get("ALLOCATED", 0)),
                "pending": int(parts.get("PENDING", 0)),
                "preorder": int(parts.get("PREORDER", 0)),
                "total": sum(int(v) for v in parts.values()),
                "lines": lines}

    def order_detail(self, order_no: str) -> dict:
        """一張訂單裡所有 SKU 的需求量、現有庫存、在途，並給出燈號。

        綠：現有庫存足夠　黃：現有不足但在途可補　紅：現有不足且沒有在途
        """
        stock = {int(r["id"]): int(r["stock"] or 0) for r in self.overview()}
        transit = self._in_transit()
        lines = []
        for r in self.conn.execute(
                "SELECT o.order_no, o.kind, o.raw_sku, o.sku_id, SUM(o.qty) qty,"
                "       MAX(o.placed_at) placed_at, MAX(o.due_at) due_at,"
                "       s.code, s.name"
                "  FROM orders o LEFT JOIN sku s ON s.id=o.sku_id"
                " WHERE o.order_no=? AND o.kind IN ('ALLOCATED','PENDING','PREORDER')"
                " GROUP BY o.sku_id, o.raw_sku"
                " ORDER BY s.code", (order_no,)).fetchall():
            sid = int(r["sku_id"])
            need = int(r["qty"] or 0)
            have = stock.get(sid, 0)
            way = int(transit.get(sid, 0))
            if have >= need:
                light, label = "green", "庫存足夠"
            elif have + way >= need:
                light, label = "yellow", "庫存不足，在途可補"
            else:
                light, label = "red", "庫存不足且無在途"
            lines.append({"order_no": r["order_no"], "kind": r["kind"], "raw_sku": r["raw_sku"],
                          "code": r["code"] or "", "name": r["name"] or r["raw_sku"],
                          "need": need, "stock": have, "in_transit": way,
                          "shortage": max(0, need - have), "light": light, "light_text": label,
                          "placed_at": r["placed_at"] or "", "due_at": r["due_at"] or ""})
        order = {"order_no": order_no, "lines": lines}
        order["light"] = ("red" if any(x["light"] == "red" for x in lines)
                          else "yellow" if any(x["light"] == "yellow" for x in lines)
                          else "green")
        order["light_text"] = {"green": "全部庫存足夠", "yellow": "部分需等途（在途可補）",
                               "red": "部分庫存不足且無在途"}[order["light"]]
        order["placed_at"] = next((x["placed_at"] for x in lines if x["placed_at"]), "")
        order["due_at"] = next((x["due_at"] for x in lines if x["due_at"]), "")
        return order

    @staticmethod
    def date_from_order_no(order_no: str) -> str | None:
        """蝦皮訂單號前 6 碼是下單日期（YYMMDD）；已知資料 74/74 相符。"""
        import datetime as _dt
        head = (order_no or "")[:6]
        if len(head) != 6 or not head.isdigit():
            return None
        try:
            return _dt.date(2000 + int(head[0:2]), int(head[2:4]), int(head[4:6])).isoformat()
        except ValueError:
            return None

    def backfill_dates_from_order_no(self, only_missing: bool = True) -> dict:
        """訂單號推回「下單日期」（只有日期、沒有時刻），並標記 dates_estimated=1。"""
        sql = ("SELECT id, order_no, placed_at FROM orders"
               + (" WHERE placed_at IS NULL OR placed_at=''" if only_missing else ""))
        filled = 0
        for row in self.conn.execute(sql).fetchall():
            guess = self.date_from_order_no(row["order_no"])
            if not guess:
                continue
            self.conn.execute(
                "UPDATE orders SET placed_at=?, dates_estimated=1 WHERE id=?",
                (guess, row["id"]))
            filled += 1
        self.conn.commit()
        return {"filled": filled}

    KIND_PRIORITY = ("ALLOCATED", "PENDING", "PREORDER")

    def order_summary_rows(self, kind: str | None = None) -> list[dict]:
        """把同一張訂單的所有 SKU 併成一列，並判斷整張訂單的燈號。

        綠＝這張訂單需要的 SKU 現有庫存都夠（可以出貨）
        黃＝有 SKU 不夠，但在途可以補
        紅＝有 SKU 不夠且沒有在途
        排序：過期時間最接近的排最前面（沒有過期時間的排最後）。
        """
        stock = {int(r["id"]): int(r["stock"] or 0) for r in self.overview()}
        transit = self._in_transit()
        per = {}
        for r in self.conn.execute(
                "SELECT o.order_no, o.sku_id, o.kind, SUM(o.qty) qty,"
                "       MAX(o.placed_at) placed_at, MAX(o.due_at) due_at,"
                "       MAX(o.dates_estimated) est, s.code, s.name"
                "  FROM orders o LEFT JOIN sku s ON s.id=o.sku_id"
                " WHERE o.kind IN ('ALLOCATED','PENDING','PREORDER')"
                " GROUP BY o.order_no, o.sku_id"):
            entry = per.setdefault(r["order_no"], {
                "order_no": r["order_no"], "kinds": set(), "items": [],
                "placed_at": "", "due_at": "", "est": False})
            entry["kinds"].add(r["kind"])
            entry["placed_at"] = max(entry["placed_at"], r["placed_at"] or "")
            # 同一張訂單取「最近的」過期時間
            due = r["due_at"] or ""
            if due and (not entry["due_at"] or due < entry["due_at"]):
                entry["due_at"] = due
            entry["est"] = entry["est"] or bool(r["est"])
            entry["items"].append({"sku_id": int(r["sku_id"]), "name": r["name"] or "",
                                   "code": r["code"] or "", "need": int(r["qty"] or 0)})

        out = []
        for order_no, e in per.items():
            order_kind = next((k for k in self.KIND_PRIORITY if k in e["kinds"]), "PENDING")
            if kind and kind not in e["kinds"]:
                continue
            worst = "green"
            short = 0
            for item in e["items"]:
                sid = item["sku_id"]
                have = stock.get(sid, 0)
                way = int(transit.get(sid, 0))
                item["stock"], item["in_transit"] = have, way
                if have < item["need"]:
                    short += item["need"] - have
                    if have + way >= item["need"]:
                        worst = "yellow" if worst == "green" else worst
                    else:
                        worst = "red"
            names = "、".join(i["name"] for i in e["items"][:2])
            if len(e["items"]) > 2:
                names += f"…等 {len(e['items'])} 種"
            out.append({
                "order_no": order_no, "kind": order_kind,
                "kind_text": ORDER_KIND_TEXT.get(order_kind, order_kind),
                "sku_count": len(e["items"]), "total_qty": sum(i["need"] for i in e["items"]),
                "sku_brief": names, "shortage": short,
                "light": worst,
                "light_text": {"green": "可出貨", "yellow": "等途補", "red": "缺貨"}[worst],
                "placed_at": e["placed_at"], "due_at": e["due_at"], "est": e["est"],
            })
        out.sort(key=lambda r: (not r["due_at"], r["due_at"] or "",
                                not r["placed_at"], r["placed_at"] or "", r["order_no"]))
        return out

    def backfill_order_dates(self, mapping: dict) -> dict:
        """把 {訂單號: (成立時間, 過期時間)} 補進缺時間的訂單列（不覆蓋已有值）。"""
        filled = 0
        for order_no, (placed, due) in mapping.items():
            cur = self.conn.execute(
                "SELECT id, placed_at, due_at FROM orders WHERE order_no=?", (order_no,)).fetchall()
            for row in cur:
                if (placed and not row["placed_at"]) or (due and not row["due_at"]):
                    self.conn.execute(
                        "UPDATE orders SET placed_at=COALESCE(placed_at,?),"
                        " due_at=COALESCE(due_at,?) WHERE id=?",
                        (placed or None, due or None, row["id"]))
                    filled += 1
        self.conn.commit()
        return {"filled": filled}

    def overview(self) -> list[dict]:
        sums = self._ledger_sums()
        demand = self._demand()
        transit = self._in_transit()
        (locked_map, shipped, preorder_map,
         shipped_pending) = self._allocated_and_shipped()
        out = []
        for s in self.conn.execute("SELECT * FROM sku ORDER BY code").fetchall():
            sid = s["id"]
            agg = sums.get(sid, {})
            # 現有庫存 = 初始 + 到貨 + 盤點差異 ± 調整 − 已出貨（訂單已鎖不從這裡扣）
            stock_now = (agg.get("init_qty", 0) + agg.get("purchase_in", 0)
                         + agg.get("mobile_in", 0)
                         + agg.get("stocktake_adj", 0) + agg.get("adjust", 0)
                         + agg.get("shipped", 0))
            locked = locked_map.get(sid, 0)
            shipped_q = int(shipped.get(sid, 0))                 # 歷史累計出貨
            shipped_pending_q = int(shipped_pending.get(sid, 0))  # 自上次歸零後（還要扣的）
            preorder_q = int(preorder_map.get(sid, 0))
            # 「訂單已鎖」欄顯示三類總和（已安排＋未安排＋預購）
            locked_all = locked + preorder_q
            # 整倉可用 = 現有庫存 − 訂單已鎖（已安排＋未安排）− 已出貨
            available = stock_now - locked - shipped_pending_q
            available_loose = available
            dem = demand.get(sid, {})
            brand = (s["brand"] if "brand" in s.keys() else "") or ""
            need = (max(0, dem.get("demand", 0) - available - transit.get(sid, 0))
                    if brand else 0)
            parts = getattr(self, "_locked_by_kind", {}).get(sid, {})
            out.append({
                "id": sid, "code": s["code"], "name": s["name"], "series": s["series"] or "",
                "brand": brand, "is_tangle": bool(brand), "image_url": s["image_url"],
                "image_path": s["image_path"], "note": s["note"] or "",
                "init_qty": agg.get("init_qty", 0),
                "alloc_qty": agg.get("alloc_qty", 0),
                "purchase_in": agg.get("purchase_in", 0),
                "mobile_in": agg.get("mobile_in", 0),
                "stocktake_adj": agg.get("stocktake_adj", 0), "adjust": agg.get("adjust", 0),
                "shipped": shipped_q, "shipped_pending": shipped_pending_q,
                "stock": stock_now, "locked": locked, "locked_all": locked_all,
                "available": available,
                "available_loose": available_loose,
                "locked_allocated": int(parts.get("ALLOCATED", 0)),
                "locked_pending": int(parts.get("PENDING", 0)),
                "locked_preorder": int(parts.get("PREORDER", 0)),
                "preorder_demand": preorder_q,
                "order_count": dem.get("order_count", 0), "in_transit": transit.get(sid, 0),
                "need_order": need,
            })
        return out

    def purchase_need(self) -> list[dict]:
        rows = [r for r in self.overview()
                if r["is_tangle"] and (r["preorder_demand"] > 0 or r["in_transit"] > 0 or r["need_order"] > 0)]
        rows.sort(key=lambda r: (-r["need_order"], -r["preorder_demand"]))
        return [{"code": r["code"], "name": r["name"], "brand": r["brand"],
                 "demand": r["preorder_demand"], "stock": r["stock"], "locked": r["locked"],
                 "available": r["available"], "in_transit": r["in_transit"],
                 "suggest": r["need_order"],
                 "order_count": r["order_count"], "sku_id": r["id"]} for r in rows]

    def order_rows(self, kind: str | None = None, limit: int = 5000):
        sql = ("SELECT o.*, s.code, s.name,"
               " COALESCE((SELECT SUM(sh.qty) FROM shipment sh"
               "           WHERE sh.order_no=o.order_no AND sh.sku_id=o.sku_id),0) AS shipped"
               " FROM orders o JOIN sku s ON s.id=o.sku_id")
        args: list = []
        if kind:
            sql += " WHERE o.kind=?"
            args.append(kind)
        sql += " ORDER BY o.imported_at DESC, o.order_no LIMIT ?"
        args.append(limit)
        out = []
        for r in self.conn.execute(sql, args).fetchall():
            d = dict(r)
            d["kind_text"] = ORDER_KIND_TEXT.get(r["kind"], r["kind"])
            d["remaining"] = max(0, int(d["qty"] or 0) - int(d.get("shipped") or 0))
            d["state_text"] = "已解除鎖定" if d["remaining"] <= 0 else "鎖定中"
            out.append(d)
        return out

    def ledger_rows(self, sku_id: int, limit: int = 200):
        rows = self.conn.execute(
            "SELECT * FROM ledger WHERE sku_id=? ORDER BY ts DESC, id DESC LIMIT ?",
            (sku_id, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["kind_text"] = {"INIT": "初始庫存", "ALLOC": "訂單已鎖", "PURCHASE_IN": "採購到貨",
                              "MOBILE_IN": "手機入庫",
                              "STOCKTAKE": "盤點", "ADJUST": "手動調整",
                              "SHIP": "每日出貨"}.get(r["kind"], r["kind"])
            out.append(d)
        return out

    def manual_adjust(self, sku_id: int, qty: int, note: str):
        ts = now_str()
        self.conn.execute(
            "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
            " VALUES(?,?,'ADJUST',?,0,?,NULL,?,?)",
            (ts, sku_id, qty, "手動調整", note, ts))
        self.conn.commit()

    # ------------------------------------------------------------ 條形碼
    def barcodes_of(self, sku_id: int) -> list[str]:
        rows = self.conn.execute(
            "SELECT code FROM sku_barcode WHERE sku_id=? ORDER BY code", (sku_id,)).fetchall()
        return [r["code"] for r in rows]

    def barcode_rows(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT b.code barcode, b.sku_id, b.source, s.code, s.name, s.series"
            " FROM sku_barcode b JOIN sku s ON s.id=b.sku_id ORDER BY s.code, b.code").fetchall()
        return [dict(r) for r in rows]

    def sku_by_barcode(self, barcode: str) -> dict | None:
        bc = nz.normalize_barcode(barcode)
        if not bc:
            return None
        row = self.conn.execute(
            "SELECT s.* FROM sku_barcode b JOIN sku s ON s.id=b.sku_id WHERE b.code=?",
            (bc,)).fetchone()
        return dict(row) if row else None

    def set_barcode(self, barcode: str, sku_id: int, source: str = "manual",
                    note: str | None = None) -> dict:
        """把條形碼綁到 SKU（已屬於別的 SKU 時改綁並回報 moved_from）。"""
        bc = nz.normalize_barcode(barcode)
        if not bc:
            raise ValueError("條形碼不可為空。")
        if len(bc) < 4:
            raise ValueError(f"條形碼太短，可能掃錯了：{barcode}")
        sku = self.conn.execute("SELECT * FROM sku WHERE id=?", (sku_id,)).fetchone()
        if sku is None:
            raise ValueError("找不到 SKU。")
        prev = self.conn.execute(
            "SELECT b.sku_id, s.code FROM sku_barcode b JOIN sku s ON s.id=b.sku_id"
            " WHERE b.code=?", (bc,)).fetchone()
        moved_from = prev["code"] if (prev is not None and prev["sku_id"] != sku_id) else None
        self.conn.execute(
            "INSERT INTO sku_barcode(code, sku_id, note, source, created_at) VALUES(?,?,?,?,?)"
            " ON CONFLICT(code) DO UPDATE SET sku_id=excluded.sku_id,"
            " note=COALESCE(excluded.note, sku_barcode.note), source=excluded.source",
            (bc, sku_id, note, source, now_str()))
        self.conn.commit()
        return {"barcode": bc, "sku_id": sku_id, "code": sku["code"], "name": sku["name"],
                "moved_from": moved_from}

    def remove_barcode(self, barcode: str) -> bool:
        bc = nz.normalize_barcode(barcode)
        cur = self.conn.execute("DELETE FROM sku_barcode WHERE code=?", (bc,))
        self.conn.commit()
        return cur.rowcount > 0

    def import_barcodes(self, path: str) -> dict:
        """匯入「SKU ↔ 條形碼」對照檔（Excel／CSV）。

        欄位：條碼（barcode／條碼／條形碼）＋ SKU（sku／代碼）或品名（name）。
        SKU 欄先當代碼比對（T0008），不是代碼就當名稱／別名比對；找不到就列在 unmatched，不自動建 SKU。
        """
        sheet = read_sheet(path)
        cols = sheet["columns"]
        if "barcode" not in cols:
            raise ValueError("條碼檔需要「條碼」欄位（標題列寫 barcode 或 條碼）。")
        if "sku" not in cols and "name" not in cols:
            raise ValueError("條碼檔需要 SKU 欄位（sku／代碼）或品名欄位（name）。")
        added = moved = 0
        unmatched: list[str] = []
        skipped: list[str] = []
        for rec in sheet["rows"]:
            bc = nz.normalize_barcode(rec.get("barcode"))
            if not bc or len(bc) < 4:
                skipped.append(str(rec.get("barcode") or "(空白)"))
                continue
            sku_id = None
            raw_sku = str(rec.get("sku") or "").strip()
            if raw_sku:
                row = self.conn.execute("SELECT id FROM sku WHERE code=?", (raw_sku.upper(),)).fetchone()
                if row:
                    sku_id = row["id"]
            if sku_id is None:
                raw_name = raw_sku or str(rec.get("name") or "").strip()
                if raw_name:
                    sku_id, _ = self.resolve_sku(raw_name, auto_create=False)
            if sku_id is None:
                unmatched.append(f"{bc} → {raw_sku or rec.get('name') or '?'}")
                continue
            res = self.set_barcode(bc, sku_id, source="import")
            added += 1
            if res.get("moved_from"):
                moved += 1
        return {"rows": len(sheet["rows"]), "added": added, "moved": moved,
                "unmatched": unmatched, "skipped": skipped, "sheet": sheet}

    # ------------------------------------------------------------ 手機掃碼（到貨入庫／庫存盤點）
    def apply_mobile_session(self, payload: dict) -> dict:
        """套用手機 App 上傳的一次作業。

        payload：{id, kind: RECEIVE|STOCKTAKE, operator, device, started_at,
                  lines:[{ts, barcode, code?, qty, bind?}]}
        RECEIVE → ledger MOBILE_IN（+qty）；STOCKTAKE → ledger STOCKTAKE（盤點實數、算差異）。
        以 id 去重：同一份上傳兩次只會套用一次。
        """
        if not isinstance(payload, dict):
            raise ValueError("手機上傳的內容格式錯誤。")
        sid = str(payload.get("id") or "").strip()
        kind = str(payload.get("kind") or "").strip().upper()
        if not sid:
            raise ValueError("手機紀錄缺少 id，無法去重。")
        if kind not in ("RECEIVE", "STOCKTAKE"):
            raise ValueError(f"不支援的手機紀錄類型：{kind or '(空白)'}")
        if self.conn.execute("SELECT 1 FROM mobile_session WHERE id=?", (sid,)).fetchone():
            return {"applied": 0, "duplicate": True, "session": sid, "kind": kind,
                    "lines": [], "bindings": [], "unknown": [], "created": []}
        operator = str(payload.get("operator") or "").strip()[:60] or None
        device = str(payload.get("device") or "").strip()[:120] or None
        started = parse_dt(payload.get("started_at")) if payload.get("started_at") else now_str()
        label_date = started[:10]
        applied, unknown, bindings = [], [], []
        created: list = []
        for raw_line in (payload.get("lines") or []):
            if not isinstance(raw_line, dict):
                continue
            bc = nz.normalize_barcode(raw_line.get("barcode"))
            code = str(raw_line.get("code") or "").strip()
            sku = self.sku_by_barcode(bc) if bc else None
            if sku is None and code:
                row = self.conn.execute("SELECT * FROM sku WHERE code=?", (code,)).fetchone()
                sku = dict(row) if row else None
            # 手機上「掃到新條碼 → 馬上新增 SKU」：new_sku={name, series?, brand?}
            if sku is None and isinstance(raw_line.get("new_sku"), dict):
                ns = raw_line["new_sku"]
                new_name = str(ns.get("name") or "").strip()
                if new_name:
                    hit = self.conn.execute("SELECT * FROM sku WHERE norm_name=?",
                                            (nz.norm(new_name),)).fetchone()
                    if hit:
                        sku = dict(hit)          # 同名 SKU 已存在 → 直接拿來用（不重複建）
                    else:
                        new_id = self.create_sku(
                            new_name,
                            brand=(str(ns.get("brand") or "").strip() or None),
                            series=(str(ns.get("series") or "").strip() or None))
                        sku = dict(self.conn.execute("SELECT * FROM sku WHERE id=?",
                                                     (new_id,)).fetchone())
                        created.append({"code": sku["code"], "name": sku["name"],
                                        "series": sku["series"] or "", "brand": sku["brand"] or "",
                                        "barcode": bc or None})
            if sku is None:
                unknown.append({"barcode": bc, "code": code, "reason": "找不到對應 SKU"})
                continue
            # 手機上第一次掃到未綁定的條碼、並指定了 SKU → 建立條碼對照
            if bc and raw_line.get("bind") and self.sku_by_barcode(bc) is None:
                self.set_barcode(bc, sku["id"], source="mobile")
                bindings.append({"barcode": bc, "code": sku["code"], "name": sku["name"]})
            try:
                qty = int(raw_line.get("qty"))
            except (TypeError, ValueError):
                unknown.append({"barcode": bc, "code": sku["code"], "reason": "數量無效"})
                continue
            ts = parse_dt(raw_line.get("ts")) if raw_line.get("ts") else started
            if kind == "RECEIVE":
                if qty <= 0:
                    continue
                self.conn.execute(
                    "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                    " VALUES(?,?,'MOBILE_IN',?,0,'手機入庫',NULL,?,?)",
                    (ts, sku["id"], qty, f"手機入庫（{operator or '手機'}）", now_str()))
                self.conn.execute(
                    "INSERT INTO mobile_line(session_id,ts,kind,sku_id,barcode,qty,book,diff,"
                    " operator,device,created_at) VALUES(?,?,'RECEIVE',?,?,?,NULL,NULL,?,?,?)",
                    (sid, ts, sku["id"], bc or None, qty, operator, device, now_str()))
                applied.append({"code": sku["code"], "name": sku["name"], "series": sku["series"] or "",
                                "barcode": bc or None, "qty": qty, "ts": ts})
            else:  # STOCKTAKE
                if qty < 0:
                    continue
                book = self.balance_of(sku["id"])
                diff = qty - book
                self.conn.execute(
                    "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                    " VALUES(?,?,'STOCKTAKE',?,?,?,NULL,?,?)",
                    (ts, sku["id"], qty, diff, f"手機盤點 {label_date}",
                     f"手機盤點（{operator or '手機'}）", now_str()))
                self.conn.execute(
                    "INSERT INTO mobile_line(session_id,ts,kind,sku_id,barcode,qty,book,diff,"
                    " operator,device,created_at) VALUES(?,?,'STOCKTAKE',?,?,?,?,?,?,?,?)",
                    (sid, ts, sku["id"], bc or None, qty, book, diff, operator, device, now_str()))
                applied.append({"code": sku["code"], "name": sku["name"], "series": sku["series"] or "",
                                "barcode": bc or None, "qty": qty, "book": book, "diff": diff, "ts": ts})
        total_qty = sum(int(a["qty"]) for a in applied)
        self.conn.execute(
            "INSERT INTO mobile_session(id,kind,operator,device,started_at,lines,total_qty,"
            " payload,applied_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, kind, operator, device, started, len(applied), total_qty,
             json.dumps(payload, ensure_ascii=False), now_str()))
        self.conn.commit()
        return {"applied": len(applied), "duplicate": False, "session": sid, "kind": kind,
                "lines": applied, "bindings": bindings, "unknown": unknown, "created": created}

    def mobile_log(self, day: str | None = None, limit: int = 2000) -> list[dict]:
        sql = ("SELECT m.id, m.session_id, m.ts, m.kind, m.barcode, m.qty, m.book, m.diff,"
               " m.operator, m.device, s.id sku_id, s.code, s.name, s.series"
               " FROM mobile_line m JOIN sku s ON s.id=m.sku_id")
        params: list = []
        if day:
            sql += " WHERE substr(m.ts,1,10)=?"
            params.append(day)
        sql += " ORDER BY m.ts DESC, m.id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def mobile_summary(self, day: str | None = None) -> list[dict]:
        """手機入庫／盤點匯總（依系列排序）。"""
        day = day or now_str()[:10]
        rows = self.conn.execute(
            "SELECT COALESCE(NULLIF(s.series,''),'（未分類）') series,"
            " SUM(CASE WHEN m.kind='RECEIVE' THEN m.qty ELSE 0 END) receive_qty,"
            " COUNT(DISTINCT CASE WHEN m.kind='RECEIVE' THEN m.sku_id END) receive_skus,"
            " COUNT(DISTINCT CASE WHEN m.kind='STOCKTAKE' THEN m.sku_id END) stocktake_skus,"
            " SUM(CASE WHEN m.kind='STOCKTAKE' THEN m.qty ELSE 0 END) stocktake_qty,"
            " SUM(CASE WHEN m.kind='STOCKTAKE' THEN m.diff ELSE 0 END) stocktake_diff"
            " FROM mobile_line m JOIN sku s ON s.id=m.sku_id"
            " WHERE substr(m.ts,1,10)=? GROUP BY 1", (day,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("receive_qty", "receive_skus", "stocktake_skus", "stocktake_qty", "stocktake_diff"):
                d[k] = int(d[k] or 0)
            out.append(d)
        out.sort(key=lambda d: (d["series"] == "（未分類）", d["series"]))
        return out

    def mobile_sessions(self, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, kind, operator, device, started_at, lines, total_qty, applied_at"
            " FROM mobile_session ORDER BY applied_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def catalog_payload(self) -> dict:
        """手機 App 用目錄：SKU＋條碼＋圖片＋現有庫存。"""
        bars: dict[int, list[str]] = defaultdict(list)
        for r in self.conn.execute("SELECT sku_id, code FROM sku_barcode ORDER BY code"):
            bars[r["sku_id"]].append(r["code"])
        stocks = self.balances()
        skus = []
        for s in self.conn.execute("SELECT * FROM sku ORDER BY code").fetchall():
            brand = s["brand"] if "brand" in s.keys() else ""
            skus.append({
                "code": s["code"], "name": s["name"], "series": s["series"] or "",
                "brand": brand or "",
                "barcodes": bars.get(s["id"], []),
                "image_url": s["image_url"] or "",
                "stock": int(stocks.get(s["id"], 0)),
            })
        return {"version": 1, "generated_at": now_str(), "skus": skus}

    def stats(self) -> dict:
        ov = self.overview()
        return {
            "sku_count": len(ov),
            "tangle_count": sum(1 for r in ov if r["is_tangle"]),
            "stock_total": sum(r["stock"] for r in ov),
            "locked_total": sum(r["locked"] for r in ov),
            "locked_all_total": sum(r["locked_all"] for r in ov),
            "available_total": sum(r["available"] for r in ov),
            "shipped_total": sum(r["shipped"] for r in ov),
            "demand_total": sum(r["preorder_demand"] for r in ov),
            "need_total": sum(r["need_order"] for r in ov),
            "orders_allocated": self.conn.execute(
                "SELECT COUNT(*) c FROM orders WHERE kind='ALLOCATED'").fetchone()["c"],
            "orders_preorder": self.conn.execute(
                "SELECT COUNT(*) c FROM orders WHERE kind='PREORDER'").fetchone()["c"],
            "orders_pending": self.conn.execute(
                "SELECT COUNT(*) c FROM orders WHERE kind='PENDING'").fetchone()["c"],
            "shipped_pending_total": sum(r["shipped_pending"] for r in ov),
            "in_transit_total": sum(r["in_transit"] for r in ov),
        }

    # ------------------------------------------------------------ 查詢輔助（UI 用）
    def aliases_of(self, sku_id: int):
        rows = self.conn.execute(
            "SELECT id,raw_name,norm_raw,source FROM alias WHERE sku_id=? ORDER BY raw_name",
            (sku_id,)).fetchall()
        return [dict(r) for r in rows]

    def all_aliases(self):
        rows = self.conn.execute(
            "SELECT a.id,a.raw_name,a.source,s.name,s.code FROM alias a"
            " JOIN sku s ON s.id=a.sku_id ORDER BY s.code, a.raw_name").fetchall()
        return [dict(r) for r in rows]

    def sku_label_map(self):
        return {f"{r['code']} {r['name']}": r["id"] for r in self.overview()}
