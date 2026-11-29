# -*- coding: utf-8 -*-
"""AI 可下发的软件板块指令目录。

定位：
- 软件板块 = 负责真正执行的步骤（浏览器、商品整理、Excel 等）。
- AI = 陪跑、答疑、故障处理；可以给出板块指令建议，但执行必须经过用户确认。

这里只收录能映射到真实 Step 类型的动作，不接屏幕坐标直操。
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

# action 名称 -> (StepType, 允许字段)
STEP_MAP: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "browser_open": ("browser_open", ("url", "wait")),
    "browser_click": ("browser_click", ("text", "selector", "selector_ref", "index")),
    "browser_input": ("browser_input", ("label", "value", "selector", "selector_ref",
                                        "clear", "submit")),
    "browser_wait": ("browser_wait", ("text", "selector", "timeout")),
    "browser_screenshot": ("browser_screenshot", ("filename",)),
    "browser_products": ("browser_products", ("max", "keyword", "save_to", "csv")),
    "fastmoss_search": ("fastmoss_api_search", ("keywords", "region", "pagesize", "orderby",
                                                "page", "save_to", "csv")),
    "product_clean": ("product_clean", ("source", "csv", "platform", "market", "keyword",
                                        "commission_min", "price_min", "price_max", "sales7_min",
                                        "gmv7_min", "sort_by", "top", "output", "save_to")),
}

CATALOG: List[Dict[str, Any]] = [
    {"action": "browser_open", "name": "打开内置浏览器", "category": "内置浏览器",
     "desc": "打开指定网址，登录态会保留", "fields": ["url", "wait"]},
    {"action": "browser_click", "name": "浏览器内点击", "category": "内置浏览器",
     "desc": "按网页拾取的选择器或按钮文字点击，多候选自愈", "fields": ["selector_ref", "selector", "text", "index"]},
    {"action": "browser_input", "name": "浏览器内输入", "category": "内置浏览器",
     "desc": "往输入框填字，可回车提交", "fields": ["selector_ref", "selector", "label", "value", "clear", "submit"]},
    {"action": "browser_wait", "name": "等待网页元素", "category": "内置浏览器",
     "desc": "等按钮/文字出现再继续", "fields": ["selector", "text", "timeout"]},
    {"action": "browser_products", "name": "提取第三方商品数据", "category": "选品数据",
     "desc": "从当前平台搜索结果提取商品表格", "fields": ["max", "keyword", "save_to", "csv"]},
    {"action": "fastmoss_search", "name": "FastMoss API 搜索", "category": "选品数据",
     "desc": "按关键词/站点搜索第三方平台商品", "fields": ["keywords", "region", "pagesize", "orderby", "page", "save_to"]},
    {"action": "product_clean", "name": "整理第三方商品数据", "category": "选品数据",
     "desc": "标准化、去重、按佣金/价格/销量筛选并导出 CSV；不接 1688 搜品", "fields": [
         "source", "csv", "platform", "market", "keyword", "commission_min", "price_min",
         "price_max", "sales7_min", "gmv7_min", "sort_by", "top", "output"]},
]

POLICY = {
    "software_boards": "负责实际操作步骤：浏览器、平台采集、商品整理、Excel 导出等",
    "ai_role": "陪跑、答疑、故障诊断、给出板块指令建议；执行前必须用户确认",
    "no_1688": "不主动去 1688 或供应商搜品，只整理第三方平台已有商品数据",
}


def catalog() -> List[Dict[str, Any]]:
    return [dict(x) for x in CATALOG]


def prompt_context() -> Dict[str, Any]:
    return {"policy": dict(POLICY), "commands": catalog()}
