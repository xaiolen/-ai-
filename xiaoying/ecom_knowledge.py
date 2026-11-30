# -*- coding: utf-8 -*-
"""电商全链路运营知识库（开店 → 选品 → 上架 → 达人 → 活动 → 优化 → 利润 → 履约）。

设计口径：
- 知识全部本地落地（data/ecom_playbook.json），不依赖云端 RAG，符合"静态文本按关键词匹配"的既定路线。
- 注入给本地小模型时分两级：常驻"压缩摘要"保证口径不跑偏，命中关键词时再补该节的完整步骤，
  避免把整本书塞进 3B 模型的上下文。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List

_DATA = Path(__file__).resolve().parent / "data" / "ecom_playbook.json"

# 用户一句话里出现这些词，就认为他在问这一节
_EXTRA_ALIAS = {
    "exposure_low": ["曝光量低", "没有曝光", "没曝光", "流量起不来", "不给我流量", "搜索不到", "排名靠后", "新品没单"],
    "cvr_low": ["不转化", "没人买", "加购少", "点击率低", "留不住人", "跳失", "详情不好"],
    "select": ["选什么", "卖什么", "挑品", "选货", "找货源", "爆品"],
    "creator": ["找达人", "达人合作", "寄样", "网红", "博主", "短视频带货"],
    "campaign": ["报名活动", "上活动", "大促", "促销", "秒杀", "优惠券"],
    "profit": ["赚多少", "亏不亏", "算利润", "佣金多少", "保本", "定价多少"],
    "listing": ["怎么写标题", "主图", "详情页", "上架流程", "listing优化"],
    "ops": ["发货慢", "退货多", "差评", "售后", "纠纷", "物流时效"],
    "open": ["怎么开店", "入驻", "新店", "店铺怎么起"],
}


@lru_cache(maxsize=1)
def _load() -> Dict[str, Any]:
    try:
        return json.loads(_DATA.read_text(encoding="utf-8"))
    except Exception:
        return {"sections": []}


def sections() -> List[Dict[str, Any]]:
    return list(_load().get("sections") or [])


def _match(text: str) -> List[Dict[str, Any]]:
    t = str(text or "").lower()
    if not t:
        return []
    hit = []
    for sec in sections():
        keys = list(sec.get("keywords") or []) + _EXTRA_ALIAS.get(sec.get("id"), [])
        if any(k.lower() in t for k in keys):
            hit.append(sec)
    return hit[:2]


def digest(limit: int = 1500) -> str:
    """常驻摘要：每节一句判断口径，控制在 1.5k 字内。"""
    lines = ["【电商运营知识库（本地手册，规则以平台后台为准）】"]
    used = 12
    for sec in sections():
        line = "- %s：%s" % (sec.get("title", ""), sec.get("summary", ""))
        if used + len(line) > limit:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines) if len(lines) > 1 else ""


def focus(text: str, limit: int = 1400) -> str:
    """命中关键词：把该节的步骤与检查项展开。"""
    parts = []
    used = 0
    for sec in _match(text):
        buf = ["【%s】" % sec.get("title", "")]
        for i, s in enumerate(sec.get("steps") or [], 1):
            buf.append("%d) %s" % (i, s))
        checks = sec.get("checks") or []
        if checks:
            buf.append("检查项：" + "；".join(str(c) for c in checks))
        one = "\n".join(buf)
        if used + len(one) > limit:
            break
        parts.append(one)
        used += len(one)
    return "\n\n".join(parts)


def segment(text: str = "", limit: int = 2900) -> str:
    """拼成可直接追加进 system 提示词的知识段。"""
    d = digest()
    f = focus(text) if text else ""
    out = "\n\n".join([p for p in (d, f) if p])
    return out[:limit]


def outline() -> str:
    """给"你都会什么"这类问题用的目录。"""
    return "、".join(s.get("title", "").replace("一、", "").replace("二、", "")
                     .replace("三、", "").replace("四、", "").replace("五、", "")
                     .replace("六、", "").replace("七、", "").replace("八、", "")
                     .replace("九、", "") for s in sections())
