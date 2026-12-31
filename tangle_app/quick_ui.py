"""簡易版 2.0 介面：小而緊湊的左右兩欄單頁（視窗最多佔螢幕一半）。

左欄 ① 最新盤點庫存（SKU／圖片／現有庫存，0 也列；未盤點可手動調整並留記錄）
右欄 ② 出庫單（貼訂單號＋SKU＋數量→出庫確認，佔用可用庫存）
     ③ 出庫總單（含日期，可切換「依訂單明細」／「依 SKU 匯總」）→ 匯出 Excel → 確定寄出
     ④ 出貨記錄　⑤ 手動調整記錄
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
SMALL_THUMB = (22, 22)


def _compact(table: DataTable):
    """縮小列高，讓小視窗裡塞得下更多列。"""
    try:
        table.tree.configure(style="Quick.Treeview")
    except Exception:  # noqa: BLE001
        pass
    return table


class AdjustStockDialog(BaseDialog):
    """手動調整某個 SKU 的現有庫存（寫一筆手動調整記錄）。"""

    def __init__(self, master, row: dict):
        super().__init__(master, "手動調整數量", "440x250")
        self.row = row
        self.make_footer()
        ttk.Label(self, padding=(14, 12, 14, 2), text=row["name"],
                  font=(FONT, 12, "bold")).pack(anchor="w")
        ttk.Label(self, padding=(14, 0), foreground="#555",
                  text=(f"系列：{row['series'] or '—'}｜最近盤點：{row['last_stocktake_date'] or '未盤點'}"
                        f"｜現有庫存：{row['stock']}")).pack(anchor="w")
        frm = ttk.Frame(self, padding=(14, 10))
        frm.pack(fill="x")
        ttk.Label(frm, text="調整成數量").grid(row=0, column=0, sticky="w", pady=5)
        self.qty_var = tk.StringVar(value=str(max(0, int(row["stock"]))))
        sp = ttk.Spinbox(frm, from_=0, to=999999, textvariable=self.qty_var, width=8)
        sp.grid(row=0, column=1, sticky="w", padx=8)
        sp.focus_set()
        sp.select_range(0, "end")
        ttk.Label(frm, text="原因（選填）").grid(row=1, column=0, sticky="w", pady=5)
        self.reason_var = tk.StringVar(value="" if row.get("counted") else "未盤點，先手動調整")
        ttk.Entry(frm, textvariable=self.reason_var, width=24).grid(row=1, column=1, sticky="w", padx=8)
        self.hint_var = tk.StringVar()
        ttk.Label(self, textvariable=self.hint_var, foreground="#0f766e", padding=(14, 2)).pack(anchor="w")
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
            self.hint_var.set(f"調整後 {new}（{'增加' if d > 0 else '減少'} {abs(d)} 件，會留一筆調整記錄）")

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


class QtyDialog(BaseDialog):
    """把 SKU 拖到右邊後，問這次要加入幾個。"""

    def __init__(self, master, row: dict):
        super().__init__(master, "加入訂單：輸入數量", "380x210")
        self.row = row
        self.make_footer()
        ttk.Label(self, padding=(14, 12, 14, 0), text=row["name"],
                  font=(FONT, 11, "bold")).pack(anchor="w")
        ttk.Label(self, padding=(14, 0), foreground="#555",
                  text=f"系列：{row['series'] or '—'}｜現有 {row['stock']}｜可用 {row['available']}"
                  ).pack(anchor="w")
        frm = ttk.Frame(self, padding=(14, 10))
        frm.pack(fill="x")
        ttk.Label(frm, text="數量").pack(side="left")
        self.qty_var = tk.StringVar(value="1")
        sp = ttk.Spinbox(frm, from_=1, to=99999, textvariable=self.qty_var, width=6)
        sp.pack(side="left", padx=6)
        sp.focus_set()
        sp.select_range(0, "end")
        self.hint_var = tk.StringVar()
        ttk.Label(self, textvariable=self.hint_var, foreground="#0f766e", padding=(14, 0)).pack(anchor="w")
        self.qty_var.trace_add("write", lambda *_: self._hint())
        self._hint()
        ttk.Button(self.footer, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(self.footer, text="加入訂單", command=self._ok).pack(side="right", padx=8)
        self.bind("<Return>", lambda e: self._ok())

    def _hint(self):
        try:
            q = int(str(self.qty_var.get()).strip())
        except ValueError:
            self.hint_var.set("請輸入整數")
            return
        if q <= 0:
            self.hint_var.set("要大於 0")
        elif q <= int(self.row["available"]):
            self.hint_var.set(f"可用足夠（剩 {int(self.row['available']) - q}）")
        else:
            self.hint_var.set(f"⚠ 超過可用庫存（可用只有 {self.row['available']}）")

    def _ok(self):
        try:
            q = int(str(self.qty_var.get()).strip())
        except ValueError:
            messagebox.showinfo("數量", "請輸入整數。", parent=self)
            return
        if q <= 0:
            messagebox.showinfo("數量", "數量要大於 0。", parent=self)
            return
        self.result = {"qty": q}
        self.destroy()


class QuickFrame(ttk.Frame):
    """簡易版主畫面（左右兩欄）。"""

    def __init__(self, master, win):
        super().__init__(master)
        self.win = win
        self.store = win.store
        self._cur: dict | None = None      # 目前正在輸入的訂單（訂單號→SKU 一列一列加，完成後才換下一張）
        self._skus: list[dict] = []
        self._sku_map: dict[str, str] = {}
        self._setup_style()
        self._build_header()
        pw = ttk.Panedwindow(self, orient="horizontal")
        pw.pack(fill="both", expand=True, padx=2, pady=1)
        left = ttk.Frame(pw)
        right = ttk.Frame(pw)
        pw.add(left, weight=1)
        pw.add(right, weight=1)
        self.pw = pw
        self._right = right
        self._drag = None
        self._drag_tip = None
        self._build_stock(left)
        self._build_orders(right)
        self.refresh()
        self.after(150, self._init_sash)

    def _init_sash(self):
        """左右欄一開始就差不多各半（左邊庫存表占 46%）。"""
        try:
            w = self.pw.winfo_width()
            if w > 200:
                self.pw.sashpos(0, int(w * 0.46))
        except Exception:  # noqa: BLE001
            pass

    def _setup_style(self):
        st = ttk.Style(self)
        try:
            st.configure("Quick.Treeview", font=(FONT, 9), rowheight=26)
            st.configure("Quick.Treeview.Heading", font=(FONT, 9, "bold"), padding=(2, 1))
            st.configure("Quick.TLabel", font=(FONT, 9), padding=(2, 0))
            st.configure("Quick.TButton", font=(FONT, 9), padding=(4, 2))
            st.configure("Quick.TNotebook.Tab", font=(FONT, 9), padding=(8, 3))
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 抬頭
    def _build_header(self):
        bar = ttk.Frame(self, padding=(6, 3, 6, 1))
        bar.pack(fill="x")
        ttk.Label(bar, text="Tangle 簡易版", style="Quick.TLabel",
                  font=(FONT, 11, "bold")).pack(side="left")
        self.head_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.head_var, foreground="#666",
                  style="Quick.TLabel").pack(side="left", padx=8)
        ttk.Button(bar, text="完整版 →", style="Quick.TButton",
                   command=lambda: self.win.set_mode("full")).pack(side="right")

    # ---------------------------------------------------------------- ① 庫存
    def _build_stock(self, parent):
        box = ttk.LabelFrame(parent, text=" ① 最新盤點庫存（黃底＝未盤點） ", padding=(4, 2))
        box.pack(fill="both", expand=True)
        bar = ttk.Frame(box)
        bar.pack(fill="x")
        ttk.Label(bar, text="搜尋", style="Quick.TLabel").pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search_var, width=6).pack(side="left", padx=2)
        self.search_var.trace_add("write", lambda *_: self.refresh_stock())
        ttk.Label(bar, text="品牌", style="Quick.TLabel").pack(side="left", padx=(2, 0))
        self.f_brand_var = tk.StringVar(value="全部")
        self.f_brand_cb = ttk.Combobox(bar, textvariable=self.f_brand_var, state="readonly", width=7,
                                       values=["全部"])
        self.f_brand_cb.pack(side="left", padx=2)
        self.f_brand_cb.bind("<<ComboboxSelected>>", lambda e: self._on_filter_brand())
        ttk.Label(bar, text="系列", style="Quick.TLabel").pack(side="left")
        self.f_series_var = tk.StringVar(value="全部")
        self.f_series_cb = ttk.Combobox(bar, textvariable=self.f_series_var, state="readonly", width=8,
                                        values=["全部"])
        self.f_series_cb.pack(side="left", padx=2)
        self.f_series_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_stock())

        bar2 = ttk.Frame(box)
        bar2.pack(fill="x")
        self.filter_var = tk.StringVar(value="全部")
        cb = ttk.Combobox(bar2, textvariable=self.filter_var, state="readonly", width=7,
                          values=["全部", "未盤點", "已盤點", "缺貨0"])
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_stock())
        ttk.Button(bar2, text="調整數量…", style="Quick.TButton",
                   command=self.act_adjust).pack(side="left", padx=3)
        self.stock_sum = tk.StringVar()
        ttk.Label(box, textvariable=self.stock_sum, foreground="#0f766e",
                  style="Quick.TLabel").pack(anchor="w")
        cols = [("pic", "圖", 34, "center"), ("name", "SKU", 110, "w"), ("series", "系列", 48, "w"),
                ("stock", "現有", 34, "center"), ("avail", "可用", 34, "center"),
                ("date", "最近盤點", 56, "center")]
        self.stock_table = _compact(DataTable(box, cols, height=14, show_tree=True))
        self.stock_table.pack(fill="both", expand=True, pady=(1, 0))
        self.stock_table.enable_gestures(on_double=lambda r: self.act_adjust())
        # 拖曳：左鍵按住庫存列的 SKU → 拖到右邊欄放開 → 問數量後加入目前訂單
        self.stock_table.tree.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.stock_table.tree.bind("<B1-Motion>", self._drag_move, add="+")
        self.stock_table.tree.bind("<ButtonRelease-1>", self._drag_end, add="+")

    def refresh_stock(self):
        rows = Q.stock_rows(self.store)
        self._skus = rows
        kw = self.search_var.get().strip().lower()
        flt = self.filter_var.get()
        fb, fs = self.f_brand_var.get(), self.f_series_var.get()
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
            if fb != "全部" and (r["brand"] or "") != fb:
                continue
            if fs != "全部" and (r["series"] or "") != fs:
                continue
            if flt == "未盤點" and r["counted"]:
                continue
            if flt == "已盤點" and not r["counted"]:
                continue
            if flt == "缺貨0" and r["stock"] > 0:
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
                        "date": (r["last_stocktake_date"][5:] if r["last_stocktake_date"] else "未盤點"),
                        "image_url": r["image_url"], "tags": tuple(tags)})
        self.stock_table.set_rows(out, image_resolver=lambda r: self.win.photo(r["image_url"], SMALL_THUMB))
        self.stock_sum.set(f"共 {len(rows)} SKU｜未盤點 {n_unc}｜庫存0：{n_zero}")

    def _load_filter_options(self):
        """左欄的「品牌」「系列」下拉：品牌全部 → 系列列出所有系列；選了品牌 → 只列該品牌的系列。"""
        rows = self._skus or Q.stock_rows(self.store)
        brands = sorted({r["brand"] for r in rows if r["brand"]}, key=lambda b: (b != "Tangle", b))
        vals = ["全部"] + brands
        self.f_brand_cb["values"] = vals
        if self.f_brand_var.get() not in vals:
            self.f_brand_var.set("全部")
        self._on_filter_brand(keep_series=True)

    def _on_filter_brand(self, keep_series: bool = False):
        b = self.f_brand_var.get()
        rows = self._skus or Q.stock_rows(self.store)
        series = sorted({r["series"] for r in rows
                         if r["series"] and (b == "全部" or (r["brand"] or "") == b)})
        vals = ["全部"] + series
        self.f_series_cb["values"] = vals
        if not keep_series or self.f_series_var.get() not in vals:
            self.f_series_var.set("全部")
        if not keep_series:
            self.refresh_stock()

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

    # ---------------------------------------------------------------- 右欄：出庫
    def _build_orders(self, parent):
        sbar = ttk.Frame(parent, padding=(4, 2, 4, 0))
        sbar.pack(fill="x")
        self.save_var = tk.StringVar(value="")
        ttk.Label(sbar, textvariable=self.save_var, foreground="#666",
                  style="Quick.TLabel").pack(side="left")
        self.btn_save = ttk.Button(sbar, text="保存（上傳雲端）", style="Quick.TButton",
                                   command=self.act_save)
        self.btn_save.pack(side="right")
        nb = ttk.Notebook(parent, style="Quick.TNotebook")
        nb.pack(fill="both", expand=True)
        self.nb = nb
        self.tab_qo = ttk.Frame(nb)
        self.tab_sum = ttk.Frame(nb)
        self.tab_ship = ttk.Frame(nb)
        self.tab_adj = ttk.Frame(nb)
        nb.add(self.tab_qo, text=" ② 出庫單 ")
        nb.add(self.tab_sum, text=" ③ 總單／寄出 ")
        nb.add(self.tab_ship, text=" ④ 出貨記錄 ")
        nb.add(self.tab_adj, text=" ⑤ 調整記錄 ")
        self._build_qo_tab()
        self._build_sum_tab()
        self._build_ship_tab()
        self._build_adj_tab()

    def _build_qo_tab(self):
        p = self.tab_qo
        r1 = ttk.Frame(p, padding=(4, 4, 4, 0))
        r1.pack(fill="x")
        ttk.Label(r1, text="訂單號", style="Quick.TLabel").pack(side="left")
        self.order_var = tk.StringVar()
        self.order_cb = ttk.Combobox(r1, textvariable=self.order_var, width=18)
        self.order_cb.pack(side="left", padx=2)
        self.order_cb.bind("<Return>", lambda e: self.act_start_order())
        self.btn_start = ttk.Button(r1, text="開始訂單", style="Quick.TButton",
                                    command=self.act_start_order)
        self.btn_start.pack(side="left", padx=2)
        self.btn_finish = ttk.Button(r1, text="完成訂單", style="Quick.TButton",
                                     command=self.act_finish_order)
        self.btn_finish.pack(side="left", padx=2)
        self.cur_var = tk.StringVar()      # 編輯狀態（畫面用訂單號欄反灰＋按鈕灰顯表示，這裡只留給狀態判斷）

        r2 = ttk.Frame(p, padding=(4, 2, 4, 0))
        r2.pack(fill="x")
        ttk.Label(r2, text="品牌", style="Quick.TLabel").pack(side="left")
        self.brand_var = tk.StringVar()
        self.brand_cb = ttk.Combobox(r2, textvariable=self.brand_var, width=8, state="readonly")
        self.brand_cb.pack(side="left", padx=2)
        self.brand_cb.bind("<<ComboboxSelected>>", lambda e: self._on_brand_change())
        ttk.Label(r2, text="系列", style="Quick.TLabel").pack(side="left", padx=(4, 0))
        self.series_var = tk.StringVar()
        self.series_cb = ttk.Combobox(r2, textvariable=self.series_var, width=10, state="readonly")
        self.series_cb.pack(side="left", padx=2)
        self.series_cb.bind("<<ComboboxSelected>>", lambda e: self._on_series_change())

        r3 = ttk.Frame(p, padding=(4, 2, 4, 0))
        r3.pack(fill="x")
        ttk.Label(r3, text="SKU", style="Quick.TLabel").pack(side="left")
        self.sku_var = tk.StringVar()
        self.sku_cb = ttk.Combobox(r3, textvariable=self.sku_var, width=14, state="readonly")
        self.sku_cb.pack(side="left", padx=2)
        ttk.Label(r3, text="數量", style="Quick.TLabel").pack(side="left", padx=(4, 0))
        self.qty_var = tk.StringVar(value="1")
        self.qty_spin = ttk.Spinbox(r3, from_=1, to=99999, textvariable=self.qty_var, width=4)
        self.qty_spin.pack(side="left", padx=2)
        self.btn_add_sku = ttk.Button(r3, text="＋ 增加 SKU", style="Quick.TButton",
                                      command=self.act_add_line)
        self.btn_add_sku.pack(side="left", padx=2)

        r4 = ttk.Frame(p, padding=(4, 2, 4, 0))
        r4.pack(fill="x")
        ttk.Button(r4, text="改數量", style="Quick.TButton", command=self.act_edit_line).pack(side="left")
        ttk.Button(r4, text="刪明細", style="Quick.TButton", command=self.act_del_line).pack(side="left", padx=3)
        ttk.Button(r4, text="刪整單", style="Quick.TButton", command=self.act_del_order).pack(side="left")
        ttk.Button(r4, text="改單號", style="Quick.TButton", command=self.act_rename_order).pack(side="left", padx=3)
        self.orders_sum = tk.StringVar()
        ttk.Label(r4, textvariable=self.orders_sum, foreground="#0f766e",
                  style="Quick.TLabel").pack(side="right")

        cols = [("order_no", "訂單號", 116, "w"), ("name", "SKU", 122, "w"),
                ("qty", "數量", 34, "center"), ("avail", "可用", 38, "center")]
        self.qo_table = _compact(DataTable(p, cols, height=6))
        self.qo_table.pack(fill="both", expand=True, padx=4, pady=(2, 4))

    def _build_sum_tab(self):
        p = self.tab_sum
        bar = ttk.Frame(p, padding=(4, 4, 4, 0))
        bar.pack(fill="x")
        self.sum_head = tk.StringVar()
        ttk.Label(bar, textvariable=self.sum_head, style="Quick.TLabel").pack(side="left")
        ttk.Button(bar, text="確定寄出", style="Quick.TButton",
                   command=self.act_ship).pack(side="right")
        ttk.Button(bar, text="匯出Excel", style="Quick.TButton",
                   command=self.act_export_sum).pack(side="right", padx=3)

        bar2 = ttk.Frame(p, padding=(4, 1, 4, 0))
        bar2.pack(fill="x")
        self.sum_mode = tk.StringVar(value="detail")
        ttk.Radiobutton(bar2, text="依訂單明細", value="detail", variable=self.sum_mode,
                        command=self.refresh_summary, style="Quick.TRadiobutton").pack(side="left")
        ttk.Radiobutton(bar2, text="依 SKU 匯總", value="sku", variable=self.sum_mode,
                        command=self.refresh_summary, style="Quick.TRadiobutton").pack(side="left", padx=4)
        self.sum_warn = tk.StringVar()
        ttk.Label(bar2, textvariable=self.sum_warn, foreground="#B3261E",
                  style="Quick.TLabel").pack(side="right")

        cols = [("c1", "訂單號", 104, "w"), ("name", "SKU", 116, "w"), ("c2", "數量", 32, "center"),
                ("c3", "", 44, "center"), ("c4", "", 38, "center"), ("c5", "", 40, "center")]
        self.sum_table = _compact(DataTable(p, cols, height=12))
        self.sum_table.pack(fill="both", expand=True, padx=4, pady=(2, 4))

    def _build_ship_tab(self):
        p = self.tab_ship
        cols = [("ship_no", "出貨單號", 90, "w"), ("shipped_at", "出貨時間", 112, "center"),
                ("orders", "單", 26, "center"), ("qty", "件數", 36, "center"),
                ("order_nos", "訂單號", 180, "w")]
        self.ship_table = _compact(DataTable(p, cols, height=5, on_select=self._on_ship_select))
        self.ship_table.pack(fill="both", expand=True, padx=4, pady=(4, 1))
        cols2 = [("order_no", "訂單號", 100, "w"), ("name", "SKU", 150, "w"), ("qty", "數量", 36, "center")]
        self.ship_detail_table = _compact(DataTable(p, cols2, height=5))
        self.ship_detail_table.pack(fill="both", expand=True, padx=4, pady=(1, 4))

    def _build_adj_tab(self):
        p = self.tab_adj
        cols = [("ts", "時間", 112, "center"), ("name", "SKU", 140, "w"),
                ("qty", "調整", 38, "center"), ("note", "原因／備註", 190, "w")]
        self.adj_table = _compact(DataTable(p, cols, height=12))
        self.adj_table.pack(fill="both", expand=True, padx=4, pady=4)

    # ---------------------------------------------------------------- 更新
    def refresh(self):
        self.head_var.set(f"{datetime.now().strftime('%m-%d %H:%M')}｜待寄出 "
                          f"{Q.ship_summary(self.store)['orders']} 張")
        self._skus = Q.stock_rows(self.store)
        self._load_filter_options()
        self.refresh_stock()
        self.refresh_orders()
        self.refresh_summary()
        self.refresh_shipments()
        self.refresh_adjust_log()

    def refresh_orders(self):
        self._load_skus()
        orders = Q.pending_orders(self.store)
        self.order_cb["values"] = [o["order_no"] for o in orders]
        if self._cur is not None and not any(o["id"] == self._cur["id"] for o in orders):
            self._cur = None          # 這張單被刪掉或已寄出 → 結束編輯狀態
        lines = Q.pending_lines(self.store)
        out = []
        for ln in lines:
            tags = ("bad",) if ln["available"] < ln["qty"] else ()
            out.append({"iid": str(ln["id"]), "order_no": ln["order_no"], "name": ln["name"],
                        "qty": ln["qty"], "avail": ln["available"], "tags": tags,
                        "id": ln["id"], "order_id": ln["order_id"], "sku_id": ln["sku_id"]})
        self.qo_table.set_rows(out)
        self.orders_sum.set(f"{len(orders)}張／{len(lines)}條／{sum(l['qty'] for l in lines)}件")
        self._apply_order_state()

    def _apply_order_state(self):
        """還沒按「開始訂單」／已按「完成訂單」→ 品牌/系列/SKU/增加 SKU 都不能用、訂單號可以輸入。"""
        editing = self._cur is not None
        for w in (self.brand_cb, self.series_cb, self.sku_cb, self.qty_spin, self.btn_add_sku):
            w.state(["!disabled"] if editing else ["disabled"])
        self.order_cb.state(["disabled"] if editing else ["!disabled"])
        self.btn_start.state(["disabled"] if editing else ["!disabled"])
        self.btn_finish.state(["!disabled"] if editing else ["disabled"])
        if editing:
            self.order_var.set(self._cur["order_no"])
            self.cur_var.set(f"編輯中：{self._cur['order_no']}")
        else:
            self.cur_var.set("")

    # ------------------------------------------------- 品牌 → 系列 → SKU 連動
    def _load_skus(self):
        self._skus = Q.stock_rows(self.store)
        brands = sorted({r["brand"] for r in self._skus if r["brand"]},
                        key=lambda b: (b != "Tangle", b))
        self.brand_cb["values"] = brands
        if self.brand_var.get() not in brands:
            self.brand_var.set(brands[0] if brands else "")
        self._on_brand_change()

    def _on_brand_change(self):
        brand = self.brand_var.get()
        series = sorted({r["series"] for r in self._skus if r["brand"] == brand and r["series"]})
        self.series_cb["values"] = series
        if self.series_var.get() not in series:
            self.series_var.set(series[0] if series else "")
        self._on_series_change()

    def _on_series_change(self):
        brand, series = self.brand_var.get(), self.series_var.get()
        labels: list[str] = []
        self._sku_map = {}
        for r in self._skus:
            if r["brand"] != brand or r["series"] != series:
                continue
            name = r["name"]
            short = name[len(series) + 1:] if series and name.startswith(series + "-") else name
            labels.append(short)
            self._sku_map[short] = name
        self.sku_cb["values"] = labels
        if self.sku_var.get() not in labels:
            self.sku_var.set(labels[0] if labels else "")

    def refresh_summary(self):
        s = Q.ship_summary(self.store)
        self.sum_head.set(f"出庫日期 {s['date']}｜{s['orders']}張 {s['lines']}條 {s['total_qty']}件")
        if self.sum_mode.get() == "sku":
            rows = [{"iid": str(r["sku_id"]), "c1": "現有 " + str(r["stock"]), "name": r["name"],
                     "c2": r["qty"], "c3": "→ " + str(r["after"]), "c4": "不足" if r["short"] else "OK",
                     "c5": r["series"], "tags": ("bad",) if r["short"] else ("ok",)}
                    for r in s["by_sku"]]
        else:
            rows = [{"iid": str(i), "c1": d["order_no"], "name": d["name"], "c2": d["qty"],
                     "c3": d["series"], "c4": "", "c5": ""}
                    for i, d in enumerate(s["detail"])]
        self.sum_table.set_rows(rows)
        if s["short"]:
            self.sum_warn.set("⚠ 不足：" + "、".join(r["name"] for r in s["short"][:3]))
        else:
            self.sum_warn.set("")

    def refresh_shipments(self):
        rows = []
        for s in Q.shipments(self.store):
            rows.append({"iid": s["ship_no"], "ship_no": s["ship_no"], "shipped_at": s["shipped_at"],
                         "orders": s["orders"], "qty": s["qty"],
                         "order_nos": "、".join(s["order_nos"])})
        self.ship_table.set_rows(rows)
        if rows:
            kids = self.ship_table.tree.get_children()
            keep = self.ship_table.tree.selection()
            iid = keep[0] if keep and keep[0] in kids else kids[0]
            self.ship_table.tree.selection_set(iid)
            self._on_ship_select(self.ship_table.row(iid))
        else:
            self.ship_detail_table.set_rows([])

    def _on_ship_select(self, row):
        if not row:
            return
        self.ship_detail_table.set_rows([
            {"iid": f"{i}", "order_no": d["order_no"], "name": d["name"], "qty": d["qty"]}
            for i, d in enumerate(Q.shipment_lines(self.store, row["ship_no"]))])

    def refresh_adjust_log(self):
        self.adj_table.set_rows([
            {"iid": str(i), "ts": r["ts"], "name": r["name"],
             "qty": f"{int(r['qty']):+d}", "note": r["note"] or ""}
            for i, r in enumerate(Q.adjust_log(self.store))])

    # ---------------------------------------------------------------- 保存
    def act_save(self):
        """按下「保存」：把資料庫上傳到雲端，成功跳「資料已保存」。"""
        cloud = getattr(self.win, "cloud", None)
        if cloud is None or not cloud.enabled:
            messagebox.showinfo("保存", "尚未啟用雲端同步（完整版 → 設定 → 雲端同步設定）。", parent=self.win)
            return
        if cloud.readonly:
            messagebox.showinfo("保存", "目前是唯讀模式（其他電腦正在編輯），這台不能上傳。", parent=self.win)
            return
        self.btn_save.state(["disabled"])
        self.save_var.set("正在上傳…")
        self.win.status_var.set("正在上傳到雲端…")

        def done(rep):
            self.win.after(0, lambda: self._after_save(rep))

        cloud.push_async("sync: 簡易版手動保存", on_done=done)

    def _after_save(self, rep):
        try:
            self.btn_save.state(["!disabled"])
        except Exception:  # noqa: BLE001
            pass
        act = (rep or {}).get("action")
        if act == "pushed":
            t = datetime.now().strftime("%H:%M:%S")
            self.save_var.set(f"已保存 {t}")
            self.win.status_var.set(f"已保存到雲端（commit {rep.get('commit', '')}）")
            messagebox.showinfo("資料已保存", f"資料已上傳到雲端（{t}）。", parent=self.win)
        elif act == "conflict":
            self.save_var.set("上傳衝突")
            messagebox.showwarning(
                "保存失敗", "雲端剛被其他電腦更新，這次沒有上傳。\n"
                "請重新開啟程式（會先下載雲端最新版）再試。", parent=self.win)
        else:
            self.save_var.set("保存失敗")
            messagebox.showwarning("保存失敗", f"上傳失敗：{rep.get('reason') or act}", parent=self.win)

    # ---------------------------------------------------------------- 拖曳 SKU 到右欄
    def _drag_start(self, event):
        self._drag = None
        iid = self.stock_table.tree.identify_row(event.y)
        row = self.stock_table.row(iid) if iid else None
        if row:
            self._drag = {"row": row, "x": event.x_root, "y": event.y_root, "moved": False}

    def _drag_move(self, event):
        d = self._drag
        if not d:
            return
        if not d["moved"] and abs(event.x_root - d["x"]) + abs(event.y_root - d["y"]) < 8:
            return
        d["moved"] = True
        if self._drag_tip is None:
            self._drag_tip = tk.Toplevel(self)
            self._drag_tip.overrideredirect(True)
            try:
                self._drag_tip.attributes("-topmost", True)
            except Exception:  # noqa: BLE001
                pass
            ttk.Label(self._drag_tip, text=f"{d['row']['name']} → 右邊加入訂單",
                      style="Quick.TLabel", background="#0f766e", foreground="white",
                      padding=(6, 2)).pack()
        self._drag_tip.geometry(f"+{event.x_root + 14}+{event.y_root + 14}")

    def _inside_right(self, widget) -> bool:
        w = widget
        while w is not None and w is not self and w is not self.win:
            if w is self._right:
                return True
            w = getattr(w, "master", None)
        return False

    def _over_right(self, x_root: int, y_root: int) -> bool:
        """滑鼠放開的位置是不是在右邊欄（用座標判斷，比 winfo_containing 準）。"""
        try:
            rx, ry = self._right.winfo_rootx(), self._right.winfo_rooty()
            rw, rh = self._right.winfo_width(), self._right.winfo_height()
        except Exception:  # noqa: BLE001
            return False
        return rx <= x_root <= rx + rw and ry <= y_root <= ry + rh

    def _drag_end(self, event):
        d, tip = self._drag, self._drag_tip
        self._drag, self._drag_tip = None, None
        if tip is not None:
            try:
                tip.destroy()
            except Exception:  # noqa: BLE001
                pass
        if not d or not d["moved"]:
            return
        if not self._over_right(event.x_root, event.y_root):
            self.win.status_var.set("已取消拖曳（要放到右邊欄才會加入訂單）")
            return
        if self._cur is None:
            messagebox.showinfo("加入訂單",
                                f"要把「{d['row']['name']}」加入訂單，請先在右邊輸入訂單號並按「開始訂單」。",
                                parent=self.win)
            return
        row = d["row"]
        info = next((r for r in self._skus if r["id"] == row["id"]), row)
        res = QtyDialog(self.win, info).show()
        if not res:
            return
        self._add_to_current(info["id"], info["name"], int(res["qty"]))

    # ---------------------------------------------------------------- 出庫單操作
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

    def act_start_order(self):
        """輸入訂單號 → 開始訂單（一張一張來；按「完成訂單」後才能輸入下一張）。"""
        if self._cur is not None:
            messagebox.showinfo("訂單編輯中",
                                f"訂單 {self._cur['order_no']} 還在編輯。\n"
                                "加完 SKU 後按「完成訂單」，才可以輸入下一張訂單號。", parent=self.win)
            return
        no = self.order_var.get().strip()
        if not no:
            messagebox.showinfo("訂單號", "請先貼上／輸入訂單號。", parent=self.win)
            return
        try:
            order = Q.add_order(self.store, no)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("訂單號", str(exc), parent=self.win)
            return
        self._cur = {"id": order["id"], "order_no": order["order_no"]}
        self.refresh_orders()
        self.win.status_var.set(
            f"訂單 {order['order_no']}：請依序選 品牌 → 系列 → SKU → 數量，按「＋ 增加 SKU」"
            "（可以一直加到這張單完成）")

    def act_finish_order(self):
        """這張訂單的 SKU 都加完了 → 才能輸入下一張訂單號。"""
        if self._cur is None:
            return
        oid, no = self._cur["id"], self._cur["order_no"]
        row = self.store.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(qty),0) q FROM quick_order_line WHERE order_id=?",
            (oid,)).fetchone()
        if not row["n"]:
            if messagebox.askyesno("還沒有 SKU",
                                   f"訂單 {no} 還沒有任何 SKU 明細。\n要刪除這張空訂單嗎？",
                                   parent=self.win):
                try:
                    Q.delete_order(self.store, oid)
                except Exception as exc:  # noqa: BLE001
                    messagebox.showwarning("無法刪除", str(exc), parent=self.win)
                    return
                self._cur = None
                self.order_var.set("")
                self.refresh_orders()
            return
        self._cur = None
        self.order_var.set("")
        self.refresh_orders()
        self.win.status_var.set(f"訂單 {no} 已完成（{row['n']} 個 SKU／{row['q']} 件）。"
                                "可以輸入下一張訂單號，或到③總單／寄出")

    def _add_to_current(self, sku_id: int, name: str, qty: int) -> bool:
        """把 SKU＋數量加進「編輯中」的那張訂單（佔用可用庫存）。"""
        if self._cur is None:
            messagebox.showinfo("增加 SKU", "請先輸入訂單號並按「開始訂單」。", parent=self.win)
            return False
        info = next((r for r in self._skus if r["id"] == sku_id), None)
        avail = int(info["available"]) if info else 0
        if qty > avail and not messagebox.askyesno(
                "可用庫存不足",
                f"{name} 可用庫存只有 {avail} 件（現有 {info['stock']}、待出 {info['pending']}）。\n"
                f"仍要加入 {qty} 件嗎？", parent=self.win):
            return False
        try:
            Q.add_line(self.store, self._cur["id"], sku_id, qty)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("無法加入", str(exc), parent=self.win)
            return False
        self.win._mutated("sync: 簡易版出庫單")
        self.win.status_var.set(
            f"已加入：訂單 {self._cur['order_no']}｜{name} × {qty}。"
            "可再拖曳或選下一個 SKU，或按「完成訂單」")
        return True

    def act_add_line(self):
        """＋ 增加 SKU：把目前選的 品牌→系列→SKU ＋數量 加進「編輯中」的那張訂單。"""
        if self._cur is None:
            messagebox.showinfo("增加 SKU", "請先輸入訂單號並按「開始訂單」。", parent=self.win)
            return
        short = self.sku_var.get().strip()
        name = self._sku_map.get(short, "")
        sku_id = self._sku_id_by_name(name) if name else None
        if sku_id is None:
            messagebox.showinfo("SKU", "請先選 品牌 → 系列 → SKU（或直接從左邊拖曳 SKU 過來）。",
                                parent=self.win)
            return
        qty = self._qty()
        if qty is None:
            return
        if self._add_to_current(sku_id, name, qty):
            self.qty_var.set("1")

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
            messagebox.showinfo("刪整單", "請先在明細表點選該訂單的任一列（或在訂單號欄輸入）。", parent=self.win)
            return
        o = Q.find_order(self.store, order_no)
        if not o:
            messagebox.showinfo("刪整單", f"找不到出庫單「{order_no}」。", parent=self.win)
            return
        lines = self.store.conn.execute(
            "SELECT COUNT(*) n FROM quick_order_line WHERE order_id=?", (o["id"],)).fetchone()["n"]
        if not messagebox.askyesno("刪除整張訂單", f"刪除訂單 {order_no}（{lines} 條明細）？", parent=self.win):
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
            messagebox.showinfo("改單號", "請先點選要改的明細（或在訂單號欄輸入）。", parent=self.win)
            return
        o = Q.find_order(self.store, old_no)
        if not o:
            messagebox.showinfo("改單號", f"找不到出庫單「{old_no}」。", parent=self.win)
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
        self._cur = None
        self.order_var.set("")
        self.win._mutated("sync: 簡易版確定寄出")
        self.nb.select(self.tab_ship)
        self.refresh_shipments()
        messagebox.showinfo(
            "已寄出",
            f"出貨單號：{rep['ship_no']}\n出貨時間：{rep['shipped_at']}\n"
            f"訂單 {rep['orders']} 張、{rep['lines']} 條明細、共 {rep['total_qty']} 件\n"
            "已從現有庫存扣除，出貨記錄已保存。", parent=self.win)
