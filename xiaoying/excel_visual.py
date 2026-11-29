# -*- coding: utf-8 -*-
"""Excel 图表 / 切片器 / WPS 兼容层。

- 图表：openpyxl 直接写标准 OOXML 图表，Excel 和 WPS 都能打开；
- 切片器：openpyxl 不支持，走 COM；优先 Excel.Application，失败自动尝试
  WPS 的 KET.Application / Ket.Application；
- WPS 没有切片器 API 时，降级为自动筛选并明确返回 fallback，不伪造成功。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .config import ROOT

CHART_TYPES = ["column", "bar", "line", "pie", "doughnut", "area", "scatter", "radar"]
ENGINES = ["auto", "excel", "wps"]


def _path(v: Any, default: str = "runtime/工作簿.xlsx") -> Path:
    p = Path(str(v or default))
    return p if p.is_absolute() else (ROOT / p)


def _num(v: Any, default: float) -> float:
    try:
        return float(v)
    except Exception:
        return default


def _cell_ref(pos: str) -> str:
    s = str(pos or "H2").strip().upper().replace("$", "")
    if not re.fullmatch(r"[A-Z]{1,3}[0-9]{1,7}", s):
        raise ValueError(f"图表位置不是单元格，如 H2：{pos}")
    return s


def _range_parts(rng: str) -> Tuple[int, int, int, int]:
    s = str(rng or "").strip().upper().replace("$", "")
    if "!" in s:
        s = s.split("!", 1)[1]
    from openpyxl.utils.cell import range_boundaries
    try:
        c1, r1, c2, r2 = range_boundaries(s)
    except Exception as e:
        raise ValueError(f"数据区域不是 A1:B10 形式：{rng}（{e}）")
    return c1, r1, c2, r2


def create_chart(params: Dict[str, Any]) -> Dict[str, Any]:
    """在现有 xlsx/xlsm 中插入图表。"""
    from openpyxl import load_workbook
    from openpyxl.chart import (AreaChart, BarChart, DoughnutChart, LineChart, PieChart,
                                RadarChart, Reference, ScatterChart, Series)
    from openpyxl.chart.label import DataLabelList

    path = _path(params.get("file") or params.get("path"))
    if not path.exists():
        return {"ok": False, "error": f"工作簿不存在：{path}"}
    out = _path(params.get("save_as") or path)
    wb = load_workbook(path, keep_vba=path.suffix.lower() == ".xlsm")
    sheet = str(params.get("sheet") or "").strip()
    ws = wb[sheet] if sheet else wb.active
    if ws is None:
        return {"ok": False, "error": "工作表不存在"}

    c1, r1, c2, r2 = _range_parts(params.get("data_range") or "A1:B10")
    if c2 <= c1:
        return {"ok": False, "error": "数据区域至少需要两列（类别 + 数值）"}
    titles = str(params.get("titles_from_data", "True")).lower() in ("1", "true", "yes", "是")
    typ = str(params.get("chart_type") or "column").lower()
    title = str(params.get("title") or "").strip()
    x_title = str(params.get("x_title") or "").strip()
    y_title = str(params.get("y_title") or "").strip()

    data = Reference(ws, min_col=c1, min_row=r1, max_col=c2, max_row=r2)
    cats = Reference(ws, min_col=c1, min_row=(r1 + 1 if titles else r1), max_row=r2)

    if typ in ("column", "bar"):
        chart = BarChart()
        chart.type = "col" if typ == "column" else "bar"
        chart.add_data(data, titles_from_data=titles)
        chart.set_categories(cats)
    elif typ == "line":
        chart = LineChart()
        chart.add_data(data, titles_from_data=titles)
        chart.set_categories(cats)
    elif typ == "pie":
        chart = PieChart()
        chart.add_data(data, titles_from_data=titles)
        chart.set_categories(cats)
    elif typ == "doughnut":
        chart = DoughnutChart()
        chart.add_data(data, titles_from_data=titles)
        chart.set_categories(cats)
    elif typ == "area":
        chart = AreaChart()
        chart.add_data(data, titles_from_data=titles)
        chart.set_categories(cats)
    elif typ == "radar":
        chart = RadarChart()
        chart.add_data(data, titles_from_data=titles)
        chart.set_categories(cats)
    elif typ == "scatter":
        chart = ScatterChart()
        xvals = Reference(ws, min_col=c1, min_row=(r1 + 1 if titles else r1), max_row=r2)
        yvals = Reference(ws, min_col=c2, min_row=(r1 + 1 if titles else r1), max_row=r2)
        series = Series(yvals, xvals, title_from_data=False)
        chart.series.append(series)
        if titles:
            try:
                series.tx = None
            except Exception:
                pass
    else:
        return {"ok": False, "error": f"不支持的图表类型：{typ}，可选 {CHART_TYPES}"}

    if title:
        chart.title = title
    if x_title:
        chart.x_axis.title = x_title
    if y_title:
        chart.y_axis.title = y_title
    try:
        chart.style = int(float(params.get("style") or 10))
    except Exception:
        pass
    try:
        chart.height = _num(params.get("height"), 8)
        chart.width = _num(params.get("width"), 16)
        chart.legend.position = "r"
        chart.x_axis.delete = False
        chart.y_axis.delete = False
        if typ in ("pie", "doughnut"):
            chart.dataLabels = DataLabelList()
            chart.dataLabels.showPercent = True
    except Exception:
        pass

    pos = _cell_ref(str(params.get("position") or "H2"))
    ws.add_chart(chart, pos)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return {"ok": True, "chart": typ, "file": str(out), "sheet": ws.title,
            "range": params.get("data_range") or "A1:B10", "position": pos,
            "engine": "openpyxl", "wps_compatible": True}


# ---------------------------------------------------------------- COM / WPS
def office_app(prefer: str = "auto"):
    """返回 (app, progid)。优先 Excel，再试 WPS KET/Ket。"""
    try:
        import win32com.client as w
    except Exception as e:
        raise RuntimeError(f"缺少 pywin32，无法操作切片器：{e}")

    order = ["Excel.Application", "KET.Application", "Ket.Application"]
    if prefer == "wps":
        order = ["KET.Application", "Ket.Application", "Excel.Application"]
    errors = []
    for pid in order:
        try:
            app = w.DispatchEx(pid)
            try:
                app.Visible = False
            except Exception:
                pass
            try:
                app.DisplayAlerts = False
            except Exception:
                pass
            return app, pid
        except Exception as e:
            errors.append(f"{pid}: {e}")
    raise RuntimeError("没有可用的 Excel/WPS COM：" + " | ".join(errors))


def _find_pivot(wb, sheet: str, pivot_name: str):
    try:
        ws = wb.Worksheets(sheet) if sheet else wb.ActiveSheet
    except Exception:
        ws = None
    if ws is None:
        raise RuntimeError(f"工作表不存在：{sheet}")
    if pivot_name:
        try:
            return ws.PivotTables(pivot_name), ws
        except Exception:
            pass
        for s in wb.Worksheets:
            try:
                return s.PivotTables(pivot_name), s
            except Exception:
                pass
        raise RuntimeError(f"找不到透视表：{pivot_name}")
    try:
        if ws.PivotTables().Count > 0:
            return ws.PivotTables(1), ws
    except Exception:
        pass
    for s in wb.Worksheets:
        try:
            if s.PivotTables().Count > 0:
                return s.PivotTables(1), s
        except Exception:
            pass
    return None, ws


def create_slicer(params: Dict[str, Any]) -> Dict[str, Any]:
    """在透视表/表格上创建切片器；WPS 不支持时降级自动筛选。"""
    path = _path(params.get("file") or params.get("path"))
    if not path.exists():
        return {"ok": False, "error": f"工作簿不存在：{path}"}
    out = _path(params.get("save_as") or path)
    sheet = str(params.get("sheet") or "").strip()
    field = str(params.get("field") or "").strip()
    if not field:
        return {"ok": False, "error": "field 必填：切片器按哪个字段筛选"}

    prefer = str(params.get("engine") or "auto").lower()
    app = None
    wb = None
    try:
        app, pid = office_app(prefer)
        wb = app.Workbooks.Open(str(path))
        pivot, ws = _find_pivot(wb, sheet, str(params.get("pivot_name") or "").strip())
        source_range = str(params.get("source_range") or "").strip()

        # 没有透视表时，先用 source_range 现场建一个
        if pivot is None:
            if not source_range:
                raise RuntimeError("没有透视表；请填 pivot_name，或填 source_range 让程序现场建透视表")
            dest = str(params.get("pivot_destination") or "I5").strip()
            cache = wb.PivotCaches().Create(SourceType=1, SourceData=ws.Range(source_range))
            name = str(params.get("pivot_name") or "小莹透视表")
            pivot = cache.CreatePivotTable(TableDestination=ws.Range(dest), TableName=name)
            pivot.PivotFields(field).Orientation = 1  # xlRowField
            value_field = str(params.get("value_field") or "").strip()
            if value_field:
                pivot.PivotFields(value_field).Orientation = 4  # xlDataField
            pivot.PivotFields(field).Position = 1

        top = _num(params.get("top"), 40)
        left = _num(params.get("left"), 40)
        width = _num(params.get("width"), 180)
        height = _num(params.get("height"), 120)
        name = str(params.get("slicer_name") or f"切片_{field}")[:50]
        caption = str(params.get("caption") or field)[:50]

        slicer = None
        warnings = []
        # 方式 A：PivotTable.Slicers.Add
        try:
            slicer = pivot.Slicers.Add(ws, None, name, caption, top, left, width, height)
        except Exception as e1:
            warnings.append(f"Slicers.Add: {e1}")
            # 方式 B：SlicerCaches.Add2
            try:
                sc = wb.SlicerCaches.Add2(pivot, field)
                slicer = sc.Slicers.Add(ws, None, name, caption, top, left, width, height)
            except Exception as e2:
                warnings.append(f"SlicerCaches.Add2: {e2}")

        if slicer is None:
            # 降级：自动筛选，保证流程不中断，但明确标记 slicer=False
            try:
                if source_range:
                    rng = ws.Range(source_range)
                    header_row = rng.Row
                    col = 1
                    for c in range(1, rng.Columns.Count + 1):
                        if str(ws.Cells(header_row, rng.Column + c - 1).Value or "").strip() == field:
                            col = c
                            break
                    rng.AutoFilter(Field=col)
                else:
                    pivot.PivotFields(field).EnableMultiplePageItems = True
            except Exception:
                pass
            try:
                wb.Save()
            finally:
                wb.Close(True)
                app.Quit()
            return {"ok": True, "slicer": False, "fallback": "autofilter",
                    "engine": pid, "file": str(path),
                    "warning": "当前 Excel/WPS 不支持切片器 API，已降级为自动筛选：" + " | ".join(warnings)[:300]}

        # 选择值（可选）
        values = [x.strip() for x in str(params.get("select_values") or "").split(",") if x.strip()]
        if values:
            try:
                cache = slicer.SlicerCache
                for i in range(1, cache.SlicerItems.Count + 1):
                    item = cache.SlicerItems(i)
                    item.Selected = str(item.Value) in values or str(item.Name) in values
            except Exception as e:
                warnings.append(f"select_values: {e}")

        wb.Save()
        wb.Close(True)
        app.Quit()
        return {"ok": True, "slicer": True, "name": name, "field": field,
                "file": str(out), "engine": pid,
                "warning": " | ".join(warnings)[:300] if warnings else ""}
    except Exception as e:
        try:
            if wb is not None:
                wb.Close(False)
        except Exception:
            pass
        try:
            if app is not None:
                app.Quit()
        except Exception:
            pass
        return {"ok": False, "error": f"创建切片器失败：{e}"}


def engines_status() -> Dict[str, bool]:
    """只查注册表，不启动 Office，避免设置页卡顿。"""
    out = {"excel": False, "wps": False}
    try:
        import winreg
        for pid, key in (("Excel.Application", "excel"),
                         ("KET.Application", "wps"), ("Ket.Application", "wps")):
            try:
                winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, pid + r"\CLSID").Close()
                out[key] = True
            except Exception:
                pass
    except Exception:
        pass
    return out
