"""簡易版 2.0 的資料邏輯：最新盤點庫存 → 出庫單（佔用可用庫存）→ 出庫總單 → 確定寄出（扣現有庫存、留出貨記錄）。

資料表（見 db.py SCHEMA）：
    quick_order        出庫單（一張要寄出的訂單：order_no / created_at / shipped_at / ship_no）
    quick_order_line   出庫單明細（order_id / sku_id / qty）

約定：
* 「現有庫存」＝ store.balance_of()（初始＋到貨＋手機入庫＋盤點差異±調整−已出貨）。
* 「待出庫」＝ 還沒寄出的出庫單明細合計（佔用庫存）；「可用庫存」＝ 現有庫存 − 待出庫。
* 確定寄出時：每條明細寫一筆 ledger kind='SHIP'（qty 為負）→ 現有庫存就扣掉了；
  出庫單標上 shipped_at / ship_no，明細保留 → 就是出貨記錄。
* 手動調整：寫 ledger kind='ADJUST'（＋原因）→ 改動記錄查得到。
"""
from __future__ import annotations

import re
from collections import defaultdict

from .db import now_str

_SHIP_NO_RE = re.compile(r"^S(\d{8})-(\d+)$")


# ------------------------------------------------------------------ 庫存
def pending_totals(store) -> dict[int, int]:
    """每個 SKU 還沒寄出的出庫數量（待出庫）。"""
    rows = store.conn.execute(
        "SELECT l.sku_id, COALESCE(SUM(l.qty),0) q FROM quick_order_line l"
        " JOIN quick_order o ON o.id=l.order_id WHERE o.shipped_at IS NULL"
        " GROUP BY l.sku_id").fetchall()
    return {int(r["sku_id"]): int(r["q"] or 0) for r in rows}


def stock_rows(store) -> list[dict]:
    """簡易版庫存列：所有 SKU 都列出（庫存 0 也列），含圖片、現有庫存、待出庫、可用庫存、最近盤點。"""
    pending = pending_totals(store)
    rows = store.stocktake_inventory_rows(only_stocktaken=False)
    out = []
    for r in rows:
        p = int(pending.get(r["id"], 0))
        stock = int(r["stock"])
        out.append({
            "id": r["id"], "code": r["code"], "name": r["name"], "series": r["series"] or "",
            "brand": r.get("brand") or "",
            "image_url": r["image_url"] or "",
            "stock": stock, "pending": p, "available": stock - p,
            "last_stocktake_date": r["last_stocktake_date"],
            "last_stocktake_at": r["last_stocktake_at"],
            "last_counted": r["last_counted"], "last_diff": r["last_diff"],
            "barcodes": r["barcodes"], "note": r["note"] or "",
            "counted": bool(r["last_stocktake_date"]),
            "stocktake_date": r["last_stocktake_date"] or "未盤點",
        })
    out.sort(key=lambda r: ((r["series"] or "") == "", r["series"] or "", r["code"]))
    return out


def adjust_stock(store, sku_id: int, new_qty: int, reason: str = "") -> dict:
    """手動把某 SKU 的現有庫存改成 new_qty（寫 ledger ADJUST 記錄）。"""
    before = store.balance_of(sku_id)
    new_qty = int(new_qty)
    delta = new_qty - before
    if delta == 0:
        return {"changed": False, "before": before, "after": before, "delta": 0}
    note = "簡易版手動調整" + (f"：{reason.strip()}" if reason and reason.strip() else "")
    ts = now_str()
    store.conn.execute(
        "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
        " VALUES(?,?,'ADJUST',?,0,'手動調整',NULL,?,?)", (ts, sku_id, delta, note, ts))
    store.conn.commit()
    return {"changed": True, "before": before, "after": new_qty, "delta": delta, "ts": ts, "note": note}


def adjust_log(store, limit: int = 200) -> list[dict]:
    """手動調整記錄（最近的在前面）。"""
    rows = store.conn.execute(
        "SELECT l.id, l.ts, l.qty, l.note, s.code, s.name, s.series FROM ledger l"
        " JOIN sku s ON s.id=l.sku_id WHERE l.kind='ADJUST' ORDER BY l.ts DESC, l.id DESC LIMIT ?",
        (limit,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ 出庫單
def pending_orders(store) -> list[dict]:
    """還沒寄出的出庫單（含明細）。"""
    out = []
    for o in store.conn.execute(
            "SELECT id, order_no, note, created_at FROM quick_order"
            " WHERE shipped_at IS NULL ORDER BY id").fetchall():
        d = dict(o)
        d["lines"] = [dict(x) for x in store.conn.execute(
            "SELECT l.id, l.sku_id, l.qty, l.created_at, s.code, s.name, s.series"
            " FROM quick_order_line l JOIN sku s ON s.id=l.sku_id"
            " WHERE l.order_id=? ORDER BY l.id", (o["id"],))]
        d["qty"] = sum(int(x["qty"]) for x in d["lines"])
        out.append(d)
    return out


def pending_lines(store) -> list[dict]:
    """所有待寄出的明細列（附現有庫存／可用庫存）。"""
    stock = {r["id"]: r for r in stock_rows(store)}
    out = []
    for o in pending_orders(store):
        for ln in o["lines"]:
            st = stock.get(ln["sku_id"], {})
            out.append({
                "id": ln["id"], "order_id": o["id"], "order_no": o["order_no"],
                "sku_id": ln["sku_id"], "code": ln["code"], "name": ln["name"],
                "series": ln["series"] or "", "qty": int(ln["qty"]),
                "created_at": ln["created_at"],
                "stock": st.get("stock", 0), "available": st.get("available", 0),
            })
    return out


def find_order(store, order_no: str) -> dict | None:
    no = str(order_no or "").strip()
    if not no:
        return None
    r = store.conn.execute(
        "SELECT * FROM quick_order WHERE order_no=? ORDER BY id DESC LIMIT 1", (no,)).fetchone()
    return dict(r) if r else None


def add_order(store, order_no: str, note: str = "") -> dict:
    """新增一張出庫單（還沒寄出）。同一個訂單號已存在（未寄出）→ 直接回傳那張單。"""
    no = str(order_no or "").strip()
    if not no:
        raise ValueError("訂單號不可以空白。")
    old = store.conn.execute("SELECT * FROM quick_order WHERE order_no=?", (no,)).fetchone()
    if old is not None:
        if old["shipped_at"] is None:
            return dict(old)
        raise ValueError(f"訂單號「{no}」已經寄出過（出貨單號 {old['ship_no'] or '—'}），"
                         "請確認訂單號是否重複。")
    ts = now_str()
    cur = store.conn.execute(
        "INSERT INTO quick_order(order_no, note, created_at) VALUES(?,?,?)", (no, note or None, ts))
    store.conn.commit()
    return dict(store.conn.execute("SELECT * FROM quick_order WHERE id=?", (cur.lastrowid,)).fetchone())


def rename_order(store, order_id: int, new_no: str) -> dict:
    no = str(new_no or "").strip()
    if not no:
        raise ValueError("訂單號不可以空白。")
    cur = store.conn.execute("SELECT * FROM quick_order WHERE id=?", (order_id,)).fetchone()
    if cur is None:
        raise ValueError("找不到這張出庫單。")
    if cur["shipped_at"] is not None:
        raise ValueError("已經寄出的訂單不能改訂單號（出貨記錄要保留原樣）。")
    if no == cur["order_no"]:
        return dict(cur)
    clash = store.conn.execute("SELECT id FROM quick_order WHERE order_no=? AND id<>?",
                               (no, order_id)).fetchone()
    if clash is not None:
        raise ValueError(f"訂單號「{no}」已存在，請直接在那張單加明細。")
    store.conn.execute("UPDATE quick_order SET order_no=? WHERE id=?", (no, order_id))
    store.conn.commit()
    return dict(store.conn.execute("SELECT * FROM quick_order WHERE id=?", (order_id,)).fetchone())


def delete_order(store, order_id: int) -> int:
    """刪除整張（未寄出的）出庫單，回傳刪掉幾條明細。"""
    cur = store.conn.execute("SELECT * FROM quick_order WHERE id=?", (order_id,)).fetchone()
    if cur is None:
        raise ValueError("找不到這張出庫單。")
    if cur["shipped_at"] is not None:
        raise ValueError("已經寄出的出貨記錄不能刪除。")
    n = store.conn.execute("DELETE FROM quick_order_line WHERE order_id=?", (order_id,)).rowcount
    store.conn.execute("DELETE FROM quick_order WHERE id=?", (order_id,))
    store.conn.commit()
    return int(n)


def add_line(store, order_id: int, sku_id: int, qty: int) -> dict:
    """把 SKU＋數量加到出庫單（同一 SKU 已在單上 → 數量相加）。"""
    qty = int(qty)
    if qty <= 0:
        raise ValueError("數量要大於 0。")
    o = store.conn.execute("SELECT * FROM quick_order WHERE id=?", (order_id,)).fetchone()
    if o is None:
        raise ValueError("找不到這張出庫單。")
    if o["shipped_at"] is not None:
        raise ValueError("這張訂單已經寄出，不能再加明細。")
    if store.conn.execute("SELECT 1 FROM sku WHERE id=?", (sku_id,)).fetchone() is None:
        raise ValueError("找不到這個 SKU。")
    row = store.conn.execute(
        "SELECT id, qty FROM quick_order_line WHERE order_id=? AND sku_id=?",
        (order_id, sku_id)).fetchone()
    if row is not None:
        store.conn.execute("UPDATE quick_order_line SET qty=qty+? WHERE id=?", (qty, row["id"]))
        line_id = row["id"]
    else:
        cur = store.conn.execute(
            "INSERT INTO quick_order_line(order_id, sku_id, qty, created_at) VALUES(?,?,?,?)",
            (order_id, sku_id, qty, now_str()))
        line_id = cur.lastrowid
    store.conn.commit()
    return {"line_id": line_id, "order_id": order_id, "sku_id": sku_id, "qty": qty}


def set_line_qty(store, line_id: int, qty: int) -> dict:
    qty = int(qty)
    if qty <= 0:
        raise ValueError("數量要大於 0（要移除請用「刪除明細」）。")
    row = store.conn.execute(
        "SELECT l.id, l.qty, o.shipped_at FROM quick_order_line l"
        " JOIN quick_order o ON o.id=l.order_id WHERE l.id=?", (line_id,)).fetchone()
    if row is None:
        raise ValueError("找不到這條明細。")
    if row["shipped_at"] is not None:
        raise ValueError("已經寄出的出貨記錄不能改數量。")
    store.conn.execute("UPDATE quick_order_line SET qty=? WHERE id=?", (qty, line_id))
    store.conn.commit()
    return {"line_id": line_id, "before": int(row["qty"]), "after": qty}


def delete_line(store, line_id: int) -> int:
    row = store.conn.execute(
        "SELECT l.id, o.shipped_at FROM quick_order_line l"
        " JOIN quick_order o ON o.id=l.order_id WHERE l.id=?", (line_id,)).fetchone()
    if row is None:
        raise ValueError("找不到這條明細。")
    if row["shipped_at"] is not None:
        raise ValueError("已經寄出的出貨記錄不能刪除。")
    store.conn.execute("DELETE FROM quick_order_line WHERE id=?", (line_id,))
    store.conn.commit()
    return int(line_id)


# ------------------------------------------------------------------ 出庫總單／寄出
def ship_summary(store) -> dict:
    """出庫總單（待寄出）：日期（今天）＋依訂單明細＋依 SKU 匯總＋檢查。"""
    today = now_str()[:10]
    orders = pending_orders(store)
    stock = {r["id"]: r for r in stock_rows(store)}
    lines = []
    by_sku: dict[int, dict] = {}
    for o in orders:
        for ln in o["lines"]:
            st = stock.get(ln["sku_id"], {})
            lines.append({"order_id": o["id"], "order_no": o["order_no"], "sku_id": ln["sku_id"],
                          "code": ln["code"], "name": ln["name"], "series": ln["series"] or "",
                          "qty": int(ln["qty"])})
            agg = by_sku.setdefault(ln["sku_id"], {
                "sku_id": ln["sku_id"], "code": ln["code"], "name": ln["name"],
                "series": ln["series"] or "", "qty": 0, "orders": 0,
                "stock": st.get("stock", 0), "available": st.get("available", 0)})
            agg["qty"] += int(ln["qty"])
            agg["orders"] += 1
    sku_rows = []
    for a in by_sku.values():
        a = dict(a)
        a["after"] = a["stock"] - a["qty"]          # 出庫後庫存
        a["short"] = a["after"] < 0                 # 不夠（會變負）
        sku_rows.append(a)
    sku_rows.sort(key=lambda r: ((r["series"] or "") == "", r["series"] or "", r["code"]))
    short = [r for r in sku_rows if r["short"]]
    return {"date": today, "orders": len(orders), "lines": len(lines),
            "total_qty": sum(l["qty"] for l in lines), "detail": lines,
            "by_sku": sku_rows, "short": short,
            "order_nos": [o["order_no"] for o in orders]}


def _next_ship_no(store, day: str) -> str:
    ymd = day.replace("-", "")
    n = 0
    for r in store.conn.execute("SELECT ship_no FROM quick_order WHERE ship_no IS NOT NULL"):
        m = _SHIP_NO_RE.match(str(r["ship_no"] or ""))
        if m and m.group(1) == ymd:
            n = max(n, int(m.group(2)))
    return f"S{ymd}-{n + 1:02d}"


def ship(store, note: str = "") -> dict:
    """確定寄出：寫出貨記錄（ledger SHIP，負數）→ 現有庫存扣掉 → 出庫單標已寄出。"""
    summary = ship_summary(store)
    if not summary["orders"]:
        raise ValueError("現在沒有待寄出的出庫單。")
    ts = now_str()
    day = ts[:10]
    ship_no = _next_ship_no(store, day)
    ords = pending_orders(store)
    n_lines = 0
    for o in ords:
        for ln in o["lines"]:
            store.conn.execute(
                "INSERT INTO ledger(ts,sku_id,kind,qty,delta,ref,batch_id,note,created_at)"
                " VALUES(?,?,'SHIP',?,0,?,NULL,?,?)",
                (ts, ln["sku_id"], -int(ln["qty"]), o["order_no"], f"簡易版出貨 {ship_no}", ts))
            n_lines += 1
        store.conn.execute(
            "UPDATE quick_order SET shipped_at=?, ship_no=? WHERE id=?", (ts, ship_no, o["id"]))
    store.conn.commit()
    return {"ship_no": ship_no, "shipped_at": ts, "date": day, "orders": summary["orders"],
            "lines": n_lines, "total_qty": summary["total_qty"],
            "order_nos": summary["order_nos"], "short": summary["short"], "note": note}


def shipments(store) -> list[dict]:
    """出貨記錄：每一次「確定寄出」的批次（新的在前面）。"""
    rows = store.conn.execute(
        "SELECT ship_no, MIN(shipped_at) shipped_at, COUNT(DISTINCT id) orders,"
        " (SELECT COUNT(*) FROM quick_order_line l JOIN quick_order o2 ON o2.id=l.order_id"
        "   WHERE o2.ship_no=quick_order.ship_no) lines,"
        " (SELECT COALESCE(SUM(l.qty),0) FROM quick_order_line l JOIN quick_order o2 ON o2.id=l.order_id"
        "   WHERE o2.ship_no=quick_order.ship_no) qty"
        " FROM quick_order WHERE ship_no IS NOT NULL GROUP BY ship_no"
        " ORDER BY shipped_at DESC, ship_no DESC").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["order_nos"] = [x["order_no"] for x in store.conn.execute(
            "SELECT order_no FROM quick_order WHERE ship_no=? ORDER BY id", (d["ship_no"],))]
        out.append(d)
    return out


def shipment_lines(store, ship_no: str) -> list[dict]:
    rows = store.conn.execute(
        "SELECT o.order_no, l.qty, s.code, s.name, s.series FROM quick_order_line l"
        " JOIN quick_order o ON o.id=l.order_id JOIN sku s ON s.id=l.sku_id"
        " WHERE o.ship_no=? ORDER BY o.id, l.id", (ship_no,)).fetchall()
    return [dict(r) for r in rows]
