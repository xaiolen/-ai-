# -*- coding: utf-8 -*-
"""自动风险标签（规则版）。

基于标题 / 类目 / 价格等可见字段，给商品打风险标签：侵权嫌疑、限售违禁、
易碎、大件重货、需认证、贵重高客单。规则只做初筛提示，不替代平台合规审核；
命中高风险时由上层流程二次确认。

纯函数、不抛异常；拿不到字段就不打标，宁缺勿错。
"""
from __future__ import annotations

from typing import Any, Dict, List

# tag: 标签；level: watch=提示 / risk=高风险；keys: 命中关键词；reason: 人话依据
_RULES: List[Dict[str, Any]] = [
    {
        "tag": "侵权嫌疑", "level": "risk",
        "keys": ["迪士尼", "disney", "漫威", "marvel", "漫威", "芭比", "barbie",
                 "海绵宝宝", "皮卡丘", "pokemon", "宝可梦", "动漫联名", "漫威",
                 "耐克", "nike", "阿迪", "adidas", "lv", "gucci", "香奈儿", "chanel",
                 "卡通形象", "同款联名", "明星同款"],
        "reason": "标题含品牌 / IP / 联名词，注意商标与版权侵权",
    },
    {
        "tag": "限售违禁", "level": "risk",
        "keys": ["电子烟", "烟弹", "大麻", "cbd", "枪支", "刀具", "匕首", "弹簧刀",
                 "催泪", "电击", "迷药", "处方药", "医疗器械", "针剂", "注射",
                 "美容针", "玻尿酸针", "减肥药", "壮阳", "高仿", "山寨"],
        "reason": "涉及平台限售 / 违禁类目，上架前需核对当地法规",
    },
    {
        "tag": "易碎", "level": "watch",
        "keys": ["玻璃", "陶瓷", "瓷器", "瓷杯", "玻璃杯", "镜片", "镜子", "酒瓶",
                 "花瓶", "搪瓷", "亚克力板"],
        "reason": "易碎品，物流破损率与包材成本需额外评估",
    },
    {
        "tag": "大件重货", "level": "watch",
        "keys": ["家具", "沙发", "床", "衣柜", "餐桌", "书桌", "推车", "自行车",
                 "电动车", "跑步机", "音箱", "冰箱", "洗衣机", "床垫", "书架", "鞋柜"],
        "reason": "大件 / 重货，头程运费与仓储成本占比高",
    },
    {
        "tag": "需认证", "level": "watch",
        "keys": ["美妆", "化妆品", "护肤", "母婴", "婴儿", "儿童", "玩具", "电池",
                 "充电宝", "电源", "充电器", "耳机", "电器", "灯具", "插头", "食品",
                 "保健品", "奶嘴", "奶瓶"],
        "reason": "类目可能需要当地认证 / 资质（如美妆备案、电器安全认证）",
    },
    {
        "tag": "贵重高客单", "level": "watch",
        "keys": ["珠宝", "黄金", "项链", "手表", "腕表", "手机", "笔记本电脑", "相机",
                 "平板", "单反", "钻戒", "翡翠", "玉石"],
        "reason": "高客单价，资金占用与售后纠纷风险偏高",
    },
]

# 标题 / 类目合并参与匹配
_TEXT_FIELDS = ("标题", "类目", "商品简介", "AI标签")


def _text(row: Dict[str, Any]) -> str:
    parts = []
    for f in _TEXT_FIELDS:
        v = row.get(f)
        if v is not None:
            parts.append(str(v))
    return " ".join(parts).lower()


def evaluate(row: Dict[str, Any]) -> Dict[str, Any]:
    """返回 {tags, details, level}。

    tags: 标签名列表；details: 每条命中的依据；level: none / watch / risk。
    """
    if not isinstance(row, dict):
        return {"tags": [], "details": [], "level": "none"}
    text = _text(row)
    details: List[Dict[str, str]] = []
    tags: List[str] = []
    level = "none"
    for rule in _RULES:
        hit = next((k for k in rule["keys"] if k and k in text), "")
        if hit:
            details.append({"tag": rule["tag"], "reason": rule["reason"], "hit": hit})
            tags.append(rule["tag"])
            if rule["level"] == "risk":
                level = "risk"
            elif level == "none":
                level = "watch"
    return {"tags": tags, "details": details, "level": level}


def tags_of(row: Dict[str, Any]) -> List[str]:
    return evaluate(row)["tags"]
