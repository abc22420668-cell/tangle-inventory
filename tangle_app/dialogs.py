"""對話框：匯入預覽、採購單、盤點、SKU 編輯。"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from . import normalize as nz
from . import sku_images as SI
from .db import now_str
from datetime import datetime

from .excelio import FIELD_LABEL, export_stocktake_day, export_stocktake_inventory

LABEL_KIND = {
    "inventory": "初始庫存",
    "orders": "訂單（已安排／預購）",
    "purchase": "採購單（含集運單號）",
    "stocktake": "盤點",
    "shipment": "每日出貨",
    "arrival": "採購到貨",
    "unknown": "無法判斷",
}


class BaseDialog(tk.Toplevel):
    def __init__(self, master, title: str, size="760x560"):
        super().__init__(master)
        self.title(title)
        self.geometry(size)
        self.transient(master)
        self.result = None
        self.resizable(True, True)
        self.grab_set()
        self.footer = None
        self.after(30, self._place)

    def make_footer(self, padding=(12, 8)):
        """先保留底部動作列空間（要在其他 widget 之前呼叫），內容再多也不會被擠出畫面。"""
        self.footer = ttk.Frame(self, padding=padding)
        self.footer.pack(side="bottom", fill="x")
        return self.footer

    def show(self):
        self.wait_window()
        return self.result

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        x = (self.winfo_screenwidth() - w) // 2
        y = (self.winfo_screenheight() - h) // 3
        self.geometry(f"+{x}+{y}")

    def _place(self):
        """置中，並確保整個視窗（含底部按鈕）不超出螢幕。"""
        try:
            self.update_idletasks()
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            w, h = self.winfo_width(), self.winfo_height()
            nw, nh = min(w, sw - 60), min(h, sh - 90)
            if (nw, nh) != (w, h):
                self.geometry(f"{nw}x{nh}")
                self.update_idletasks()
                w, h = self.winfo_width(), self.winfo_height()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 3)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass


class ImportPreviewDialog(BaseDialog):
    """匯入前預覽：顯示自動辨識結果與前幾列，避免匯錯檔。"""

    def __init__(self, master, path: str, sheet: dict, action: str):
        super().__init__(master, "匯入預覽", "880x620")
        self.make_footer()
        self.path = path
        self.sheet = sheet
        self.action = action
        pad = {"padx": 10, "pady": 4}

        info = ttk.LabelFrame(self, text="檔案資訊")
        info.pack(fill="x", **pad)
        rows = [
            ("檔名", os.path.basename(path)),
            ("工作表", sheet["sheet"]),
            ("表頭列", f"第 {sheet['header_row']} 列"),
            ("資料列數", str(len(sheet["rows"]))),
            ("自動判斷類型", LABEL_KIND.get(sheet["kind"], sheet["kind"])),
            ("欄位對應", "、".join(f"{FIELD_LABEL.get(k, k)}→第{v + 1}欄"
                                 for k, v in sorted(sheet["columns"].items(), key=lambda x: x[1]))),
        ]
        for i, (k, v) in enumerate(rows):
            ttk.Label(info, text=k, width=12, font=("", 9, "bold")).grid(row=i, column=0, sticky="w", padx=8, pady=2)
            ttk.Label(info, text=v, wraplength=700).grid(row=i, column=1, sticky="w", padx=8, pady=2)

        opt = ttk.LabelFrame(self, text="匯入選項")
        opt.pack(fill="x", **pad)
        self.kind_var = tk.StringVar(value="ALLOCATED")
        self.reset_var = tk.BooleanVar(value=False)
        self.label_var = tk.StringVar(value=os.path.splitext(os.path.basename(path))[0])
        if action == "orders":
            ttk.Label(opt, text="這是哪一種訂單？").grid(row=0, column=0, sticky="w", padx=8, pady=4)
            ttk.Radiobutton(opt, text="已安排訂單（會從庫存扣除）", value="ALLOCATED",
                            variable=self.kind_var).grid(row=0, column=1, sticky="w")
            ttk.Radiobutton(opt, text="預購訂單（計算採購需求）", value="PREORDER",
                            variable=self.kind_var).grid(row=0, column=2, sticky="w")
        elif action == "inventory":
            ttk.Checkbutton(opt, text="重設初始庫存（先清除舊的初始庫存紀錄）",
                            variable=self.reset_var).grid(row=0, column=0, columnspan=2, sticky="w", padx=8, pady=4)
        elif action == "stocktake":
            ttk.Label(opt, text="盤點批次標籤").grid(row=0, column=0, sticky="w", padx=8, pady=4)
            ttk.Entry(opt, textvariable=self.label_var, width=40).grid(row=0, column=1, sticky="w")
        elif action == "arrival":
            self.allow_unordered_var = tk.BooleanVar(value=False)
            ttk.Label(
                opt, justify="left", wraplength=780,
                text=("用「集運單號＋SKU」對應採購單：相符 → 現有庫存 +數量、在途 −數量（可分次到貨）。\n"
                      "對不上採購單的列 → 列為錯誤，不計入庫存（下方可勾選例外）。"),
            ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=4)
            ttk.Checkbutton(opt, text="允許沒有採購單的到貨（仍計入現有庫存，會標記為無採購單）",
                            variable=self.allow_unordered_var).grid(
                row=1, column=0, columnspan=3, sticky="w", padx=8, pady=2)
        elif action == "shipment":
            ttk.Label(
                opt, justify="left", wraplength=780,
                text=("會用「訂單號＋SKU」與『訂單已鎖』逐筆比對：\n"
                      "・比對相符 → 實扣現有庫存一次（同一訂單＋SKU 再匯入不會重複扣）\n"
                      "・訂單號不在已安排訂單、或 SKU 不符 → 列為錯誤，不扣庫存\n"
                      "・數量超過鎖定量 → 照扣，但標記「超出鎖定量」"),
            ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=4)
            ttk.Separator(opt, orient="horizontal").grid(row=1, column=0, columnspan=3, sticky="ew", pady=6)
            ttk.Label(opt, text="同一次也匯入「到貨表」（選填）").grid(
                row=2, column=0, sticky="w", padx=8)
            self.arrival_var = tk.StringVar(value="")
            ttk.Entry(opt, textvariable=self.arrival_var, width=48, state="readonly").grid(
                row=2, column=1, sticky="w", padx=6)
            ttk.Button(opt, text="選擇檔案…", command=self._pick_arrival).grid(row=2, column=2, padx=4)
            ttk.Label(opt, foreground="#666",
                      text="到貨會同時：現有庫存 +數量、在途 −數量").grid(
                row=3, column=1, columnspan=2, sticky="w", padx=6)
        else:
            ttk.Label(opt, text="採購單會依「集運單號 + SKU」彙總，重複匯入不會重複計入。").grid(
                row=0, column=0, sticky="w", padx=8, pady=4)

        prev = ttk.LabelFrame(self, text="前 8 列預覽")
        prev.pack(fill="both", expand=True, **pad)
        cols = list(sheet["columns"].keys())
        tree = ttk.Treeview(prev, columns=cols, show="headings", height=8)
        for c in cols:
            tree.heading(c, text=FIELD_LABEL.get(c, c))
            tree.column(c, width=180, anchor="w")
        for rec in sheet["rows"][:8]:
            tree.insert("", "end", values=[str(rec.get(c, "") or "")[:60] for c in cols])
        tree.pack(fill="both", expand=True, padx=6, pady=6)

        warn = ""
        if sheet["kind"] in ("unknown",) or (action != "stocktake" and sheet["kind"] != action):
            warn = f"注意：自動判斷為「{LABEL_KIND.get(sheet['kind'])}」，與你選擇的匯入動作不同，請確認。"
        if sheet.get("warnings"):
            warn += " " + " ".join(sheet["warnings"])
        if warn:
            ttk.Label(self, text=warn, foreground="#B00020", wraplength=820).pack(fill="x", padx=10)

        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="開始匯入", command=self._ok).pack(side="right", padx=8)

    def _pick_arrival(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="選擇到貨表（集運單號／SKU／數量）",
            filetypes=[("Excel 活頁簿", "*.xlsx *.xlsm"), ("所有檔案", "*.*")])
        if path:
            self.arrival_var.set(path)

    def _ok(self):
        if len(self.sheet["rows"]) == 0:
            messagebox.showwarning("沒有資料", "這個檔案沒有可匯入的資料列。", parent=self)
            return
        self.result = {
            "kind": self.kind_var.get(),
            "reset": self.reset_var.get(),
            "label": self.label_var.get().strip(),
            "arrival_path": self.arrival_var.get().strip() if hasattr(self, "arrival_var") else "",
            "allow_unordered": bool(getattr(self, "allow_unordered_var", tk.BooleanVar(value=False)).get()),
        }
        self.destroy()


class PurchaseDialog(BaseDialog):
    """建立採購單：以集運單號彙總採購 SKU 數量。"""

    def __init__(self, master, store, preset: dict | None = None):
        super().__init__(master, "建立採購單", "900x620")
        self.make_footer()
        self.store = store
        self.lines: dict[int, int] = {}
        self.sku_map: dict[str, int] = {}
        pad = {"padx": 10, "pady": 4}

        head = ttk.LabelFrame(self, text="採購單資訊")
        head.pack(fill="x", **pad)
        ttk.Label(head, text="集運單號").grid(row=0, column=0, sticky="w", padx=8, pady=6)
        self.cons_var = tk.StringVar()
        ttk.Entry(head, textvariable=self.cons_var, width=32).grid(row=0, column=1, sticky="w")
        ttk.Label(head, text="（必填，同一集運單號的 SKU 會歸在同一張採購單）").grid(
            row=0, column=2, sticky="w")
        self.receive_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(head, text="建立時即標記為已到貨（同時寫入庫存）",
                        variable=self.receive_var).grid(row=1, column=1, columnspan=2, sticky="w", pady=4)

        add = ttk.LabelFrame(self, text="加入明細")
        add.pack(fill="x", **pad)
        self.sku_var = tk.StringVar()
        names = [f"{r['code']} {r['name']}" for r in store.overview()]
        self.combo = ttk.Combobox(add, textvariable=self.sku_var, values=names, width=52, state="readonly")
        self.combo.grid(row=0, column=0, padx=8, pady=6)
        ttk.Label(add, text="數量").grid(row=0, column=1)
        self.qty_var = tk.StringVar(value="1")
        ttk.Entry(add, textvariable=self.qty_var, width=8).grid(row=0, column=2, padx=6)
        ttk.Button(add, text="加入", command=self._add).grid(row=0, column=3, padx=4)
        ttk.Button(add, text="帶入建議採購量", command=self._fill_suggest).grid(row=0, column=4, padx=4)
        ttk.Button(add, text="清除明細", command=self._clear).grid(row=0, column=5, padx=4)

        body = ttk.LabelFrame(self, text="採購明細")
        body.pack(fill="both", expand=True, **pad)
        cols = ("code", "name", "qty", "suggest")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", height=12)
        for c, t, w in (("code", "SKU代碼", 80), ("name", "SKU名稱", 360),
                        ("qty", "採購數量", 100), ("suggest", "系統建議", 100)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center" if c != "name" else "w")
        self.tree.pack(side="left", fill="both", expand=True, padx=6, pady=6)
        ttk.Scrollbar(body, orient="vertical", command=self.tree.yview).pack(side="left", fill="y")
        ttk.Button(body, text="移除所選", command=self._remove).pack(side="bottom", padx=6, pady=6)

        self.total_var = tk.StringVar(value="合計 0 件 / 0 種")
        ttk.Label(self, textvariable=self.total_var).pack(fill="x", padx=12)
        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="建立採購單", command=self._ok).pack(side="right", padx=8)

        self._sku_rows = store.overview()
        self._by_label = {f"{r['code']} {r['name']}": r["id"] for r in self._sku_rows}
        self._suggest = {r["sku_id"]: r["suggest"] for r in store.purchase_need()}
        if preset:
            for sku_id, qty in preset.items():
                self.lines[sku_id] = qty
            self._render()

    # --
    def _add(self):
        label = self.sku_var.get()
        if not label:
            messagebox.showinfo("請選擇 SKU", "請先從清單選擇 SKU。", parent=self)
            return
        try:
            qty = int(self.qty_var.get())
        except ValueError:
            messagebox.showerror("數量錯誤", "數量必須是整數。", parent=self)
            return
        if qty <= 0:
            messagebox.showerror("數量錯誤", "數量必須大於 0。", parent=self)
            return
        sku_id = self._by_label[label]
        self.lines[sku_id] = self.lines.get(sku_id, 0) + qty
        self._render()

    def _fill_suggest(self):
        added = 0
        for r in self.store.purchase_need():
            if r["suggest"] > 0 and self.lines.get(r["sku_id"], 0) < r["suggest"]:
                self.lines[r["sku_id"]] = r["suggest"]
                added += 1
        self._render()
        if added == 0:
            messagebox.showinfo("沒有建議", "目前沒有需要採購的 SKU（建議採購量皆為 0）。", parent=self)

    def _clear(self):
        self.lines.clear()
        self._render()

    def _remove(self):
        for iid in self.tree.selection():
            self.lines.pop(int(iid), None)
        self._render()

    def _render(self):
        self.tree.delete(*self.tree.get_children())
        names = {r["id"]: (r["code"], r["name"]) for r in self._sku_rows}
        for sku_id, qty in sorted(self.lines.items()):
            code, name = names.get(sku_id, ("?", "?"))
            self.tree.insert("", "end", iid=str(sku_id), values=(code, name, qty,
                                                                self._suggest.get(sku_id, 0)))
        self.total_var.set(f"合計 {sum(self.lines.values())} 件 / {len(self.lines)} 種")

    def _ok(self):
        cons = self.cons_var.get().strip()
        if not cons:
            messagebox.showerror("缺少集運單號", "請填寫集運單號。", parent=self)
            return
        if not self.lines:
            messagebox.showerror("沒有明細", "請至少加入一筆採購 SKU。", parent=self)
            return
        self.result = {"consolidation_no": cons, "items": list(self.lines.items()),
                       "receive": self.receive_var.get()}
        self.destroy()


class StocktakeDialog(BaseDialog):
    """手動盤點：輸入盤點時間與各 SKU 實盤數量。"""

    def __init__(self, master, store):
        super().__init__(master, "手動盤點", "900x620")
        self.make_footer()
        self.store = store
        self.lines: dict[int, int] = {}
        pad = {"padx": 10, "pady": 4}

        head = ttk.LabelFrame(self, text="盤點資訊")
        head.pack(fill="x", **pad)
        ttk.Label(head, text="盤點時間").grid(row=0, column=0, sticky="w", padx=8, pady=6)
        self.ts_var = tk.StringVar(value=now_str())
        ttk.Entry(head, textvariable=self.ts_var, width=24).grid(row=0, column=1, sticky="w")
        ttk.Label(head, text="批次標籤").grid(row=0, column=2, sticky="w", padx=8)
        self.label_var = tk.StringVar(value="每週盤點 " + now_str()[:10])
        ttk.Entry(head, textvariable=self.label_var, width=28).grid(row=0, column=3, sticky="w")

        add = ttk.LabelFrame(self, text="輸入盤點數量")
        add.pack(fill="x", **pad)
        self.sku_var = tk.StringVar()
        rows = store.overview()
        self._by_label = {f"{r['code']} {r['name']}": r["id"] for r in rows}
        self._balances = {r["id"]: r["stock"] for r in rows}
        self._names = {r["id"]: (r["code"], r["name"]) for r in rows}
        self.combo = ttk.Combobox(add, textvariable=self.sku_var, values=list(self._by_label),
                                  width=52, state="readonly")
        self.combo.grid(row=0, column=0, padx=8, pady=6)
        ttk.Label(add, text="實盤數量").grid(row=0, column=1)
        self.qty_var = tk.StringVar(value="0")
        ttk.Entry(add, textvariable=self.qty_var, width=8).grid(row=0, column=2, padx=6)
        ttk.Button(add, text="加入", command=self._add).grid(row=0, column=3, padx=4)
        ttk.Button(add, text="帶入全部 SKU（以帳面為初值）", command=self._fill_all).grid(
            row=0, column=4, padx=4)
        ttk.Button(add, text="清除", command=self._clear).grid(row=0, column=5, padx=4)

        body = ttk.LabelFrame(self, text="盤點明細（差異會自動記錄）")
        body.pack(fill="both", expand=True, **pad)
        cols = ("code", "name", "book", "counted", "diff")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", height=12)
        for c, t, w in (("code", "SKU代碼", 80), ("name", "SKU名稱", 340),
                        ("book", "帳面", 90), ("counted", "盤點", 90), ("diff", "差異", 90)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center" if c != "name" else "w")
        self.tree.tag_configure("diff", background="#FFF2CC")
        self.tree.pack(side="left", fill="both", expand=True, padx=6, pady=6)
        ttk.Scrollbar(body, orient="vertical", command=self.tree.yview).pack(side="left", fill="y")

        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="套用盤點", command=self._ok).pack(side="right", padx=8)

    def _add(self):
        label = self.sku_var.get()
        if not label:
            return
        try:
            qty = int(self.qty_var.get())
        except ValueError:
            messagebox.showerror("數量錯誤", "盤點數量必須是整數。", parent=self)
            return
        self.lines[self._by_label[label]] = qty
        self._render()

    def _fill_all(self):
        for sku_id, bal in self._balances.items():
            self.lines[sku_id] = bal
        self._render()

    def _clear(self):
        self.lines.clear()
        self._render()

    def _render(self):
        self.tree.delete(*self.tree.get_children())
        for sku_id, counted in sorted(self.lines.items()):
            code, name = self._names.get(sku_id, ("?", "?"))
            book = self._balances.get(sku_id, 0)
            diff = counted - book
            self.tree.insert("", "end", iid=str(sku_id), values=(code, name, book, counted, diff),
                             tags=("diff",) if diff else ())

    def _ok(self):
        if not self.lines:
            messagebox.showerror("沒有明細", "請至少輸入一個 SKU 的盤點數量。", parent=self)
            return
        label = self.label_var.get().strip() or ("盤點 " + self.ts_var.get())
        self.result = {"ts": self.ts_var.get().strip(), "label": label,
                       "items": list(self.lines.items())}
        self.destroy()


class SkuEditDialog(BaseDialog):
    """編輯 SKU ／ 新增 SKU：名稱、系列、品牌、條形碼、圖片連結、備註。"""

    def __init__(self, master, store, sku_id: int | None = None, barcode: str = ""):
        super().__init__(master, "編輯 SKU" if sku_id else "新增 SKU", "740x580")
        self.store = store
        self.sku_id = sku_id
        self.saved_id = sku_id
        self.result = None
        self._mode = "edit" if sku_id else "new"
        self._bcs: list[str] = []
        self._orig_bcs: list[str] = []
        self.make_footer()
        self._build()
        self._reload(barcode=barcode)

    # ---------------------------------------------------------------- 版面
    def _build(self):
        form = ttk.Frame(self, padding=(18, 12))
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        pad = {"padx": (0, 8), "pady": 5}

        ttk.Label(form, text="SKU 代碼").grid(row=0, column=0, sticky="w", **pad)
        self.code_var = tk.StringVar()
        ttk.Label(form, textvariable=self.code_var, font=("", 10, "bold")).grid(
            row=0, column=1, sticky="w", pady=5)

        ttk.Label(form, text="SKU 名稱 *").grid(row=1, column=0, sticky="w", **pad)
        self.name_var = tk.StringVar()
        self.name_entry = ttk.Entry(form, textvariable=self.name_var, width=46)
        self.name_entry.grid(row=1, column=1, sticky="ew", pady=5)

        ttk.Label(form, text="系列").grid(row=2, column=0, sticky="w", **pad)
        self.series_var = tk.StringVar()
        ttk.Combobox(form, textvariable=self.series_var, width=24,
                     values=self._values("series")).grid(row=2, column=1, sticky="w", pady=5)

        ttk.Label(form, text="品牌").grid(row=3, column=0, sticky="w", **pad)
        self.brand_var = tk.StringVar()
        ttk.Combobox(form, textvariable=self.brand_var, width=24,
                     values=self._values("brand")).grid(row=3, column=1, sticky="w", pady=5)
        ttk.Label(form, text="（品牌留空＝不列入採購需求；Tangle 商品請填 Tangle，新品牌直接打名稱）",
                  foreground="#666").grid(row=4, column=1, sticky="w")

        ttk.Label(form, text="條形碼").grid(row=5, column=0, sticky="nw", **pad)
        bf = ttk.Frame(form)
        bf.grid(row=5, column=1, sticky="ew", pady=5)
        self.bc_list = tk.Listbox(bf, height=4, font=("Microsoft JhengHei UI", 10),
                                  activestyle="none", exportselection=False)
        self.bc_list.pack(fill="x")
        row = ttk.Frame(bf)
        row.pack(fill="x", pady=(4, 0))
        self.bc_var = tk.StringVar()
        bc_ent = ttk.Entry(row, textvariable=self.bc_var, width=24)
        bc_ent.pack(side="left")
        bc_ent.bind("<Return>", lambda e: self._bc_add())
        ttk.Button(row, text="加入條形碼", command=self._bc_add).pack(side="left", padx=4)
        ttk.Button(row, text="移除選取的條形碼", command=self._bc_remove).pack(side="left", padx=2)
        ttk.Label(bf, text="用掃描槍掃一次或手動貼上，按「加入條形碼」；按「儲存」才寫入。",
                  foreground="#666").pack(anchor="w", pady=(3, 0))

        ttk.Label(form, text="圖片連結").grid(row=6, column=0, sticky="w", **pad)
        self.url_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.url_var, width=46).grid(row=6, column=1, sticky="ew", pady=5)

        ttk.Label(form, text="備註").grid(row=7, column=0, sticky="w", **pad)
        self.note_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.note_var, width=46).grid(row=7, column=1, sticky="ew", pady=5)

        self.hint_var = tk.StringVar(value="")
        ttk.Label(form, textvariable=self.hint_var, foreground="#0f766e",
                  wraplength=660, justify="left").grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))

        bar = self.footer
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="儲存", command=self._save).pack(side="right", padx=8)
        self.btn_new = ttk.Button(bar, text="＋ 新增 SKU", command=self._switch_new)
        self.btn_new.pack(side="left")
        self.btn_label = ttk.Label(bar, foreground="#666", text="")
        self.btn_label.pack(side="left", padx=8)

    def _values(self, col: str) -> list[str]:
        rows = self.store.conn.execute(
            f"SELECT DISTINCT {col} v FROM sku WHERE {col} IS NOT NULL AND {col}<>'' ORDER BY 1"
        ).fetchall()
        return ["Tangle"] + [r["v"] for r in rows if r["v"] != "Tangle"]

    # ---------------------------------------------------------------- 載入
    def _reload(self, barcode: str = "", new: bool = False):
        self.hint_var.set("")
        if new or not self.sku_id:
            self._mode = "new"
            self.title("新增 SKU")
            self.code_var.set("（自動編號）")
            self.name_var.set("")
            self.series_var.set("")
            self.brand_var.set("Tangle")
            self.url_var.set("")
            self.note_var.set("")
            self._bcs, self._orig_bcs = [], []
            self.btn_new.state(["disabled"])
            self.btn_label.configure(text="目前是新增模式：填好資料按「儲存」就會建立新 SKU")
            self.name_entry.focus_set()
        else:
            row = self.store.conn.execute("SELECT * FROM sku WHERE id=?", (self.sku_id,)).fetchone()
            if row is None:
                return
            self._mode = "edit"
            self.title("編輯 SKU")
            self.code_var.set(row["code"])
            self.name_var.set(row["name"])
            self.series_var.set(row["series"] or "")
            self.brand_var.set(row["brand"] or "")
            self.url_var.set(row["image_url"] or "")
            self.note_var.set(row["note"] or "")
            self._orig_bcs = self.store.barcodes_of(self.sku_id)
            self._bcs = list(self._orig_bcs)
            self.btn_new.state(["!disabled"])
            self.btn_label.configure(text=f"編輯中：{row['code']}（按「＋ 新增 SKU」改為建立新的一筆）")
        if barcode:
            self._bc_add(barcode)
        self._refresh_bc()

    def _switch_new(self):
        self._reload(new=True)

    def _refresh_bc(self):
        self.bc_list.delete(0, "end")
        for bc in self._bcs:
            self.bc_list.insert("end", bc)

    def _bc_add(self, value: str | None = None):
        raw = self.bc_var.get() if value is None else value
        try:
            bc = nz.normalize_barcode(raw)
        except Exception:
            bc = str(raw or "").strip()
        if not bc:
            return
        if len(bc) < 4:
            messagebox.showinfo("條形碼", f"條形碼太短，可能掃錯了：{raw}", parent=self)
            return
        if bc in self._bcs:
            self.bc_var.set("")
            return
        other = self.store.sku_by_barcode(bc)
        if other is not None and other["id"] != self.sku_id:
            if not messagebox.askyesno(
                    "條形碼已屬於別的 SKU",
                    f"條形碼 {bc} 目前屬於 {other['code']} {other['name']}。\n"
                    "要改綁到這個 SKU 嗎？（儲存後生效）", parent=self):
                return
        self._bcs.append(bc)
        self.bc_var.set("")
        self._refresh_bc()

    def _bc_remove(self):
        sel = list(self.bc_list.curselection())
        if not sel:
            messagebox.showinfo("移除條形碼", "請先在清單選一個條形碼。", parent=self)
            return
        for idx in sorted(sel, reverse=True):
            del self._bcs[idx]
        self._refresh_bc()

    # ---------------------------------------------------------------- 儲存
    def _sync_from_form(self):
        self.name_var.set(self.name_var.get().strip())
        self.series_var.set(self.series_var.get().strip())
        self.brand_var.set(self.brand_var.get().strip())

    def _save(self):
        self._sync_from_form()
        name = self.name_var.get()
        if not name:
            messagebox.showerror("SKU 名稱", "SKU 名稱不可空白。", parent=self)
            return
        brand = self.brand_var.get()
        series = self.series_var.get()
        url = self.url_var.get().strip()
        note = self.note_var.get().strip()

        if self._mode == "new":
            dup = self.store.conn.execute(
                "SELECT id, code, name FROM sku WHERE norm_name=?", (nz.norm(name),)).fetchone()
            if dup is not None:
                if not messagebox.askyesno(
                        "已有相同 SKU",
                        f"資料庫已經有同名 SKU：{dup['code']} {dup['name']}\n\n"
                        "要改成編輯那一筆（把上面的資料與條形碼存到它）嗎？\n"
                        "選「否」可以回去改名稱。", parent=self):
                    return
                self.sku_id = dup["id"]
                self.saved_id = dup["id"]
                self._orig_bcs = self.store.barcodes_of(self.sku_id)
                self._mode = "edit"
            else:
                new_id = self.store.create_sku(name, brand=brand or None, series=series or None,
                                               image_url=url or None, note=note or None)
                self.sku_id = new_id
                self.saved_id = new_id
                self._orig_bcs = []
                self._mode = "edit"
                self._sync_barcodes(new_id)
                row = self.store.conn.execute(
                    "SELECT code, name FROM sku WHERE id=?", (new_id,)).fetchone()
                self.result = True
                self._reload()
                self.hint_var.set(
                    f"✓ 已新增 SKU：{row['code']} {row['name']}（條形碼 {len(self._bcs)} 個）。"
                    "視窗保持開啟，可以繼續加條碼或按「關閉」。")
                return

        # 編輯既有 SKU
        self.store.update_sku(self.sku_id, name=name, brand=brand, series=series,
                              image_url=url, note=note)
        self._sync_barcodes(self.sku_id)
        self.result = True
        self._reload()
        self.hint_var.set(f"✓ 已儲存 {self.code_var.get()}（條形碼 {len(self._bcs)} 個）")

    def _sync_barcodes(self, sku_id: int):
        for bc in self._bcs:
            if self.store.sku_by_barcode(bc) is None:
                try:
                    self.store.set_barcode(bc, sku_id, source="manual")
                except ValueError:
                    pass
        for bc in self._orig_bcs:
            if bc not in self._bcs:
                self.store.remove_barcode(bc)
        self._orig_bcs = list(self._bcs)


class ShipmentResultDialog(BaseDialog):
    """每日出貨匯入結果：成功／重複／錯誤／超出鎖定量 分段列出。"""

    def __init__(self, master, rep: dict):
        super().__init__(master, "每日出貨匯入結果", "900x600")
        self.make_footer()
        head = ttk.Frame(self, padding=(12, 10))
        head.pack(fill="x")
        arr = rep.get("arrival") or {}
        extra = ""
        if arr:
            extra = (
                f"\n同時到貨（現有庫存 +／在途 −）：{arr.get('ok', 0)} 筆／{arr.get('qty', 0)} 件"
                f"\n到貨錯誤：{len(arr.get('errors', []))} 筆"
                f"\n超出採購量（仍照收）：{len(arr.get('overs', []))} 筆")
        ttk.Label(
            head, justify="left", font=("", 10, "bold"),
            text=(f"已扣現有庫存：{rep['ok']} 筆／{rep['qty']} 件（已出貨計數歸零）\n"
                  f"其中對上鎖定並解除：{rep.get('matched', rep['ok'])} 筆\n"
                  f"未匹配（照扣，訂單不在未出貨清單）：{len(rep.get('unmatched', []))} 筆\n"
                  f"重複（已扣過，未再扣）：{rep['dup']} 筆\n"
                  f"略過（非 Tangle／無法對應）：{len(rep['errors'])} 筆\n"
                  f"超出鎖定量（仍照扣，已標記）：{len(rep['overs'])} 筆" + extra),
        ).pack(anchor="w")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=12, pady=6)
        cols = ("type", "order_no", "sku", "qty", "reason")
        tree = ttk.Treeview(body, columns=cols, show="headings", height=16)
        for key, title, width in (("type", "類別", 110), ("order_no", "訂單號", 150),
                                  ("sku", "出貨表 SKU", 260), ("qty", "數量", 70),
                                  ("reason", "說明", 300)):
            tree.heading(key, text=title)
            tree.column(key, width=width, anchor="center" if key == "qty" else "w")
        tree.tag_configure("err", foreground="#C00000")
        tree.tag_configure("dup", foreground="#8A6D00")
        tree.tag_configure("over", foreground="#7A4B00")
        for e in rep["errors"]:
            tree.insert("", "end", values=("錯誤（未扣）", e["order_no"], e["raw_sku"],
                                           e["qty"], e["reason"]), tags=("err",))
        for d in rep["duplicates"]:
            tree.insert("", "end", values=("重複（未扣）", d["order_no"], d["raw_sku"],
                                           d["qty"], d["reason"]), tags=("dup",))
        for u in rep.get("unmatched", []):
            tree.insert("", "end", values=("出貨·未匹配(照扣)", u.get("order_no", ""),
                                           u.get("raw_sku", ""), u.get("qty", ""),
                                           u.get("reason", "")), tags=("over",))
        if arr:
            for o in arr.get("overs", []):
                tree.insert("", "end", values=("到貨·超出採購量", o.get("consolidation_no", ""),
                                               o.get("raw_sku", ""), o.get("qty", ""),
                                               f"超出採購量 {o.get('over', 0)} 件（已照收）"),
                            tags=("over",))
            for e in arr.get("errors", []):
                tree.insert("", "end", values=("到貨·錯誤（未計入）", e.get("consolidation_no", ""),
                                               e.get("raw_sku", ""), e.get("qty", ""),
                                               e.get("reason", "")), tags=("err",))
        for o in rep["overs"]:
            tree.insert("", "end", values=("超出鎖定量", o["order_no"], o["raw_sku"], o["qty"],
                                           f"鎖定 {o['locked']} 件，超出 {o['over']} 件（已照扣）"),
                        tags=("over",))
        tree.pack(side="left", fill="both", expand=True)
        ttk.Scrollbar(body, orient="vertical", command=tree.yview).pack(side="left", fill="y")

        bar = self.footer
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")


class CloudSettingsDialog(BaseDialog):
    """GitHub 雲端同步設定（repo / 分支 / token）。"""

    def __init__(self, master, cloud):
        super().__init__(master, "雲端同步設定（GitHub）", "760x460")
        self.cloud = cloud
        from .cloud import GitHubClient

        pad = {"padx": 12, "pady": 6}
        ttk.Label(
            self, justify="left", wraplength=720,
            text=("資料庫會放在你指定的 GitHub 私有 repo，各辦公室開程式時自動下載最新版，\n"
                  "並以「編輯鎖」確保同一時間只有一台在改資料，避免互相覆蓋。\n"
                  "Token 只存在本機，不會寫進 repo。建議用 fine-grained PAT，\n"
                  "權限只給該資料庫 repo 的 Contents: Read and write。"),
            foreground="#444").grid(row=0, column=0, columnspan=2, sticky="w", **pad)

        self.enabled_var = tk.BooleanVar(value=bool(cloud.cfg.get("enabled")))
        ttk.Checkbutton(self, text="啟用雲端同步", variable=self.enabled_var).grid(
            row=1, column=1, sticky="w", **pad)

        self.repo_var = tk.StringVar(value=cloud.cfg.get("repo", ""))
        self.branch_var = tk.StringVar(value=cloud.cfg.get("branch", "main"))
        self.token_var = tk.StringVar(value=cloud.cfg.get("token", ""))
        ttk.Label(self, text="Repo（owner/name）").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(self, textvariable=self.repo_var, width=48).grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(self, text="分支").grid(row=3, column=0, sticky="w", **pad)
        ttk.Entry(self, textvariable=self.branch_var, width=20).grid(row=3, column=1, sticky="w", **pad)
        ttk.Label(self, text="存取 token").grid(row=4, column=0, sticky="w", **pad)
        ttk.Entry(self, textvariable=self.token_var, width=48, show="•").grid(row=4, column=1, sticky="w", **pad)

        self.result_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.result_var, foreground="#0A5", wraplength=700).grid(
            row=5, column=0, columnspan=2, sticky="w", **pad)

        bar = ttk.Frame(self)
        bar.grid(row=6, column=0, columnspan=2, pady=14)
        ttk.Button(bar, text="測試連線", command=self._test).pack(side="left", padx=6)
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(bar, text="儲存", command=self._save).pack(side="right", padx=6)

    def _test(self):
        from .cloud import CloudError, GitHubClient
        try:
            info = GitHubClient(self.repo_var.get().strip(), self.token_var.get().strip(),
                                self.branch_var.get().strip() or "main").test()
        except CloudError as exc:
            self.result_var.set(f"✗ {exc}")
            return
        self.result_var.set(
            f"✓ 連線成功：{info['full_name']}"
            f"｜私有 repo：{'是' if info['private'] else '否'}"
            f"｜可寫入：{'是' if info['can_push'] else '否（只能讀取）'}")

    def _save(self):
        if self.enabled_var.get() and not (self.repo_var.get().strip() and self.token_var.get().strip()):
            messagebox.showerror("資料不完整", "啟用同步時必須填 repo 與 token。", parent=self)
            return
        self.result = {"enabled": self.enabled_var.get(), "repo": self.repo_var.get().strip(),
                       "branch": self.branch_var.get().strip() or "main",
                       "token": self.token_var.get().strip()}
        self.destroy()


class PasswordDialog(BaseDialog):
    """第一次使用（或換密碼後）解鎖雲端同步。"""

    def __init__(self, master, blob: dict, retry: bool = False):
        super().__init__(master, "啟用雲端同步", "560x300")
        self.blob = blob
        self.result = None
        pad = {"padx": 16, "pady": 8}
        ttk.Label(self, text="Tangle 庫存／採購管理系統", font=("", 12, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", **pad)
        ttk.Label(
            self, justify="left", wraplength=500,
            text=("第一次使用需要輸入公司共用密碼，才能連上雲端資料庫。\n"
                  "（只要輸入一次，之後開啟程式會自動同步）"),
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=16)

        ttk.Label(self, text="共用密碼").grid(row=2, column=0, sticky="w", **pad)
        self.pwd_var = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.pwd_var, show="•", width=34)
        self.entry.grid(row=2, column=1, sticky="w", **pad)
        self.entry.focus_set()

        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text="顯示密碼", variable=self.show_var,
                        command=lambda: self.entry.configure(show="" if self.show_var.get() else "•")
                        ).grid(row=3, column=1, sticky="w", padx=16)

        self.msg_var = tk.StringVar(value="密碼錯誤，請再試一次" if retry else "")
        ttk.Label(self, textvariable=self.msg_var, foreground="#C00000").grid(
            row=4, column=0, columnspan=2, sticky="w", padx=16, pady=(6, 0))

        bar = ttk.Frame(self)
        bar.grid(row=5, column=0, columnspan=2, pady=14)
        ttk.Button(bar, text="結束程式", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="確定", command=self._ok).pack(side="right", padx=8)
        self.bind("<Return>", lambda e: self._ok())

    def _ok(self):
        from .keyblob import KeyError_, open_blob
        pwd = self.pwd_var.get()
        if not pwd:
            self.msg_var.set("請輸入密碼")
            return
        try:
            data = open_blob(self.blob, pwd)
        except KeyError_ as exc:
            self.msg_var.set(str(exc))
            self.pwd_var.set("")
            return
        self.result = data
        self.destroy()


def toast(widget, text: str, ms: int = 1400):
    """在父視窗底部浮出短暫提示（例如「已複製訂單號」）。"""
    try:
        top = tk.Toplevel(widget)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        frame = tk.Frame(top, bg="#222831", padx=14, pady=8)
        frame.pack()
        tk.Label(frame, text=text, bg="#222831", fg="#F2F2F2",
                 font=("", 10)).pack()
        top.update_idletasks()
        pw, ph = widget.winfo_width(), widget.winfo_height()
        x = widget.winfo_rootx() + max(0, (pw - top.winfo_width()) // 2)
        y = widget.winfo_rooty() + ph - top.winfo_height() - 60
        top.geometry(f"+{x}+{y}")
        top.after(ms, top.destroy)
        return top
    except Exception:
        return None


LIGHT_COLOR = {"green": "#2E7D32", "yellow": "#F9A825", "red": "#C62828"}
LIGHT_TEXT = {"green": "庫存足夠", "yellow": "在途可補", "red": "庫存不足"}
LIGHT_TAG = {"green": "ok", "yellow": "wait", "red": "bad"}   # 對應 DataTable 的底色 tag


class OrderSkusDialog(BaseDialog):
    """雙擊訂單號：看這張訂單所有 SKU 的需求量、庫存是否足夠（綠／黃／紅燈）。"""

    def __init__(self, master, store, order_no: str):
        from .ui import DataTable
        from .store import ORDER_KIND_TEXT
        detail = store.order_detail(order_no)
        super().__init__(master, f"訂單明細 — {order_no}", "940x560")
        self.make_footer()
        self._center()

        head = ttk.Frame(self, padding=(14, 10))
        head.pack(fill="x")
        color = LIGHT_COLOR[detail["light"]]
        top_line = ttk.Frame(head)
        top_line.pack(anchor="w", fill="x")
        tk.Label(top_line, text="●", fg=color, font=("", 20, "bold")).pack(side="left")
        ttk.Label(top_line, text=f"{order_no}", font=("", 14, "bold")).pack(side="left", padx=(6, 10))
        ttk.Label(top_line, text=detail["light_text"], foreground=color,
                  font=("", 11, "bold")).pack(side="left")
        when = []
        if detail["placed_at"]:
            when.append(f"成立時間 {detail['placed_at']}")
        if detail["due_at"]:
            when.append(f"過期時間 {detail['due_at']}")
        if when:
            ttk.Label(head, text="　｜　".join(when), foreground="#555").pack(anchor="w", pady=(4, 0))
        kind_text = ORDER_KIND_TEXT.get(detail["lines"][0]["kind"], "") if detail["lines"] else ""
        ttk.Label(head, text=f"類型：{kind_text}　｜　共 {len(detail['lines'])} 個 SKU　｜"
                             f"{sum(x['need'] for x in detail['lines'])} 件",
                  foreground="#555").pack(anchor="w", pady=(2, 0))

        cols = [("light_text", "判定", 100, "center"), ("code", "代碼", 70, "center"),
                ("name", "SKU 名稱", 215, "w"), ("need", "此訂單需要", 90, "center"),
                ("stock", "現有庫存", 80, "center"), ("in_transit", "在途", 60, "center"),
                ("shortage", "還缺", 60, "center"), ("raw_sku", "原始 SKU", 170, "w")]
        self.table = DataTable(self, cols, height=8)
        self.table.pack(fill="both", expand=True, padx=14, pady=(4, 8))
        self.table.set_rows([{
            "iid": f"{ln['code']}|{ln['raw_sku']}",
            "light_text": LIGHT_TEXT[ln["light"]],
            "code": ln["code"], "name": ln["name"], "need": ln["need"], "stock": ln["stock"],
            "in_transit": ln["in_transit"], "shortage": ln["shortage"] or "",
            "raw_sku": ln["raw_sku"], "tags": (LIGHT_TAG[ln["light"]],),
        } for ln in detail["lines"]])

        bar = self.footer
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="複製訂單號", command=lambda: (
            self.clipboard_clear(), self.clipboard_append(order_no),
            toast(self, f"已複製訂單號 {order_no}"))).pack(side="right", padx=(0, 8))
        ttk.Label(bar, text="綠＝現有庫存足夠　黃＝不足但在途可補　紅＝不足且沒有在途",
                  foreground="#555").pack(side="left")


class LockBreakdownDialog(BaseDialog):
    """訂單已鎖明細：已安排／未安排／預購各鎖幾件，以及逐筆尚未出貨的訂單。"""

    def __init__(self, master, store, sku_row):
        from .ui import DataTable
        from .store import ORDER_KIND_TEXT
        super().__init__(master, f"訂單已鎖明細 — {sku_row['name']}", "1000x620")
        self.make_footer()
        self._center()
        info = store.locked_breakdown(sku_row["id"])

        head = ttk.Frame(self, padding=(12, 10))
        head.pack(fill="x")
        ttk.Label(head, text=sku_row["name"], font=("", 13, "bold")).pack(anchor="w")
        ttk.Label(
            head, justify="left",
            text=(f"現有庫存 {sku_row['stock']}　已出貨 {sku_row['shipped']}"
                  f"　訂單已鎖合計 {info['total']}\n"
                  f"整倉可用（現有庫存 − 已安排+未安排 − 已出貨）"
                  f"= {sku_row['available']}　｜預購需求 = {sku_row.get('preorder_demand', 0)}"),
        ).pack(anchor="w", pady=(4, 0))

        cards = ttk.Frame(self, padding=(12, 2))
        cards.pack(fill="x")
        for i, (label, val) in enumerate((("已安排訂單", info["allocated"]),
                                          ("未安排訂單", info["pending"]),
                                          ("預購訂單", info["preorder"]),
                                          ("訂單已鎖合計", info["total"]))):
            box = ttk.Frame(cards, relief="groove", padding=(16, 6))
            box.grid(row=0, column=i, padx=(0, 10), sticky="w")
            ttk.Label(box, text=label).pack(anchor="w")
            ttk.Label(box, text=str(val), font=("", 16, "bold")).pack(anchor="w")

        cols = [("order_no", "訂單號", 165, "w"), ("kind_text", "類型", 70, "center"),
                ("raw_sku", "原始 SKU", 250, "w"), ("qty", "訂單數量", 70, "center"),
                ("shipped", "已出貨", 60, "center"), ("locked", "剩餘鎖定", 70, "center"),
                ("placed_at", "成立時間", 135, "center"), ("due_at", "過期時間", 135, "center")]
        self.table = DataTable(self, cols, height=14)
        self.table.pack(fill="both", expand=True, padx=12, pady=8)
        self.table.set_rows([{
            "iid": f"{ln['order_no']}|{ln['raw_sku']}",
            "order_no": ln["order_no"],
            "kind_text": ORDER_KIND_TEXT.get(ln["kind"], ln["kind"]),
            "raw_sku": ln["raw_sku"], "qty": ln["qty"], "shipped": ln["shipped"],
            "locked": ln["locked"],
            "placed_at": (ln["placed_at"] + ("＊" if ln.get("placed_est") else "")),
            "due_at": ln["due_at"],
            "tags": ("need",) if ln["kind"] == "PREORDER" else (),
        } for ln in info["lines"]])

        def _copy_order(row):
            order_no = row.get("order_no", "")
            self.clipboard_clear()
            self.clipboard_append(order_no)
            toast(self, f"已複製訂單號 {order_no}")

        def _show_order(row):
            OrderSkusDialog(self, store, row.get("order_no", "")).show()

        self.table.enable_gestures(on_longpress=_copy_order, on_double=_show_order)

        bar = self.footer
        ttk.Label(bar, text=f"{len(info['lines'])} 筆尚未出貨（依最近過期排序，黃色＝預購）"
                             "　長按訂單號＝複製　雙擊訂單號＝看整張訂單　"
                             "＊＝日期由訂單號推定，來源檔無此欄位").pack(side="left")
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")


class MergeSkuDialog(BaseDialog):
    """合併 SKU：把「來源」併進「目標」，搬紀錄並建立永久對照。"""

    def __init__(self, master, store):
        super().__init__(master, "合併 SKU（同一商品的不同名稱）", "760x520")
        self.make_footer()
        self.store = store
        rows = store.overview()
        self.sku_map = {f"{r['code']}　{r['name']}（庫存 {r['stock']}）": r for r in rows}
        values = list(self.sku_map.keys())

        head = ttk.Frame(self, padding=(14, 12))
        head.pack(fill="x")
        ttk.Label(head, text="把兩個其實是同一款商品的 SKU 合併成一個",
                  font=("", 12, "bold")).pack(anchor="w")
        ttk.Label(head, justify="left", wraplength=700, foreground="#555",
                  text=("合併後：來源的訂單／出貨／流水／採購全部搬到目標，"
                        "來源 SKU 會被刪除，並且建立永久對照——\n"
                        "之後 Excel 再出現來源名稱（或它的各種寫法）都會自動算在目標 SKU 上。")
                  ).pack(anchor="w", pady=(4, 0))

        body = ttk.Frame(self, padding=(14, 4))
        body.pack(fill="x")
        ttk.Label(body, text="來源 SKU（會被合併掉）", font=("", 10, "bold")).grid(row=0, column=0, sticky="w", pady=(6, 2))
        self.src_var = tk.StringVar()
        self.src_cb = ttk.Combobox(body, textvariable=self.src_var, values=values, width=54, state="readonly")
        self.src_cb.grid(row=1, column=0, sticky="w")
        ttk.Label(body, text="→", font=("", 14, "bold")).grid(row=1, column=1, padx=10)
        ttk.Label(body, text="目標 SKU（保留這個）", font=("", 10, "bold")).grid(row=0, column=2, sticky="w", pady=(6, 2))
        self.dst_var = tk.StringVar()
        self.dst_cb = ttk.Combobox(body, textvariable=self.dst_var, values=values, width=54, state="readonly")
        self.dst_cb.grid(row=1, column=2, sticky="w")

        self.preview = tk.Text(self, height=9, wrap="word", relief="flat", background="#F7F7F7",
                               font=("", 10))
        self.preview.pack(fill="x", padx=14, pady=10)
        self.preview.configure(state="disabled")
        self.src_cb.bind("<<ComboboxSelected>>", lambda e: self._update_preview())
        self.dst_cb.bind("<<ComboboxSelected>>", lambda e: self._update_preview())

        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="合併", command=self._do_merge).pack(side="right", padx=8)

    def _pick(self):
        src = self.sku_map.get(self.src_var.get())
        dst = self.sku_map.get(self.dst_var.get())
        return src, dst

    def _update_preview(self):
        src, dst = self._pick()
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        if not src or not dst:
            self.preview.insert("1.0", "請先選來源與目標 SKU。")
        elif src["id"] == dst["id"]:
            self.preview.insert("1.0", "來源與目標是同一個 SKU，請重新選擇。")
        else:
            lines = []
            for label, row in (("來源", src), ("目標", dst)):
                lines.append(
                    f"{label}：{row['code']} {row['name']}｜現有庫存 {row['stock']}"
                    f"｜訂單已鎖 {row['locked']}｜預購 {row['preorder_demand']}")
            lines.append("")
            lines.append("合併後：來源的紀錄全部歸到目標、來源 SKU 刪除，並建立永久對照。")
            lines.append("此動作不會刪除任何訂單／出貨紀錄，只會改變它們歸屬的 SKU。")
            self.preview.insert("1.0", chr(10).join(lines))
        self.preview.configure(state="disabled")

    def _do_merge(self):
        src, dst = self._pick()
        if not src or not dst:
            messagebox.showinfo("合併 SKU", "請先選來源與目標 SKU。", parent=self)
            return
        if src["id"] == dst["id"]:
            messagebox.showinfo("合併 SKU", "來源與目標是同一個 SKU。", parent=self)
            return
        ok = messagebox.askyesno(
            "確認合併",
            f"要把「{src['code']} {src['name']}」合併到「{dst['code']} {dst['name']}」嗎？\n\n"
            f"• 來源的訂單／出貨／流水／採購會搬到目標\n"
            f"• 來源 SKU 會被刪除\n"
            f"• 之後匯入出現「{src['name']}」會自動算在「{dst['name']}」\n\n"
            "（建議先備份；程式每次啟動與匯入前都會自動備份）", parent=self)
        if not ok:
            return
        try:
            self.result = self.store.merge_sku(src["id"], dst["id"])
        except Exception as exc:
            messagebox.showerror("合併失敗", str(exc), parent=self)
            return
        self.destroy()


class UpdateDialog(BaseDialog):
    """檢查／下載／安裝更新。"""

    def __init__(self, master, info: dict, on_done=None):
        from . import update as upd
        super().__init__(master, "系統更新", "720x520")
        self.make_footer()
        self._center()
        self.info = info
        self.on_done = on_done
        self._busy = False
        self._q: queue.Queue = queue.Queue()     # 背景執行緒只能丟訊息，Tk 由主執行緒更新
        self._poll_job = None

        head = ttk.Frame(self, padding=(16, 12))
        head.pack(fill="x")
        newer = info.get("newer")
        ttk.Label(head, text="有新版本可以更新" if newer else "目前已經是最新版本",
                  font=("", 13, "bold")).pack(anchor="w")
        ttk.Label(head, foreground="#555", text=(
            f"目前版本：{info.get('current', '')}　→　最新版本：{info.get('latest', '')}"
            + (f"　（發佈 {str(info.get('published') or '')[:10]}）" if info.get("published") else "")
        )).pack(anchor="w", pady=(4, 0))

        ttk.Label(self, text="這次更新內容", font=("", 10, "bold")).pack(anchor="w", padx=16)
        box = ttk.Frame(self, padding=(16, 4))
        box.pack(fill="both", expand=True)
        self.text = tk.Text(box, height=10, wrap="word", relief="solid", borderwidth=1)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.insert("1.0", (info.get("notes") or "（這個版本沒有提供更新說明）").strip())
        self.text.configure(state="disabled")

        prog = ttk.Frame(self, padding=(16, 6))
        prog.pack(fill="x")
        self.progress = ttk.Progressbar(prog, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        self.state_var = tk.StringVar(value="")
        ttk.Label(prog, textvariable=self.state_var, foreground="#555").pack(anchor="w", pady=(4, 0))

        bar = self.footer
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")
        self.go_btn = ttk.Button(bar, text="立即下載並更新", command=self._start)
        self.go_btn.pack(side="right", padx=8)
        if not newer:
            self.go_btn.state(["disabled"])
            self.state_var.set("目前使用的就是最新版本，不需要更新。")
        elif upd.install_dir() is None:
            self.go_btn.state(["disabled"])
            self.state_var.set("（目前是從原始碼執行，只能手動下載新版本。）")

    # ---- 下載 ------------------------------------------------------
    def _start(self):
        from . import update as upd
        if self._busy:
            return
        target = upd.install_dir()
        if target is None:
            messagebox.showinfo("系統更新", "目前是開發模式（從原始碼執行），請手動下載新版本。",
                                parent=self)
            return
        self._busy = True
        self.go_btn.state(["disabled"])
        self.state_var.set("正在下載…")
        self.progress.configure(value=0)
        threading.Thread(target=self._download_worker, args=(target,), daemon=True).start()
        self._poll_queue()

    def _download_worker(self, target: str):
        """背景執行緒：只做網路與檔案工作，訊息一律丟進 queue。"""
        import tempfile
        from . import update as upd
        dest = os.path.join(tempfile.gettempdir(), f"tangle_update_dl_{os.getpid()}.zip")

        def progress(done, total):
            self._q.put(("progress", done, total))

        try:
            upd.download(self.info["url"], dest, progress=progress)
            if not upd.verify_zip(dest):
                raise RuntimeError("下載的檔案不完整或格式不對。")
            self._q.put(("state", "下載完成，正在準備更新…"))
            src = upd.stage(dest, self.info["latest"])
            script = upd.write_apply_script(src, target)
            self._q.put(("ready", script))
        except Exception as exc:                      # noqa: BLE001
            self._q.put(("fail", str(exc)))

    def _poll_queue(self):
        """主執行緒輪詢：把背景進度畫到畫面上。"""
        try:
            while True:
                msg = self._q.get_nowait()
                kind = msg[0]
                if kind == "progress":
                    _, done, total = msg
                    pct = (done * 100.0 / total) if total else 0
                    self.progress.configure(value=pct)
                    self.state_var.set(
                        f"下載中… {done/1048576:.1f} / {total/1048576:.1f} MB" if total
                        else f"下載中… {done/1048576:.1f} MB")
                elif kind == "state":
                    self.state_var.set(msg[1])
                elif kind == "ready":
                    self._ready(msg[1])
                    return
                elif kind == "fail":
                    self._failed(msg[1])
                    return
        except queue.Empty:
            pass
        if self._busy:
            self._poll_job = self.after(120, self._poll_queue)

    def _ready(self, script: str):
        from . import update as upd
        self._busy = False
        self.progress.configure(value=100)
        self.state_var.set("準備完成。按「立即重新啟動」會關閉程式、更新後自動重開。")
        self.go_btn.configure(text="立即重新啟動並更新", command=lambda: self._relaunch(script))
        self.go_btn.state(["!disabled"])

    def _relaunch(self, script: str):
        from . import update as upd
        if not messagebox.askyesno(
                "系統更新",
                "程式會先關閉，更新完成後自動重新開啟。\n"
                "（資料庫在 AppData，不會受影響）\n\n現在重新啟動嗎？", parent=self):
            return
        try:
            upd.run_apply_script(script)
        except Exception as exc:                      # noqa: BLE001
            messagebox.showerror("系統更新", f"無法啟動更新程序：{exc}", parent=self)
            return
        if self.on_done:
            self.on_done()
        root = self.winfo_toplevel()
        root.destroy()
        # 一定要「立即」結束行程：只要還有背景執行緒，Python 會拖著行程不放，
        # 執行檔就會被鎖住 → 更新腳本無法覆蓋檔案。
        os._exit(0)

    def _failed(self, msg: str):
        self._busy = False
        self.go_btn.state(["!disabled"])
        self.state_var.set(f"更新失敗：{msg}")
        messagebox.showerror("系統更新", f"更新失敗：{msg}\n\n請稍後再試，或直接到 GitHub Releases 下載。",
                             parent=self)


class NewSkuDialog(BaseDialog):
    """在新增採購單時，直接建立一個資料庫裡還沒有的 SKU。"""

    def __init__(self, master, store, brand_hint: str = "", series_hint: str = ""):
        super().__init__(master, "新增 SKU（採購新品項）", "580x340")
        self.make_footer()
        self._center()
        self.store = store
        rows = store.overview()
        brands = sorted({(r.get("brand") or "").strip() for r in rows if (r.get("brand") or "").strip()})
        series = sorted({(r.get("series") or "").strip() for r in rows if (r.get("series") or "").strip()})
        next_code = store._next_code()

        form = ttk.Frame(self, padding=(18, 14))
        form.pack(fill="x")
        ttk.Label(form, text="這個 SKU 不在清單裡？在這裡建立，會同時加入採購明細",
                  font=("", 10), foreground="#555").grid(row=0, column=0, columnspan=2, sticky="w",
                                                        pady=(0, 10))
        ttk.Label(form, text="① 品牌").grid(row=1, column=0, sticky="w")
        self.brand_var = tk.StringVar(value=brand_hint or (brands[0] if brands else "Tangle"))
        ttk.Combobox(form, textvariable=self.brand_var, values=brands, width=22).grid(
            row=2, column=0, sticky="w", pady=(0, 8))

        ttk.Label(form, text="② 系列").grid(row=1, column=1, sticky="w", padx=(14, 0))
        self.series_var = tk.StringVar(value=series_hint)
        ttk.Combobox(form, textvariable=self.series_var, values=series, width=22).grid(
            row=2, column=1, sticky="w", pady=(0, 8))

        ttk.Label(form, text="③ SKU 名稱（例如：城市漫步-大阪）").grid(
            row=3, column=0, columnspan=2, sticky="w")
        self.name_var = tk.StringVar()
        entry = ttk.Entry(form, textvariable=self.name_var, width=52)
        entry.grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 8))
        entry.focus_set()

        ttk.Label(form, text="④ 數量").grid(row=5, column=0, sticky="w")
        self.qty_var = tk.StringVar(value="1")
        ttk.Entry(form, textvariable=self.qty_var, width=8).grid(row=6, column=0, sticky="w")

        ttk.Label(form, text=f"代碼：{next_code}（自動編號）", foreground="#555").grid(
            row=6, column=1, sticky="w", padx=(14, 0))
        ttk.Label(form, text="建立後會出現在 SKU 清單，庫存從 0 開始；採購到貨才計入庫存。",
                  foreground="#555", wraplength=500).grid(row=7, column=0, columnspan=2,
                                                          sticky="w", pady=(10, 0))

        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="建立並加入明細", command=self._ok).pack(side="right", padx=8)
        self.bind("<Return>", lambda e: self._ok())

    def _ok(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showinfo("新增 SKU", "請填 SKU 名稱。", parent=self)
            return
        try:
            qty = int(str(self.qty_var.get()).strip())
        except ValueError:
            messagebox.showinfo("新增 SKU", "數量請填整數。", parent=self)
            return
        if qty <= 0:
            messagebox.showinfo("新增 SKU", "數量大於 0。", parent=self)
            return
        exist = self.store.conn.execute(
            "SELECT id, code, name FROM sku WHERE norm_name=?", (nz.norm(name),)).fetchone()
        if exist:
            messagebox.showinfo("新增 SKU",
                                f"已經有相同的 SKU：{exist['code']} {exist['name']}\n"
                                "已直接幫你加入明細。", parent=self)
            self.result = {"sku_id": exist["id"], "qty": qty, "created": False}
            self.destroy()
            return
        sku_id = self.store.create_sku(name, brand=self.brand_var.get().strip() or None,
                                       series=self.series_var.get().strip() or None)
        self.result = {"sku_id": sku_id, "qty": qty, "created": True, "name": name}
        self.destroy()


class PurchaseEntryDialog(BaseDialog):
    """新增採購單（手動）：採購平臺 + 採購訂單號 + 多筆 SKU／數量。"""

    PLATFORMS = ["蝦皮", "淘寶", "1688", "拼多多", "官網", "其他"]

    def __init__(self, master, store):
        from .ui import DataTable
        super().__init__(master, "新增採購單（手動輸入）", "900x600")
        self.make_footer()
        self.store = store
        self.lines: list[tuple[int, int]] = []
        self._new_sku_ids: list[int] = []      # 這次對話框內新建的 SKU（取消時收回）
        self._saved = False
        rows = store.overview()
        self.sku_map = {f"{r['code']}　{r['name']}": r for r in rows}
        sku_values = list(self.sku_map.keys())

        head = ttk.Frame(self, padding=(14, 12))
        head.pack(fill="x")
        ttk.Label(head, text="新增採購單", font=("", 13, "bold")).grid(row=0, column=0, columnspan=6, sticky="w")
        ttk.Label(head, text="採購平臺").grid(row=1, column=0, sticky="w", pady=(8, 2))
        self.platform_var = tk.StringVar(value="蝦皮")
        ttk.Combobox(head, textvariable=self.platform_var, values=self.PLATFORMS,
                     width=14).grid(row=2, column=0, sticky="w")
        ttk.Label(head, text="採購訂單號").grid(row=1, column=1, sticky="w", padx=(12, 0))
        self.po_var = tk.StringVar()
        ttk.Entry(head, textvariable=self.po_var, width=26).grid(row=2, column=1, sticky="w", padx=(12, 0))
        ttk.Label(head, text="有了採購訂單號，就列為「在途」",
                  foreground="#666").grid(row=2, column=2, columnspan=3, sticky="w", padx=10)

        add = ttk.Frame(self, padding=(14, 4))
        add.pack(fill="x")
        self.all_skus = rows
        ttk.Label(add, text="① 品牌").grid(row=0, column=0, sticky="w")
        self.brand_var = tk.StringVar()
        self.brand_cb = ttk.Combobox(add, textvariable=self.brand_var, width=16, state="readonly")
        self.brand_cb.grid(row=1, column=0, sticky="w")
        ttk.Label(add, text="② 系列").grid(row=0, column=1, sticky="w", padx=(12, 0))
        self.series_var = tk.StringVar()
        self.series_cb = ttk.Combobox(add, textvariable=self.series_var, width=18, state="readonly")
        self.series_cb.grid(row=1, column=1, sticky="w", padx=(12, 0))
        ttk.Label(add, text="③ SKU 品項（含庫存）").grid(row=0, column=2, sticky="w", padx=(12, 0))
        self.sku_var = tk.StringVar()
        self.sku_cb = ttk.Combobox(add, textvariable=self.sku_var, width=34, state="readonly")
        self.sku_cb.grid(row=1, column=2, sticky="w", padx=(12, 0))
        ttk.Label(add, text="數量").grid(row=0, column=3, sticky="w", padx=(12, 0))
        self.qty_var = tk.StringVar(value="1")
        ttk.Entry(add, textvariable=self.qty_var, width=6).grid(row=1, column=3, padx=(12, 0))
        ttk.Button(add, text="加入明細", command=self._add_line).grid(row=1, column=4, padx=(10, 4))
        ttk.Button(add, text="＋ 新 SKU…", width=11, command=self._new_sku).grid(row=1, column=5, padx=(0, 4))

        self.brand_cb.bind("<<ComboboxSelected>>", lambda e: self._load_series())
        self.series_cb.bind("<<ComboboxSelected>>", lambda e: self._load_items())
        self._load_brands()

        cols = [("code", "代碼", 80, "center"), ("name", "SKU 名稱", 320, "w"),
                ("qty", "數量", 80, "center")]
        self.table = DataTable(self, cols, height=10)
        self.table.pack(fill="both", expand=True, padx=14, pady=8)

        bar = self.footer
        ttk.Button(bar, text="刪除所選", command=self._del_line).pack(side="left")
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="儲存採購單", command=self._save).pack(side="right", padx=8)
        self.hint = tk.StringVar(value="尚無明細")
        ttk.Label(bar, textvariable=self.hint).pack(side="left", padx=12)

    # ---- 品牌 → 系列 → 品項 ----------------------------------------------
    def _brands(self):
        out = []
        for r in self.all_skus:
            b = (r.get("brand") or "").strip()
            label = b if b else "（無品牌）"
            if label not in out:
                out.append(label)
        return sorted(out, key=lambda x: (x == "（無品牌）", x))

    def _load_brands(self):
        brands = self._brands()
        self.brand_cb.configure(values=brands)
        if brands:
            self.brand_var.set(brands[0])
        self._load_series()

    def _series_of_brand(self):
        b = self.brand_var.get()
        out = []
        for r in self.all_skus:
            rb = (r.get("brand") or "").strip() or "（無品牌）"
            if rb != b:
                continue
            ser = (r.get("series") or "").strip() or "（未分類）"
            if ser not in out:
                out.append(ser)
        return sorted(out, key=lambda x: (x == "（未分類）", x))

    def _load_series(self):
        series = self._series_of_brand()
        self.series_cb.configure(values=series)
        self.series_var.set(series[0] if series else "")
        self._load_items()

    def _load_items(self):
        b = self.brand_var.get()
        ser = self.series_var.get()
        self.sku_map = {}
        items = []
        for r in self.all_skus:
            rb = (r.get("brand") or "").strip() or "（無品牌）"
            rs = (r.get("series") or "").strip() or "（未分類）"
            if rb != b or rs != ser:
                continue
            label = f"{r['code']}　{r['name']}（庫存 {r['stock']}）"
            self.sku_map[label] = r
            items.append(label)
        self.sku_cb.configure(values=items)
        self.sku_var.set(items[0] if items else "")

    def _refresh(self):
        out = []
        for i, (sku_id, qty) in enumerate(self.lines):
            r = self.store.conn.execute("SELECT code,name FROM sku WHERE id=?", (sku_id,)).fetchone()
            out.append({"iid": str(i), "code": r["code"], "name": r["name"], "qty": qty})
        self.table.set_rows(out)
        self.hint.set(f"共 {len(self.lines)} 筆｜{sum(q for _, q in self.lines)} 件")

    def _add_line(self):
        row = self.sku_map.get(self.sku_var.get())
        if row is None:
            messagebox.showinfo("新增採購單", "請先選擇 SKU（可直接輸入關鍵字）。", parent=self)
            return
        try:
            qty = int(str(self.qty_var.get()).strip())
        except ValueError:
            messagebox.showinfo("新增採購單", "數量請填整數。", parent=self)
            return
        if qty <= 0:
            messagebox.showinfo("新增採購單", "數量大於 0。", parent=self)
            return
        self.lines.append((row["id"], qty))
        self.qty_var.set("1")
        self._refresh()

    def _new_sku(self):
        dlg = NewSkuDialog(self, self.store, brand_hint=self.brand_var.get(),
                           series_hint=self.series_var.get())
        res = dlg.show()
        if not res:
            return
        if res.get("created"):
            self._new_sku_ids.append(res["sku_id"])
        # 重新載入三層選單，並把新建的 SKU 選好
        self.all_skus = self.store.overview()
        self._load_brands()
        row = next((r for r in self.all_skus if r["id"] == res["sku_id"]), None)
        if row:
            self.brand_var.set((row.get("brand") or "").strip() or "（無品牌）")
            self._load_series()
            self.series_var.set((row.get("series") or "").strip() or "（未分類）")
            self._load_items()
            label = next((k for k, v in self.sku_map.items() if v["id"] == row["id"]), "")
            if label:
                self.sku_var.set(label)
        self.lines.append((res["sku_id"], res["qty"]))
        self._refresh()

    def destroy(self):
        # 沒有儲存就關掉 → 把這次剛建立、還沒被使用的 SKU 收回
        if not getattr(self, "_saved", True):
            for sid in getattr(self, "_new_sku_ids", []):
                self.store.discard_sku_if_unused(sid)
        super().destroy()

    def _del_line(self):
        row = self.table.selected()
        if not row:
            return
        self.lines.pop(int(row["iid"]))
        self._refresh()

    def _save(self):
        po = self.po_var.get().strip()
        if not po:
            messagebox.showinfo("新增採購單", "請填採購訂單號。", parent=self)
            return
        if not self.lines:
            messagebox.showinfo("新增採購單", "請至少加入一筆 SKU 明細。", parent=self)
            return
        n = 0
        for sku_id, qty in self.lines:
            self.store.add_purchase_line(self.platform_var.get(), po, sku_id, qty)
            n += 1
        self._saved = True
        self.result = {"platform": self.platform_var.get(), "po_no": po,
                       "lines": n, "qty": sum(q for _, q in self.lines)}
        self.destroy()


class ConsolidationDialog(BaseDialog):
    """在途：輸入集運單號，勾選屬於這張集運單的採購訂單。"""

    def __init__(self, master, store):
        from .ui import DataTable
        super().__init__(master, "在途｜設定集運單號", "880x620")
        self.make_footer()
        self.store = store
        head = ttk.Frame(self, padding=(14, 12))
        head.pack(fill="x")
        ttk.Label(head, text="輸入集運單號，並把屬於它的採購訂單選進來",
                  font=("", 13, "bold")).pack(anchor="w")
        self.orders = store.purchase_pending_orders()

        row = ttk.Frame(self, padding=(14, 4))
        row.pack(fill="x")
        ttk.Label(row, text="集運單號", font=("", 10, "bold")).pack(side="left")
        self.cons_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.cons_var, width=34).pack(side="left", padx=8)
        ttk.Label(row, text="（可按住 Ctrl／Shift 一次選多張採購訂單）",
                  foreground="#666").pack(side="left")

        cols = [("po_no", "採購訂單號", 200, "w"), ("platform", "採購平臺", 110, "center"),
                ("lines", "SKU 種數", 90, "center"), ("qty", "件數", 80, "center"),
                ("created_at", "建立時間", 150, "center")]
        self.table = DataTable(self, cols, height=14)
        self.table.pack(fill="both", expand=True, padx=14, pady=8)
        self.table.tree.configure(selectmode="extended")
        self.table.set_rows([{
            "iid": o["po_no"], "po_no": o["po_no"], "platform": o["platform"],
            "lines": o["lines"], "qty": o["qty"], "created_at": o["created_at"],
        } for o in self.orders])

        self.total = tk.StringVar()
        self.total.set(f"目前在途、尚未分配集運單：{len(self.orders)} 張採購訂單"
                       f"／{sum(o['qty'] for o in self.orders)} 件")
        bar = self.footer
        ttk.Label(bar, textvariable=self.total).pack(side="left")
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="確定", command=self._ok).pack(side="right", padx=8)

    def _ok(self):
        sel = list(self.table.tree.selection())
        if not self.cons_var.get().strip():
            messagebox.showinfo("集運單號", "請先輸入集運單號。", parent=self)
            return
        if not sel:
            messagebox.showinfo("集運單號", "請至少選一張採購訂單。", parent=self)
            return
        rep = self.store.assign_consolidation(self.cons_var.get(), sel)
        self.result = rep
        messagebox.showinfo(
            "已建立集運單",
            f"集運單號 {rep['consolidation_no']}\n"
            f"已包含 {rep['po_count']} 張採購訂單、{rep['lines']} 筆明細。\n\n"
            "回到採購頁點「到貨」，這張集運單的數量就會加進現有庫存。", parent=self)
        self.destroy()


class BarcodeDialog(BaseDialog):
    """商品條形碼管理：SKU ↔ 條形碼對照（手動輸入／掃描槍／匯入 Excel）。"""

    def __init__(self, master, store):
        super().__init__(master, "條形碼管理（SKU ↔ 商品條碼）", "940x640")
        from .ui import DataTable
        self.store = store
        self.changed = False
        self._current: dict | None = None
        self.make_footer()

        ttk.Label(
            self, justify="left", foreground="#444", wraplength=880, padding=(12, 8, 12, 2),
            text=("① 在上表選一個 SKU（可用搜尋）→ ② 在「條形碼」欄用掃描槍掃一次（或手動貼上條碼）→ ③ 按「綁定到所選 SKU」。\n"
                  "同一個 SKU 可以綁多個條碼；一個條碼只會屬於一個 SKU（改綁會提示原來的 SKU）。\n"
                  "也可以按「匯入條碼 Excel…」一次匯入（要有「條碼」欄 ＋ 「SKU 代碼」或「品名」欄）。"),
        ).pack(fill="x")

        top = ttk.Frame(self, padding=(12, 6))
        top.pack(fill="x")
        ttk.Label(top, text="搜尋").pack(side="left")
        self.search_var = tk.StringVar()
        ent = ttk.Entry(top, textvariable=self.search_var, width=30)
        ent.pack(side="left", padx=6)
        self.search_var.trace_add("write", lambda *_: self._fill())
        self.count_var = tk.StringVar()
        ttk.Label(top, textvariable=self.count_var, foreground="#666").pack(side="right")

        cols = [("code", "代碼", 70, "center"), ("name", "SKU 名稱", 230, "w"),
                ("series", "系列", 110, "w"), ("barcode", "條形碼", 340, "w")]
        self.table = DataTable(self, cols, height=13, on_select=self._on_select)
        self.table.pack(fill="both", expand=True, padx=12, pady=(0, 4))

        edit = ttk.Frame(self, padding=(12, 6))
        edit.pack(fill="x")
        self.sel_var = tk.StringVar(value="（尚未選擇 SKU）")
        ttk.Label(edit, textvariable=self.sel_var, width=30).pack(side="left")
        ttk.Label(edit, text="條形碼").pack(side="left", padx=(6, 2))
        self.bc_var = tk.StringVar()
        self.bc_entry = ttk.Entry(edit, textvariable=self.bc_var, width=22)
        self.bc_entry.pack(side="left")
        self.bc_entry.bind("<Return>", lambda e: self._bind())
        ttk.Button(edit, text="綁定到所選 SKU", command=self._bind).pack(side="left", padx=6)
        ttk.Button(edit, text="移除所選 SKU 的條碼", command=self._unbind).pack(side="left", padx=2)

        bar = self.footer
        ttk.Button(bar, text="匯入條碼 Excel…", command=self._import).pack(side="left")
        ttk.Button(bar, text="＋ 新增 SKU 並綁定此條碼…", command=self._new_sku).pack(side="left", padx=8)
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")
        self._fill()

    # ---------------------------------------------------------------- 資料
    def _fill(self):
        q = self.search_var.get().strip().lower()
        rows = []
        bound = 0
        for s in self.store.overview():
            bcs = self.store.barcodes_of(s["id"])
            if bcs:
                bound += 1
            bc_text = ", ".join(bcs)
            hay = f"{s['code']} {s['name']} {s['series']} {bc_text}".lower()
            if q and q not in hay:
                continue
            rows.append({"iid": str(s["id"]), "id": s["id"], "code": s["code"], "name": s["name"],
                         "series": s["series"], "barcode": bc_text or "（未綁定）"})
        self.table.set_rows(rows)
        self.count_var.set(f"SKU {len(self.store.overview())} 個，已綁條碼 {bound} 個")
        if self._current:
            self._select(str(self._current["id"]))

    def _select(self, iid: str):
        try:
            self.table.tree.selection_set(iid)
            self.table.tree.see(iid)
        except Exception:
            pass

    def _on_select(self, row):
        if not row:
            return
        self._current = row
        bcs = self.store.barcodes_of(row["id"])
        self.sel_var.set(f"{row['code']} {row['name']}（{len(bcs)} 個條碼）")
        self.bc_var.set(bcs[0] if len(bcs) == 1 else "")
        self.bc_entry.focus_set()

    # ---------------------------------------------------------------- 動作
    def _bind(self):
        if not self._current:
            messagebox.showinfo("先選 SKU", "請先在上表選一個 SKU。", parent=self)
            return
        try:
            res = self.store.set_barcode(self.bc_var.get(), self._current["id"])
        except ValueError as exc:
            messagebox.showerror("條形碼", str(exc), parent=self)
            return
        self.changed = True
        self._fill()
        if res.get("moved_from"):
            messagebox.showinfo("已改綁", f"條形碼 {res['barcode']} 原本屬於 {res['moved_from']}，\n"
                                        f"已改綁到 {res['code']} {res['name']}。", parent=self)
            self._current = None
        else:
            self.sel_var.set(f"{res['code']} {res['name']}（已綁定 {res['barcode']}）")

    def _unbind(self):
        if not self._current:
            messagebox.showinfo("先選 SKU", "請先在上表選一個 SKU。", parent=self)
            return
        bcs = self.store.barcodes_of(self._current["id"])
        if not bcs:
            messagebox.showinfo("沒有條碼", "這個 SKU 目前沒有綁定條形碼。", parent=self)
            return
        if not messagebox.askyesno("移除條碼", f"移除 {self._current['code']} {self._current['name']} 的條碼？\n"
                                            + "\n".join(bcs), parent=self):
            return
        for bc in bcs:
            self.store.remove_barcode(bc)
        self.changed = True
        self._fill()

    def _new_sku(self):
        """掃到新條碼、清單裡又沒有這個 SKU → 直接新增一個 SKU 並綁定。"""
        bc = self.bc_var.get().strip()
        dlg = SkuEditDialog(self, self.store, None, barcode=bc)
        if dlg.show():
            self.changed = True
            self._fill()
            self._select(str(dlg.saved_id))
            self.sel_var.set("已新增 SKU 並綁定條碼")
            self.bc_var.set("")

    def _import(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self, title="選擇條碼檔",
            filetypes=[("Excel／CSV", "*.xlsx *.xlsm *.csv"), ("所有檔案", "*.*")])
        if not path:
            return
        try:
            rep = self.store.import_barcodes(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("匯入失敗", str(exc), parent=self)
            return
        if rep["added"]:
            self.changed = True
        msg = (f"讀到 {rep['rows']} 列\n成功綁定 {rep['added']} 個條形碼"
               f"（其中 {rep['moved']} 個原本屬於別的 SKU，已改綁）\n"
               f"找不到 SKU：{len(rep['unmatched'])} 列；條碼空白或太短：{len(rep['skipped'])} 列")
        if rep["unmatched"]:
            msg += "\n\n找不到 SKU（前 8 筆）：\n" + "\n".join(rep["unmatched"][:8])
        messagebox.showinfo("匯入條碼", msg, parent=self)
        self._fill()


class MobileAppDialog(BaseDialog):
    """手機掃碼 App（Android／Chrome）的網址與設定。"""

    def __init__(self, master, cloud, url: str):
        super().__init__(master, "手機掃碼 App（Android）設定", "780x560")
        # 這個對話框用 grid 排版：底部列直接放最後一列（不使用 pack 的 make_footer）
        self.footer = ttk.Frame(self, padding=(12, 8))
        self.footer.grid(row=99, column=0, columnspan=3, sticky="ew")
        self.columnconfigure(1, weight=1)
        pad = {"padx": 12, "pady": 6}
        ttk.Label(
            self, justify="left", wraplength=740, foreground="#333",
            text=("手機用 Chrome 打開下面的網址 → 選單「加到主畫面」就會變成 App；\n"
                  "第一次打開要先在 App 的 ⚙ 設定貼上這台電腦的 Token（只存在手機裡）。\n"
                  "手機上傳的入庫／盤點，這台電腦每分鐘會自動收回來並上傳雲端——所以電腦保持開著即可。\n"
                  "掃到的條形碼若還沒對應 SKU，App 會請你選 SKU，之後自動建立條碼對照。"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", **pad)

        self.url = url
        token = (cloud.cfg.get("token") if cloud else "") or ""
        repo = (cloud.cfg.get("repo") if cloud else "") or ""

        ttk.Label(self, text="App 網址", font=("", 9, "bold")).grid(row=1, column=0, sticky="w", **pad)
        url_var = tk.StringVar(value=url)
        e1 = ttk.Entry(self, textvariable=url_var, width=62)
        e1.grid(row=1, column=1, sticky="w", **pad)
        ttk.Button(self, text="複製", command=lambda: self._copy(url, "網址已複製")).grid(row=1, column=2, padx=4)

        ttk.Label(self, text="資料 repo", font=("", 9, "bold")).grid(row=2, column=0, sticky="w", **pad)
        ttk.Label(self, text=repo or "（尚未設定雲端同步）").grid(row=2, column=1, sticky="w", padx=12)

        ttk.Label(self, text="存取 Token", font=("", 9, "bold")).grid(row=3, column=0, sticky="w", **pad)
        tok_var = tk.StringVar(value=token)
        ent_tok = ttk.Entry(self, textvariable=tok_var, width=62, show="•")
        ent_tok.grid(row=3, column=1, sticky="w", **pad)
        ttk.Button(self, text="複製", command=lambda: self._copy(token, "Token 已複製")).grid(row=3, column=2, padx=4)
        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text="顯示 Token", variable=self.show_var,
                        command=lambda: ent_tok.configure(show="" if self.show_var.get() else "•"),
                        ).grid(row=4, column=1, sticky="w", padx=12)

        ttk.Label(
            self, justify="left", foreground="#666", wraplength=740,
            text="（Token 是「資料 repo」的 GitHub fine-grained PAT，權限只需 Contents: Read and write；\n"
                 "只給員工在手機 App 上輸入一次即可。若日後換 Token，這裡會跟著更新。）",
        ).grid(row=5, column=0, columnspan=3, sticky="w", **pad)

        bar = self.footer
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")

    def _copy(self, text: str, msg: str):
        self.clipboard_clear()
        self.clipboard_append(text or "")
        messagebox.showinfo("已複製", msg, parent=self)

class ExportStocktakeDialog(BaseDialog):
    """匯出「盤點後的現有庫存」Excel：勾選要匯出的欄位（含盤點日期）。"""

    SORTS = [("依系列（預設）", "series"), ("依代碼", "code"), ("依最近盤點差異", "diff")]

    def __init__(self, master, store, default_dir: str | None = None):
        super().__init__(master, "匯出盤點後的現有庫存（Excel）", "860x560")
        self.store = store
        self.default_dir = default_dir
        self.saved_path = None
        self.make_footer()

        ttk.Label(self, padding=(14, 10, 14, 2), justify="left", wraplength=820,
                  text=("勾選要匯出的欄位（「盤點日期」＝每個 SKU 最近一次盤點的日期），"
                        "一個 SKU 一列。\n"
                        "「現有庫存」是目前庫存；「最近盤點數量／帳面／差異」是最後一次盤點的數字（手動、Excel、手機盤點都算）。")
                  ).pack(fill="x")

        body = ttk.Frame(self, padding=(14, 6))
        body.pack(fill="both", expand=True)
        defaults = set(store.STOCKTAKE_EXPORT_DEFAULT)
        self.vars: dict[str, tk.BooleanVar] = {}
        cols = 3
        for i, (key, label) in enumerate(store.STOCKTAKE_EXPORT_FIELDS):
            v = tk.BooleanVar(value=key in defaults)
            self.vars[key] = v
            ttk.Checkbutton(body, text=label, variable=v, command=self._update_preview).grid(
                row=i // cols, column=i % cols, sticky="w", padx=(0, 16), pady=2)

        opt = ttk.LabelFrame(self, text="範圍與排序", padding=(12, 8))
        opt.pack(fill="x", padx=14, pady=(6, 0))
        self.only_var = tk.BooleanVar(value=True)
        ttk.Radiobutton(opt, text="只匯出有盤點過的 SKU（建議）", variable=self.only_var,
                        value=True, command=self._update_preview).pack(side="left")
        ttk.Radiobutton(opt, text="全部 SKU（沒盤點過的盤點欄位留空）", variable=self.only_var,
                        value=False, command=self._update_preview).pack(side="left", padx=(12, 0))
        ttk.Label(opt, text="排序").pack(side="left", padx=(24, 4))
        self.sort_var = tk.StringVar(value=self.SORTS[0][0])
        ttk.Combobox(opt, textvariable=self.sort_var, state="readonly", width=16,
                     values=[s for s, _ in self.SORTS]).pack(side="left")
        self.sort_var.trace_add("write", lambda *_: self._update_preview())

        self.preview_var = tk.StringVar()
        ttk.Label(self, textvariable=self.preview_var, foreground="#0f766e",
                  padding=(16, 8)).pack(fill="x")

        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="匯出 Excel…", command=self._export).pack(side="right", padx=8)
        ttk.Button(bar, text="全部勾選", command=lambda: self._check_all(True)).pack(side="left")
        ttk.Button(bar, text="回到預設欄位", command=lambda: self._check_all(None)).pack(side="left", padx=6)
        ttk.Button(bar, text="全部不選", command=lambda: self._check_all(False)).pack(side="left")
        self._update_preview()

    def _check_all(self, value):
        defaults = set(self.store.STOCKTAKE_EXPORT_DEFAULT)
        for key, v in self.vars.items():
            v.set(True if value is True else (False if value is False else key in defaults))
        self._update_preview()

    def _keys(self) -> list[str]:
        return [k for k, _ in self.store.STOCKTAKE_EXPORT_FIELDS if self.vars[k].get()]

    def _update_preview(self):
        keys = self._keys()
        rows = self.store.stocktake_inventory_rows(only_stocktaken=bool(self.only_var.get()))
        dates = sorted({r["last_stocktake_date"] for r in rows if r["last_stocktake_date"]})
        span = f"｜盤點日期 {dates[0]}～{dates[-1]}" if dates else ""
        self.preview_var.set(f"將匯出 {len(rows)} 筆 SKU／{len(keys)} 個欄位{span}")

    def _export(self):
        keys = self._keys()
        if not keys:
            messagebox.showinfo("匯出", "請至少勾選一個欄位。", parent=self)
            return
        from tkinter import filedialog
        name = f"盤點後現有庫存_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
        path = filedialog.asksaveasfilename(
            parent=self, title="儲存 Excel", defaultextension=".xlsx", initialfile=name,
            initialdir=self.default_dir or os.path.expanduser("~"),
            filetypes=[("Excel 活頁簿", "*.xlsx")])
        if not path:
            return
        sort_key = dict(self.SORTS).get(self.sort_var.get(), "series")
        try:
            rep = export_stocktake_inventory(
                path, self.store, fields=keys,
                only_stocktaken=bool(self.only_var.get()), sort_key=sort_key)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("匯出失敗", str(exc), parent=self)
            return
        self.saved_path = path
        self.result = rep
        if messagebox.askyesno("匯出完成",
                               f"已匯出 {rep['rows']} 筆 SKU、{len(rep['fields'])} 個欄位：\n{path}\n\n"
                               "要現在打開這個檔案嗎？", parent=self):
            try:
                os.startfile(path)
            except Exception:
                pass
        self.destroy()

class SkuImageImportDialog(BaseDialog):
    """匯入 SKU 配圖表（Excel：Image URL ＋ SKU 字串）→ 配對並套用 SKU 圖片。"""

    FILTERS = ["全部", "會更新", "已有圖片（略過）", "近似匹配", "找不到 SKU", "重複列"]

    def __init__(self, master, store, path: str):
        super().__init__(master, "匯入 SKU 圖片（配圖表）", "960x690")
        from .ui import DataTable
        self.store = store
        self.path = path
        self.report = SI.match_image_rows(store, SI.read_image_excel(path))
        self.sm = SI.summarize(self.report)
        self.applied = None
        self.make_footer()

        sm = self.sm
        name = os.path.basename(path)
        ttk.Label(self, padding=(14, 10, 14, 2), justify="left", wraplength=900,
                  font=("Microsoft JhengHei UI", 10, "bold"),
                  text=(f"配圖表：{name}｜共 {sm['rows']} 列 → 對應 {sm['all_skus']} 個 SKU"
                        f"（直接對到 {sm['matched_skus']} 個、近似匹配 {sm['guess_skus']} 個）")).pack(fill="x")
        ttk.Label(self, padding=(14, 0, 14, 4), justify="left", wraplength=900, foreground="#444",
                  text=(f"其中 {sm['fill']} 個目前沒有圖片 → 會補圖；{sm['has_img']} 個已有圖片（勾下面的「覆蓋」才會換）"
                        f"｜重複列：{sm['dup_skus']} 個 SKU 在表中出現多次（圖片相同，用第一列）"
                        f"｜找不到 SKU：{sm['unmatched']} 列（多半是軟件裡還沒有的新 SKU）")).pack(fill="x")

        top = ttk.Frame(self, padding=(14, 4))
        top.pack(fill="x")
        ttk.Label(top, text="顯示").pack(side="left")
        self.filter_var = tk.StringVar(value=self.FILTERS[0])
        cb = ttk.Combobox(top, textvariable=self.filter_var, state="readonly", width=18, values=self.FILTERS)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self._fill())
        self.count_var = tk.StringVar()
        ttk.Label(top, textvariable=self.count_var, foreground="#666").pack(side="left", padx=10)

        self.overwrite_var = tk.BooleanVar(value=False)
        self.guess_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="已有的圖片也換成這份表的圖（覆蓋）", variable=self.overwrite_var,
                        command=self._fill).pack(side="right")
        ttk.Checkbutton(top, text="套用近似匹配（同系列唯一沒對到的）", variable=self.guess_var,
                        command=self._fill).pack(side="right", padx=10)

        cols = [("row", "列", 40, "center"), ("name", "Excel 的 SKU 字串", 250, "w"),
                ("target", "對應 SKU", 168, "w"), ("cur", "目前圖片", 58, "center"),
                ("result", "結果", 112, "w"), ("note", "備註", 250, "w")]
        self.table = DataTable(self, cols, height=16)
        self.table.pack(fill="both", expand=True, padx=12, pady=(2, 4))

        bar = self.footer
        ttk.Button(bar, text="關閉", command=self.destroy).pack(side="right")
        self.btn_apply = ttk.Button(bar, text="套用並更新", command=self._apply)
        self.btn_apply.pack(side="right", padx=8)
        ttk.Label(bar, foreground="#666",
                  text="套用後會上傳雲端，並更新手機 App 的商品目錄（圖片連結）。").pack(side="left")
        self._picking = bool(sm["dup_skus"])
        if self._picking:
            self.btn_apply.state(["disabled"])
        self._fill()
        if self._picking:      # 重複列要下載縮圖看白底比例（挑產品圖、避開促銷圖）→ 背景做
            threading.Thread(target=self._pick_worker, daemon=True).start()

    def _pick_worker(self):
        try:
            SI.auto_pick(self.report)
        except Exception:  # noqa: BLE001
            pass
        self._picking = False
        try:
            self.after(0, self._after_pick)
        except Exception:  # noqa: BLE001
            pass

    def _after_pick(self):
        self.btn_apply.state(["!disabled"])
        self._fill()

    def _view(self, it: dict) -> tuple[str, str, str]:
        """(bucket, 結果文字, 目前圖片文字)"""
        st = it["status"]
        picked = it.get("pick")
        same = (it.get("image_url") or "") == (it.get("url") or "")
        cur = "已有" if it.get("image_url") else ("沒有" if st in ("matched", "guess") else "")
        tag = "（採用）" if (picked and str(it.get("pick_note") or "").startswith("採用")) else ""
        if st == "matched":
            if picked is False:
                return ("dup", "重複列，不採用", cur)
            if it["image_url"]:
                if same:
                    return ("has", "已有圖片（相同）" + tag, cur)
                return ("has", ("覆蓋" if self.overwrite_var.get() else "已有圖片（略過）") + tag, cur)
            return ("fill", "補圖" + tag, cur)
        if st == "guess":
            if picked is False:
                return ("dup", "近似・重複不採用", cur)
            if not self.guess_var.get():
                return ("guess", "近似（不套用）", cur)
            if same:
                return ("guess", "近似（圖片相同）" + tag, cur)
            return ("guess", "近似匹配" + tag, cur)
        if st == "ambiguous":
            return ("amb", "待確認（多個 SKU）", cur)
        return ("miss", "找不到 SKU", cur)

    def _fill(self):
        if self._picking:
            self.table.set_rows([])
            self.count_var.set("正在檢查重複列的圖片（自動挑白底產品圖，約幾秒）…")
            return
        flt = self.filter_var.get()
        rows = []
        n_upd = 0
        for idx, it in enumerate(self.report["items"]):
            bucket, res, cur = self._view(it)
            sug = it.get("suggest")
            note = it.get("note") or ""
            if it.get("pick_note"):
                note = (note + "；" if note else "") + it["pick_note"]
            if it["status"] == "matched" and it.get("how") and it["how"] != "完全相符":
                note = (f"以「{it['how']}」對到；" + note) if note else f"以「{it['how']}」對到"
            if it["status"] in ("unmatched", "ambiguous") and sug:
                sug_txt = f"建議：{sug['code']} {sug['sku_name']}（{sug['score']:.2f}）"
                note = (note + "；" if note else "") + sug_txt
            target = f"{it['code']} {it['sku_name']}".strip() if it["code"] else ""
            same = (it.get("image_url") or "") == (it.get("url") or "")
            will_change = (not same) and (
                bucket == "fill"
                or (bucket == "guess" and self.guess_var.get())
                or (bucket == "has" and self.overwrite_var.get()))
            if will_change:
                n_upd += 1
            if flt == "會更新" and not will_change:
                continue
            if flt == "已有圖片（略過）" and not (bucket == "has" and not self.overwrite_var.get()):
                continue
            if flt == "近似匹配" and bucket not in ("guess",):
                continue
            if flt == "找不到 SKU" and bucket not in ("miss", "amb"):
                continue
            if flt == "重複列" and "重複" not in note:
                continue
            tags = ("ok",) if bucket == "fill" else (("nontangle",) if bucket == "dup" else ())
            rows.append({"iid": str(idx), "row": it["row"], "name": it["name"], "target": target,
                         "cur": cur, "result": res, "note": note, "tags": tags})
        self.table.set_rows(rows)
        self.count_var.set(f"顯示 {len(rows)} 列｜按「套用並更新」會處理 {n_upd} 列")

    def _apply(self):
        if self._picking:
            return
        rep = SI.apply_matches(self.store, self.report, overwrite=bool(self.overwrite_var.get()),
                               include_guess=bool(self.guess_var.get()))
        self.applied = rep
        msg = f"已更新 {len(rep['updated'])} 個 SKU 的圖片。"
        if rep["same"]:
            msg += f"\n圖片本來就一樣：{len(rep['same'])} 個"
        if rep["skipped"]:
            msg += f"\n已有圖片、沒有覆蓋：{len(rep['skipped'])} 個（要換請勾「覆蓋」再套用一次）"
        if rep["failed"]:
            msg += f"\n失敗：{len(rep['failed'])} 個"
        messagebox.showinfo("匯入 SKU 圖片", msg, parent=self)
        self.result = rep
        self.destroy()


class ExportStocktakeDayDialog(BaseDialog):
    """匯出某一天的盤點清單 Excel：已盤點的列在一起（前）、未盤點的列在一起（後，備註「未盤點」）。"""

    def __init__(self, master, store, default_dir: str | None = None):
        super().__init__(master, "匯出每日盤點清單（Excel）", "820x400")
        self.store = store
        self.default_dir = default_dir
        self.saved_path = None
        self.make_footer()

        ttk.Label(self, padding=(14, 10, 14, 2), justify="left", wraplength=780,
                  text=("匯出某一天的盤點清單：那天盤點過的 SKU 列在一起（前面），"
                        "沒盤點的列在一起（後面，備註「未盤點」、灰底）。\n"
                        "「數量」＝現有庫存；「盤點日期」只有那天盤點過才有值。")
                  ).pack(fill="x")

        top = ttk.Frame(self, padding=(14, 8, 14, 2))
        top.pack(fill="x")
        ttk.Label(top, text="日期").pack(side="left")
        self.day_var = tk.StringVar(value=datetime.now().strftime("%Y-%m-%d"))
        ent = ttk.Entry(top, textvariable=self.day_var, width=12)
        ent.pack(side="left", padx=6)
        self.day_var.trace_add("write", lambda *_: self._update_preview())
        ttk.Button(top, text="今天", command=lambda: self.day_var.set(
            datetime.now().strftime("%Y-%m-%d"))).pack(side="left")
        self.preview_var = tk.StringVar()
        ttk.Label(top, textvariable=self.preview_var, foreground="#0f766e").pack(side="left", padx=14)

        body = ttk.Frame(self, padding=(14, 6))
        body.pack(fill="both", expand=True)
        defaults = set(store.STOCKTAKE_DAY_DEFAULT)
        self.vars: dict[str, tk.BooleanVar] = {}
        cols = 4
        for i, (key, label) in enumerate(store.STOCKTAKE_DAY_FIELDS):
            v = tk.BooleanVar(value=key in defaults)
            self.vars[key] = v
            ttk.Checkbutton(body, text=label, variable=v, command=self._update_preview).grid(
                row=i // cols, column=i % cols, sticky="w", padx=(0, 14), pady=2)

        bar = self.footer
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(bar, text="匯出 Excel…", command=self._export).pack(side="right", padx=8)
        ttk.Button(bar, text="預設欄位", command=lambda: self._check(None)).pack(side="left", padx=6)
        ttk.Button(bar, text="全部勾選", command=lambda: self._check(True)).pack(side="left")
        ttk.Button(bar, text="全部不選", command=lambda: self._check(False)).pack(side="left")
        self._update_preview()

    def _check(self, value):
        defaults = set(self.store.STOCKTAKE_DAY_DEFAULT)
        for key, v in self.vars.items():
            v.set(True if value is True else (False if value is False else key in defaults))
        self._update_preview()

    def _day(self) -> str:
        return (self.day_var.get() or "").strip()[:10]

    def _keys(self) -> list[str]:
        return [k for k, _ in self.store.STOCKTAKE_DAY_FIELDS if self.vars[k].get()]

    def _update_preview(self):
        day = self._day()
        try:
            rows = self.store.stocktake_day_rows(day)
        except Exception:  # noqa: BLE001
            self.preview_var.set("")
            return
        counted = [r for r in rows if r["counted_today"]]
        self.preview_var.set(
            f"{day}：已盤點 {len(counted)} 個 SKU／{sum(int(r['stock'] or 0) for r in counted)} 件、"
            f"未盤點 {len(rows) - len(counted)} 個 SKU（共 {len(rows)} 筆）")

    def _export(self):
        keys = self._keys()
        if not keys:
            messagebox.showinfo("匯出", "請至少勾選一個欄位。", parent=self)
            return
        day = self._day()
        from tkinter import filedialog
        path = filedialog.asksaveasfilename(
            parent=self, title="儲存 Excel", defaultextension=".xlsx",
            initialfile=f"盤點清單_{day}.xlsx",
            initialdir=self.default_dir or os.path.expanduser("~"),
            filetypes=[("Excel 活頁簿", "*.xlsx")])
        if not path:
            return
        try:
            rep = export_stocktake_day(path, self.store, day=day, fields=keys)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("匯出失敗", str(exc), parent=self)
            return
        self.saved_path = path
        self.result = rep
        if messagebox.askyesno(
                "匯出完成",
                f"{rep['day']}：已盤點 {rep['counted']} 個 SKU（{rep['counted_qty']} 件）、"
                f"未盤點 {rep['missing']} 個 SKU，共 {rep['rows']} 筆。\n{path}\n\n要現在打開這個檔案嗎？",
                parent=self):
            try:
                os.startfile(path)
            except Exception:
                pass
        self.destroy()
