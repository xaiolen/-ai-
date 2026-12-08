# -*- coding: utf-8 -*-
"""商品生命周期阶段判定（规则版）。

阶段：新品 / 上升 / 成熟 / 衰退 / 滞销 / 数据不足。
依据近 7 天销量、销量增量、排名变化、上架时间做规则判断；字段缺失时
如实返回「数据不足」，不硬判阶段。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Dict, Optional


def _num(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _days_since(date_str: str) -> Optional[float]:
    s = str(date_str or "")[:10]
    if not s[:2] == "20":
        return None
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
        return (datetime.now() - d).days
    except (ValueError, TypeError):
        return None


def evaluate(row: Dict[str, Any]) -> Dict[str, str]:
    if not isinstance(row, dict):
        return {"stage": "数据不足", "reason": "不是一条商品数据"}

    sales7 = _num(row.get("近7天销量"))
    sales_inc = _num(row.get("近7天销量增量"))
    rank_change = _num(row.get("排名变化"))
    launch = _days_since(str(row.get("上架时间") or ""))

    if sales7 is None and sales_inc is None and launch is None:
        return {"stage": "数据不足", "reason": "缺少销量 / 排名 / 上架时间，无法判阶段"}

    # 滞销：近 7 天无销量
    if sales7 is not None and sales7 <= 0:
        return {"stage": "滞销", "reason": "近 7 天无销量，处于滞销状态"}

    # 新品：上架不满两周
    if launch is not None and launch <= 14:
        return {"stage": "新品", "reason": "上架不满 14 天，属新品期"}

    # 上升：销量环比增长，或排名上升
    up = (sales_inc is not None and sales_inc > 0) or (rank_change is not None and rank_change < 0)
    down = (sales_inc is not None and sales_inc < 0) or (rank_change is not None and rank_change > 0)
    if up and not down:
        return {"stage": "上升", "reason": "销量 / 排名环比上行，处于上升期"}
    if down and not up:
        return {"stage": "衰退", "reason": "销量 / 排名环比下滑，进入衰退期"}
    return {"stage": "成熟", "reason": "销量与排名相对平稳，处于成熟期"}


def stage_of(row: Dict[str, Any]) -> str:
    return evaluate(row)["stage"]
