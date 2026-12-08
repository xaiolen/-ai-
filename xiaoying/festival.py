# -*- coding: utf-8 -*-
"""大促 / 节日备货日历。

内置一份东南亚五国 + 跨境通用 + 国内主要大促基线，启动或手动触发时入库；
联网补充的节日（若抓到）一并去重写入。伊斯兰历节日（斋月 / 开斋节）日期
逐年浮动，基线只给大致区间并注明「以官方公告为准」，不写死精确日期。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List

# name, market, country, start, end, type, note
_BASELINE: List[Dict[str, str]] = [
    # 跨境通用大促
    {"name": "618 年中大促", "market": "跨境通用", "country": "通用", "start": "06-01",
     "end": "06-18", "type": "大促", "note": "年中大促，提前 2–3 周备货"},
    {"name": "双 11 全球购物节", "market": "跨境通用", "country": "通用", "start": "11-01",
     "end": "11-11", "type": "大促", "note": "全年最大促之一，提前 3–4 周备货"},
    {"name": "双 12 年终促销", "market": "跨境通用", "country": "通用", "start": "12-01",
     "end": "12-12", "type": "大促", "note": "年终促销"},
    {"name": "圣诞 / 跨年促销", "market": "跨境通用", "country": "通用", "start": "12-20",
     "end": "12-31", "type": "节日", "note": "礼品 / 装饰 / 节日消费"},
    # 马来西亚
    {"name": "开斋节（哈芝节前后）", "market": "马来西亚", "country": "马来西亚", "start": "03-30",
     "end": "04-02", "type": "节日", "note": "伊斯兰历节日，日期逐年浮动，以官方公告为准"},
    {"name": "屠妖节", "market": "马来西亚", "country": "马来西亚", "start": "10-20",
     "end": "10-20", "type": "节日", "note": "印度族节日，灯饰 / 礼品消费"},
    {"name": "马来西亚国庆日", "market": "马来西亚", "country": "马来西亚", "start": "08-31",
     "end": "08-31", "type": "节日", "note": "国庆促销"},
    # 泰国
    {"name": "宋干节（泼水节）", "market": "泰国", "country": "泰国", "start": "04-13",
     "end": "04-15", "type": "节日", "note": "泼水节，消暑 / 水上用品 / 服饰"},
    {"name": "水灯节", "market": "泰国", "country": "泰国", "start": "11-05",
     "end": "11-06", "type": "节日", "note": "水灯节，礼品 / 手工品类"},
    # 印尼
    {"name": "开斋节", "market": "印尼", "country": "印尼", "start": "03-30",
     "end": "04-02", "type": "节日", "note": "伊斯兰历节日，日期逐年浮动，以官方公告为准"},
    {"name": "印尼独立日", "market": "印尼", "country": "印尼", "start": "08-17",
     "end": "08-17", "type": "节日", "note": "国庆促销"},
    # 菲律宾
    {"name": "圣周（Holy Week）", "market": "菲律宾", "country": "菲律宾", "start": "03-31",
     "end": "04-06", "type": "节日", "note": "复活节周，物流时效可能延迟"},
    {"name": "圣诞节", "market": "菲律宾", "country": "菲律宾", "start": "12-16",
     "end": "12-25", "type": "节日", "note": "菲律宾圣诞季长，礼品 / 装饰提前备货"},
    # 越南
    {"name": "越南春节 Tết", "market": "越南", "country": "越南", "start": "01-20",
     "end": "02-02", "type": "节日", "note": "春节，年货 / 服饰 / 礼品；节前物流停发"},
    {"name": "越南国庆日", "market": "越南", "country": "越南", "start": "09-02",
     "end": "09-02", "type": "节日", "note": "国庆促销"},
    # 国内
    {"name": "国内春节", "market": "国内", "country": "中国", "start": "01-28",
     "end": "02-04", "type": "节日", "note": "年货 / 礼品 / 服饰，节前工厂停工"},
    {"name": "国内国庆黄金周", "market": "国内", "country": "中国", "start": "10-01",
     "end": "10-07", "type": "节日", "note": "长假消费与出行品类"},
]


def _full_date(mmdd: str) -> str:
    year = time.strftime("%Y")
    return "%s-%s" % (year, str(mmdd or ""))


def seed_baseline() -> int:
    """把内置基线写入节日表（去重），返回写入 / 命中条数。"""
    from . import selection_store

    n = 0
    for f in _BASELINE:
        selection_store.upsert_festival(
            name=f["name"], market=f["market"], country=f["country"],
            start_date=_full_date(f["start"]), end_date=_full_date(f["end"]),
            type_=f["type"], note=f["note"], source="内置基线")
        n += 1
    return n


def list_upcoming(country: str = "", upcoming_only: bool = True) -> List[Dict[str, Any]]:
    """读取节日日历；首次调用若库为空则先种基线。"""
    from . import selection_store

    rows = selection_store.list_festivals(country=country, upcoming_only=upcoming_only)
    if not rows:
        seed_baseline()
        rows = selection_store.list_festivals(country=country, upcoming_only=upcoming_only)
    return rows
