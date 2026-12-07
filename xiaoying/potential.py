# -*- coding: utf-8 -*-
"""潜力拆解：把一个「AI 分」拆成五块说得清的子分，再写成三条带数字的理由。

为什么要有这个模块：原来只有一个总分，你没法知道它是被销量拉起来的，
还是被高佣金硬撑起来的；也没法知道哪个维度是空的。选品要花钱，
"分高"必须能指出是哪三条数字支撑的。

硬规矩：
- **缺字段就是缺，不补 0、不估。** 子分返回 None，理由里写"缺什么"。
- 总分只按**有数据的维度**重新归一，不拿缺失维度当 0 分拖后腿，
  但会在 `missing` 里写明少算了哪些维度。
- 不产出任何新的数字（不猜运费、不猜转化率），只用行里已有的字段。

对外：`subscores` / `total` / `explain` / `brief`。全部不抛异常。
"""
from __future__ import annotations

import datetime as _dt
from typing import Any, Dict, List, Optional, Tuple

# 五个维度与权重。权重是「我认为多重要」，不是平台给的，所以总数只当排序用。
WEIGHTS = {
    "需求": 30.0,
    "利润": 25.0,
    "流量": 20.0,
    "竞争": 15.0,
    "可持续": 10.0,
}


def _num(value: Any) -> float:
    try:
        text = str(value if value is not None else "").replace(",", "").replace("%", "").strip()
        if not text:
            return 0.0
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _days_since(value: Any, today: Optional[_dt.date] = None) -> Optional[int]:
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        got = _dt.date.fromisoformat(text[:10])
    except ValueError:
        return None
    base = today or _dt.date.today()
    return (base - got).days


def _part(label: str, score: Optional[float], basis: str, missing: str = "") -> Dict[str, Any]:
    return {"维度": label, "得分": None if score is None else round(float(score), 1),
            "权重": WEIGHTS.get(label, 0.0), "依据": basis,
            "缺失": missing}


def subscores(row: Dict[str, Any], today: Optional[_dt.date] = None) -> List[Dict[str, Any]]:
    """五个子分。每一项要么给分+依据，要么明确写缺哪个字段。"""
    row = row if isinstance(row, dict) else {}
    out: List[Dict[str, Any]] = []

    # 1 需求：近 7 天销量，开方压缩，避免一个爆款把分拉满
    sales7 = _num(row.get("近7天销量"))
    if sales7 > 0:
        score = min(100.0, (sales7 ** 0.5) * 2.2)
        out.append(_part("需求", score, "近7天销量 %s 件" % int(sales7)))
    else:
        out.append(_part("需求", None, "没有近7天销量", "近7天销量"))

    # 2 利润：佣金率 + 价格带，两段各自封顶
    commission = _num(row.get("佣金比例"))
    price_lo = _num(row.get("售价下限"))
    if commission > 0:
        comm_part = min(60.0, commission * 3.0)
        if 8 <= price_lo <= 150:
            price_part, band = 40.0, "价格带可跟"
        elif 5 <= price_lo <= 250:
            price_part, band = 20.0, "价格带偏边缘"
        else:
            price_part, band = 0.0, "价格带不适合跟"
        unit = round(price_lo * commission / 100.0, 2) if price_lo > 0 else None
        basis = "佣金 %s%%%s；%s" % (
            ("%.1f" % commission) if commission % 1 else int(commission),
            ("（单件约 %.2f）" % unit) if unit else "", band)
        out.append(_part("利润", min(100.0, comm_part + price_part), basis))
    else:
        out.append(_part("利润", None, "佣金未返回，算不出单件利润", "佣金比例"))

    # 3 流量：自然流量占比越高越好，广告占比高要扣
    card = _num(row.get("商品卡占比"))
    video = _num(row.get("视频占比"))
    ad = _num(row.get("广告流量占比"))
    if card + video > 0:
        natural = card + video
        score = min(100.0, natural * 1.2) - (15.0 if ad >= 30 else 0.0)
        basis = "商品卡 %s%% + 视频 %s%% = 自然 %s%%" % (
            int(card), int(video), int(natural))
        if ad > 0:
            basis += "，广告 %s%%" % int(ad)
        out.append(_part("流量", max(0.0, score), basis))
    else:
        out.append(_part("流量", None, "没采到流量结构（商品卡/视频占比）", "商品卡占比"))

    # 4 竞争：同款关联达人越多，越难抢到流量
    creators = _num(row.get("关联达人"))
    if creators > 0:
        if creators <= 100:
            score, word = 100.0, "竞争小"
        elif creators <= 300:
            score, word = 75.0, "竞争中等"
        elif creators <= 800:
            score, word = 45.0, "竞争偏大"
        elif creators <= 2000:
            score, word = 20.0, "竞争激烈"
        else:
            score, word = 5.0, "已被打烂"
        out.append(_part("竞争", score, "关联达人 %d 个，%s" % (int(creators), word)))
    else:
        out.append(_part("竞争", None, "达人数据未取到，无法判断竞争", "关联达人"))

    # 5 可持续：上架越久越接近生命周期尾部；只认真实上架日期
    days = _days_since(row.get("上架时间"), today)
    if days is None:
        out.append(_part("可持续", None, "没有上架时间，判断不了处在哪个阶段", "上架时间"))
    else:
        if days < 0:
            out.append(_part("可持续", None, "上架时间晚于今天，数据可疑", "上架时间"))
        elif days <= 90:
            out.append(_part("可持续", 90.0, "上架 %d 天，还在爬坡期" % days))
        elif days <= 180:
            out.append(_part("可持续", 75.0, "上架 %d 天，仍在增长窗口" % days))
        elif days <= 365:
            out.append(_part("可持续", 55.0, "上架 %d 天，进入成熟期" % days))
        else:
            out.append(_part("可持续", 35.0, "上架 %d 天，接近尾部" % days))
    return out


def total(parts: List[Dict[str, Any]]) -> Tuple[Optional[float], List[str]]:
    """按有数据的维度归一。全缺返回 (None, 缺失维度)。"""
    scored = [p for p in parts if p.get("得分") is not None]
    missing = [str(p.get("维度")) for p in parts if p.get("得分") is None]
    if not scored:
        return None, missing
    weight_sum = sum(float(p.get("权重") or 0) for p in scored)
    if weight_sum <= 0:
        return None, missing
    value = sum(float(p["得分"]) * float(p.get("权重") or 0) for p in scored) / weight_sum
    return round(value, 1), missing


def _verdict(score: Optional[float], scored_count: int) -> str:
    if score is None:
        return "先补详情"
    if scored_count < 2:
        return "先补详情"
    if score >= 70:
        return "建议跟"
    if score >= 55:
        return "小量试"
    if score >= 40:
        return "观察"
    return "放弃"


def _link(row: Dict[str, Any]) -> str:
    for key in ("商品链接", "TikTok链接"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def explain(row: Dict[str, Any], today: Optional[_dt.date] = None) -> Dict[str, Any]:
    """三条带数字的理由 + 风险 + 出处。凑不满三条就少给，不编。"""
    row = row if isinstance(row, dict) else {}
    parts = subscores(row, today)
    score, missing = total(parts)
    scored = [p for p in parts if p.get("得分") is not None]

    # 理由按「得分 × 权重」排，先讲最撑得住的
    ranked = sorted(scored, key=lambda p: -(float(p["得分"]) * float(p.get("权重") or 0)))
    reasons: List[str] = []
    for part in ranked[:3]:
        reasons.append("%s：%s" % (part["维度"], part["依据"]))
    # 负面维度也要说，别只报喜
    weak = [p for p in scored if float(p["得分"]) < 40]
    for part in weak[:2]:
        text = "%s偏弱：%s" % (part["维度"], part["依据"])
        if text not in reasons:
            reasons.append(text)
    reasons = reasons[:3]

    risks: List[str] = []
    ad = _num(row.get("广告流量占比"))
    if ad >= 30:
        risks.append("广告流量 %d%%，自然流量弱" % int(ad))
    creators = _num(row.get("关联达人"))
    if creators > 800:
        risks.append("关联达人 %d 个，抢流量难" % int(creators))
    if not str(row.get("运费") or "").strip():
        risks.append("运费未取到，到手利润要人工核")
    if str(row.get("数据可信度") or "") == "低":
        risks.append("数据可信度低")
    if missing:
        risks.append("缺 " + "、".join(missing) + "，这几项没算进分")

    link = _link(row)
    return {
        "潜力分": score,
        "建议": _verdict(score, len(scored)),
        "理由": reasons,
        "理由文本": "；".join(reasons) if reasons else "可验证的数字不够，先补详情",
        "风险": risks,
        "缺失维度": missing,
        "出处": link or "无商品链接",
        "已算维度": [p["维度"] for p in scored],
        "分项": parts,
    }


def brief(row: Dict[str, Any], today: Optional[_dt.date] = None) -> str:
    """一行话，塞进「AI评分口径」那种字段用。"""
    data = explain(row, today)
    pieces = []
    for part in data["分项"]:
        if part["得分"] is None:
            pieces.append("%s=缺" % part["维度"])
        else:
            pieces.append("%s=%.0f" % (part["维度"], part["得分"]))
    head = "潜力 %.1f（%s）" % (data["潜力分"], data["建议"]) if data["潜力分"] is not None \
        else "潜力不足无法评分（%s）" % data["建议"]
    return head + "，" + " ".join(pieces)