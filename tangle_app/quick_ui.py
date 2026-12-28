"""簡易版 2.0 介面：一頁乾淨的操作畫面。

① 最新盤點庫存（SKU／圖片／現有庫存，0 也列；未盤點可手動調整並留記錄）
② 出庫單：貼上訂單號 → 選 SKU＋數量 → 訂單出庫確認（佔用可用庫存）
③ 出庫總單：全部待寄出訂單的總表（含日期）→ 匯出 Excel
④ 確定寄出（扣現有庫存、留出貨記錄）／出貨記錄／調整記錄
"""
from __future__ import annotations

import os
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import quick as Q
from .dialogs import BaseDialog
from .ui import DataTable

FONT = "Microsoft JhengHei UI"


class AdjustStockDialog(BaseDialog):
    """手動調整某個 SKU 的現有庫存（寫一筆手動調整記錄）。"""

    def __init__(self, master, row: dict):
        super().__init__(master, "手動調整數量", "480x270")
        self.row = row
        self.make_footer()
        ttk.Label(self, padding=(16, 14, 16, 2), text=row["name"],
                  font=(FONT, 13, "bold")).pack(anchor="w")
        ttk.Label(self, padding=(16, 0), foreground="#555",
                  text=(f"系列：{row['series'] or '—'}｜最近盤點：{row['last_stocktake_date'] or '未盤點'}"
                        f"｜目前現有庫存：{row['stock']}")).pack(anchor="w")
        frm = ttk.Frame(self, padding=(16, 12))
        frm.pack(fill="x")
        ttk.Label(frm, text="調整成數量").grid(row=0, column=0, sticky="w", pady=6)
        self.qty_var = tk.StringVar(value=str(max(0, int(row["stock"]))))
        sp = ttk.Spinbox(frm, from_=0, to=999999, textvariable=self.qty_var, width=10)
        sp.grid(row=0, column=1, sticky="w", padx=8)
        sp.focus_set()
        sp.select_range(0, "end")
        ttk.Label(frm, text="原因（選填）").grid(row=1, column=0, sticky="w", pady=6)
        self.reason_var = tk.StringVar(value="" if row.get("counted") else "未盤點，先手動調整")
        ttk.Entry(frm, textvariable=self.reason_var, width=30).grid(row=1, column=1, sticky="w", padx=8)
        self.hint_var = tk.StringVar()
        ttk.Label(self, textvariable=self.hint_var, foreground="#0f766e", padding=(16, 4)).pack(anchor="w")
        self.qty_var.trace_add("write", lambda *_: self._hint())
        self._hint()
        ttk.Button(self.footer, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(self.footer, text="確定調整", command=self._ok).pack(side="right", padx=8)
        self.bind("<Return>", lambda e: self._ok())

    def _hint(self):
        try:
            new = int(str(self.qty_var.get()).strip())
        except ValueError:
            self.hint_var.set("請輸入整數")
            return
        d = new - int(self.row["stock"])
        if d == 0:
            self.hint_var.set("數量沒有變")
        else:
            self.hint_var.set(f"調整後 {new}（{'增加' if d > 0 else '減少'} {abs(d)} 件，"
                              "會留下一筆手動調整記錄）")

    def _ok(self):
        try:
            new = int(str(self.qty_var.get()).strip())
        except ValueError:
            messagebox.showinfo("數量", "請輸入整數。", parent=self)
            return
        if new < 0:
            messagebox.showinfo("數量", "數量不能小於 0。", parent=self)
            return
        self.result = {"new_qty": new, "reason": self.reason_var.get().strip()}
        self.destroy()


class QuickFrame(ttk.Frame):
    """簡易版主畫面。"""

    def __init__(self, master, win):
        super().__init__(master)
        self.win = win
        self.store = win.store
        self._sku_names: list[str] = []
        self._build_header()
        pw = ttk.Panedwindow(self, orient="vertical")
        pw.pack(fill="both", expand=True, padx=2, pady=2)
        top = ttk.Frame(pw)
        bottom = ttk.Frame(pw)
        pw.add(top, weight=3)
        pw.add(bottom, weight=1)
        self._build_stock(top)
        self._build_orders(bottom)
        self.refresh()

    # ---------------------------------------------------------------- 抬頭
    def _build_header(self):
        bar = ttk.Frame(self, padding=(8, 6, 8, 2))
        bar.pack(fill="x")
        ttk.Label(bar, text="Tangle 簡易版", font=(FONT, 15, "bold")).pack(side="left")
        self.head_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.head_var, foreground="#555").pack(side="left", padx=12)
        self.mode_btn = ttk.Button(bar, text="切換完整版 →", command=lambda: self.win.set_mode("full"))
        self.mode_btn.pack(side="right")

    # ---------------------------------------------------------------- ① 庫存
    def _build_stock(self, parent):
        box = ttk.LabelFrame(parent, text=" ① 最新盤點庫存（所有 SKU，庫存 0 也列；黃底＝未盤點，可手動調整） ",
                             padding=(8, 4))
        box.pack(fill="both", expand=True)
        bar = ttk.Frame(box)
        bar.pack(fill="x")
        ttk.Label(bar, text="搜尋").pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search_var, width=18).pack(side="left", padx=4)
        self.search_var.trace_add("write", lambda *_: self.refresh_stock())
        ttk.Label(bar, text="顯示").pack(side="left", padx=(6, 0))
        self.filter_var = tk.StringVar(value="全部")
        cb = ttk.Combobox(bar, textvariable=self.filter_var, state="readonly", width=10,
                          values=["全部", "未盤點", "已盤點", "缺貨（0）"])
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_stock())
        ttk.Button(bar, text="手動調整數量…", command=self.act_adjust).pack(side="left", padx=6)
        self.stock_sum = tk.StringVar()
        ttk.Label(bar, textvariable=self.stock_sum, foreground="#0f766e").pack(side="right")

        cols = [("pic", "圖片", 54, "center"), ("name", "SKU", 220, "w"), ("series", "系列", 84, "w"),
                ("stock", "現有庫存", 72, "center"), ("pending", "待出庫", 62, "center"),
                ("avail", "可用庫存", 72, "center"), ("date", "最近盤點", 92, "center")]
        self.stock_table = DataTable(box, cols, height=14, show_tree=True)
        self.stock_table.pack(fill="both", expand=True, pady=(4, 0))
        self.stock_table.enable_gestures(on_double=lambda r: self.act_adjust())

    def refresh_stock(self):
        rows = Q.stock_rows(self.store)
        kw = self.search_var.get().strip().lower()
        flt = self.filter_var.get()
        out = []
        n_zero = n_unc = 0
        for r in rows:
            if r["stock"] <= 0:
                n_zero += 1
            if not r["counted"]:
                n_unc += 1
            if kw and kw not in r["name"].lower() and kw not in r["code"].lower() \
                    and kw not in (r["barcodes"] or "").lower():
                continue
            if flt == "未盤點" and r["counted"]:
                continue
            if flt == "已盤點" and not r["counted"]:
                continue
            if flt == "缺貨（0）" and r["stock"] > 0:
                continue
            tags = []
            if r["stock"] < 0:
                tags.append("bad")
            elif r["stock"] == 0:
                tags.append("wait")
            elif not r["counted"]:
                tags.append("need")
            if r["pending"]:
                tags.append("changed" if r["available"] >= 0 else "bad")
            out.append({"iid": str(r["id"]), "text": "", "id": r["id"], "code": r["code"],
                        "name": r["name"], "series": r["series"] or "—",
                        "stock": r["stock"], "pending": r["pending"] or "",
                        "avail": r["available"],
                        "date": r["last_stocktake_date"] or "未盤點",
                        "image_url": r["image_url"], "tags": tuple(tags)})
        self.stock_table.set_rows(out, image_resolver=lambda r: self.win.photo(r["image_url"]))
        self.stock_sum.set(f"共 {len(rows)} 個 SKU｜未盤點 {n_unc}｜庫存 0：{n_zero}")

    def act_adjust(self):
        row = self.stock_table.selected()
        if not row:
            messagebox.showinfo("手動調整", "請先在庫存表點選一個 SKU。", parent=self.win)
            return
        info = next((r for r in Q.stock_rows(self.store) if r["id"] == row["id"]), None)
        if info is None:
            return
        if info["counted"] and not messagebox.askyesno(
                "這個 SKU 已經有盤點紀錄",
                f"{info['name']} 最近盤點日 {info['last_stocktake_date']}。\n"
                "平常請用「手機掃碼盤點」更新數量；仍然要手動調整嗎？", parent=self.win):
            return
        res = AdjustStockDialog(self.win, info).show()
        if not res:
            return
        rep = Q.adjust_stock(self.store, info["id"], res["new_qty"], res["reason"])
        if rep["changed"]:
            self.win._mutated(f"sync: 簡易版手動調整 {info['name']}")
            self.win.status_var.set(
                f"已手動調整 {info['name']}：{rep['before']} → {rep['after']}"
                f"（{'%+d' % rep['delta']}，已留調整記錄）")
        else:
            self.win.status_var.set(f"{info['name']} 數量沒有變（{rep['after']}）")

    # ---------------------------------------------------------------- ②③④ 出庫
    def _build_orders(self, parent):
        nb = ttk.Notebook(parent)
        nb.pack(fill="both", expand=True)
        self.nb = nb
        self.tab_qo = ttk.Frame(nb)
        self.tab_sum = ttk.Frame(nb)
        self.tab_ship = ttk.Frame(nb)
        self.tab_adj = ttk.Frame(nb)
        nb.add(self.tab_qo, text=" ② 出庫單（待寄出） ")
        nb.add(self.tab_sum, text=" ③ 出庫總單／確定寄出 ")
        nb.add(self.tab_ship, text=" ④ 出貨記錄 ")
        nb.add(self.tab_adj, text=" ⑤ 手動調整記錄 ")
        self._build_qo_tab()
        self._build_sum_tab()
        self._build_ship_tab()
        self._build_adj_tab()

    def _build_qo_tab(self):
        p = self.tab_qo
        bar = ttk.Frame(p, padding=(6, 6, 6, 2))
        bar.pack(fill="x")
        ttk.Label(bar, text="訂單號").pack(side="left")
        self.order_var = tk.StringVar()
        self.order_cb = ttk.Combobox(bar, textvariable=self.order_var, width=20)
        self.order_cb.pack(side="left", padx=4)
        ttk.Label(bar, text="SKU").pack(side="left", padx=(8, 0))
        self.sku_search_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self.sku_search_var, width=10).pack(side="left", padx=4)
        self.sku_search_var.trace_add("write", lambda *_: self._filter_sku_cb())
        self.sku_var = tk.StringVar()
        self.sku_cb = ttk.Combobox(bar, textvariable=self.sku_var, width=24, state="readonly")
        self.sku_cb.pack(side="left", padx=4)
        ttk.Label(bar, text="數量").pack(side="left", padx=(8, 0))
        self.qty_var = tk.StringVar(value="1")
        ttk.Spinbox(bar, from_=1, to=99999, textvariable=self.qty_var, width=6).pack(side="left", padx=4)
        ttk.Button(bar, text="訂單出庫確認：加入明細", command=self.act_add_line).pack(side="left", padx=6)

        bar2 = ttk.Frame(p, padding=(6, 0, 6, 2))
        bar2.pack(fill="x")
        ttk.Button(bar2, text="修改數量…", command=self.act_edit_line).pack(side="left")
        ttk.Button(bar2, text="刪除明細", command=self.act_del_line).pack(side="left", padx=6)
        ttk.Button(bar2, text="刪除整張訂單", command=self.act_del_order).pack(side="left")
        ttk.Button(bar2, text="修改訂單號…", command=self.act_rename_order).pack(side="left", padx=6)
        self.orders_sum = tk.StringVar()
        ttk.Label(bar2, textvariable=self.orders_sum, foreground="#0f766e").pack(side="right")

        cols = [("order_no", "訂單號", 130, "w"), ("name", "SKU", 230, "w"), ("series", "系列", 84, "w"),
                ("qty", "數量", 56, "center"), ("stock", "現有庫存", 70, "center"),
                ("avail", "可用庫存", 70, "center"), ("created_at", "加入時間", 130, "center")]
        self.qo_table = DataTable(p, cols, height=5)
        self.qo_table.pack(fill="both", expand=True, padx=6, pady=(2, 6))

    def _build_sum_tab(self):
        p = self.tab_sum
        bar = ttk.Frame(p, padding=(6, 6, 6, 2))
        bar.pack(fill="x")
        self.sum_head = tk.StringVar()
        ttk.Label(bar, textvariable=self.sum_head, font=(FONT, 10, "bold")).pack(side="left")
        ttk.Button(bar, text="確定寄出（扣現有庫存）", command=self.act_ship).pack(side="right")
        ttk.Button(bar, text="匯出總單 Excel…", command=self.act_export_sum).pack(side="right", padx=6)
        self.sum_warn = tk.StringVar()
        ttk.Label(p, textvariable=self.sum_warn, foreground="#B3261E", padding=(8, 0, 8, 2)).pack(anchor="w")

        body = ttk.Frame(p, padding=(6, 2))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        ttk.Label(left, text="依 SKU 匯總（出庫後庫存）").pack(anchor="w")
        cols = [("name", "SKU", 190, "w"), ("qty", "出庫數量", 70, "center"),
                ("stock", "現有庫存", 70, "center"), ("after", "出庫後", 66, "center"),
                ("check", "檢查", 56, "center")]
        self.sum_sku_table = DataTable(left, cols, height=5)
        self.sum_sku_table.pack(fill="both", expand=True)
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        ttk.Label(right, text="依訂單明細").pack(anchor="w")
        cols2 = [("order_no", "訂單號", 130, "w"), ("name", "SKU", 200, "w"), ("qty", "數量", 56, "center")]
        self.sum_detail_table = DataTable(right, cols2, height=5)
        self.sum_detail_table.pack(fill="both", expand=True)

    def _build_ship_tab(self):
        p = self.tab_ship
        cols = [("ship_no", "出貨單號", 130, "w"), ("shipped_at", "出貨時間", 150, "center"),
                ("orders", "訂單數", 70, "center"), ("lines", "明細數", 70, "center"),
                ("qty", "件數", 70, "center"), ("order_nos", "訂單號", 360, "w")]
        self.ship_table = DataTable(p, cols, height=4, on_select=self._on_ship_select)
        self.ship_table.pack(fill="both", expand=True, padx=6, pady=(6, 2))
        cols2 = [("order_no", "訂單號", 130, "w"), ("name", "SKU", 220, "w"), ("series", "系列", 84, "w"),
                 ("qty", "數量", 60, "center")]
        self.ship_detail_table = DataTable(p, cols2, height=4)
        self.ship_detail_table.pack(fill="both", expand=True, padx=6, pady=(2, 6))

    def _build_adj_tab(self):
        p = self.tab_adj
        cols = [("ts", "時間", 150, "center"), ("name", "SKU", 230, "w"), ("series", "系列", 84, "w"),
                ("qty", "調整", 66, "center"), ("note", "原因／備註", 330, "w")]
        self.adj_table = DataTable(p, cols, height=10)
        self.adj_table.pack(fill="both", expand=True, padx=6, pady=6)

    # ---------------------------------------------------------------- 更新
    def refresh(self):
        self.head_var.set(f"{datetime.now().strftime('%Y-%m-%d %H:%M')}｜"
                          f"待寄出 {Q.ship_summary(self.store)['orders']} 張訂單")
        self.refresh_stock()
        self.refresh_orders()
        self.refresh_summary()
        self.refresh_shipments()
        self.refresh_adjust_log()

    def refresh_orders(self):
        names = sorted(r["name"] for r in Q.stock_rows(self.store))
        self._sku_names = names
        self._filter_sku_cb()
        orders = Q.pending_orders(self.store)
        self.order_cb["values"] = [o["order_no"] for o in orders]
        lines = Q.pending_lines(self.store)
        out = []
        for ln in lines:
            tags = ("bad",) if ln["available"] < ln["qty"] else ()
            out.append({"iid": str(ln["id"]), "order_no": ln["order_no"], "name": ln["name"],
                        "series": ln["series"] or "—", "qty": ln["qty"], "stock": ln["stock"],
                        "avail": ln["available"], "created_at": ln["created_at"], "tags": tags,
                        "id": ln["id"], "order_id": ln["order_id"], "sku_id": ln["sku_id"]})
        self.qo_table.set_rows(out)
        self.orders_sum.set(f"待寄出 {len(orders)} 張訂單／{len(lines)} 條明細／共 "
                            f"{sum(l['qty'] for l in lines)} 件")

    def refresh_summary(self):
        s = Q.ship_summary(self.store)
        self.sum_head.set(f"出庫總單｜出庫日期 {s['date']}｜{s['orders']} 張訂單、{s['lines']} 條明細、"
                          f"共 {s['total_qty']} 件")
        rows = []
        for r in s["by_sku"]:
            rows.append({"iid": str(r["sku_id"]), "name": r["name"], "qty": r["qty"],
                         "stock": r["stock"], "after": r["after"],
                         "check": "不足" if r["short"] else "OK",
                         "tags": ("bad",) if r["short"] else ("ok",)})
        self.sum_sku_table.set_rows(rows)
        self.sum_detail_table.set_rows([
            {"iid": f"{i}", "order_no": d["order_no"], "name": d["name"], "qty": d["qty"]}
            for i, d in enumerate(s["detail"])])
        if s["short"]:
            names = "、".join(r["name"] for r in s["short"][:6])
            self.sum_warn.set(f"⚠ 出庫後會變負的 SKU：{names}（{len(s['short'])} 個）— "
                              "請先確認現有庫存或先盤點")
        else:
            self.sum_warn.set("")

    def refresh_shipments(self):
        rows = []
        for i, s in enumerate(Q.shipments(self.store)):
            rows.append({"iid": s["ship_no"], "ship_no": s["ship_no"], "shipped_at": s["shipped_at"],
                         "orders": s["orders"], "lines": s["lines"], "qty": s["qty"],
                         "order_nos": "、".join(s["order_nos"])})
        self.ship_table.set_rows(rows)
        if rows:
            kids = self.ship_table.tree.get_children()
            keep = self.ship_table.tree.selection()
            iid = keep[0] if keep and keep[0] in kids else kids[0]
            self.ship_table.tree.selection_set(iid)
            self._on_ship_select(self.ship_table.row(iid))     # 自動展開最新一筆的出貨明細
        else:
            self.ship_detail_table.set_rows([])

    def _on_ship_select(self, row):
        if not row:
            return
        self.ship_detail_table.set_rows([
            {"iid": f"{i}", "order_no": d["order_no"], "name": d["name"],
             "series": d["series"] or "—", "qty": d["qty"]}
            for i, d in enumerate(Q.shipment_lines(self.store, row["ship_no"]))])

    def refresh_adjust_log(self):
        self.adj_table.set_rows([
            {"iid": str(i), "ts": r["ts"], "name": r["name"], "series": r["series"] or "—",
             "qty": f"{int(r['qty']):+d}", "note": r["note"] or ""}
            for i, r in enumerate(Q.adjust_log(self.store))])

    # ---------------------------------------------------------------- 出庫單操作
    def _filter_sku_cb(self):
        kw = self.sku_search_var.get().strip().lower()
        vals = [n for n in self._sku_names if not kw or kw in n.lower()]
        self.sku_cb["values"] = vals
        if self.sku_var.get() not in vals:
            self.sku_var.set(vals[0] if vals else "")

    def _sku_id_by_name(self, name: str) -> int | None:
        row = self.store.conn.execute("SELECT id FROM sku WHERE name=?", (name.strip(),)).fetchone()
        return int(row["id"]) if row else None

    def _qty(self) -> int | None:
        try:
            q = int(str(self.qty_var.get()).strip())
        except ValueError:
            messagebox.showinfo("數量", "數量要輸入整數。", parent=self.win)
            return None
        if q <= 0:
            messagebox.showinfo("數量", "數量要大於 0。", parent=self.win)
            return None
        return q

    def act_add_line(self):
        """訂單出庫確認：把「訂單號＋SKU＋數量」加進出庫單（沒有的訂單號自動建立）。"""
        order_no = self.order_var.get().strip()
        if not order_no:
            messagebox.showinfo("訂單號", "請先貼上／輸入訂單號。", parent=self.win)
            return
        name = self.sku_var.get().strip()
        sku_id = self._sku_id_by_name(name) if name else None
        if sku_id is None:
            messagebox.showinfo("SKU", "請先選擇 SKU（可用左邊的搜尋框過濾）。", parent=self.win)
            return
        qty = self._qty()
        if qty is None:
            return
        try:
            order = Q.add_order(self.store, order_no)
            info = next((r for r in Q.stock_rows(self.store) if r["id"] == sku_id), None)
            avail = info["available"] if info else 0
            if qty > avail and not messagebox.askyesno(
                    "可用庫存不足",
                    f"{name} 可用庫存只有 {avail} 件（現有 {info['stock']}、待出庫 {info['pending']}）。\n"
                    f"仍要加入 {qty} 件嗎？", parent=self.win):
                return
            Q.add_line(self.store, order["id"], sku_id, qty)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法加入", str(exc), parent=self.win)
            return
        self.qty_var.set("1")
        self.win._mutated("sync: 簡易版出庫單")
        self.win.status_var.set(f"已加入：訂單 {order_no}｜{name} × {qty}（已佔用可用庫存）")

    def _sel_line(self) -> dict | None:
        row = self.qo_table.selected()
        if not row:
            messagebox.showinfo("出庫單", "請先在明細表點選一列。", parent=self.win)
            return None
        return row

    def act_edit_line(self):
        row = self._sel_line()
        if not row:
            return
        from tkinter import simpledialog
        new = simpledialog.askinteger(
            "修改數量", f"{row['order_no']}｜{row['name']}\n新的數量：", parent=self.win,
            initialvalue=int(row["qty"]), minvalue=1, maxvalue=999999)
        if new is None:
            return
        try:
            Q.set_line_qty(self.store, row["id"], int(new))
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法修改", str(exc), parent=self.win)
            return
        self.win._mutated("sync: 簡易版出庫單")
        self.win.status_var.set(f"已改數量：{row['order_no']}｜{row['name']} → {new}")

    def act_del_line(self):
        row = self._sel_line()
        if not row:
            return
        if not messagebox.askyesno("刪除明細", f"刪除 {row['order_no']}｜{row['name']} × {row['qty']}？",
                                   parent=self.win):
            return
        try:
            Q.delete_line(self.store, row["id"])
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法刪除", str(exc), parent=self.win)
            return
        self.win._mutated("sync: 簡易版出庫單")
        self.win.status_var.set(f"已刪除明細：{row['order_no']}｜{row['name']}")

    def act_del_order(self):
        row = self.qo_table.selected()
        order_no = row["order_no"] if row else self.order_var.get().strip()
        if not order_no:
            messagebox.showinfo("刪除整張訂單", "請先在明細表點選該訂單的任一列（或在訂單號欄輸入）。",
                                parent=self.win)
            return
        o = Q.find_order(self.store, order_no)
        if not o:
            messagebox.showinfo("刪除整張訂單", f"找不到出庫單「{order_no}」。", parent=self.win)
            return
        lines = self.store.conn.execute(
            "SELECT COUNT(*) n FROM quick_order_line WHERE order_id=?", (o["id"],)).fetchone()["n"]
        if not messagebox.askyesno("刪除整張訂單",
                                   f"刪除訂單 {order_no}（{lines} 條明細）？整張單會移除。", parent=self.win):
            return
        try:
            Q.delete_order(self.store, o["id"])
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法刪除", str(exc), parent=self.win)
            return
        self.win._mutated("sync: 簡易版出庫單")
        self.win.status_var.set(f"已刪除整張訂單：{order_no}")

    def act_rename_order(self):
        row = self.qo_table.selected()
        old_no = row["order_no"] if row else self.order_var.get().strip()
        if not old_no:
            messagebox.showinfo("修改訂單號", "請先點選要改的明細（或在訂單號欄輸入）。", parent=self.win)
            return
        o = Q.find_order(self.store, old_no)
        if not o:
            messagebox.showinfo("修改訂單號", f"找不到出庫單「{old_no}」。", parent=self.win)
            return
        from tkinter import simpledialog
        new_no = simpledialog.askstring("修改訂單號", f"訂單 {old_no} 改成：", parent=self.win,
                                        initialvalue=old_no)
        if not new_no or new_no.strip() == old_no:
            return
        try:
            Q.rename_order(self.store, o["id"], new_no)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法修改", str(exc), parent=self.win)
            return
        self.order_var.set(new_no.strip())
        self.win._mutated("sync: 簡易版出庫單")
        self.win.status_var.set(f"已改訂單號：{old_no} → {new_no.strip()}")

    # ---------------------------------------------------------------- 總單／寄出
    def act_export_sum(self):
        s = Q.ship_summary(self.store)
        if not s["orders"]:
            messagebox.showinfo("出庫總單", "現在沒有待寄出的出庫單。", parent=self.win)
            return
        from . import excelio
        path = filedialog.asksaveasfilename(
            parent=self.win, title="儲存出庫總單", defaultextension=".xlsx",
            initialfile=f"出庫總單_{s['date']}.xlsx",
            initialdir=os.path.expanduser("~"), filetypes=[("Excel 活頁簿", "*.xlsx")])
        if not path:
            return
        try:
            rep = excelio.export_quick_ship_summary(path, self.store, s)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("匯出失敗", str(exc), parent=self.win)
            return
        self.win.status_var.set(f"已匯出出庫總單：{path}（{rep['lines']} 條明細、{rep['qty']} 件）")
        if messagebox.askyesno("匯出完成", f"已匯出出庫總單（{s['date']}）：\n{path}\n\n要現在打開嗎？",
                               parent=self.win):
            try:
                os.startfile(path)
            except Exception:
                pass

    def act_ship(self):
        s = Q.ship_summary(self.store)
        if not s["orders"]:
            messagebox.showinfo("確定寄出", "現在沒有待寄出的出庫單。", parent=self.win)
            return
        msg = (f"確定要寄出嗎？\n\n出庫日期：{s['date']}\n訂單：{s['orders']} 張"
               f"（{'、'.join(s['order_nos'][:6])}{'…' if len(s['order_nos']) > 6 else ''}）\n"
               f"明細：{s['lines']} 條、共 {s['total_qty']} 件\n\n"
               "按下確定後：現有庫存會扣掉這些數量，並留下一筆出貨記錄。")
        if s["short"]:
            msg += "\n\n⚠ 有 SKU 出庫後會變負的：" + "、".join(r["name"] for r in s["short"][:6])
        if not messagebox.askyesno("確定寄出", msg, parent=self.win):
            return
        try:
            rep = Q.ship(self.store)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法寄出", str(exc), parent=self.win)
            return
        self.win._mutated("sync: 簡易版確定寄出")
        self.nb.select(self.tab_ship)
        self.refresh_shipments()
        messagebox.showinfo(
            "已寄出",
            f"出貨單號：{rep['ship_no']}\n出貨時間：{rep['shipped_at']}\n"
            f"訂單 {rep['orders']} 張、{rep['lines']} 條明細、共 {rep['total_qty']} 件\n"
            "已從現有庫存扣除，出貨記錄已保存。", parent=self.win)

