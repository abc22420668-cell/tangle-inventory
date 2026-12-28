"""SQLite 結構與連線。

設計原則：庫存只有一個事實來源 —— ledger（流水帳）。
任何「現有庫存」都是 INIT / ALLOC / PURCHASE_IN / ADJUST / STOCKTAKE 依時間回放的結果，
因此盤點必然覆蓋帳面、差異必然可查、匯入必然可回溯（batch_id）。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))  # 台北時間

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS sku (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT UNIQUE,
    name        TEXT NOT NULL,
    norm_name   TEXT NOT NULL,
    series      TEXT,
    brand       TEXT NOT NULL DEFAULT 'Tangle',
    is_tangle   INTEGER NOT NULL DEFAULT 1,
    image_url   TEXT,
    image_path  TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sku_norm ON sku(norm_name);

CREATE TABLE IF NOT EXISTS alias (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_name    TEXT NOT NULL UNIQUE,
    norm_raw    TEXT NOT NULL,
    sku_id      INTEGER NOT NULL REFERENCES sku(id) ON DELETE CASCADE,
    source      TEXT NOT NULL DEFAULT 'manual',   -- seed / manual / auto
    confidence  REAL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alias_norm ON alias(norm_raw);

CREATE TABLE IF NOT EXISTS purchase_archive (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    platform         TEXT,
    po_no            TEXT,
    consolidation_no TEXT,
    sku_code         TEXT,
    sku_name         TEXT,
    qty              INTEGER NOT NULL,
    received_at      TEXT,
    archived_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_parch_po ON purchase_archive(po_no);
CREATE INDEX IF NOT EXISTS idx_parch_cons ON purchase_archive(consolidation_no);

CREATE TABLE IF NOT EXISTS merge_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    src_code    TEXT, src_name TEXT, src_id INTEGER,
    dst_code    TEXT, dst_name TEXT, dst_id INTEGER,
    moved       TEXT,           -- JSON：各表搬移筆數
    merged_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key         TEXT PRIMARY KEY,
    value       TEXT
);

CREATE TABLE IF NOT EXISTS batch (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,      -- inventory / allocated / preorder / purchase / stocktake
    filename    TEXT NOT NULL,
    file_hash   TEXT,
    imported_at TEXT NOT NULL,
    rows_total  INTEGER NOT NULL DEFAULT 0,
    rows_new    INTEGER NOT NULL DEFAULT 0,
    rows_dup    INTEGER NOT NULL DEFAULT 0,
    rows_skipped INTEGER NOT NULL DEFAULT 0,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no    TEXT NOT NULL,
    kind        TEXT NOT NULL,      -- ALLOCATED / PREORDER
    raw_sku     TEXT NOT NULL,
    sku_id      INTEGER NOT NULL REFERENCES sku(id),
    qty         INTEGER NOT NULL,
    image_url   TEXT,
    batch_id    INTEGER REFERENCES batch(id),
    imported_at TEXT NOT NULL,
    placed_at   TEXT,               -- 訂單成立時間
    due_at      TEXT,               -- 訂單過期時間
    dates_estimated INTEGER NOT NULL DEFAULT 0,   -- 1＝日期由訂單號推定（來源檔沒有此欄位）
    UNIQUE(order_no, raw_sku)
);
CREATE INDEX IF NOT EXISTS idx_orders_kind ON orders(kind, sku_id);

CREATE TABLE IF NOT EXISTS ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    sku_id      INTEGER NOT NULL REFERENCES sku(id),
    kind        TEXT NOT NULL,      -- INIT / ALLOC(僅鎖定,不影響現有庫存) / PURCHASE_IN /
                                    -- STOCKTAKE / ADJUST / SHIP(每日出貨,扣現有庫存)
    qty         INTEGER NOT NULL,   -- 增減量；STOCKTAKE 為盤點實數（絕對值）
    delta       INTEGER NOT NULL DEFAULT 0,  -- 僅 STOCKTAKE：盤點數 - 帳面數
    ref         TEXT,               -- 訂單號 / 集運單號 / 盤點批次標籤
    batch_id    INTEGER REFERENCES batch(id),
    note        TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_sku ON ledger(sku_id, ts, id);

CREATE TABLE IF NOT EXISTS shipment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no    TEXT NOT NULL,
    raw_sku     TEXT NOT NULL,
    sku_id      INTEGER NOT NULL REFERENCES sku(id),
    qty         INTEGER NOT NULL,
    locked_qty  INTEGER NOT NULL DEFAULT 0,   -- 比對當下該訂單鎖定的數量
    over_qty    INTEGER NOT NULL DEFAULT 0,   -- 超出鎖定量的數量（照扣但標記）
    status      TEXT NOT NULL DEFAULT 'MATCHED',  -- MATCHED / OVER
    batch_id    INTEGER REFERENCES batch(id),
    imported_at TEXT NOT NULL,
    note        TEXT,
    UNIQUE(order_no, raw_sku)
);
CREATE INDEX IF NOT EXISTS idx_shipment_sku ON shipment(sku_id);

CREATE TABLE IF NOT EXISTS purchase (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    consolidation_no TEXT,             -- 集運單號（尚未到集運倉時為 NULL＝在途）
    platform         TEXT,             -- 採購平臺
    po_no            TEXT,             -- 採購訂單號
    sku_id           INTEGER NOT NULL REFERENCES sku(id),
    qty              INTEGER NOT NULL,
    received_qty     INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'ORDERED',
    unit_note        TEXT,
    created_at       TEXT NOT NULL,
    received_at      TEXT,
    batch_id         INTEGER REFERENCES batch(id)
);

CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS ignore_sku (
    raw_name   TEXT PRIMARY KEY,      -- 匯入時要忽略的外部 SKU 字串
    norm       TEXT NOT NULL,
    reason     TEXT,
    created_at TEXT NOT NULL
);

-- 商品條形碼 ↔ SKU（一個 SKU 可有多個條碼；一個條碼只屬於一個 SKU）
CREATE TABLE IF NOT EXISTS sku_barcode (
    code       TEXT PRIMARY KEY,      -- EAN-13 / Code128 等正規化後的條碼
    sku_id     INTEGER NOT NULL REFERENCES sku(id) ON DELETE CASCADE,
    note       TEXT,
    source     TEXT NOT NULL DEFAULT 'manual',   -- manual / import / mobile
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_barcode_sku ON sku_barcode(sku_id);

-- 手機 App 上傳的作業（一次「完成」＝一筆）：用 id 去重，重複上傳不會重複扣帳
CREATE TABLE IF NOT EXISTS mobile_session (
    id         TEXT PRIMARY KEY,      -- 手機產生的 UUID
    kind       TEXT NOT NULL,         -- RECEIVE(到貨入庫) / STOCKTAKE(庫存盤點)
    operator   TEXT,
    device     TEXT,
    started_at TEXT,
    lines      INTEGER NOT NULL DEFAULT 0,
    total_qty  INTEGER NOT NULL DEFAULT 0,
    payload    TEXT,                  -- 原始 JSON，留存可追溯
    applied_at TEXT NOT NULL
);

-- 手機每一條掃碼明細（入庫／盤點日誌）
CREATE TABLE IF NOT EXISTS mobile_line (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    ts         TEXT NOT NULL,
    kind       TEXT NOT NULL,         -- RECEIVE / STOCKTAKE
    sku_id     INTEGER NOT NULL REFERENCES sku(id),
    barcode    TEXT,
    qty        INTEGER NOT NULL,      -- RECEIVE：入庫數；STOCKTAKE：盤點實數
    book       INTEGER,               -- STOCKTAKE：盤點當下帳面數
    diff       INTEGER,               -- STOCKTAKE：差異（盤點 − 帳面）
    operator   TEXT,
    device     TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mline_ts ON mobile_line(ts, id);
CREATE INDEX IF NOT EXISTS idx_mline_sku ON mobile_line(sku_id);
-- 簡易版 2.0：出庫單（一筆＝一張要寄出的訂單）與明細
CREATE TABLE IF NOT EXISTS quick_order (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no    TEXT NOT NULL,
    note        TEXT,
    created_at  TEXT NOT NULL,
    shipped_at  TEXT,
    ship_no     TEXT
);
CREATE TABLE IF NOT EXISTS quick_order_line (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES quick_order(id) ON DELETE CASCADE,
    sku_id      INTEGER NOT NULL REFERENCES sku(id),
    qty         INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quick_line_order ON quick_order_line(order_id);
CREATE INDEX IF NOT EXISTS idx_quick_line_sku ON quick_order_line(sku_id);
CREATE INDEX IF NOT EXISTS idx_quick_order_no ON quick_order(order_no);
"""


def now_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(value) -> str:
    """把 Excel 的日期/字串統一成 'YYYY-MM-DD HH:MM:SS'（台北時間）。"""
    if value is None or value == "":
        return now_str()
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value).strip().replace("T", " ").replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%Y%m%d %H%M", "%Y%m%d", "%m-%d %H:%M", "%m/%d %H:%M"):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.year < 2000:  # 只給了月日時補上今年
                dt = dt.replace(year=datetime.now(TZ).year)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return text if text else now_str()


def connect(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # check_same_thread=False：雲端同步在背景執行緒進行時會用到同一個連線。
    # SQLite 以 serialized 模式（threadsafety=3）編譯，單一連線可跨執行緒使用；
    # 這裡只有「啟動時套用遠端資料庫」與「上傳前快照」會跨執行緒，且都在使用者操作之前。
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn
