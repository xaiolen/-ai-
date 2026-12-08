# -*- coding: utf-8 -*-
"""竞品店铺追踪。

把对标店铺加入监控，基于商品库内已采集到的同店商品生成每期快照
（在售款数、价格带、销量合计、佣金区间）；后续可接店铺页联网抓取补充。
快照按期留存，可回看动向时间线。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import selection_store


def _num(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def snapshot_from_rows(shop: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """从库内同店商品行聚合一版快照。"""
    prices: List[float] = []
    commissions: List[float] = []
    sales = 0.0
    for r in rows:
        p = _num(r.get("售价下限") or r.get("售价上限"))
        if p is not None:
            prices.append(p)
        c = _num(r.get("佣金比例"))
        if c is not None:
            commissions.append(c)
        s = _num(r.get("近7天销量") or r.get("总销量"))
        if s is not None:
            sales += s
    return {
        "shop": shop,
        "products": len(rows),
        "price_min": round(min(prices), 2) if prices else None,
        "price_max": round(max(prices), 2) if prices else None,
        "commission_min": round(min(commissions), 1) if commissions else None,
        "commission_max": round(max(commissions), 1) if commissions else None,
        "sales7_sum": round(sales, 1),
        "sample_titles": [str(r.get("标题") or "")[:40] for r in rows[:5]],
    }


def add(platform: str, shop: str, country: str = "", url: str = "",
        note: str = "") -> int:
    return selection_store.upsert_competitor(platform, shop, country, url, note)


def remove(cid: int) -> bool:
    return selection_store.remove_competitor(cid)


def list_all(active_only: bool = True) -> List[Dict[str, Any]]:
    return selection_store.list_competitors(active_only=active_only)


def refresh(cid: int) -> Dict[str, Any]:
    """用库内同店商品重新生成并保存一期快照。"""
    comps = selection_store.list_competitors(active_only=False)
    target = next((c for c in comps if int(c["id"]) == int(cid)), None)
    if not target:
        return {"ok": False, "error": "竞品不存在"}
    rows = selection_store.list_products(platform=target["platform"], include_blocked=False)
    shop = str(target["shop"] or "")
    same_shop = [r for r in rows if str(r.get("店铺") or "") == shop]
    snap = snapshot_from_rows(shop, same_shop)
    selection_store.save_competitor_snapshot(cid, snap)
    return {"ok": True, "snapshot": snap}


def history(cid: int, limit: int = 30) -> List[Dict[str, Any]]:
    return selection_store.list_competitor_snapshots(cid, limit=limit)
