# -*- coding: utf-8 -*-
"""通用办公能力：直接生成 xlsx / docx，不靠鼠标点单元格。

设计原则：
- 结构化任务优先直接生成文件，Excel / Word 只负责打开校对；
- 不写截图、不建临时图片目录；
- 所有输出统一放 runtime/agent_out，文件名带时间戳，避免覆盖。
"""
from __future__ import annotations

import csv
import datetime as _dt
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .config import ROOT

OUT_DIR = ROOT / "runtime" / "agent_out"


def _safe_name(name: str, suffix: str) -> str:
    base = re.sub(r"[\\/:*?\"<>|\r\n]+", "_", str(name or "小莹输出")).strip("_ ")
    base = base[:48] or "小莹输出"
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{base}_{stamp}{suffix}"


def ensure_out_dir() -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUT_DIR


def _cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (int, float, str, bool)):
        return value
    return str(value)


def make_xlsx(title: str, columns: Sequence[str], rows: Sequence[Sequence[Any]] | Sequence[Dict[str, Any]],
              filename: str = "", note: str = "") -> Dict[str, Any]:
    """生成带表头、筛选、冻结首行和列宽的 Excel。"""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    ensure_out_dir()
    path = OUT_DIR / (filename or _safe_name(title, ".xlsx"))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (re.sub(r"[\\/:*?\[\]]+", "_", title) or "数据")[:31]

    cols = [str(c) for c in columns]
    if rows and isinstance(rows[0], dict):
        extra = [k for r in rows for k in r.keys() if k not in cols]
        cols += [str(k) for k in extra if k not in cols]
    ws.append(cols)

    for row in rows:
        if isinstance(row, dict):
            ws.append([_cell(row.get(c, "")) for c in cols])
        else:
            ws.append([_cell(v) for v in list(row)[:len(cols)]])

    head_fill = PatternFill("solid", fgColor="0B1220")
    head_font = Font(color="FFFFFF", bold=True)
    thin = Side(style="thin", color="E4E7EC")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for c in range(1, len(cols) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = head_fill
        cell.font = head_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
        vals = [len(str(cols[c - 1])) + 4]
        vals.extend(len(str(ws.cell(row=r, column=c).value or "")) + 2
                    for r in range(2, min(ws.max_row, 80) + 1))
        width = max(10, min(38, max(vals)))
        ws.column_dimensions[get_column_letter(c)].width = width
    for r in range(2, ws.max_row + 1):
        for c in range(1, len(cols) + 1):
            ws.cell(row=r, column=c).border = border
            ws.cell(row=r, column=c).alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"
    if ws.max_row >= 2:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{ws.max_row}"
    if note:
        ws.cell(row=ws.max_row + 2, column=1, value="说明：" + note).font = Font(color="667085", size=9)
    wb.save(path)
    return {"ok": True, "path": str(path), "rows": len(rows), "columns": cols}


def make_csv(title: str, columns: Sequence[str], rows: Sequence[Sequence[Any]],
             filename: str = "") -> Dict[str, Any]:
    ensure_out_dir()
    path = OUT_DIR / (filename or _safe_name(title, ".csv"))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([str(c) for c in columns])
        for row in rows:
            w.writerow([_cell(v) for v in row])
    return {"ok": True, "path": str(path), "rows": len(rows)}


def make_docx(title: str, body: str, filename: str = "", subtitle: str = "") -> Dict[str, Any]:
    """生成 Word：标题、可选副标题、正文按空行分段。"""
    from docx import Document
    from docx.shared import Pt

    ensure_out_dir()
    path = OUT_DIR / (filename or _safe_name(title, ".docx"))
    doc = Document()
    styles = doc.styles
    try:
        styles["Normal"].font.name = "Microsoft YaHei"
        styles["Normal"].font.size = Pt(11)
    except Exception:
        pass
    doc.add_heading(title or "小莹文档", level=0)
    if subtitle:
        p = doc.add_paragraph(subtitle)
        if p.runs:
            p.runs[0].italic = True
    blocks = [b.strip() for b in re.split(r"\n\s*\n", str(body or "")) if b.strip()]
    for block in blocks:
        for line in block.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("### "):
                doc.add_heading(line[4:], level=3)
            elif line.startswith("## "):
                doc.add_heading(line[3:], level=2)
            elif line.startswith("# "):
                doc.add_heading(line[2:], level=1)
            elif re.match(r"^[一二三四五六七八九十]+、", line) or re.match(r"^\d+\.", line):
                doc.add_paragraph(line)
            else:
                doc.add_paragraph(line)
    doc.save(path)
    text = "\n".join(p.text for p in doc.paragraphs)
    chars = len(re.findall(r"[\u4e00-\u9fff]", text))
    return {"ok": True, "path": str(path), "chars": chars, "paragraphs": len(doc.paragraphs)}


def essay(llm, title: str, chars: int = 1000, requirements: str = "") -> Dict[str, Any]:
    """让模型写正文，再用 Word 落盘；字数不足自动补写一次。"""
    if llm is None or not getattr(llm, "ready", False):
        raise RuntimeError("当前模型未就绪，无法写作；请先在设置里检查模型端点")
    target = max(300, int(chars or 1000))
    sys_prompt = (
        "你是中文写作助手。直接输出正文，不要解释写作过程，不要输出 Markdown 代码块。"
        "文章要有明确标题、开头、分段展开和收束；语言自然，不要堆砌空话。"
    )
    try:
        from . import memory_store
        # 本地写作入口：偏好 + 相关经验段一起注入；外部网关才只注偏好。
        _mem = memory_store.get_memory().segment(query=f"{title} {requirements}", limit=4)
        if _mem:
            sys_prompt += "\n" + _mem
    except Exception:
        _mem = ""
    user = (
        f"题目：{title}\n目标字数：不少于 {target} 个汉字（允许 ±10%）。\n"
        f"额外要求：{requirements or '无'}\n"
        "请直接写正文，标题单独一行。"
    )
    text = str(llm.chat([
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user},
    ], max_tokens=max(1200, int(target * 1.8)), temperature=0.7)).strip()
    count = len(re.findall(r"[\u4e00-\u9fff]", text))
    if count < target * 0.85:
        more = str(llm.chat([
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"下面文章只有 {count} 个汉字，请把它扩写到不少于 {target} 个汉字。"
                                        f"保留原有结构，直接输出完整正文：\n\n{text}"},
        ], max_tokens=max(1400, int(target * 1.9)), temperature=0.6)).strip()
        if len(re.findall(r"[\u4e00-\u9fff]", more)) > count:
            text = more
            count = len(re.findall(r"[\u4e00-\u9fff]", text))
    body = text
    first = body.splitlines()[0].strip() if body else ""
    if first and first == title:
        body = "\n".join(body.splitlines()[1:]).lstrip()
    result = make_docx(title, body)
    result["requested_chars"] = target
    result["actual_chars"] = count
    result["ok"] = bool(text)
    return result


def open_path(path: str) -> None:
    try:
        if os.path.exists(path):
            os.startfile(path)  # type: ignore[attr-defined]
    except Exception:
        pass
