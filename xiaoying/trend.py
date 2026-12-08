# -*- coding: utf-8 -*-
"""类目大盘热度趋势（库内聚合）。

基于商品库内已有快照按类目聚合：商品数、近 7 天销量合计、平均评分、
环比方向。时序序列优先读 product_trends；库内没有历史点时不画线、不造点。
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional

from . import selection_store


def _num(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _direction(sales_inc: Optional[float]) -> str:
    if not isinstance(sales_inc, (int, float)):
        return "未知"
    if sales_inc > 0:
        return "上升"
    if sales_inc < 0:
        return "下降"
    return "平稳"


def category_overview(platform: str = "") -> List[Dict[str, Any]]:
    """按类目聚合库内商品，返回大盘概览（按近 7 天销量合计降序）。"""
    rows = selection_store.list_products(platform=platform, include_blocked=False)
    buckets: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"products": 0, "sales7": 0.0, "score_sum": 0.0, "score_n": 0,
                 "inc_sum": 0.0, "inc_n": 0})
    for r in rows:
        cat = str(r.get("类目") or "未分类").strip() or "未分类"
        b = buckets[cat]
        b["products"] += 1
        s7 = _num(r.get("近7天销量"))
        if s7 is not None:
            b["sales7"] += s7
        score = _num(r.get("AI分"))
        if score is not None:
            b["score_sum"] += score
            b["score_n"] += 1
        inc = _num(r.get("近7天销量增量"))
        if inc is not None:
            b["inc_sum"] += inc
            b["inc_n"] += 1

    out: List[Dict[str, Any]] = []
    for cat, b in buckets.items():
        avg_score = round(b["score_sum"] / b["score_n"], 1) if b["score_n"] else None
        avg_inc = b["inc_sum"] / b["inc_n"] if b["inc_n"] else None
        out.append({
            "category": cat, "products": b["products"],
            "sales7": round(b["sales7"], 1),
            "avg_score": avg_score, "direction": _direction(avg_inc),
        })
    out.sort(key=lambda x: -x["sales7"])
    return out


def category_series(category: str, platform: str = "", metric: str = "sales7") -> List[List[Any]]:
    """类目时序占位：单品序列从 product_trends 读；类目级历史由多次采集累积。

    当前返回库内可聚合的最近点；没有历史点时返回空列表，前端不画空线。
    """
    # 类目级时序待多次采集后由 product_trends 聚合；这里先返回空，避免造点。
    return []
