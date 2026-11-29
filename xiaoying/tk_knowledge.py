# -*- coding: utf-8 -*-
"""TikTok Shop 多站点运营知识库加载。

把 data/tk_market_knowledge.json 拼成可注入 AI 提示词的知识段；
站点对不上时只返回通用规则，避免编造本地不存在的国家知识。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

_DATA = Path(__file__).resolve().parent / "data" / "tk_market_knowledge.json"

# 常见站点代码 / 别名 -> 知识库代码
_ALIAS = {
    "malaysia": "MY", "my": "MY", "马来": "MY", "马来西亚": "MY",
    "us": "US", "usa": "US", "america": "US", "美国": "US",
    "jp": "JP", "japan": "JP", "日本": "JP",
    "id": "ID", "indonesia": "ID", "印尼": "ID", "印度尼西亚": "ID",
    "ph": "PH", "philippines": "PH", "菲律宾": "PH",
    "vn": "VN", "vietnam": "VN", "越南": "VN",
    "th": "TH", "thailand": "TH", "泰国": "TH",
    "gb": "GB", "uk": "GB", "united kingdom": "GB", "英国": "GB",
    "mx": "MX", "mexico": "MX", "墨西哥": "MX",
    "es": "ES", "spain": "ES", "西班牙": "ES",
    "de": "DE", "germany": "DE", "德国": "DE",
    "fr": "FR", "france": "FR", "法国": "FR",
    "it": "IT", "italy": "IT", "意大利": "IT",
    "br": "BR", "brazil": "BR", "巴西": "BR",
    "sg": "SG", "singapore": "SG", "新加坡": "SG",
}


@lru_cache(maxsize=1)
def _load() -> Dict[str, Any]:
    try:
        return json.loads(_DATA.read_text(encoding="utf-8"))
    except Exception:
        return {"markets": {}, "global_rules": []}


def resolve_market(code: Optional[str]) -> Optional[str]:
    if not code:
        return None
    key = str(code).strip().lower()
    return _ALIAS.get(key) or (key.upper() if key.upper() in _load().get("markets", {}) else None)


def market_segment(code: Optional[str]) -> str:
    """返回指定站点的知识段；未知站点返回空串。"""
    data = _load()
    mc = resolve_market(code)
    if not mc:
        return ""
    m = data.get("markets", {}).get(mc)
    if not m:
        return ""
    lines = [f"【站点：{m.get('name', mc)}】"]
    for label, key in (("语言", "lang"), ("货币", "currency"), ("文化与偏好", "culture"),
                       ("注意事项", "notes"), ("常见热门类目", "hot_categories")):
        val = m.get(key)
        if val:
            if isinstance(val, list):
                val = "、".join(str(x) for x in val)
            lines.append(f"- {label}：{val}")
    return "\n".join(lines)


def global_segment() -> str:
    rules = _load().get("global_rules", [])
    if not rules:
        return ""
    return "【TK 选品与运营通用规则】\n" + "\n".join(f"- {r}" for r in rules)


def knowledge_segment(market: Optional[str] = None) -> str:
    """拼好可直接追加到 system 提示词的知识段。"""
    parts = [global_segment(), market_segment(market)]
    parts = [p for p in parts if p]
    if not parts:
        return ""
    return "【TK 运营知识（供参考，规则以平台后台为准）】\n" + "\n\n".join(parts)
