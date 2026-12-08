"""页面结构与取值校验（眼睛）。

界面改版不会提前打招呼：表头多一列、改个名、换个顺序，按位置读就会整体错一格。
错出来的数字看着都很正常，其实全是隔壁列的——过去那批「上架时间=4840」
「佣金=6000%」就是这么来的，光看日志根本发现不了。

这里做三件事：

1. **记住表头**：每个平台上次见到的表头序列存一份，本轮不一致就报警，
   说清楚是"多了哪列、少了哪列、哪两列换了位置"。
2. **不因为改版就瞎读**：关键列还在就继续采，但把"结构已变"记进结果，
   界面上能看见，不用等人事后猜。
3. **值级校验**：上架时间必须是日期、比例必须在 0~100、计数不能是负的，
   不合格的字段一律置空（页面显示「—」），并记下是哪一条哪个字段。

原则只有一条：宁可留空，不把可疑值当真实值展示。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List

from . import swallow

_SIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "runtime", "page_signatures.json")

# 每个平台"必须能对上"的表头关键词：任一缺失即视为结构大改，要报警。
REQUIRED = {
    "fastmoss": ["商品", "店铺"],
    "zhenghe": ["商品信息", "店铺信息"],
    "feigua": ["商品"],
}

_RE_DATE = re.compile(r"^(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})")
_RE_NUM = re.compile(r"^-?\d+(?:\.\d+)?$")


def _norm(head: Any) -> str:
    return re.sub(r"[\s\u00a0]+", "", str(head or "")).replace("：", "").replace(":", "")


def _load() -> Dict[str, Any]:
    try:
        with open(_SIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        # 第一次跑还没有指纹文件，这是正常状态，不算异常
        return {}
    except Exception as exc:  # noqa: BLE001
        swallow.note("page_eye:load", exc)
        return {}


def _save(data: Dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_SIG_PATH), exist_ok=True)
        tmp = _SIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _SIG_PATH)
    except Exception as exc:  # noqa: BLE001
        swallow.note("page_eye:save", exc)


def diff_heads(old: List[str], new: List[str]) -> Dict[str, Any]:
    """比两次表头：多了什么、少了什么、哪些换了位置。"""
    old_n = [_norm(h) for h in (old or [])]
    new_n = [_norm(h) for h in (new or [])]
    added = [h for h in new_n if h not in old_n]
    removed = [h for h in old_n if h not in new_n]
    moved = []
    for head in new_n:
        if head in old_n:
            i, j = old_n.index(head), new_n.index(head)
            if i != j:
                moved.append("%s：第 %d 列 → 第 %d 列" % (head, i + 1, j + 1))
    return {
        "added": added,
        "removed": removed,
        "moved": moved,
        "changed": bool(added or removed or moved),
    }


def remember(platform: str, heads: List[str]) -> Dict[str, Any]:
    """记下本轮表头，并和上次比。首次见到的表头只记录、不报警。"""
    heads = [str(h or "") for h in (heads or []) if str(h or "").strip()]
    if not heads:
        return {"first": False, "changed": False, "detail": "没读到表头"}
    data = _load()
    prev = data.get(platform) or {}
    old = prev.get("heads") or []
    info = diff_heads(old, heads)
    info["missing_required"] = [
        k for k in REQUIRED.get(platform, []) if not any(k in _norm(h) for h in heads)]
    if not old:
        info.update({"first": True, "changed": False,
                     "detail": "首次记录表头 %d 列" % len(heads)})
    data[platform] = {"heads": heads, "seen_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save(data)
    return info


def describe(info: Dict[str, Any]) -> str:
    """把差异说成人话，直接写进日志。"""
    if info.get("first"):
        return info.get("detail") or "首次记录表头"
    parts = []
    if info.get("added"):
        parts.append("新增列「%s」" % "、".join(info["added"]))
    if info.get("removed"):
        parts.append("少了列「%s」" % "、".join(info["removed"]))
    if info.get("moved"):
        parts.append("列顺序变了（%s）" % "；".join(info["moved"]))
    if info.get("missing_required"):
        parts.append("关键列缺失：%s" % "、".join(info["missing_required"]))
    return "；".join(parts) if parts else "表头与上次一致"


# ------------------------------------------------------------------ 值级校验

def _f(value: Any) -> float | None:
    s = str(value if value is not None else "").strip().replace(",", "")
    if s in ("", "-", "--", "—", "N/A", "n/a"):
        return None
    if not _RE_NUM.match(s):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _bad_date(value: Any) -> bool:
    """上架时间必须是 2000 年以后、不晚于明年的真实日期。"""
    s = str(value or "").strip()
    if not s:
        return False
    m = _RE_DATE.match(s)
    if not m:
        return True
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (2000 <= year <= time.localtime().tm_year + 1):
        return True
    return not (1 <= month <= 12 and 1 <= day <= 31)


def check_row(row: Dict[str, Any], platform: str = "") -> List[Dict[str, str]]:
    """逐字段校验，不合格的原地置空。返回 [{field, value, why}]。

    只做"这个值不可能是真的"这一档判断，不猜业务语义：
    日期不像日期、比例超出 0~100、计数是负数、7 天销量比累计还大，都属于这一档。
    """
    issues: List[Dict[str, str]] = []

    def drop(key: str, why: str) -> None:
        issues.append({"field": key, "value": str(row.get(key))[:24], "why": why})
        row[key] = ""

    if _bad_date(row.get("上架时间")):
        drop("上架时间", "不是日期，疑似读到了相邻列")

    # 比例类：口径 0~100（占比/佣金/转化率）
    ratio_keys = (
        "佣金比例", "转化率", "商品卡占比", "店铺自营占比", "达人分销占比",
        "视频占比", "直播占比", "广告流量占比", "成交占比可信",
    )
    for key in ratio_keys:
        val = _f(row.get(key))
        if val is not None and not (0.0 <= val <= 100.0):
            drop(key, "比例应在 0~100 之间，当前 %s" % val)

    # 计数类：不能为负
    count_keys = (
        "总销量", "近7天销量", "关联达人", "视频数", "直播总数",
        "曝光量", "评论数", "SKU数", "库存",
    )
    for key in count_keys:
        val = _f(row.get(key))
        if val is not None and val < 0:
            drop(key, "计数不能为负")

    # 评分：主流五星制 0~5，超出多半读错列
    rating = _f(row.get("评分"))
    if rating is not None and not (0.0 <= rating <= 5.0):
        drop("评分", "评分应在 0~5 之间，当前 %s" % rating)

    # 7 天销量比累计总销量还大 → 总销量那一格多半读错了列
    s7, total = _f(row.get("近7天销量")), _f(row.get("总销量"))
    if s7 and total and s7 > total * 1.5:
        drop("总销量", "7 天销量 %.0f 大于累计 %.0f，总销量疑似读错列" % (s7, total))

    return issues


def summary(issues: List[Dict[str, str]]) -> str:
    if not issues:
        return ""
    return "、".join("%s(%s)" % (i["field"], i["why"]) for i in issues[:5])