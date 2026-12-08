# -*- coding: utf-8 -*-
"""相似款 / 重复款聚类。

用于商品库去重：同一商品因榜单 / 国家口径不同拆成多行时，聚成一组，
供人工确认后合并。匹配优先级：商品ID 相同 > 标题高度相似。纯本地规则，
不调模型；相似度不够就不并组，宁缺勿错。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)
# 常见无意义后缀 / 营销词，归一化时去掉
_STOP_WORDS = {"新款", "爆款", "热卖", "热销", "同款", "正品", "厂家直销", "批发", "跨境"}


def normalize_title(title: Any) -> str:
    s = str(title or "").lower()
    s = _PUNCT.sub("", s)
    for w in _STOP_WORDS:
        s = s.replace(w, "")
    return s


def _jaccard(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb)


def similar(a_title: str, b_title: str, threshold: float = 0.72) -> bool:
    na, nb = normalize_title(a_title), normalize_title(b_title)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if na in nb or nb in na:
        return True
    return _jaccard(na, nb) >= threshold


def find_groups(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把重复 / 相似款聚组。

    输入行需含 _key / _platform_key / 标题 / 商品ID。
    返回 [{keep, members:[{key, platform, title}], reason}]，只返回 ≥2 成员的组。
    """
    if not isinstance(rows, list):
        return []
    items: List[Dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        pid = str(r.get("商品ID") or "").strip()
        items.append({
            "key": str(r.get("_key") or ""),
            "platform": str(r.get("_platform_key") or r.get("平台") or ""),
            "title": str(r.get("标题") or ""),
            "pid": pid,
        })

    groups: List[List[int]] = []
    for i, it in enumerate(items):
        placed = False
        for g in groups:
            rep = items[g[0]]
            same_id = it["pid"] and rep["pid"] and it["pid"] == rep["pid"]
            if same_id or similar(it["title"], rep["title"]):
                g.append(i)
                placed = True
                break
        if not placed:
            groups.append([i])

    out: List[Dict[str, Any]] = []
    for g in groups:
        if len(g) < 2:
            continue
        members = [items[i] for i in g]
        reason = "商品ID 相同" if members[0]["pid"] else "标题高度相似"
        out.append({"keep": members[0]["key"], "members": members, "reason": reason})
    return out
