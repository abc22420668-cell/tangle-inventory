"""Excel 讀取（自動辨識表頭）與匯出。"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .db import parse_dt

# 表頭關鍵字（依優先順序比對；同時支援簡體與繁體）
HEADER_HINTS: list[tuple[str, list[str]]] = [
    ("order_no", ["订单号", "訂單號", "订单编号", "訂單編號", "orderno"]),
    ("placed_at", ["订单成立时间", "訂單成立時間", "下单时间", "下單時間", "订单创建时间",
                   "订单时间", "成立时间", "下单日期", "创建时间", "订单日期"]),
    ("due_at", ["订单过期时间", "訂單過期時間", "过期时间", "過期時間", "出货期限", "出貨期限",
                "最晚出货时间", "最晚出貨時間", "预计出货时间", "預計出貨時間", "出货时间", "出貨時間"]),
    ("consolidation", ["集运单号", "集運單號", "运单号", "運單號", "集運編號", "集运编号"]),
    ("counted", ["盘点数量", "盤點數量", "实际数量", "實際數量", "库存数量", "庫存數量",
                 "现有数量", "現有數量", "盘点数", "盤點數", "实盘数", "實盤數"]),
    ("ts", ["盘点时间", "盤點時間", "盘点日期", "盤點日期", "时间", "時間", "日期"]),
    ("image", ["图片链接", "圖片鏈接", "图片", "圖片", "imageurl", "image"]),
    ("barcode", ["商品条形码", "商品條形碼", "条形码", "條形碼", "条码", "條碼", "barcode", "ean13",
                 "ean", "upc"]),
    ("qty", ["数量", "數量", "件数", "件數", "qty"]),
    ("sku", ["商品sku", "品名sku", "sku名称", "sku名稱", "sku", "商品编号", "商品編號", "卖家sku"]),
    ("name", ["品名", "名称", "名稱", "商品名称", "商品名稱"]),
]

FIELD_LABEL = {
    "order_no": "訂單號", "consolidation": "集運單號", "counted": "盤點數量",
    "ts": "日期時間", "image": "圖片鏈接", "qty": "數量", "sku": "SKU", "name": "品名SKU",
    "placed_at": "訂單成立時間", "due_at": "訂單過期時間", "barcode": "條形碼",
}


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return str(v).strip()


def _key(text: str) -> str:
    t = re.sub(r"[\s\u3000\-_()（）\[\]【】:：]+", "", str(text or "")).lower()
    return t


def parse_int(v, default=None):
    if v is None or v == "":
        return default
    if isinstance(v, (int,)):
        return int(v)
    if isinstance(v, float):
        return int(round(v))
    text = _key(str(v))
    text = text.replace(",", "")
    m = re.search(r"-?\d+", text)
    return int(m.group()) if m else default


def _match_field(header: str, used: set[str]) -> str | None:
    h = _key(header)
    if not h:
        return None
    for field, hints in HEADER_HINTS:
        if field in used:
            continue
        for hint in hints:
            k = _key(hint)
            if h == k or k in h:
                return field
    return None


def read_sheet(path: str) -> dict:
    """讀取第一個工作表，自動找出表頭列並對應欄位。

    回傳：{kind, header_row, columns{field:index}, rows[{field:value}], headers, sheet, warnings}
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active
    grid = [[c for c in row] for row in ws.iter_rows(values_only=True)]
    warnings: list[str] = []

    best = None
    for idx, row in enumerate(grid[:15]):
        used: set[str] = set()
        cols: dict[str, int] = {}
        for ci, cell in enumerate(row):
            field = _match_field(_cell_text(cell), used)
            if field:
                used.add(field)
                cols[field] = ci
        score = len(cols)
        if score >= 2 and (best is None or score > best[0]):
            best = (score, idx, cols)

    if best is None:
        raise ValueError("找不到可辨識的表頭（需含訂單號／SKU／數量等欄位）。")

    header_row = best[1]
    cols = best[2]
    headers = [_cell_text(c) for c in grid[header_row]]

    rows = []
    skipped = 0
    for row in grid[header_row + 1:]:
        rec = {}
        for field, ci in cols.items():
            rec[field] = row[ci] if ci < len(row) else None
        # 完全空白列直接略過
        if all(_cell_text(v) == "" for v in rec.values()):
            continue
        # 排除小計／合計列
        joined = " ".join(_cell_text(v) for v in rec.values())
        if re.search(r"^(合计|合計|小计|小計|总计|總計)", joined):
            skipped += 1
            continue
        rows.append(rec)

    kind = detect_kind(cols)
    if kind == "unknown":
        warnings.append("無法自動判斷檔案類型，請在上方手動指定。")
    return {
        "kind": kind,
        "header_row": header_row + 1,
        "columns": cols,
        "headers": headers,
        "rows": rows,
        "sheet": ws.title,
        "skipped": skipped,
        "warnings": warnings,
        "file_hash": sha256_file(path),
    }


def detect_kind(cols: dict) -> str:
    if "consolidation" in cols and ("sku" in cols or "name" in cols):
        return "purchase"
    if "counted" in cols and "order_no" not in cols:
        return "stocktake"
    if "ts" in cols and "order_no" not in cols:
        return "stocktake"
    if "order_no" in cols and ("sku" in cols or "name" in cols):
        return "orders"
    if ("name" in cols or "sku" in cols) and ("counted" in cols or "qty" in cols):
        return "inventory"
    return "unknown"


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- 匯出

_HDR_FILL = PatternFill("solid", fgColor="1F3864")
_HDR_FONT = Font(bold=True, color="FFFFFF", size=11)
_THIN = Side(style="thin", color="BFBFBF")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_WARN_FILL = PatternFill("solid", fgColor="FFF2CC")


def _write_sheet(ws, title: str, headers: list[str], rows: list[list], widths=None, highlight=None):
    ws.title = title
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = _HDR_FILL
        cell.font = _HDR_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _BORDER
    for r in rows:
        ws.append(r)
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=len(headers)):
        for cell in row:
            cell.border = _BORDER
            cell.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(ws.max_row, 1)}"
    for i, h in enumerate(headers, 1):
        width = (widths or {}).get(h)
        if width is None:
            longest = len(str(h))
            for row in rows[:200]:
                if i - 1 < len(row):
                    longest = max(longest, len(str(row[i - 1])))
            width = min(max(10, longest * 1.8), 46)
        ws.column_dimensions[get_column_letter(i)].width = width
    if highlight:
        for ridx in highlight:
            for cell in ws[ridx + 2]:
                cell.fill = _WARN_FILL


def export_workbook(path: str, store) -> str:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    ov = store.overview()
    _write_sheet(
        wb.create_sheet(), "SKU庫存總覽",
        ["SKU代碼", "SKU名稱", "品牌", "系列", "現有庫存", "訂單已鎖", "已出貨",
         "盤點調整", "整倉可用", "預購需求", "在途採購", "建議採購", "初始庫存",
         "採購到貨", "圖片連結", "備註"],
        [[r["code"], r["name"], r["brand"], r["series"], r["stock"], r["locked"], r["shipped"],
          r["stocktake_adj"], r["available"], r["preorder_demand"], r["in_transit"],
          r["need_order"], r["init_qty"], r["purchase_in"],
          r["image_url"] or "", r["note"] or ""] for r in ov],
        widths={"SKU名稱": 30, "圖片連結": 40, "備註": 24},
    )

    need = store.purchase_need()
    _write_sheet(
        wb.create_sheet(), "採購需求",
        ["SKU代碼", "SKU名稱", "品牌", "預購需求", "整倉可用", "在途採購", "建議採購", "訂單數"],
        [[r["code"], r["name"], r["brand"], r["demand"], r["available"], r["in_transit"],
          r["suggest"], r["order_count"]] for r in need],
        highlight=[i for i, r in enumerate(need) if r["suggest"] > 0],
    )

    ships = store.shipment_rows()
    _write_sheet(
        wb.create_sheet(), "每日出貨",
        ["訂單號", "SKU原始字串", "SKU代碼", "SKU名稱", "出貨數量", "鎖定量", "超出鎖定量", "狀態", "匯入時間"],
        [[r["order_no"], r["raw_sku"], r["code"], r["name"], r["qty"], r["locked_qty"],
          r["over_qty"], "超出鎖定量" if r["status"] == "OVER" else "相符",
          r["imported_at"]] for r in ships],
        widths={"SKU原始字串": 34},
        highlight=[i for i, r in enumerate(ships) if r["status"] == "OVER"],
    )

    po = store.purchase_rows()
    _write_sheet(
        wb.create_sheet(), "採購單",
        ["集運單號", "SKU代碼", "SKU名稱", "數量", "已到貨", "未到貨(在途)", "狀態", "建立時間", "到貨時間"],
        [[r["consolidation_no"], r["code"], r["name"], r["qty"],
          r.get("received_qty", 0), max(0, r["qty"] - r.get("received_qty", 0)),
          r["status_text"], r["created_at"], r["received_at"] or ""] for r in po],
    )

    st = store.stocktake_history()
    _write_sheet(
        wb.create_sheet(), "盤點差異",
        ["盤點時間", "盤點批次", "SKU代碼", "SKU名稱", "盤點數量", "帳面數量", "差異"],
        [[r["ts"], r["label"], r["code"], r["name"], r["counted"], r["book"], r["diff"]]
         for r in st],
        highlight=[i for i, r in enumerate(st) if r["diff"] != 0],
    )

    od = store.order_rows()
    _write_sheet(
        wb.create_sheet(), "訂單明細",
        ["訂單號", "類型", "原始SKU字串", "SKU代碼", "SKU名稱", "數量", "匯入時間"],
        [[r["order_no"], r["kind_text"], r["raw_sku"], r["code"], r["name"], r["qty"],
          r["imported_at"]] for r in od],
        widths={"原始SKU字串": 38},
    )

    bt = store.batches()
    _write_sheet(
        wb.create_sheet(), "匯入批次",
        ["批次", "類型", "檔名", "匯入時間", "總列數", "新增", "重複略過", "其他略過", "備註"],
        [[r["id"], r["kind_text"], r["filename"], r["imported_at"], r["rows_total"],
          r["rows_new"], r["rows_dup"], r["rows_skipped"], r["note"] or ""] for r in bt],
        widths={"檔名": 50},
    )

    wb.save(path)
    return path


def export_purchase_order(path: str, store, consolidation_no: str) -> str:
    rows = store.purchase_rows(consolidation_no)
    wb = openpyxl.Workbook()
    ws = wb.active
    total = sum(r["qty"] for r in rows)
    _write_sheet(
        ws, "採購單",
        ["集運單號", "SKU代碼", "SKU名稱", "數量", "狀態"],
        [[r["consolidation_no"], r["code"], r["name"], r["qty"], r["status_text"]] for r in rows],
    )
    ws.append(["合計", "", "", total, ""])
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
        cell.border = _BORDER
    wb.save(path)
    return path


def export_stocktake_inventory(path: str, store, fields: list[str] | None = None,
                               only_stocktaken: bool = True, sort_key: str = "series",
                               meta: dict | None = None) -> dict:
    """匯出「盤點後的現有庫存」Excel：可選欄位（含盤點日期），一個 SKU 一列。

    fields：store.STOCKTAKE_EXPORT_FIELDS 的 key 清單（依給定順序輸出）。
    sort_key：series（依系列，預設）／ code（依代碼）／ diff（依最近盤點差異，負的在前）。
    """
    labels = dict(store.STOCKTAKE_EXPORT_FIELDS)
    if fields is None:
        fields = store.STOCKTAKE_EXPORT_DEFAULT
    fields = [f for f in fields if f in labels]
    if not fields:
        raise ValueError("至少要選一個欄位。")
    rows = store.stocktake_inventory_rows(only_stocktaken=only_stocktaken)
    if sort_key == "code":
        rows.sort(key=lambda r: r["code"])
    elif sort_key == "diff":
        rows.sort(key=lambda r: (r["last_diff"] is None, r["last_diff"] or 0,
                                 r["series"] or "", r["code"]))
    else:
        rows.sort(key=lambda r: ((r["series"] or "（未分類）") == "（未分類）",
                                 r["series"] or "", r["code"]))
    headers = [labels[f] for f in fields]
    data = [[r.get(f) if r.get(f) is not None else "" for f in fields] for r in rows]

    wb = openpyxl.Workbook()
    ws = wb.active
    _write_sheet(ws, "盤點後現有庫存", headers, data,
                 widths={"SKU名稱": 30, "圖片連結": 40, "備註": 24, "條形碼": 22,
                         "系列": 16, "最近盤點時間": 20, "盤點日期": 12})
    hi = []
    for i, r in enumerate(rows):
        bad = (r["stock"] < 0) or (r["last_diff"] is not None and r["last_diff"] != 0)
        if bad:
            hi.append(i)
    if hi:
        for ridx in hi:
            for cell in ws[ridx + 2]:
                cell.fill = _WARN_FILL

    info = wb.create_sheet("匯出資訊")
    info.column_dimensions["A"].width = 18
    info.column_dimensions["B"].width = 70
    lines = [
        ("匯出時間", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("報表", "盤點後的現有庫存"),
        ("範圍", "只含盤點過的 SKU" if only_stocktaken else "全部 SKU（沒盤點過的盤點欄位留空）"),
        ("排序", {"series": "依系列", "code": "依代碼", "diff": "依最近盤點差異"}.get(sort_key, sort_key)),
        ("筆數", len(rows)),
        ("欄位", "、".join(headers)),
        ("說明", "「盤點日期／最近盤點數量／最近盤點帳面／最近盤點差異」取每個 SKU 最近一次盤點（手動盤點、Excel 匯入、手機盤點都算）。"
                 "「現有庫存」是目前庫存（初始＋到貨＋手機入庫＋盤點差異±調整−已出貨）。"),
    ]
    if meta:
        lines.extend((str(k), str(v)) for k, v in meta.items())
    for k, v in lines:
        info.append([k, v])
    for cell in info["A"]:
        cell.font = Font(bold=True)
    wb.save(path)
    return {"path": path, "rows": len(rows), "fields": fields}


_MISS_FILL = PatternFill("solid", fgColor="F2F2F2")


def export_stocktake_day(path: str, store, day: str = "", fields: list[str] | None = None,
                         meta: dict | None = None) -> dict:
    """匯出某一天的盤點清單 Excel：那天盤點過的 SKU 列在一起（前面），沒盤點的列在一起（後面、備註「未盤點」）。

    fields：store.STOCKTAKE_DAY_FIELDS 的 key 清單（依給定順序輸出）。
    """
    labels = dict(store.STOCKTAKE_DAY_FIELDS)
    if fields is None:
        fields = store.STOCKTAKE_DAY_DEFAULT
    fields = [f for f in fields if f in labels]
    if not fields:
        raise ValueError("至少要選一個欄位。")
    day = (str(day or "").strip() or datetime.now().strftime("%Y-%m-%d"))[:10]
    rows = store.stocktake_day_rows(day)
    headers = [labels[f] for f in fields]
    data = [[(r.get(f) if r.get(f) is not None else "") for f in fields] for r in rows]

    wb = openpyxl.Workbook()
    ws = wb.active
    _write_sheet(ws, f"盤點清單 {day}", headers, data,
                 widths={"SKU": 26, "SKU代碼": 10, "系列": 14, "條形碼": 22, "數量": 8,
                         "盤點日期": 12, "備註": 12, "最近盤點日期": 14,
                         "最近盤點數量": 12, "最近盤點差異": 12, "盤點次數": 10,
                         "整倉可用": 10, "訂單已鎖": 10})
    for i, r in enumerate(rows):
        if not r["counted_today"]:
            for cell in ws[i + 2]:
                cell.fill = _MISS_FILL

    counted = [r for r in rows if r["counted_today"]]
    missing = [r for r in rows if not r["counted_today"]]
    info = wb.create_sheet("匯出資訊")
    info.column_dimensions["A"].width = 18
    info.column_dimensions["B"].width = 70
    lines = [
        ("匯出時間", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("報表", f"{day} 盤點清單"),
        ("盤點日期", day),
        ("已盤點", f"{len(counted)} 個 SKU／{sum(int(r['stock'] or 0) for r in counted)} 件"),
        ("未盤點", f"{len(missing)} 個 SKU（備註標「未盤點」，排在後面、灰底）"),
        ("筆數", len(rows)),
        ("欄位", "、".join(headers)),
        ("說明", "「數量」＝現有庫存（今日已盤點的就是今天盤點的數量，除非之後又出貨）。"
                 "「盤點日期」只有當天盤點過的才有值；沒盤點的看「最近盤點日期」。"),
    ]
    if meta:
        lines.extend((str(k), str(v)) for k, v in meta.items())
    for k, v in lines:
        info.append([k, v])
    for cell in info["A"]:
        cell.font = Font(bold=True)
    wb.save(path)
    return {"path": path, "day": day, "rows": len(rows), "counted": len(counted),
            "counted_qty": sum(int(r["stock"] or 0) for r in counted),
            "missing": len(missing), "fields": headers}


def export_quick_ship_summary(path: str, store, summary: dict | None = None) -> dict:
    """匯出簡易版「出庫總單」Excel：含出庫日期、依訂單明細、依 SKU 匯總。"""
    if summary is None:
        from . import quick as _quick
        summary = _quick.ship_summary(store)
    wb = openpyxl.Workbook()
    ws = wb.active
    detail = [[d["order_no"], d["name"], d["series"] or "", int(d["qty"])] for d in summary["detail"]]
    _write_sheet(ws, "出庫總單", ["訂單號", "SKU", "系列", "數量"], detail,
                 widths={"訂單號": 24, "SKU": 30, "系列": 14, "數量": 8})
    ws2 = wb.create_sheet("依 SKU 匯總")
    rows2 = [[r["name"], r["series"] or "", int(r["qty"]), int(r["stock"]), int(r["after"]),
              "不足" if r["short"] else "OK"] for r in summary["by_sku"]]
    _write_sheet(ws2, "依 SKU 匯總", ["SKU", "系列", "出庫數量", "現有庫存", "出庫後庫存", "檢查"], rows2,
                 widths={"SKU": 30, "系列": 14, "出庫數量": 10, "現有庫存": 10, "出庫後庫存": 12, "檢查": 8})
    info = wb.create_sheet("匯出資訊")
    info.column_dimensions["A"].width = 16
    info.column_dimensions["B"].width = 70
    for k, v in [("匯出時間", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                 ("出庫日期", summary["date"]),
                 ("訂單數", summary["orders"]), ("明細數", summary["lines"]),
                 ("總件數", summary["total_qty"]),
                 ("訂單號", "、".join(summary["order_nos"])),
                 ("說明", "這是「尚未寄出」的出庫總單（最後確認用）；按下「確定寄出」後才會扣現有庫存。")]:
        info.append([k, v])
    for cell in info["A"]:
        cell.font = Font(bold=True)
    wb.save(path)
    return {"path": path, "date": summary["date"], "lines": summary["lines"],
            "orders": summary["orders"], "qty": summary["total_qty"]}
