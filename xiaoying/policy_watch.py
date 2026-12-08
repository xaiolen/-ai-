# -*- coding: utf-8 -*-
"""平台新政策 / 新费用监控。

每日定时（默认 08:00）遍历各平台规则中心 / 公告页，把命中政策关键词的新条目
去重写入 policies 表；抓不到、需登录或页面为空时如实记录状态，不编造政策。

联网走 playwright_fetch 无头渲染（软件内置浏览器通道，百分百联网）；
Playwright 不可用时由其内部回退静态抓取。
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import selection_store

# 规则中心 / 公告页候选源。market 区分面向市场；url 为公开可访问入口。
SOURCES: List[Dict[str, str]] = [
    {"platform": "TikTok Shop", "market": "跨境通用",
     "url": "https://seller-us.tiktok.com/university/learning?lang=zh",
     "category": "平台规则"},
    {"platform": "TikTok Shop", "market": "东南亚",
     "url": "https://seller-my.tiktok.com/university/learning?lang=zh",
     "category": "平台规则"},
    {"platform": "Shopee", "market": "东南亚",
     "url": "https://shopee.cn/seller/education/",
     "category": "平台规则"},
    {"platform": "Lazada", "market": "东南亚",
     "url": "https://sellercenter.lazada.com.my/help",
     "category": "平台规则"},
    {"platform": "抖音电商", "market": "国内",
     "url": "https://rule.jinritemai.com/",
     "category": "平台规则"},
]

# 标题命中这些词才视为政策 / 费用条目；避免把普通导航链接录进来。
_KEYWORDS = ("政策", "规则", "佣金", "费率", "保证金", "罚款", "处罚", "物流",
             "新规", "更新", "公告", "调整", "收费", "结算", "售后", "禁售",
             "资质", "入驻", "履约", "罚款", "扣分")

_MAX_TITLE = 80


def _is_policy_title(title: str) -> bool:
    t = (title or "").strip()
    if len(t) < 4 or len(t) > _MAX_TITLE:
        return False
    return any(k in t for k in _KEYWORDS)


def fetch_source(src: Dict[str, str], limit: int = 20) -> Dict[str, Any]:
    """抓单个规则中心页，抽取政策候选并入库。返回本源状态与新增条数。"""
    from . import playwright_fetch

    result: Dict[str, Any] = {"platform": src["platform"], "market": src["market"],
                              "url": src["url"], "status": "", "added": 0,
                              "kept": 0, "error": "", "need_login": False}
    try:
        page = playwright_fetch.fetch_text(src["url"], wait_after=2.0, timeout=30)
    except Exception as exc:  # noqa: BLE001
        result["status"] = "failed"
        result["error"] = "%s: %s" % (type(exc).__name__, exc)
        return result

    if not page.get("ok"):
        result["status"] = "failed"
        result["error"] = str(page.get("error") or "页面未取到")
        return result

    result["need_login"] = bool(page.get("need_login"))
    links = page.get("links") or []
    kept = 0
    added = 0
    for link in links:
        title = str(link.get("text") or "").strip()
        href = str(link.get("href") or "").strip()
        if not _is_policy_title(title):
            continue
        _pid, is_new = selection_store.upsert_policy(
            platform=src["platform"], market=src["market"], title=title,
            url=href, category=src.get("category", "平台规则"),
            source=src["url"])
        if is_new:
            added += 1
        else:
            kept += 1
        if kept + added >= limit:
            break
    result["added"] = added
    result["kept"] = kept
    result["status"] = "need_login" if result["need_login"] else "ok"
    return result


def run_daily(limit_per_source: int = 20) -> Dict[str, Any]:
    """每日定时入口：遍历全部源，汇总新增 / 命中 / 失败。单源失败不影响其他源。"""
    summary: Dict[str, Any] = {"added": 0, "kept": 0, "failed": 0, "sources": []}
    for src in SOURCES:
        r = fetch_source(src, limit=limit_per_source)
        summary["sources"].append(r)
        summary["added"] += r["added"]
        summary["kept"] += r["kept"]
        if r["status"] == "failed":
            summary["failed"] += 1
    return summary


def list_policies(platform: str = "", market: str = "",
                  unread_only: bool = False, limit: int = 200) -> List[Dict[str, Any]]:
    return selection_store.list_policies(platform=platform, market=market,
                                         unread_only=unread_only, limit=limit)


def mark_read(pid: int) -> bool:
    return selection_store.mark_policy_read(pid)


def stats() -> Dict[str, Any]:
    return selection_store.policy_stats()
