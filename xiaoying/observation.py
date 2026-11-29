# -*- coding: utf-8 -*-
"""结构化观察摘要（P0-1）。

把平铺的 OCR 文字坐标表提炼成模型更容易读的层级结构：
- 页面标题：顶部区域里字号最大的一行；
- 表头候选：同一水平行上多个短词并列的一行；
- 正文行：按 y 聚类后的前若干行；
- 亮点词：高置信、字号偏大的词。

纯函数、无外部依赖、任何异常都退回空摘要，不影响主闭环。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


def _box(it: Dict[str, Any]) -> Tuple[int, int, int, int]:
    """从 OCR 条目取 (left, top, right, bottom)，box 缺失时退回中心点。"""
    box = it.get("box") or []
    try:
        if len(box) >= 4:
            xs = [int(p[0]) for p in box]
            ys = [int(p[1]) for p in box]
            return min(xs), min(ys), max(xs), max(ys)
    except Exception:
        pass
    cx = int(it.get("x", 0))
    cy = int(it.get("y", 0))
    return cx, cy, cx, cy


def _clean(text: Any) -> str:
    return str(text or "").strip()


def summarize_ocr(items: List[Dict[str, Any]],
                  img_w: int = 0, img_h: int = 0,
                  max_lines: int = 8, max_items: int = 60) -> Dict[str, Any]:
    """把 OCR 条目整理成 {title, header, lines, highlights}。"""
    words: List[Dict[str, Any]] = []
    for it in (items or [])[:max_items]:
        txt = _clean(it.get("text"))
        if not txt:
            continue
        left, top, right, bottom = _box(it)
        h = max(1, bottom - top)
        try:
            score = float(it.get("score") or 0.0)
        except Exception:
            score = 0.0
        words.append({"text": txt, "left": left, "top": top,
                      "h": h, "score": score})

    if not words:
        return {"title": "", "header": "", "lines": [], "highlights": []}

    # ---- 按水平行聚类（行内 y 接近）----
    tol = max(8, min(w["h"] for w in words) // 2)
    lines: List[Dict[str, Any]] = []
    for w in words:
        placed = False
        for ln in lines:
            if abs(ln["top"] - w["top"]) <= tol:
                ln["words"].append(w)
                ln["top"] = (ln["top"] + w["top"]) / 2
                placed = True
                break
        if not placed:
            lines.append({"top": float(w["top"]), "words": [w]})

    for ln in lines:
        ln["words"].sort(key=lambda z: z["left"])
        ln["text"] = " ".join(z["text"] for z in ln["words"])
        ln["h"] = max(z["h"] for z in ln["words"])
    lines.sort(key=lambda z: z["top"])

    # ---- 标题：顶部区域内字号最大的行 ----
    head_limit = max(40, img_h * 0.18) if img_h else lines[0]["top"] + tol * 2
    head_zone = [ln for ln in lines if ln["top"] <= head_limit] or lines[:1]
    title_line = max(head_zone, key=lambda z: (z["h"], -z["top"]))
    title = title_line["text"][:60]

    # ---- 表头：同行 ≥2 个短词并列（排除标题行本身）----
    header = ""
    for ln in lines:
        ws = ln["words"]
        if len(ws) >= 2 and all(len(z["text"]) <= 12 for z in ws):
            header = ln["text"][:80]
            break

    # ---- 亮点词：字号偏大 + 高置信 ----
    heights = sorted(z["h"] for z in words)
    med_h = heights[len(heights) // 2]
    highlights = [z["text"] for z in words
                  if z["h"] >= med_h * 1.15 and z["score"] >= 0.6][:6]

    body = [ln["text"][:60] for ln in lines[:max_lines]]
    return {"title": title, "header": header, "lines": body, "highlights": highlights}


def observation_brief(items: List[Dict[str, Any]],
                       img_w: int = 0, img_h: int = 0) -> str:
    """生成注入决策 prompt 的「页面结构摘要」段；无内容时返回空串。"""
    try:
        s = summarize_ocr(items, img_w=img_w, img_h=img_h)
    except Exception:
        return ""
    if not any([s.get("title"), s.get("header"), s.get("lines"), s.get("highlights")]):
        return ""

    parts: List[str] = ["【页面结构摘要】"]
    if s["title"]:
        parts.append(f"页面标题：{s['title']}")
    if s["header"]:
        parts.append(f"表头/栏目：{s['header']}")
    if s["highlights"]:
        parts.append("重点文字：" + "、".join(s["highlights"]))
    if s["lines"]:
        parts.append("页面文字（自上而下）：")
        parts.extend(f"  · {ln}" for ln in s["lines"])
    return "\n".join(parts)
