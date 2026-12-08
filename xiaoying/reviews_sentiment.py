# -*- coding: utf-8 -*-
"""评论情感与差评词云（词典 + 词频版）。

好评 / 差评 / 中立的归类复用 selection_pipeline.classify_reviews；
这里补一层差评高频词提取，供详情页词云展示。纯本地、不调模型；
提取不出词就返回空列表，不编造「普遍反映」。
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List

# 常见差评主题词典：命中即计入对应主题（与 selection_pipeline 的话题表互补）
_BAD_TOPICS: Dict[str, List[str]] = {
    "质量差": ["质量差", "质量很差", "劣质", "粗糙", "容易坏", "破损", "开裂", "掉色", "脱线"],
    "物流慢": ["物流慢", "发货慢", "快递慢", "等了很久", "迟迟不发", "物流很慢"],
    "尺码问题": ["尺码小", "尺码大", "偏小", "偏大", "不合身", "尺码不准"],
    "色差": ["色差", "颜色不一样", "图货不符", "与图片不符"],
    "假货/假货感": ["假货", "山寨", "高仿", "假货感", "不像正品"],
    "包装差": ["包装破", "包装简陋", "压坏", "压扁"],
    "客服差": ["客服不理", "客服态度", "售后差", "推诿"],
    "与描述不符": ["不符", "不对版", "不一样", "虚假宣传"],
}

_STOP = {"的", "了", "是", "我", "也", "都", "就", "很", "太", "买", "买了", "这个",
          "一个", "东西", "感觉", "觉得", "但是", "不过", "而且", "然后", "没有", "有点",
          "真的", "非常", "特别", "比较", "已经", "还是", "就是", "这样", "那样", "什么"}

_CN = re.compile(r"[\u4e00-\u9fa5]+")


def _topics_from_body(body: str) -> List[str]:
    low = body.lower()
    return [topic for topic, keys in _BAD_TOPICS.items() if any(k in low for k in keys)]


def bad_word_cloud(rows: List[Dict[str, Any]], top: int = 20) -> List[Dict[str, Any]]:
    """从差评正文提取高频词 + 主题，返回 [{word, count, type}]。

    type: topic=主题词典命中 / word=高频片段。
    """
    from .selection_pipeline import classify_reviews

    if not isinstance(rows, list) or not rows:
        return []
    rows = [r for r in rows if isinstance(r, dict)]
    summary = classify_reviews(rows)
    bad_rows = [r for r in rows if str(r.get("sentiment") or "").lower() == "bad"]
    if not bad_rows:
        # 平台未标情感时，按 classify 口径的差评集合取
        bad_rows = [r for r in rows if _rating_bad(r)]

    counter: Counter[str] = Counter()
    topic_counter: Counter[str] = Counter()
    for r in bad_rows:
        if not isinstance(r, dict):
            continue
        body = str(r.get("body") or "")
        for t in _topics_from_body(body):
            topic_counter[t] += 1
        for seg in _CN.findall(body):
            if len(seg) < 2:
                continue
            for i in range(len(seg) - 1):
                gram = seg[i:i + 2]
                if gram in _STOP:
                    continue
                counter[gram] += 1

    out: List[Dict[str, Any]] = [
        {"word": t, "count": c, "type": "topic"}
        for t, c in topic_counter.most_common()
    ]
    seen = {x["word"] for x in out}
    for w, c in counter.most_common(top * 2):
        if w in seen or c < 2:
            continue
        out.append({"word": w, "count": c, "type": "word"})
        seen.add(w)
        if len(out) >= top:
            break
    return out


def _rating_bad(r: Dict[str, Any]) -> bool:
    try:
        rate = r.get("rating")
        return rate is not None and float(rate) <= 2
    except (TypeError, ValueError):
        return False


def sentiment_summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """好评 / 差评 / 中立计数 + 差评词云，供详情页一次性取用。"""
    from .selection_pipeline import classify_reviews

    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    summary = classify_reviews(rows)
    summary["bad_cloud"] = bad_word_cloud(rows)
    return summary
