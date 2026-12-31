"""主視窗（Tkinter）。"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from . import backup as backup_mod
from . import dialogs, excelio
from .version import APP_TITLE, APP_VERSION, MOBILE_APP_URL
from .db import now_str
from . import keyblob
from .cloud import CloudSync
from .dialogs import (BarcodeDialog, CloudSettingsDialog, ExportStocktakeDayDialog,
                      ExportStocktakeDialog, ImportPreviewDialog, MobileAppDialog, PasswordDialog,
                      PurchaseDialog, ShipmentResultDialog, SkuEditDialog, SkuImageImportDialog,
                      StocktakeDialog)
from .images import ImageStore
from .store import ORDER_KIND_TEXT, STATUS_TEXT, Store

FONT = "Microsoft JhengHei UI"
THUMB = (36, 36)
DETAIL_THUMB = (150, 150)


def f(bold=False, size=10):
    return (FONT, size, "bold" if bold else "normal")


def write_action(fn):
    """唯讀模式（別台正在作業）時，擋下所有寫入動作。"""
    def wrapper(self, *args, **kwargs):
        if not self._can_write():
            return None
        return fn(self, *args, **kwargs)
    wrapper.__name__ = fn.__name__
    return wrapper


class DataTable(ttk.Frame):
    """Treeview 包裝：欄位定義、排序、選取回傳。"""

    def __init__(self, master, columns, height=15, on_select=None, show_tree=False):
        super().__init__(master)
        self.columns = columns
        self.show_tree = show_tree
        self._rows: dict[str, dict] = {}
        self._sort_key = None
        self._sort_desc = False
        self.on_select = on_select
        if show_tree:
            # 第一欄作為 Treeview 的 #0（可放縮圖），其餘才是資料欄
            keys = [c[0] for c in columns[1:]]
            self._value_keys = keys
            self.tree = ttk.Treeview(self, columns=keys, show="tree headings", height=height,
                                     selectmode="browse")
            self.tree.heading("#0", text=columns[0][1])
            self.tree.column("#0", width=columns[0][2], anchor="w")
            cols = columns[1:]
        else:
            keys = [c[0] for c in columns]
            self._value_keys = keys
            self.tree = ttk.Treeview(self, columns=keys, show="headings", height=height,
                                     selectmode="browse")
            cols = columns
        for key, title, width, anchor in cols:
            self.tree.heading(key, text=title, command=lambda k=key: self._sort_by(k))
            self.tree.column(key, width=width, anchor=anchor,
                             stretch=key in ("name", "filename", "raw_sku"))
        ysb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        xsb = ttk.Scrollbar(self, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.tree.tag_configure("need", background="#FFF7D6")
        self.tree.tag_configure("neg", foreground="#C00000")
        self.tree.tag_configure("nontangle", foreground="#7A7A7A")
        self.tree.tag_configure("changed", background="#FFF7D6")
        self.tree.tag_configure("ok", background="#E6F4EA", foreground="#1B5E20")
        self.tree.tag_configure("wait", background="#FFF4CE", foreground="#7A5B00")
        self.tree.tag_configure("bad", background="#FDE7E9", foreground="#B3261E")
        if on_select:
            self.tree.bind("<<TreeviewSelect>>", lambda e: on_select(self.selected()))

    def enable_gestures(self, on_longpress=None, on_double=None, hold_ms=600,
                        on_click=None, click_column=None):
        """長按（hold_ms）、雙擊、以及「點擊指定欄位」手勢。

        長按觸發後，放開滑鼠不會再觸發點擊。
        """
        self.on_longpress = on_longpress
        self.on_double = on_double
        self.on_click = on_click
        self.click_column = click_column
        self._hold_ms = hold_ms
        self._hold_id = None
        self._hold_row = None
        self.tree.bind("<ButtonPress-1>", self._g_press, add="+")
        self.tree.bind("<ButtonRelease-1>", self._g_release, add="+")
        self.tree.bind("<Double-Button-1>", self._g_double, add="+")
        self.tree.bind("<Leave>", lambda e: self._g_cancel(), add="+")

    def _g_cancel(self):
        if self._hold_id:
            try:
                self.after_cancel(self._hold_id)
            except Exception:
                pass
        self._hold_id = None
        self._hold_row = None

    def _g_press(self, event):
        self._g_cancel()
        self._g_fired = False
        self._g_event = event
        iid = str(self.tree.identify_row(event.y))
        row = self._rows.get(iid)
        if row and getattr(self, "on_longpress", None):
            self._hold_row = row
            self._hold_id = self.after(self._hold_ms, self._g_fire)

    def _g_fire(self):
        self._hold_id = None
        row, self._hold_row = self._hold_row, None
        if row and getattr(self, "on_longpress", None):
            self._g_fired = True
            self.on_longpress(row)

    def _g_release(self, event):
        if self._hold_id:
            self._g_cancel()
            if (not getattr(self, "_g_fired", False)
                    and getattr(self, "on_click", None)
                    and getattr(self, "click_column", None) is not None
                    and self.tree.identify_region(event.x, event.y) == "cell"
                    and self.tree.identify_column(event.x) == f"#{self.click_column + 1}"):
                row = self._rows.get(str(self.tree.identify_row(event.y)))
                if row:
                    self.on_click(row)
        self._g_cancel()
        self._g_fired = False

    def _g_double(self, event):
        self._g_cancel()
        self._g_fired = True
        iid = str(self.tree.identify_row(event.y))
        row = self._rows.get(iid)
        if row and getattr(self, "on_double", None):
            self.on_double(row)
            return "break"

    def set_rows(self, rows, image_resolver=None):
        self._rows = {str(r["iid"]): r for r in rows}
        self.tree.delete(*self.tree.get_children())
        for r in rows:
            values = [r.get(k, "") for k in self._value_keys]
            tags = tuple(r.get("tags", ()))
            img = image_resolver(r) if image_resolver else None
            self.tree.insert("", "end", iid=str(r["iid"]), text=r.get("text", ""),
                             values=values, tags=tags, image=img or "")
        self._apply_sort()

    def _sort_by(self, key):
        self._sort_desc = not self._sort_desc if self._sort_key == key else False
        self._sort_key = key
        self._apply_sort()

    def _apply_sort(self):
        if not self._sort_key:
            return
        key = self._sort_key

        def conv(v):
            try:
                return (0, float(str(v).replace(",", "")))
            except ValueError:
                return (1, str(v))

        items = list(self.tree.get_children())
        items.sort(key=lambda i: conv(self.tree.set(i, key)) if key else 0,
                   reverse=self._sort_desc)
        for idx, iid in enumerate(items):
            self.tree.move(iid, "", idx)

    def selected(self):
        sel = self.tree.selection()
        return self._rows.get(sel[0]) if sel else None

    def row(self, iid):
        return self._rows.get(iid)

    def clear(self):
        self._rows = {}
        self.tree.delete(*self.tree.get_children())


class MainWindow(tk.Tk):
    def __init__(self, db_path: str, base_dir: str):
        super().__init__()
        self.store = Store(db_path)
        self.images = ImageStore(base_dir)
        self.db_path = db_path
        self._photos: dict[tuple, ImageTk.PhotoImage] = {}
        self._img_q: queue.Queue = queue.Queue()
        self._prefetching = False
        self.title(f"{APP_TITLE} v{APP_VERSION}")
        self.update_info: dict | None = None
        self.geometry("1400x860")
        self.minsize(1200, 720)
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("Treeview", font=f(), rowheight=38)
        style.configure("Treeview.Heading", font=f(True))
        style.configure("TNotebook.Tab", font=f(True, 10), padding=(14, 6))

        self._build_menu()
        self._build_toolbar()
        self._build_notebook()
        self._build_status()
        self.cloud = CloudSync(self.store, os.path.join(
            os.path.dirname(os.path.abspath(db_path)) or ".", "cloud.json"))
        self.refresh_all()          # 啟動時只讀本機，不上傳
        self._refresh_cloud_status()
        self.quick = None
        self.mode = "full"
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.set_mode("simple")     # 啟動一律先開簡易版（乾淨的單頁），可切換完整版
        self.after(400, self._startup_sync)
        self.after(2500, self._auto_backup)
        self.start_image_prefetch()
        self.after(700, self._poll_images)
        self.after(4000, lambda: self.act_check_update(silent=True))

    # ------------------------------------------------------------ 版面
    def _build_menu(self):
        m = tk.Menu(self)
        file_menu = tk.Menu(m, tearoff=0)
        file_menu.add_command(label="匯出完整報表（Excel）…", command=self.act_export_all)
        file_menu.add_separator()
        file_menu.add_command(label="結束", command=self.destroy)
        m.add_cascade(label="檔案", menu=file_menu)
        imp = tk.Menu(m, tearoff=0)
        imp.add_command(label="匯入初始庫存…", command=lambda: self.act_import("inventory"))
        imp.add_command(label="匯入已安排訂單…", command=lambda: self.act_import_orders("ALLOCATED"))
        imp.add_command(label="匯入未安排訂單（含預購判斷）…", command=self.act_import_unallocated)
        imp.add_command(label="匯入預購訂單…", command=lambda: self.act_import_orders("PREORDER"))
        imp.add_command(label="匯入盤點…", command=lambda: self.act_import("stocktake"))
        imp.add_command(label="匯入每日出貨表…", command=lambda: self.act_import("shipment"))
        imp.add_command(label="新增採購單（手動）…", command=self.act_new_purchase)
        imp.add_command(label="在途（設定集運單號）…", command=self.act_in_transit)
        m.add_cascade(label="匯入", menu=imp)
        setting_menu = tk.Menu(m, tearoff=0)
        setting_menu.add_command(label="雲端同步設定（GitHub）…", command=self.act_cloud_settings)
        setting_menu.add_command(label="立即上傳資料庫到雲端", command=self.act_cloud_push)
        setting_menu.add_command(label="重新輸入共用密碼…", command=self.act_cloud_relogin)
        m.add_cascade(label="設定", menu=setting_menu)
        help_menu = tk.Menu(m, tearoff=0)
        help_menu.add_command(label="檢查更新…", command=self.act_check_update)
        help_menu.add_command(label="使用說明", command=self.act_help)
        help_menu.add_command(label="關於", command=self.act_about)
        m.add_cascade(label="說明", menu=help_menu)
        self.config(menu=m)

    def _build_toolbar(self):
        self.toolbar_buttons = []
        bar = ttk.Frame(self, padding=(8, 6))
        bar.pack(fill="x")
        self.toolbar = bar
        btns = [
            ("① 匯入初始庫存", lambda: self.act_import("inventory")),
            ("② 匯入已安排訂單", lambda: self.act_import_orders("ALLOCATED")),
            ("③ 匯入未安排訂單", self.act_import_unallocated),
            ("④ 匯入預購訂單", lambda: self.act_import_orders("PREORDER")),
            ("⑤ 新增採購單", self.act_new_purchase),
            ("⑥ 盤點", lambda: self.act_import("stocktake")),
            ("⑦ 匯入每日出貨表", lambda: self.act_import("shipment")),
            ("⑧ 到貨（集運單）", self.act_receive),
        ]
        for text, cmd in btns:
            b = ttk.Button(bar, text=text, command=cmd)
            b.pack(side="left", padx=4)
            self.toolbar_buttons.append(b)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="匯出 Excel 報表", command=self.act_export_all).pack(side="left", padx=4)
        ttk.Button(bar, text="重新整理", command=self.refresh_all).pack(side="left", padx=4)
        ttk.Button(bar, text="抓取 SKU 圖片", command=self.start_image_prefetch).pack(side="left", padx=4)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        self.update_btn = ttk.Button(bar, text="系統更新", command=self.act_check_update)
        self.update_btn.pack(side="left", padx=4)
        ttk.Button(bar, text="切換簡易版 ⇄", command=lambda: self.set_mode("simple")).pack(
            side="right", padx=4)

    def _build_notebook(self):
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        self.tab_inventory = ttk.Frame(self.nb)
        self.tab_need = ttk.Frame(self.nb)
        self.tab_purchase = ttk.Frame(self.nb)
        self.tab_stocktake = ttk.Frame(self.nb)
        self.tab_orders = ttk.Frame(self.nb)
        self.tab_mobile = ttk.Frame(self.nb)
        self.tab_mapping = ttk.Frame(self.nb)
        self.tab_batches = ttk.Frame(self.nb)
        for frame, title in ((self.tab_inventory, "SKU 庫存總覽"), (self.tab_need, "預購需求／採購建議"),
                             (self.tab_purchase, "採購單（集運單號）"), (self.tab_stocktake, "盤點與差異"),
                             (self.tab_orders, "訂單明細"), (self.tab_mobile, "手機掃碼（入庫／盤點）"),
                             (self.tab_mapping, "SKU 對照與設定"),
                             (self.tab_batches, "匯入紀錄")):
            self.nb.add(frame, text=title)
        self._build_inventory_tab()
        self._build_need_tab()
        self._build_purchase_tab()
        self._build_stocktake_tab()
        self._build_orders_tab()
        self._build_mobile_tab()
        self._build_mapping_tab()
        self._build_batches_tab()

    def _build_status(self):
        bar = ttk.Frame(self, padding=(8, 4))
        bar.pack(fill="x")
        self.status_bar = bar
        self.status_var = tk.StringVar(value="就緒")
        ttk.Label(bar, textvariable=self.status_var, anchor="w").pack(side="left", fill="x", expand=True)
        self.cloud_var = tk.StringVar(value="")
        self.cloud_label = ttk.Label(bar, textvariable=self.cloud_var, anchor="e", foreground="#0A5")
        self.cloud_label.pack(side="right", padx=10)
        ttk.Label(bar, text=f"資料庫：{self.db_path}", anchor="e", foreground="#666").pack(side="right")

    # ------------------------------------------------------------ 圖片
    def photo(self, url: str | None, size=THUMB):
        if not url:
            return None
        key = (url, size)
        if key in self._photos:
            return self._photos[key]
        path = self.images.cached(url)
        if not path:
            return None
        try:
            img = Image.open(path)
            img.thumbnail(size)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGB")
            ph = ImageTk.PhotoImage(img)
        except Exception:
            return None
        self._photos[key] = ph
        return ph

    def start_image_prefetch(self):
        urls = [r["image_url"] for r in self.store.overview()
                if r["image_url"] and not self.images.cached(r["image_url"])]
        if not urls:
            missing = [r["image_url"] for r in self.store.overview() if r["image_url"]]
            self.status_var.set(f"圖片：已快取 {sum(1 for u in missing if self.images.cached(u))} / "
                                f"{len(missing)} 張")
            return
        if self._prefetching:
            return
        self._prefetching = True
        self.status_var.set(f"正在下載 SKU 圖片（0 / {len(urls)}）…")

        def work():
            done = 0
            for u in urls:
                self.images.fetch(u)
                done += 1
                self._img_q.put((done, len(urls)))

        threading.Thread(target=work, daemon=True).start()

    def _poll_images(self):
        updated = False
        last = None
        while True:
            try:
                last = self._img_q.get_nowait()
            except queue.Empty:
                break
            updated = True
        if updated and last:
            done, total = last
            if done >= total:
                self._prefetching = False
                self.status_var.set(f"圖片下載完成（{done} 張）")
                self.refresh_inventory()
            else:
                self.status_var.set(f"正在下載 SKU 圖片（{done} / {total}）…")
                if done % 5 == 0:
                    self.refresh_inventory()
        self.after(700, self._poll_images)

    # ------------------------------------------------------------ SKU 總覽
    def _build_inventory_tab(self):
        top = ttk.Frame(self.tab_inventory, padding=(6, 6))
        top.pack(fill="x")
        ttk.Label(top, text="搜尋 SKU").pack(side="left")
        self.search_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.search_var, width=26).pack(side="left", padx=6)
        self.search_var.trace_add("write", lambda *_: self.refresh_inventory())
        self.filter_var = tk.StringVar(value="全部")
        ttk.Combobox(top, textvariable=self.filter_var, width=16, state="readonly",
                     values=["全部", "只看有品牌", "只看無品牌", "只看需採購", "只看負庫存"]
                     ).pack(side="left", padx=6)
        self.filter_var.trace_add("write", lambda *_: self.refresh_inventory())
        ttk.Button(top, text="＋ 新增 SKU", command=self.act_new_sku).pack(side="left", padx=6)
        ttk.Button(top, text="編輯 SKU", command=self.act_edit_sku).pack(side="left", padx=6)
        ttk.Button(top, text="移除 SKU", command=self.act_purge_sku).pack(side="left", padx=6)
        ttk.Button(top, text="手動調整庫存", command=self.act_manual_adjust).pack(side="left", padx=6)
        ttk.Button(top, text="訂單已鎖明細", command=self.act_locked_breakdown).pack(side="left", padx=6)
        ttk.Button(top, text="匯入 SKU 圖片…", command=self.act_import_sku_images).pack(side="left", padx=6)
        self.inv_summary = tk.StringVar()
        ttk.Label(top, textvariable=self.inv_summary, font=f(True)).pack(side="right", padx=8)

        paned = ttk.PanedWindow(self.tab_inventory, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        left = ttk.Frame(paned)
        cols = [
            ("name", "SKU 名稱（含圖片）", 200, "w"),
            ("code", "代碼", 55, "center"),
            ("series", "系列", 60, "center"),
            ("brand", "品牌", 62, "center"),
            ("stock", "現有庫存", 68, "center"),
            ("locked", "訂單已鎖", 68, "center"),
            ("shipped", "已出貨", 58, "center"),
            ("stocktake_adj", "盤點調整", 60, "center"),
            ("available", "整倉可用", 68, "center"),
            ("preorder_demand", "預購需求", 64, "center"),
            ("in_transit", "在途", 46, "center"),
            ("need_order", "建議採購", 62, "center"),
        ]
        self.inv_table = DataTable(left, cols, height=24, on_select=self._on_sku_select, show_tree=True)
        self.inv_table.tree.bind("<Button-1>", self._on_inv_click, add="+")
        self.inv_table.pack(fill="both", expand=True)
        paned.add(left, weight=3)

        right = ttk.Frame(paned, padding=(10, 4))
        paned.add(right, weight=1)
        self.detail_img = ttk.Label(right, text="（無圖片）", anchor="center", width=20)
        self.detail_img.pack(pady=(6, 4))
        self.detail_info = tk.Text(right, height=11, width=46, wrap="word", relief="flat",
                                   background="#F7F7F7", font=f(size=10))
        self.detail_info.pack(fill="x", pady=4)
        self.detail_info.configure(state="disabled")
        ttk.Label(right, text="SKU 別名（外部字串 → 本 SKU）", font=f(True, 9)).pack(anchor="w", pady=(6, 2))
        self.alias_list = tk.Listbox(right, height=5, font=f(size=9), activestyle="none")
        self.alias_list.pack(fill="x")
        ttk.Label(right, text="庫存流水", font=f(True, 9)).pack(anchor="w", pady=(8, 2))
        self.ledger_table = DataTable(
            right,
            [("ts", "時間", 150, "center"), ("kind_text", "類型", 90, "w"),
             ("qty", "數量", 60, "center"), ("ref", "單號／批次", 110, "w")],
            height=8)
        self.ledger_table.pack(fill="both", expand=True)

    def _on_sku_select(self, row):
        if not row:
            return
        sku_id = row["id"]
        self.detail_info.configure(state="normal")
        self.detail_info.delete("1.0", "end")
        lines = [
            f"代碼：{row['code']}",
            f"名稱：{row['name']}",
            f"系列：{row['series']}",
                f"品牌：{row['brand'] or '（無）'}",
            f"初始 {row['init_qty']}｜到貨 {row['purchase_in']}｜盤點調整 {row['stocktake_adj']:+d}"
            f"｜已出貨 {row['shipped']}",
            f"訂單已鎖：{row['locked']}（已安排＋未安排＋預購）",
            f"　└ 已安排 {row['locked_allocated']}＋未安排 {row['locked_pending']}"
            f"＋預購 {row['locked_preorder']}",
            f"現有庫存：{row['stock']}　整倉可用：{row['available']}"
            f"（算法：庫存 − 已安排+未安排 {row['locked_formula']} − 已出貨 {row['shipped']}）",
            f"已出貨（未歸零）：{row['shipped']}　累計出貨：{row.get('shipped_cum', 0)}",
            f"預購需求：{row['preorder_demand']}　在途採購：{row['in_transit']}"
            f"　建議採購：{row['need_order']}",
            f"圖片：{'已快取' if self.images.cached(row['image_url']) else ('有連結，未下載' if row['image_url'] else '無')}",
        ]
        if row["note"]:
            lines.append(f"備註：{row['note']}")
        self.detail_info.insert("1.0", "\n".join(lines))
        self.detail_info.configure(state="disabled")
        ph = self.photo(row["image_url"], DETAIL_THUMB)
        self.detail_img.configure(image=ph or "", text="" if ph else "（無圖片）")
        aliases = [a["raw_name"] for a in self.store.aliases_of(sku_id)]
        self.alias_list.delete(0, "end")
        for a in aliases:
            self.alias_list.insert("end", a)
        led = self.store.ledger_rows(sku_id, limit=60)
        self.ledger_table.set_rows([{"iid": str(r["id"]), "ts": r["ts"], "kind_text": r["kind_text"],
                                     "qty": r["qty"], "ref": r["ref"] or ""} for r in led])

    def refresh_inventory(self):
        rows = self.store.overview()
        kw = self.search_var.get().strip().lower()
        flt = self.filter_var.get()
        out = []
        for r in rows:
            if kw and kw not in r["name"].lower() and kw not in r["code"].lower() \
                    and kw not in (r["image_url"] or "").lower():
                continue
            if flt == "只看有品牌" and not r["is_tangle"]:
                continue
            if flt == "只看無品牌" and r["is_tangle"]:
                continue
            if flt == "只看需採購" and r["need_order"] <= 0:
                continue
            if flt == "只看負庫存" and r["stock"] >= 0:
                continue
            tags = []
            if r["need_order"] > 0:
                tags.append("need")
            if r["stock"] < 0:
                tags.append("neg")
            if not r["is_tangle"]:
                tags.append("nontangle")
            out.append({
                "iid": str(r["id"]), "id": r["id"], "text": r["name"], "name": r["name"],
                "code": r["code"], "series": r["series"],
                "brand": r["brand"] or "—", "is_tangle": r["is_tangle"],
                "init_qty": r["init_qty"], "purchase_in": r["purchase_in"],
                "stocktake_adj": r["stocktake_adj"], "shipped": r["shipped_pending"],
                "shipped_cum": r["shipped"],
                "stock": r["stock"], "locked": r["locked_all"],
                "locked_formula": r["locked"], "available": r["available"],
                "locked_allocated": r["locked_allocated"],
                "locked_pending": r["locked_pending"],
                "locked_preorder": r["locked_preorder"],
                "preorder_demand": r["preorder_demand"],
                "in_transit": r["in_transit"], "need_order": r["need_order"],
                "image_url": r["image_url"], "note": r["note"], "tags": tuple(tags),
                "alloc_qty": r["alloc_qty"],
            })
        self.inv_table.set_rows(out, image_resolver=lambda r: self.photo(r["image_url"]))
        if out and not self.inv_table.tree.selection():
            first = str(out[0]["iid"])
            if self.inv_table.tree.exists(first):
                self.inv_table.tree.selection_set(first)
                self._on_sku_select(out[0])
        st = self.store.stats()
        self.inv_summary.set(
            f"SKU {st['sku_count']}｜現有庫存 {st['stock_total']} 件"
            f"｜訂單已鎖 {st['locked_all_total']} 件（已安排+未安排 {st['locked_total']}＋預購 {st['demand_total']}）"
            f"｜整倉可用 {st['available_total']} 件｜建議採購 {st['need_total']} 件")

    # ------------------------------------------------------------ 預購需求
    def _build_need_tab(self):
        top = ttk.Frame(self.tab_need, padding=(6, 6))
        top.pack(fill="x")
        ttk.Button(top, text="依建議建立採購單", command=self.act_purchase_from_suggest).pack(side="left")
        ttk.Button(top, text="匯出採購需求", command=lambda: self.act_export_all()).pack(side="left", padx=6)
        self.need_summary = tk.StringVar()
        ttk.Label(top, textvariable=self.need_summary, font=f(True)).pack(side="right", padx=8)
        cols = [("code", "代碼", 80, "center"), ("name", "SKU 名稱", 320, "w"),
                ("brand", "品牌", 80, "center"), ("demand", "預購需求", 90, "center"),
                ("available", "整倉可用", 90, "center"),
                ("in_transit", "在途採購", 90, "center"), ("suggest", "建議採購", 90, "center"),
                ("order_count", "訂單數", 80, "center")]
        self.need_table = DataTable(self.tab_need, cols, height=26)
        self.need_table.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def refresh_need(self):
        rows = self.store.purchase_need()
        self.need_table.set_rows([{
            "iid": str(r["sku_id"]), "code": r["code"], "name": r["name"], "brand": r["brand"],
            "demand": r["demand"], "available": r["available"],
            "in_transit": r["in_transit"], "suggest": r["suggest"],
            "order_count": r["order_count"], "tags": ("need",) if r["suggest"] > 0 else (),
        } for r in rows])
        self.need_summary.set(f"需採購 SKU {sum(1 for r in rows if r['suggest'] > 0)} 種／"
                              f"合計 {sum(r['suggest'] for r in rows)} 件")

    # ------------------------------------------------------------ 採購單
    def _build_purchase_tab(self):
        top = ttk.Frame(self.tab_purchase, padding=(6, 6))
        top.pack(fill="x")
        ttk.Button(top, text="＋ 新增採購單", command=self.act_new_purchase).pack(side="left")
        ttk.Button(top, text="在途（設定集運單號）…", command=self.act_in_transit).pack(side="left", padx=6)
        ttk.Button(top, text="到貨", command=self.act_receive).pack(side="left", padx=6)
        ttk.Button(top, text="顯示全部在途明細", command=self._show_all_pending).pack(side="left", padx=6)
        ttk.Button(top, text="到貨歸檔查詢", command=self.act_purchase_archive).pack(side="left", padx=6)
        self.purchase_summary = tk.StringVar()
        ttk.Label(top, textvariable=self.purchase_summary, font=f(True)).pack(side="right", padx=8)

        paned = ttk.PanedWindow(self.tab_purchase, orient="vertical")
        paned.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        up = ttk.Frame(paned)
        cols = [("consolidation_no", "集運單號", 190, "w"), ("po_count", "採購訂單數", 100, "center"),
                ("sku_count", "SKU 種數", 90, "center"), ("qty", "總件數", 90, "center"),
                ("created_at", "建立時間", 150, "center")]
        self.purchase_table = DataTable(up, cols, height=8, on_select=self._on_cons_select)
        self.purchase_table.pack(fill="both", expand=True)
        paned.add(up, weight=1)
        down = ttk.Frame(paned)
        cols2 = [("platform", "採購平臺", 90, "center"), ("po_no", "採購訂單號", 160, "w"),
                 ("consolidation_no", "集運單號", 160, "w"),
                 ("code", "代碼", 70, "center"), ("name", "SKU 名稱", 260, "w"),
                 ("qty", "採購數量", 80, "center"), ("status_text", "狀態", 100, "center")]
        self.purchase_items = DataTable(down, cols2, height=12)
        self.purchase_items.pack(fill="both", expand=True)
        paned.add(down, weight=2)

    def _on_cons_select(self, row):
        if not row:
            return
        self._fill_purchase_items(row["consolidation_no"])

    def _fill_purchase_items(self, consolidation_no=None):
        rows = self.store.purchase_open_lines(consolidation_no)
        out = []
        for r in rows:
            out.append({
                "iid": str(r["id"]), "platform": r.get("platform") or "—",
                "po_no": r.get("po_no") or "", "consolidation_no": r.get("consolidation_no") or "（未分配）",
                "code": r["code"], "name": r["name"], "qty": r["qty"],
                "status_text": "在途" if not (r.get("consolidation_no") or "").strip()
                               else "已分配集運單",
                "tags": ("need",) if not (r.get("consolidation_no") or "").strip() else (),
            })
        self.purchase_items.set_rows(out)

    def _show_all_pending(self):
        self.purchase_table.tree.selection_remove(*self.purchase_table.tree.selection())
        self._fill_purchase_items(None)
        self.status_var.set("顯示全部在途明細（含尚未分配集運單的採購單）")

    def refresh_purchase(self):
        groups = self.store.consolidation_groups()
        self.purchase_table.set_rows([{
            "iid": g["consolidation_no"], "consolidation_no": g["consolidation_no"],
            "po_count": g.get("po_count", 0), "sku_count": g.get("sku_count", 0),
            "qty": g["qty"], "created_at": g["created_at"],
        } for g in groups])
        pending = self.store.purchase_open_lines(None)
        unassigned = [r for r in pending if not (r.get("consolidation_no") or "").strip()]
        self.purchase_summary.set(
            f"集運單 {len(groups)} 張｜在途明細 {len(pending)} 筆／{sum(r['qty'] for r in pending)} 件"
            f"（其中 {len(unassigned)} 筆／{sum(r['qty'] for r in unassigned)} 件尚未分配集運單）")
        if groups:
            first = groups[0]["consolidation_no"]
            if self.purchase_table.tree.exists(first):
                self.purchase_table.tree.selection_set(first)
                self._fill_purchase_items(first)
        else:
            self._fill_purchase_items(None)

    # ------------------------------------------------------------ 盤點
    def _build_stocktake_tab(self):
        top = ttk.Frame(self.tab_stocktake, padding=(6, 6))
        top.pack(fill="x")
        ttk.Button(top, text="匯入盤點 Excel", command=lambda: self.act_import("stocktake")).pack(side="left")
        ttk.Button(top, text="手動盤點", command=self.act_manual_stocktake).pack(side="left", padx=6)
        ttk.Button(top, text="匯出盤點差異", command=self.act_export_all).pack(side="left")
        ttk.Button(top, text="匯出盤點後現有庫存（Excel）…",
                   command=self.act_export_stocktake_inventory).pack(side="left", padx=6)
        ttk.Button(top, text="匯出當日盤點清單（Excel）…",
                   command=self.act_export_stocktake_day).pack(side="left")
        self.stocktake_summary = tk.StringVar()
        ttk.Label(top, textvariable=self.stocktake_summary, font=f(True)).pack(side="right", padx=8)
        cols = [("ts", "盤點時間", 150, "center"), ("label", "盤點批次", 160, "w"),
                ("code", "代碼", 80, "center"), ("name", "SKU 名稱", 300, "w"),
                ("counted", "盤點數量", 90, "center"), ("book", "帳面數量", 90, "center"),
                ("diff", "差異", 80, "center")]
        self.stocktake_table = DataTable(self.tab_stocktake, cols, height=26)
        self.stocktake_table.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def refresh_stocktake(self):
        rows = self.store.stocktake_history()
        self.stocktake_table.set_rows([{
            "iid": f"{r['ts']}-{r['sku_id']}", "ts": r["ts"], "label": r["label"],
            "code": r["code"], "name": r["name"], "counted": r["counted"], "book": r["book"],
            "diff": f"{r['diff']:+d}" if r["diff"] else 0,
            "tags": ("changed",) if r["diff"] else (),
        } for r in rows])
        batches = {r["label"] for r in rows}
        changed = sum(1 for r in rows if r["diff"])
        self.stocktake_summary.set(f"盤點紀錄 {len(rows)} 筆／批次 {len(batches)} 次／有差異 {changed} 筆")

    # ------------------------------------------------------------ 訂單明細
    # ------------------------------------------------------------ 手機掃碼（入庫／盤點）
    def _build_mobile_tab(self):
        top = ttk.Frame(self.tab_mobile, padding=(6, 6))
        top.pack(fill="x")
        ttk.Label(top, text="日期").pack(side="left")
        self.mobile_day_var = tk.StringVar(value=datetime.now().strftime("%Y-%m-%d"))
        ent = ttk.Entry(top, textvariable=self.mobile_day_var, width=11)
        ent.pack(side="left", padx=(4, 8))
        ent.bind("<Return>", lambda e: self.refresh_mobile())
        ttk.Button(top, text="重新整理", command=self.refresh_mobile).pack(side="left", padx=3)
        ttk.Button(top, text="立即檢查手機上傳", command=self.act_check_mobile).pack(side="left", padx=3)
        ttk.Button(top, text="條碼管理…", command=self.act_barcode_manager).pack(side="left", padx=3)
        ttk.Button(top, text="手機 App 設定…", command=self.act_mobile_app).pack(side="left", padx=3)
        self.mobile_summary_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.mobile_summary_var, font=f(True)).pack(side="right", padx=8)

        ttk.Label(self.tab_mobile, text="當日匯總（預設依系列排序；點欄位標題可改排序）",
                  font=f(True), padding=(8, 2)).pack(anchor="w")
        cols = [("series", "系列", 150, "w"),
                ("receive_qty", "入庫件數", 90, "center"),
                ("receive_skus", "入庫 SKU 數", 100, "center"),
                ("stocktake_skus", "盤點 SKU 數", 100, "center"),
                ("stocktake_qty", "盤點件數", 90, "center"),
                ("stocktake_diff", "盤點差異", 90, "center")]
        self.mobile_sum_table = DataTable(self.tab_mobile, cols, height=7)
        self.mobile_sum_table.pack(fill="x", padx=6, pady=(0, 4))

        ttk.Label(self.tab_mobile, text="庫存更新日誌（手機掃碼：到貨入庫／庫存盤點）",
                  font=f(True), padding=(8, 2)).pack(anchor="w")
        cols2 = [("ts", "時間", 150, "center"), ("kind_text", "類型", 90, "center"),
                 ("barcode", "條形碼", 150, "w"), ("code", "代碼", 66, "center"),
                 ("name", "SKU 名稱", 210, "w"), ("series", "系列", 100, "w"),
                 ("qty", "數量", 62, "center"), ("book", "帳面", 62, "center"),
                 ("diff", "差異", 62, "center"), ("operator", "操作人", 90, "w")]
        self.mobile_log_table = DataTable(self.tab_mobile, cols2, height=12)
        self.mobile_log_table.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def refresh_mobile(self):
        day = (self.mobile_day_var.get() or "").strip()[:10]
        self.mobile_sum_table.clear()
        self.mobile_log_table.clear()
        if not day:
            self.mobile_summary_var.set("")
            return
        summ = self.store.mobile_summary(day)
        log = self.store.mobile_log(day)
        self.mobile_sum_table.set_rows([{
            "iid": f"s-{r['series']}", "series": r["series"],
            "receive_qty": r["receive_qty"], "receive_skus": r["receive_skus"],
            "stocktake_skus": r["stocktake_skus"], "stocktake_qty": r["stocktake_qty"],
            "stocktake_diff": f"{r['stocktake_diff']:+d}" if r["stocktake_diff"] else 0,
            "tags": ("changed",) if r["stocktake_diff"] else (),
        } for r in summ])
        self.mobile_log_table.set_rows([{
            "iid": str(r["id"]), "ts": r["ts"],
            "kind_text": "到貨入庫" if r["kind"] == "RECEIVE" else "庫存盤點",
            "barcode": r["barcode"] or "", "code": r["code"], "name": r["name"],
            "series": r["series"] or "", "qty": r["qty"],
            "book": r["book"] if r["book"] is not None else "",
            "diff": (f"{r['diff']:+d}" if r["diff"] else 0) if r["diff"] is not None else "",
            "operator": r["operator"] or "",
            "tags": ("neg",) if (r["diff"] or 0) < 0 else (),
        } for r in log])
        recv = sum(r["receive_qty"] for r in summ)
        recv_sku = sum(r["receive_skus"] for r in summ)
        st_qty = sum(r["stocktake_qty"] for r in summ)
        st_sku = sum(r["stocktake_skus"] for r in summ)
        st_diff = sum(r["stocktake_diff"] for r in summ)
        if not summ:
            self.mobile_summary_var.set(f"{day}：尚無手機入庫／盤點紀錄")
        else:
            self.mobile_summary_var.set(
                f"{day}：入庫 {recv} 件（{recv_sku} SKU）／盤點 {st_qty} 件（{st_sku} SKU，"
                f"差異 {st_diff:+d}）")

    @write_action
    def act_barcode_manager(self):
        dlg = BarcodeDialog(self, self.store)
        dlg.show()
        if dlg.changed:
            self._mutated("sync: 更新條形碼對照")

    def act_mobile_app(self):
        MobileAppDialog(self, self.cloud, MOBILE_APP_URL).show()

    @write_action
    def act_check_mobile(self, silent: bool = False):
        cloud = self.cloud
        if not cloud.enabled:
            if not silent:
                messagebox.showinfo(
                    "未啟用雲端同步",
                    "手機 App 上傳的內容要透過雲端同步收取。\n"
                    "請先到「設定 → 雲端同步設定」啟用 GitHub 同步。")
            return
        if cloud.readonly:
            if not silent:
                messagebox.showinfo("唯讀模式", "目前由其他辦公室作業中，這台先不收手機上傳。")
            return
        self.status_var.set("正在檢查手機上傳…")

        def done(rep):
            self.after(0, lambda: self._after_mobile_check(rep))

        if not cloud.sync_mobile_async(on_done=done) and not silent:
            messagebox.showinfo("無法檢查", "目前無法檢查手機上傳（唯讀或未啟用同步）。")

    def _after_mobile_check(self, rep: dict):
        self._refresh_cloud_status()
        if rep.get("action") == "error":
            self.status_var.set(f"檢查手機上傳失敗：{rep.get('reason')}")
            return
        n = int(rep.get("processed") or 0)
        if not n:
            self.status_var.set(f"沒有新的手機上傳（{datetime.now().strftime('%H:%M')}）")
            return
        lines = sum(int(s.get("applied") or 0) for s in rep.get("sessions", []))
        binds = sum(len(s.get("bindings") or []) for s in rep.get("sessions", []))
        created = sum(len(s.get("created") or []) for s in rep.get("sessions", []))
        unknown = sum(len(s.get("unknown") or []) for s in rep.get("sessions", []))
        self.mobile_day_var.set(datetime.now().strftime("%Y-%m-%d"))
        self.refresh_all()
        msg = f"已套用手機上傳 {n} 筆（{lines} 個 SKU）"
        if created:
            msg += f"，新增 SKU {created} 個"
        if binds:
            msg += f"，新建條碼對照 {binds} 個"
        if unknown:
            msg += f"，{unknown} 筆找不到 SKU 未套用"
        push = rep.get("push") or {}
        if push and push.get("action") != "pushed":
            reason = push.get("reason") or push.get("action") or "未知原因"
            self.status_var.set(f"{msg}｜⚠ 上傳雲端失敗：{reason}（上傳檔留在雲端，稍後自動重試）")
            return
        self.status_var.set(msg + "，已上傳雲端")

    def _after_mobile_poll(self, rep: dict):
        if rep.get("processed"):
            self._after_mobile_check(rep)

    def _auto_backup(self):
        r"""每天自動備份資料庫一次（保留最近 10 天）→ Documents\Tangle備份\每日自動備份。"""
        try:
            rep = backup_mod.daily_backup(self.db_path)
        except Exception as exc:  # noqa: BLE001
            self.status_var.set(f"自動備份失敗：{exc}")
            return
        if rep.get("created"):
            self.status_var.set(f"已自動備份資料庫：{rep['path']}（保留最近 10 天）")

    def _poll_mobile(self):
        cloud = getattr(self, "cloud", None)
        self._auto_backup()          # 一天一份；已做過就跳過（很省）
        if cloud and cloud.enabled and not cloud.readonly:
            cloud.sync_mobile_async(
                on_done=lambda rep: self.after(0, lambda: self._after_mobile_poll(rep)))
        self.after(60000, self._poll_mobile)

    def _build_orders_tab(self):
        top = ttk.Frame(self.tab_orders, padding=(6, 6))
        top.pack(fill="x")
        ttk.Label(top, text="篩選").pack(side="left")
        self.order_kind_var = tk.StringVar(value="全部")
        cb = ttk.Combobox(top, textvariable=self.order_kind_var, width=12, state="readonly",
                          values=["全部", "已安排", "未安排", "預購", "每日出貨"])
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_orders())
        ttk.Label(top, text="訂單號／SKU").pack(side="left", padx=(10, 0))
        self.order_search_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.order_search_var, width=24).pack(side="left", padx=6)
        self.order_search_var.trace_add("write", lambda *_: self.refresh_orders())
        self.order_summary = tk.StringVar()
        ttk.Label(top, textvariable=self.order_summary, font=f(True)).pack(side="right", padx=8)
        cols = [("order_no", "訂單號", 150, "w"), ("light_text", "能否出貨", 90, "center"),
                ("kind_text", "類型", 65, "center"), ("sku_count", "SKU 種數", 75, "center"),
                ("total_qty", "總件數", 65, "center"), ("shortage", "還缺", 55, "center"),
                ("sku_brief", "SKU（摘要）", 300, "w"),
                ("placed_at", "成立時間", 140, "center"), ("due_at", "過期時間", 140, "center")]
        self.order_table = DataTable(self.tab_orders, cols, height=26)
        self.order_table.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        ttk.Label(self.tab_orders, foreground="#555", text=(
            "一張訂單一列（同一訂單的 SKU 都在同一列）　｜　綠＝可出貨　黃＝等途補　紅＝缺貨"
            "　｜　點訂單號＝看這張訂單全部 SKU　長按訂單號＝複製　｜　＊＝日期由訂單號推定"
        )).pack(anchor="w", padx=8, pady=(0, 4))

    def refresh_orders(self):
        kw = self.order_search_var.get().strip().lower()
        if self.order_kind_var.get() == "每日出貨":
            rows = self.store.shipment_rows()
            if kw:
                rows = [r for r in rows if kw in r["order_no"].lower()
                        or kw in r["raw_sku"].lower() or kw in r["name"].lower()]
            self.order_table.set_rows([{
                "iid": f"S{r['id']}", "order_no": r["order_no"],
                "kind_text": "出貨（超出鎖定）" if r["status"] == "OVER" else "出貨",
                "raw_sku": r["raw_sku"], "name": r["name"], "qty": r["qty"],
                "imported_at": r["imported_at"],
                "tags": ("need",) if r["status"] == "OVER" else (),
            } for r in rows])
            self.order_summary.set(f"每日出貨 {len(rows)} 筆／{sum(r['qty'] for r in rows)} 件"
                                   f"（已依訂單號＋SKU 去重，不重複扣）")
            return
        kind = {"已安排": "ALLOCATED", "未安排": "PENDING",
                "預購": "PREORDER"}.get(self.order_kind_var.get())
        rows = self.store.order_summary_rows(kind)
        if kw:
            rows = [r for r in rows if kw in r["order_no"].lower()
                    or kw in r["sku_brief"].lower()]
        tag = {"green": "ok", "yellow": "wait", "red": "bad"}
        self.order_table.set_rows([{
            "iid": r["order_no"], "order_no": r["order_no"],
            "light_text": r["light_text"], "kind_text": r["kind_text"],
            "sku_count": r["sku_count"], "total_qty": r["total_qty"],
            "shortage": r["shortage"] or "", "sku_brief": r["sku_brief"],
            "placed_at": r["placed_at"] + ("＊" if r["est"] else ""),
            "due_at": r["due_at"], "tags": (tag[r["light"]],),
        } for r in rows])

        def _copy_order(row):
            order_no = row.get("order_no", "")
            self.clipboard_clear()
            self.clipboard_append(order_no)
            dialogs.toast(self, f"已複製訂單號 {order_no}")

        def _open_order(row):
            dialogs.OrderSkusDialog(self, self.store, row.get("order_no", "")).show()

        self.order_table.enable_gestures(on_longpress=_copy_order, on_double=_open_order,
                                         on_click=_open_order, click_column=0)
        n_ok = sum(1 for r in rows if r["light"] == "green")
        n_wait = sum(1 for r in rows if r["light"] == "yellow")
        n_bad = sum(1 for r in rows if r["light"] == "red")
        self.order_summary.set(f"{len(rows)} 張訂單：可出貨 {n_ok}／等途補 {n_wait}／缺貨 {n_bad}"
                               f"（共 {sum(r['total_qty'] for r in rows)} 件）")

    # ------------------------------------------------------------ 對照與設定
    def _build_mapping_tab(self):
        sub = ttk.Notebook(self.tab_mapping)
        sub.pack(fill="both", expand=True, padx=6, pady=6)
        page_alias = ttk.Frame(sub)
        page_ignore = ttk.Frame(sub)
        sub.add(page_alias, text="SKU 對照表")
        sub.add(page_ignore, text="忽略清單（非 Tangle／扭扭樂）")
        self.mapping_sub = sub

        top = ttk.Frame(page_alias, padding=(6, 6))
        top.pack(fill="x")
        ttk.Label(page_alias, text="待確認對照（自動建立但疑似既有 SKU）",
                  font=f(True)).pack(anchor="w", padx=8, pady=(8, 2))
        cols = [("raw_name", "原始 SKU 字串", 340, "w"), ("sku_name", "目前指向", 220, "w"),
                ("cand_name", "建議合併到", 220, "w"), ("cand_score", "相似度", 80, "center")]
        self.pending_table = DataTable(page_alias, cols, height=5)
        self.pending_table.pack(fill="x", padx=6)
        bar = ttk.Frame(page_alias, padding=(6, 4))
        bar.pack(fill="x")
        ttk.Button(bar, text="合併到建議 SKU", command=self.act_merge_pending).pack(side="left")
        ttk.Label(bar, text="手動指定").pack(side="left", padx=(18, 4))
        self.map_sku_var = tk.StringVar()
        self.map_combo = ttk.Combobox(bar, textvariable=self.map_sku_var, width=46, state="readonly")
        self.map_combo.pack(side="left")
        ttk.Button(bar, text="套用對照", command=self.act_apply_mapping).pack(side="left", padx=6)
        ttk.Button(bar, text="合併 SKU…", command=self.act_merge_skus).pack(side="left", padx=(18, 6))

        ttk.Label(page_alias, text="全部別名對照表", font=f(True)).pack(anchor="w", padx=8, pady=(10, 0))
        bar2 = ttk.Frame(page_alias, padding=(6, 4))
        bar2.pack(fill="x")
        ttk.Label(bar2, text="搜尋").pack(side="left")
        self.alias_search_var = tk.StringVar()
        ttk.Entry(bar2, textvariable=self.alias_search_var, width=30).pack(side="left", padx=6)
        self.alias_search_var.trace_add("write", lambda *_: self.refresh_mapping())
        cols2 = [("raw_name", "原始 SKU 字串", 380, "w"), ("name", "對應 SKU", 240, "w"),
                 ("code", "代碼", 80, "center"), ("source", "來源", 90, "center")]
        self.alias_table = DataTable(page_alias, cols2, height=12)
        self.alias_table.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        ttk.Label(page_ignore, text="已忽略的 SKU（非 Tangle／扭扭樂，匯入時直接跳過）",
                  font=f(True)).pack(anchor="w", padx=8, pady=(10, 4))
        bar3 = ttk.Frame(page_ignore, padding=(6, 4))
        bar3.pack(fill="x")
        ttk.Button(bar3, text="移除非 Tangle／扭扭樂 SKU",
                   command=self.act_purge_non_tangle).pack(side="left")
        ttk.Button(bar3, text="從忽略清單移除所選（恢復成可匯入）",
                   command=self.act_restore_ignore).pack(side="left", padx=8)
        cols3 = [("raw_name", "SKU 字串", 380, "w"), ("reason", "原因", 420, "w"),
                 ("created_at", "加入時間", 150, "center")]
        self.ignore_table = DataTable(page_ignore, cols3, height=20)
        self.ignore_table.pack(fill="both", expand=True, padx=6, pady=(0, 8))

    def refresh_mapping(self):
        pend = self.store.pending_aliases()
        self.pending_table.set_rows([{
            "iid": str(p["alias_id"]), "raw_name": p["raw_name"], "sku_name": p["sku_name"],
            "cand_name": p["cand_name"], "cand_score": f"{p['cand_score']:.2f}",
        } for p in pend])
        kw = self.alias_search_var.get().strip().lower()
        rows = self.store.all_aliases()
        if kw:
            rows = [r for r in rows if kw in r["raw_name"].lower() or kw in r["name"].lower()]
        self.alias_table.set_rows([{
            "iid": str(r["id"]), "raw_name": r["raw_name"], "name": r["name"], "code": r["code"],
            "source": {"seed": "內建對照", "auto": "自動建立", "manual": "手動"}.get(r["source"], r["source"]),
        } for r in rows])
        names = [f"{r['code']} {r['name']}" for r in self.store.overview()]
        self.map_combo.configure(values=names)
        self.ignore_table.set_rows([{
            "iid": r["raw_name"], "raw_name": r["raw_name"], "reason": r["reason"] or "",
            "created_at": r["created_at"],
        } for r in self.store.ignore_list()])

    # ------------------------------------------------------------ 匯入紀錄
    def _build_batches_tab(self):
        top = ttk.Frame(self.tab_batches, padding=(6, 6))
        top.pack(fill="x")
        ttk.Button(top, text="復原所選批次", command=self.act_undo_batch).pack(side="left")
        ttk.Label(top, text="（復原會刪除該批次匯入的訂單、流水與採購明細）").pack(side="left", padx=8)
        cols = [("id", "批次", 60, "center"), ("kind_text", "類型", 100, "center"),
                ("filename", "檔名", 380, "w"), ("imported_at", "匯入時間", 150, "center"),
                ("rows_total", "總列數", 80, "center"), ("rows_new", "新增", 70, "center"),
                ("rows_dup", "重複略過", 90, "center"), ("rows_skipped", "其他略過", 90, "center")]
        self.batch_table = DataTable(self.tab_batches, cols, height=26)
        self.batch_table.pack(fill="both", expand=True, padx=6, pady=(0, 6))

    def refresh_batches(self):
        self.batch_table.set_rows([{
            "iid": str(r["id"]), "id": r["id"], "kind_text": r["kind_text"],
            "filename": r["filename"], "imported_at": r["imported_at"],
            "rows_total": r["rows_total"], "rows_new": r["rows_new"], "rows_dup": r["rows_dup"],
            "rows_skipped": r["rows_skipped"],
        } for r in self.store.batches()])

    # ------------------------------------------------------------ 動作
    def set_mode(self, mode: str = "simple"):
        """切換介面：simple＝簡易版 2.0（單頁）、full＝完整版（原來的 8 個分頁）。"""
        if mode == "simple":
            if getattr(self, "quick", None) is None:
                from .quick_ui import QuickFrame
                self.quick = QuickFrame(self, self)
            self.mode = "simple"
            self.toolbar.pack_forget()
            self.nb.pack_forget()
            self.quick.pack(fill="both", expand=True, padx=4, pady=(2, 0), before=self.status_bar)
            self.config(menu="")
            self.title(f"{APP_TITLE} 簡易版 v{APP_VERSION}")
            try:                     # 簡易版視窗不超過螢幕一半（左右各半邊可以放別的視窗）
                sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
                w, h = max(760, sw // 2), max(470, sh // 2)
                self.state("normal")
                self.minsize(720, 440)
                self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
            except Exception:  # noqa: BLE001
                pass
            self.quick.refresh()
        else:
            self.mode = "full"
            if getattr(self, "quick", None) is not None:
                self.quick.pack_forget()
            self.toolbar.pack(fill="x", before=self.status_bar)
            self.nb.pack(fill="both", expand=True, padx=8, pady=(0, 4), before=self.status_bar)
            self._build_menu()
            self.title(f"{APP_TITLE} v{APP_VERSION}")
            try:
                self.state("normal")
                self.minsize(1200, 720)
                self.geometry("1400x860")
            except Exception:  # noqa: BLE001
                pass
            self.refresh_all()

    def refresh_all(self):
        self.refresh_inventory()
        self.refresh_need()
        self.refresh_purchase()
        self.refresh_stocktake()
        self.refresh_orders()
        self.refresh_mapping()
        self.refresh_batches()
        self.refresh_mobile()
        if getattr(self, "quick", None) is not None and getattr(self, "mode", "") == "simple":
            self.quick.refresh()

    @write_action
    def act_import(self, action: str):
        path = filedialog.askopenfilename(
            title="選擇 Excel 檔", filetypes=[("Excel 活頁簿", "*.xlsx *.xlsm"), ("所有檔案", "*.*")])
        if not path:
            return
        self._import_path(path, action, preset_kind=None)

    @write_action
    def act_import_orders(self, kind: str):
        path = filedialog.askopenfilename(
            title="選擇訂單 Excel 檔",
            filetypes=[("Excel 活頁簿", "*.xlsx *.xlsm"), ("所有檔案", "*.*")])
        if not path:
            return
        self._import_path(path, "orders", preset_kind=kind)

    def act_import_unallocated(self):
        """未安排訂單（含預購判斷）：過期時間 − 成立時間 > 3 天 → 預購。"""
        path = filedialog.askopenfilename(
            title="選擇未安排訂單 Excel 檔（需含訂單成立時間、訂單過期時間）",
            filetypes=[("Excel 活頁簿", "*.xlsx *.xlsm"), ("所有檔案", "*.*")])
        if not path:
            return
        try:
            rep = self.store.import_unallocated(path)
        except Exception as exc:
            messagebox.showerror("匯入失敗", str(exc))
            return
        self.refresh_all()
        self.nb.select(self.tab_orders)
        messagebox.showinfo(
            "未安排訂單匯入結果",
            f"新增 {rep['new']} 筆（未安排 {rep['pending']} 筆／預購 {rep['preorder']} 筆）\n"
            f"重複 {rep['dup']} 筆｜分類更新 {rep['upgraded']} 筆｜略過 {rep['skipped']} 筆\n"
            f"缺日期無法判斷 {rep['no_date']} 筆（列為未安排）\n\n"
            f"判斷規則：訂單過期時間 − 訂單成立時間 > {rep['threshold_days']:g} 天 → 預購訂單\n"
            f"三類訂單都會計入「訂單已鎖」。")
        self.status_var.set(f"未安排訂單：新增 {rep['new']} 筆（預購 {rep['preorder']}）")

    def act_locked_breakdown(self, iid: str | None = None):
        row = self.inv_table.selected()
        if iid:
            row = self.inv_table.row(iid) or row
        if not row:
            messagebox.showinfo("訂單已鎖明細", "請先選一個 SKU。")
            return
        from .dialogs import LockBreakdownDialog
        LockBreakdownDialog(self, self.store, row).show()

    def _on_inv_click(self, event):
        """點在「訂單已鎖」那一欄時，彈出三類訂單的鎖定明細。"""
        try:
            col = self.inv_table.tree.identify_column(event.x)
            iid = self.inv_table.tree.identify_row(event.y)
            if not iid or not col or col == "#0":
                return
            idx = int(col[1:]) - 1
            keys = self.inv_table._value_keys
            if 0 <= idx < len(keys) and keys[idx] == "locked":
                self.after(60, lambda: self.act_locked_breakdown(iid))
        except Exception:
            pass

    def _import_path(self, path: str, action: str, preset_kind: str | None):
        try:
            sheet = excelio.read_sheet(path)
        except Exception as exc:
            messagebox.showerror("無法讀取檔案", f"{exc}\n\n{path}")
            return
        dlg = ImportPreviewDialog(self, path, sheet, action)
        if preset_kind:
            dlg.kind_var.set(preset_kind)
        opts = dlg.show()
        if not opts:
            self.status_var.set("已取消匯入")
            return
        ship_rep = None
        try:
            if action == "inventory":
                rep = self.store.import_inventory(path, reset=opts["reset"])
                msg = (f"初始庫存匯入完成\n\nSKU 筆數：{rep['skus']}\n數量合計：{rep['qty_total']}\n"
                       f"略過列數：{rep['skipped']}")
            elif action == "orders":
                rep = self.store.import_orders(path, opts["kind"])
                msg = (f"訂單匯入完成（{ORDER_KIND_TEXT[rep['kind']]}）\n\n"
                       f"新增明細：{rep['new']} 筆\n重複略過：{rep['dup']} 筆\n"
                       f"無法解析略過：{rep['skipped']} 筆")
                if rep["new_skus"]:
                    msg += "\n\n新 SKU（已加入 SKU 列表）：\n" + "\n".join(f"・{x}" for x in rep["new_skus"][:15])
            elif action == "purchase":
                rep = self.store.import_purchase(path)
                msg = (f"採購單匯入完成\n\n新增明細：{rep['new']} 筆\n"
                       f"同集運單號合併：{rep['dup']} 筆\n略過：{rep['skipped']} 筆")
            elif action == "stocktake":
                rep = self.store.import_stocktake(path, label=opts["label"] or None)
                msg = (f"盤點匯入完成\n\n批次：{rep['label']}\n套用 SKU：{rep['lines']} 筆\n"
                       f"與帳面有差異：{rep['changed']} 筆\n略過：{len(rep['skipped'])} 筆")
            elif action == "shipment":
                ship_rep = self.store.import_shipments(path)
                msg = (f"每日出貨匯入：相符 {ship_rep['ok']} 筆／{ship_rep['qty']} 件，"
                       f"重複 {ship_rep['dup']} 筆，錯誤 {len(ship_rep['errors'])} 筆")
                # 同一次也匯入到貨表（＋現有庫存、−在途）
                arrival_path = (opts or {}).get("arrival_path") or ""
                if arrival_path:
                    try:
                        ship_rep["arrival"] = self.store.import_arrivals(arrival_path)
                    except Exception as exc:
                        ship_rep["arrival"] = {"ok": 0, "qty": 0, "dup": 0,
                                               "errors": [{"consolidation_no": "", "raw_sku": "",
                                                           "qty": "", "reason": f"到貨表匯入失敗：{exc}"}],
                                               "overs": []}
                    arr = ship_rep["arrival"]
                    msg += f"；同時到貨 {arr['ok']} 筆／{arr['qty']} 件"
            elif action == "arrival":
                arrival_rep = self.store.import_arrivals(
                    path, allow_unordered=(opts or {}).get("allow_unordered", False))
                msg = (f"到貨匯入：計入 {arrival_rep['ok']} 筆／{arrival_rep['qty']} 件，"
                       f"重複／已收滿 {arrival_rep['dup']} 筆，錯誤 {len(arrival_rep['errors'])} 筆")
            else:
                return
        except Exception as exc:
            messagebox.showerror("匯入失敗", str(exc))
            return
        self._mutated()
        self.status_var.set(msg.splitlines()[0])
        if ship_rep is not None:
            ShipmentResultDialog(self, ship_rep).show()
        else:
            messagebox.showinfo("匯入結果", msg)
        self.nb.select(self._tab_for(action))

    def _tab_for(self, action: str):
        return {"inventory": self.tab_inventory, "orders": self.tab_orders,
                "purchase": self.tab_purchase, "stocktake": self.tab_stocktake,
                "shipment": self.tab_orders, "arrival": self.tab_purchase}[action]

    @write_action
    def act_new_purchase(self):
        from .dialogs import PurchaseEntryDialog
        res = PurchaseEntryDialog(self, self.store).show()
        if not res:
            return
        self._mutated()
        self.nb.select(self.tab_purchase)
        messagebox.showinfo(
            "已新增採購單",
            f"採購平臺：{res['platform']}\n採購訂單號：{res['po_no']}\n"
            f"{res['lines']} 筆 SKU／{res['qty']} 件\n\n"
            "已列為「在途」。等集運單號到了，按「在途（設定集運單號）」把採購訂單選進同一張集運單。")

    def act_in_transit(self):
        from .dialogs import ConsolidationDialog
        rep = ConsolidationDialog(self, self.store).show()
        if not rep:
            return
        self._mutated()
        self.status_var.set(
            f"集運單 {rep['consolidation_no']} 已包含 {rep['po_count']} 張採購訂單")

    def act_receive(self):
        row = self.purchase_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先在上方選一張集運單（或先按「在途」建立集運單號）。")
            return
        cons = row["consolidation_no"]
        qty = row["qty"]
        if not messagebox.askyesno(
                "確認到貨",
                f"集運單 {cons}：{qty} 件\n\n"
                "按下「是」之後：\n"
                "• 數量會加進現有庫存\n"
                "• 這張集運單的明細會先歸檔（採購平臺／訂單號／SKU／數量），再從在途清空\n\n"
                "要繼續嗎？"):
            return
        try:
            got = self.store.receive_consolidation(cons)
        except Exception as exc:
            messagebox.showerror("到貨失敗", str(exc))
            return
        self._mutated()
        messagebox.showinfo(
            "已到貨",
            f"集運單 {cons}：{got['lines']} 筆明細／{got['qty']} 件已加進現有庫存。\n\n"
            "在途清單已清空這張集運單，明細已歸檔（選單：到貨歸檔查詢）。")

    def act_purchase_archive(self):
        rows = self.store.purchase_archive_rows(2000)
        win = tk.Toplevel(self)
        win.title("採購到貨歸檔（歷史查詢）")
        win.geometry("960x560")
        win.transient(self)
        top = ttk.Frame(win, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text=f"共 {len(rows)} 筆到貨明細（由「到貨」按鈕自動歸檔）",
                  font=f(True)).pack(side="left")
        cols = [("archived_at", "歸檔時間", 150, "center"),
                ("consolidation_no", "集運單號", 150, "w"),
                ("platform", "採購平臺", 90, "center"),
                ("po_no", "採購訂單號", 150, "w"),
                ("sku_code", "SKU 代碼", 80, "center"),
                ("sku_name", "SKU 名稱", 240, "w"),
                ("qty", "數量", 70, "center")]
        table = DataTable(win, cols, height=20)
        table.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        table.set_rows([{
            "iid": str(r["id"]), "archived_at": r["archived_at"],
            "consolidation_no": r["consolidation_no"] or "", "platform": r["platform"] or "—",
            "po_no": r["po_no"] or "", "sku_code": r["sku_code"] or "",
            "sku_name": r["sku_name"] or "", "qty": r["qty"],
        } for r in rows])

    @write_action
    def act_purchase_from_suggest(self):
        preset = {r["sku_id"]: r["suggest"] for r in self.store.purchase_need() if r["suggest"] > 0}
        if not preset:
            messagebox.showinfo("沒有需求", "目前沒有建議採購的 SKU。")
            return
        from .dialogs import PurchaseEntryDialog
        res = PurchaseEntryDialog(self, self.store).show()
        if not res:
            return
        self._mutated()
        self.nb.select(self.tab_purchase)

    def act_export_purchase(self):
        row = self.purchase_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先選擇一張採購單。")
            return
        cons = row["consolidation_no"]
        path = filedialog.asksaveasfilename(
            defaultextension=".xlsx", initialfile=f"採購單_{cons}.xlsx",
            filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        excelio.export_purchase_order(path, self.store, cons)
        self.status_var.set(f"已匯出採購單：{path}")
        messagebox.showinfo("匯出完成", f"已匯出：\n{path}")

    def act_export_stocktake_inventory(self):
        """匯出盤點後的現有庫存 Excel（可選欄位，含盤點日期）。"""
        dlg = ExportStocktakeDialog(self, self.store, default_dir=os.path.expanduser("~"))
        rep = dlg.show()
        if rep:
            self.status_var.set(f"已匯出盤點後現有庫存：{dlg.saved_path}（{rep['rows']} 筆）")

    def act_export_stocktake_day(self):
        """匯出某一天的盤點清單 Excel（已盤點在前、未盤點在後並備註「未盤點」）。"""
        dlg = ExportStocktakeDayDialog(self, self.store, default_dir=os.path.expanduser("~"))
        rep = dlg.show()
        if rep:
            self.status_var.set(
                f"已匯出 {rep['day']} 盤點清單：{rep['rows']} 筆（已盤點 {rep['counted']}、"
                f"未盤點 {rep['missing']}）→ {dlg.saved_path}")

    def act_export_all(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".xlsx",
            initialfile=f"Tangle庫存報表_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
            filetypes=[("Excel", "*.xlsx")])
        if not path:
            return
        excelio.export_workbook(path, self.store)
        self.status_var.set(f"已匯出報表：{path}")
        messagebox.showinfo("匯出完成", f"已匯出 6 個工作表：\n{path}")

    @write_action
    def act_manual_stocktake(self):
        res = StocktakeDialog(self, self.store).show()
        if not res:
            return
        rep = self.store.apply_stocktake(res["ts"], res["items"], res["label"])
        self._mutated()
        messagebox.showinfo(
            "盤點已套用",
            f"批次：{rep['label']}\n盤點時間：{rep['ts']}\nSKU：{rep['lines']} 筆\n"
            f"與帳面不同：{rep['changed']} 筆\n（差異已記錄，可在「盤點與差異」查詢）")
        self.nb.select(self.tab_stocktake)

    @write_action
    @write_action
    def act_import_sku_images(self):
        """匯入 SKU 配圖表（Excel：Image URL ＋ SKU 字串）→ 配對 SKU 圖片。"""
        path = filedialog.askopenfilename(
            parent=self, title="選擇 SKU 配圖表（Excel：Image URL ＋ SKU）",
            filetypes=[("Excel／CSV", "*.xlsx *.xlsm *.csv"), ("所有檔案", "*.*")])
        if not path:
            return
        try:
            dlg = SkuImageImportDialog(self, self.store, path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("讀取配圖表失敗", str(exc), parent=self)
            return
        res = dlg.show()
        if res and res.get("updated"):
            self._mutated("sync: 匯入 SKU 圖片")
            self.status_var.set(f"已匯入 SKU 圖片：更新 {len(res['updated'])} 個 SKU"
                                f"（略過 {len(res.get('skipped') or [])} 個已有圖片）")
            try:
                self.start_image_prefetch()
            except Exception:
                pass

    @write_action
    def act_new_sku(self):
        """新增 SKU（名稱、系列、品牌、條形碼）。"""
        dlg = SkuEditDialog(self, self.store, None)
        if dlg.show():
            self._mutated("sync: 新增 SKU")
            self._select_sku(dlg.saved_id)

    @write_action
    def act_edit_sku(self):
        row = self.inv_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先在 SKU 列表選擇一筆。")
            return
        dlg = SkuEditDialog(self, self.store, row["id"])
        if dlg.show():
            self._mutated()
            self._select_sku(dlg.saved_id)

    def _select_sku(self, sku_id):
        """在 SKU 清單選取某一筆（新增／編輯後定位）。"""
        if not sku_id:
            return
        try:
            tree = self.inv_table.tree
            iid = str(sku_id)
            if tree.exists(iid):
                tree.selection_set(iid)
                tree.focus(iid)
                tree.see(iid)
        except Exception:
            pass

    @write_action
    def act_purge_sku(self):
        row = self.inv_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先在 SKU 列表選擇一筆。")
            return
        if not messagebox.askyesno(
                "確認移除 SKU",
                f"要移除「{row['code']} {row['name']}」嗎？\n\n"
                "會一併刪除它的訂單明細、庫存流水、採購與出貨紀錄。\n"
                "移除後會列入忽略清單，之後匯入的同名 SKU 會自動跳過。"):
            return
        rep = self.store.purge_sku(row["id"])
        self._mutated()
        messagebox.showinfo("已移除", f"已移除 {rep.get('name', '')}。")

    @write_action
    def act_purge_non_tangle(self):
        rows = self.store.non_tangle_skus()
        if not rows:
            messagebox.showinfo("沒有可移除的 SKU", "目前所有 SKU 都有品牌，沒有非 Tangle／扭扭樂的商品。")
            return
        preview = "\n".join(f"・{r['code']} {r['name']}" for r in rows[:20])
        more = f"\n…另有 {len(rows) - 20} 筆" if len(rows) > 20 else ""
        if not messagebox.askyesno(
                "確認移除非 Tangle／扭扭樂 SKU",
                f"將移除 {len(rows)} 個 SKU，並一併刪除它們的訂單明細、庫存流水、採購與出貨紀錄：\n\n"
                f"{preview}{more}\n\n"
                "移除後會列入「忽略清單」，之後匯入的 Excel 若再出現同樣 SKU 會自動跳過。\n"
                "此動作無法復原，建議先「匯出 Excel 報表」備份。"):
            return
        rep = self.store.purge_non_tangle()
        self._mutated()
        messagebox.showinfo(
            "已移除",
            f"移除 {rep['count']} 個 SKU。\n"
            f"連帶刪除訂單明細 {rep['orders']} 筆、庫存流水 {rep['ledger']} 筆。")

    @write_action
    def act_restore_ignore(self):
        row = self.ignore_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先在忽略清單選擇一筆。")
            return
        if not messagebox.askyesno("取消忽略", f"讓「{row['raw_name']}」之後可以再被匯入？"):
            return
        self.store.remove_ignore(row["raw_name"])
        self._mutated()

    @write_action
    def act_manual_adjust(self):
        row = self.inv_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先在 SKU 列表選擇一筆。")
            return
        qty = simpledialog.askinteger("手動調整", f"{row['name']}\n輸入調整數量（可為負數）：",
                                      parent=self)
        if qty is None:
            return
        reason = simpledialog.askstring("調整原因", "請輸入原因（會寫入流水）：", parent=self)
        if reason is None:
            return
        self.store.manual_adjust(row["id"], qty, reason)
        self._mutated()

    @write_action
    def act_merge_pending(self):
        row = self.pending_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先選擇一筆待確認對照。")
            return
        pend = {str(p["alias_id"]): p for p in self.store.pending_aliases()}
        p = pend.get(str(row["iid"]))
        if not p:
            return
        if not messagebox.askyesno("確認合併",
                                   f"把「{p['raw_name']}」從「{p['sku_name']}」合併到「{p['cand_name']}」？\n"
                                   "訂單、庫存流水、採購明細都會一起移轉。"):
            return
        self.store.merge_sku(p["sku_id"], p["cand_id"])
        self._mutated()

    @write_action
    def act_merge_skus(self):
        """把兩個其實是同一商品的 SKU 合併（搬紀錄＋永久對照）。"""
        from .dialogs import MergeSkuDialog
        rep = MergeSkuDialog(self, self.store).show()
        if not rep:
            return
        self.refresh_all()
        m = rep["moved"]
        messagebox.showinfo(
            "合併完成",
            f"{rep['src']['code']} {rep['src']['name']} → {rep['dst']['code']} {rep['dst']['name']}\n\n"
            f"搬移：訂單 {m.get('orders', 0)} 筆｜出貨 {m.get('shipment', 0)} 筆"
            f"｜流水 {m.get('ledger', 0)} 筆｜採購 {m.get('purchase', 0)} 筆\n"
            f"建立永久對照 {m.get('aliases', 0)} 條（之後匯入會自動歸到目標 SKU）")
        self.status_var.set(
            f"已合併 SKU：{rep['src']['name']} → {rep['dst']['name']}")

    def act_apply_mapping(self):
        row = self.pending_table.selected() or self.alias_table.selected()
        if not row or not self.map_sku_var.get():
            messagebox.showinfo("請選擇", "請選擇要對照的原始 SKU，並指定目標 SKU。")
            return
        label = self.map_sku_var.get()
        sku_id = getattr(self.store, "_label_map", {}).get(label)
        if sku_id is None:
            sku_id = self.store.sku_label_map().get(label)
        if sku_id is None:
            messagebox.showerror("找不到 SKU", "請重新選擇目標 SKU。")
            return
        raw = row.get("raw_name")
        self.store.set_alias(raw, sku_id, "manual")
        self._mutated()

    @write_action
    def act_undo_batch(self):
        row = self.batch_table.selected()
        if not row:
            messagebox.showinfo("請選擇", "請先選擇要復原的匯入批次。")
            return
        if not messagebox.askyesno("確認復原", f"復原批次 #{row['id']}（{row['filename']}）？\n"
                                             "此批匯入的訂單、庫存流水與採購明細會被刪除。"):
            return
        self.store.delete_batch(int(row["id"]))
        self._mutated()

    # ------------------------------------------------------------ 雲端同步
    def _refresh_cloud_status(self):
        cloud = getattr(self, "cloud", None)
        if cloud is None:
            return
        self.cloud_var.set(cloud.status_text())
        self.cloud_label.configure(
            foreground="#C00000" if (cloud.readonly or cloud.last_error) else "#0A5")

    def _can_write(self) -> bool:
        cloud = getattr(self, "cloud", None)
        if cloud and cloud.readonly:
            holder = cloud.lock_holder or "其他辦公室"
            messagebox.showwarning(
                "唯讀模式",
                f"目前由「{holder}」在作業，為避免互相覆蓋資料，\n"
                "這台電腦暫時只能查詢。等對方關閉程式（或 45 分鐘後鎖過期）即可恢復作業。")
            return False
        return True

    def _mutated(self, msg: str = "sync: 更新資料庫"):
        self.refresh_all()
        cloud = getattr(self, "cloud", None)
        if cloud and cloud.enabled and not cloud.readonly:
            self.status_var.set("已更新，正在上傳到雲端…")
            cloud.push_async(msg, on_done=lambda rep: self.after(0, lambda: self._after_push(rep)))
        self._refresh_cloud_status()

    def _after_push(self, rep):
        self._refresh_cloud_status()
        act = rep.get("action")
        if act == "pushed":
            self.status_var.set(f"已同步到雲端（commit {rep.get('commit', '')}）")
        elif act == "conflict":
            self.status_var.set("雲端同步衝突：本機變更未上傳")
            messagebox.showwarning(
                "雲端同步衝突",
                "別的辦公室剛更新了資料庫，這次的本機變更沒有上傳（避免覆蓋別人）。\n\n"
                f"本機版本已另存備份：\n{rep.get('conflict_copy')}\n\n"
                "請重新開啟程式（會先下載最新版），再重新做這次的操作。")
        elif act == "blocked":
            self.status_var.set("唯讀模式：未上傳")
        elif act == "error":
            self.status_var.set(f"雲端同步失敗：{rep.get('reason')}")

    def _first_run_unlock(self) -> bool:
        """未設定同步時，若程式夾帶 sync.key 就要求輸入共用密碼。"""
        path, blob = keyblob.find_blob()
        if not blob:
            return False
        auto_pwd = os.environ.get("TANGLE_SYNC_PASSWORD")
        if auto_pwd:  # 供 IT 批次部署／自動化測試使用，不跳過驗證
            try:
                data = keyblob.open_blob(blob, auto_pwd)
                return self._apply_cloud_credentials(data, source=path)
            except Exception:
                pass
        retry = False
        while True:
            res = PasswordDialog(self, blob, retry=retry).show()
            if not res:
                return False
            ok = self._apply_cloud_credentials(res, source=path)
            if ok:
                return True
            retry = True

    def _apply_cloud_credentials(self, data: dict, source: str = "") -> bool:
        """驗證憑證可用後才寫入設定（避免存進壞掉的 token）。"""
        from .cloud import CloudError, GitHubClient
        try:
            info = GitHubClient(data["repo"], data["token"], data.get("branch", "main")).test()
        except CloudError as exc:
            messagebox.showerror("無法連線",
                                 str(exc) + "\n\n請確認網路，或向管理員索取新的密碼／憑證。")
            return False
        if not info.get("can_push"):
            messagebox.showwarning("權限不足", "這組憑證只能讀取，無法上傳庫存變更。請向管理員索取可寫入的憑證。")
        self.cloud.save_config(enabled=True, repo=data["repo"], branch=data.get("branch", "main"),
                               token=data["token"])
        self.status_var.set(f"已啟用雲端同步：{info.get('full_name')}（來源 {os.path.basename(source) if source else '手動輸入'}）")
        return True

    def act_cloud_relogin(self):
        path, blob = keyblob.find_blob()
        if not blob:
            messagebox.showinfo("沒有內建憑證",
                                "找不到 sync.key。\n請改用「設定 → 雲端同步設定」手動填入。")
            return
        res = PasswordDialog(self, blob).show()
        if not res:
            return
        if self._apply_cloud_credentials(res, source=path):
            self.cloud.readonly = False
            self._startup_sync()

    def _startup_sync(self):
        cloud = self.cloud
        self._refresh_cloud_status()
        if not cloud.enabled:
            if not self._first_run_unlock():
                self._refresh_cloud_status()
                return
        self.status_var.set("正在與雲端同步…")

        def work():
            rep = cloud.startup_sync()
            self.after(0, lambda: self._after_startup(rep))

        threading.Thread(target=work, daemon=True).start()

    def _after_startup(self, rep):
        self.refresh_all()
        self._auto_backup()
        self._refresh_cloud_status()
        cloud = self.cloud
        pull = rep.get("pull", {}) or {}
        if pull.get("action") == "pulled":
            kb = pull.get("bytes", 0) // 1024
            self.status_var.set(f"已從雲端下載最新資料庫（{kb} KB）")
        elif pull.get("action") == "conflict":
            self.status_var.set("雲端有更新，但本機也有未上傳變更")
            yes = messagebox.askyesno(
                "雲端有其他更新",
                "雲端資料比你上次同步的版本新，而這台電腦也有未上傳的變更。\n\n"
                "要「先上傳本機版本」嗎？\n"
                "選『是』＝上傳本機（雲端舊資料會被這次上傳取代）\n"
                "選『否』＝下載雲端版本（本機會先自動備份）")
            try:
                if yes:
                    r = cloud.push("sync: 本機優先上傳")
                    if r.get("action") == "conflict":
                        messagebox.showwarning("仍無法上傳", r.get("reason", ""))
                        if messagebox.askyesno(
                                "改用雲端版本",
                                "本機版本還是傳不上去（雲端比本機新）。\n要改用雲端版本嗎？"
                                "（本機會先自動備份）"):
                            r2 = cloud.pull(force=True)
                            if r2.get("action") == "pulled":
                                self.refresh_all()
                else:
                    r = cloud.pull(force=True)
                    if r.get("action") == "pulled":
                        self.refresh_all()
                        messagebox.showinfo("已下載", "已採用雲端版本（本機原檔已備份在 backups 資料夾）。")
            except Exception as exc:
                messagebox.showerror("同步失敗", str(exc))
        elif pull.get("action") == "none":
            self.status_var.set(f"雲端已是最新（{datetime.now().strftime('%H:%M')}）")
        elif pull.get("action") == "error":
            messagebox.showwarning("雲端同步失敗", pull.get("reason", ""))

        inbox = rep.get("inbox") or {}
        if inbox.get("processed"):
            lines = sum(int(s.get("applied") or 0) for s in inbox.get("sessions", []))
            self.status_var.set(f"已收取手機上傳 {inbox['processed']} 筆（{lines} 個 SKU）並同步到雲端")
            self.refresh_mobile()
        if rep.get("lock") is False or cloud.readonly:
            self._set_readonly(True)
            holder = cloud.lock_holder or "其他辦公室"
            messagebox.showwarning(
                "唯讀模式",
                f"目前由「{holder}」作業中，這台先以唯讀開啟。\n"
                "可以查詢、匯出，但不能匯入或修改。")
        else:
            self._set_readonly(False)
            self.after(60000, self._poll_mobile)

    def _set_readonly(self, flag: bool):
        state = "disabled" if flag else "normal"
        for b in getattr(self, "toolbar_buttons", []):
            try:
                b.configure(state=state)
            except Exception:
                pass
        self.cloud_var.set(self.cloud.status_text())

    def act_cloud_settings(self):
        res = CloudSettingsDialog(self, self.cloud).show()
        if not res:
            return
        self.cloud.save_config(**res)
        self._refresh_cloud_status()
        if self.cloud.enabled:
            self.status_var.set("已儲存雲端設定，正在同步…")
            self.cloud.readonly = False
            self._startup_sync()
        else:
            self.status_var.set("已關閉雲端同步（本機模式）")
        self._set_readonly(False)

    def act_cloud_push(self):
        if not self.cloud.enabled:
            messagebox.showinfo("未啟用", "請先在「設定 → 雲端同步設定」填入 repo 與 token。")
            return
        try:
            rep = self.cloud.push("sync: 手動上傳")
        except Exception as exc:
            messagebox.showerror("上傳失敗", str(exc))
            return
        self._after_push(rep)
        if rep.get("action") == "pushed":
            messagebox.showinfo("已上傳", f"資料庫已上傳到 {self.cloud.cfg['repo']}。")

    def _on_close(self):
        try:
            self.cloud.close()
        except Exception:
            pass
        try:
            self.store.close()
        except Exception:
            pass
        self.destroy()
        # 保險：確保行程立刻結束（背景執行緒不會拖住行程、鎖住 exe）
        os._exit(0)

    def act_check_update(self, silent: bool = False):
        """檢查 GitHub Releases 是否有新版本；silent=True 時只在有新版本時提示。"""
        import threading
        from . import update as upd
        try:                                  # 順手清掉舊的下載／更新暫存
            upd.cleanup_downloads()
            upd.cleanup_scripts(keep_pid=os.getpid())
        except Exception:                     # noqa: BLE001
            pass

        def work():
            try:
                info = upd.check_latest(APP_VERSION)
            except Exception as exc:                   # noqa: BLE001
                if not silent:
                    self.after(0, lambda: messagebox.showwarning(
                        "檢查更新", f"無法檢查更新：{exc}\n\n（可能是網路或 GitHub 暫時無法連線）",
                        parent=self))
                return
            self.after(0, lambda: self._on_update_checked(info, silent))

        if not silent:
            self.status_var.set("正在檢查更新…")
        threading.Thread(target=work, daemon=True).start()

    def _on_update_checked(self, info: dict, silent: bool):
        from . import update as upd
        self.update_info = info
        try:
            if info.get("newer"):
                self.update_btn.configure(text=f"系統更新（有新版 {info['latest']}）")
                self.status_var.set(f"有新版本 {info['latest']} —— 按「系統更新」即可更新")
                if silent:
                    dialogs.UpdateDialog(self, info).show()
            else:
                self.update_btn.configure(text="系統更新")
                if not silent:
                    self.status_var.set("已是最新版本")
                    messagebox.showinfo("檢查更新",
                                        f"目前版本 v{APP_VERSION} 已經是最新版本。", parent=self)
                else:
                    self.status_var.set(f"就緒（v{APP_VERSION} 已是最新）")
        except Exception:                              # noqa: BLE001
            pass

    def act_help(self):
        messagebox.showinfo(
            "使用說明",
            "標準作業流程：\n\n"
            "① 匯入初始庫存（品名SKU + 數量）——建立 SKU 列表與起始庫存。\n"
            "② 匯入已安排訂單——這批訂單的 SKU 數量計入「訂單已鎖」。\n"
            "③ 匯入未安排訂單——含預購判斷：訂單過期時間 − 訂單成立時間 > 3 天＝預購訂單，\n"
            "　　其餘列為未安排；缺日期者列為未安排並標記。\n"
            "④ 匯入預購訂單——直接指定為預購（不需要日期欄位）。\n"
            "　　※ 已安排＋未安排＋預購三類都計入「訂單已鎖」；\n"
            "　　　在庫存頁點「訂單已鎖」那一欄，會彈出三類各幾件的明細。\n"
            "⑤ 採購單——以集運單號彙總採購 SKU 與數量；到貨時 +現有庫存、−在途。\n"
            "⑥ 盤點——匯入盤點時間／SKU／實盤數量，盤點數為準，差異保存在「盤點與差異」。\n"
            "⑦ 每日出貨表——用「訂單號＋SKU」與三類已鎖訂單比對：\n"
            "　　相符 → 現有庫存 −實際出貨；該筆鎖定同步解除（剩餘鎖定歸 0）。\n"
            "　　同一訂單＋SKU 只扣一次；對不上或 SKU 不符一律列為錯誤且不扣。\n"
            "⑧ 到貨表——集運單號＋SKU 對應採購單，現有庫存 +、在途 −（可分次到貨）。\n\n"
            "現有庫存 = 初始 + 採購到貨 + 盤點差異 ± 手動調整 − 已出貨\n"
            "訂單已鎖（畫面欄位）= 已安排 + 未安排 + 預購 的總和\n"
            "　　整倉可用只扣「已安排 + 未安排」，預購另以「預購需求」計算建議採購\n"
            "預購需求 = 預購訂單尚未出貨的數量\n"
            "已出貨 = 每日出貨表實際扣掉的數量（累計）\n"
            "整倉可用 = 現有庫存 − 訂單已鎖 − 已出貨\n"
            "　　已出貨在「更新現有庫存之後歸零」，所以平時為 0；累計出貨看右側明細。\n"
            "建議採購 = max(0, 預購需求 − 整倉可用 − 在途採購)")


    def act_about(self):
        st = self.store.stats()
        messagebox.showinfo(
            "關於",
            f"{APP_TITLE} v{APP_VERSION}\n\n"
            f"資料庫：{self.db_path}\n"
            f"SKU {st['sku_count']} 筆｜訂單明細 已安排 {st['orders_allocated']}／未安排 {st['orders_pending']}／預購 {st['orders_preorder']} 筆\n\n"
            "本程式只依你匯入的 Excel 計算，不會自行產生數字。")
