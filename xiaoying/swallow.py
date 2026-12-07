"""异常账本：把「被忽略的异常」按严重程度记下来，跑到最后给一张分级清单。

这个应用里到处是 `except Exception: return default`——它的好处是一条数据读失败
不会炸掉整轮采集，坏处是数据缺了你也看不出来，只看到「跑完了，但只有 37 条」。

三级（对应清单里"错误无分级"那条）：

    RETRY  = "retry"   可重试：网络抖动、元素还没出来
    MANUAL = "manual"  需人工：写库失败、文件缺失、站点改版
    FATAL  = "fatal"   致命：进程状态已不可信，必须停下来

用法：
    from . import swallow
    try: ...
    except Exception as e:
        swallow.note("selection_pipeline.detail", e, level=swallow.RETRY)
        return default

    lines = swallow.summary()      # 分级人话清单，没有记录时返回 []
    lvl = swallow.worst_level()    # 本轮最严重到了哪一级

默认按「位置 + 异常类型」聚合去重，不会因为循环 500 次就写 500 条。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

RETRY = "retry"
MANUAL = "manual"
FATAL = "fatal"
LEVELS = (RETRY, MANUAL, FATAL)
_RANK = {RETRY: 1, MANUAL: 2, FATAL: 3}

_lock = threading.Lock()
_items: Dict[str, Dict[str, Any]] = {}
_budget = 300  # 单轮最多记 300 个不同位置，防止内存无限长


def reset() -> None:
    with _lock:
        _items.clear()


def note(where: str, exc: Optional[BaseException] = None, level: str = RETRY) -> None:
    """记一次被忽略的异常。同一 where+类型 只累加次数，级别只升不降。"""
    kind = type(exc).__name__ if exc is not None else "Exception"
    msg = str(exc)[:200] if exc is not None else ""
    lvl = level if level in _RANK else RETRY
    key = "%s|%s" % (where, kind)
    with _lock:
        it = _items.get(key)
        if it is None:
            if len(_items) >= _budget:
                return
            _items[key] = {"where": where, "kind": kind, "msg": msg, "n": 1,
                           "level": lvl, "first": time.time()}
        else:
            it["n"] += 1
            if msg and not it.get("msg"):
                it["msg"] = msg
            # 第一次记为 retry、后来又出现致命错误时，级别要抬上去
            if _RANK.get(lvl, 1) > _RANK.get(str(it.get("level")), 1):
                it["level"] = lvl


def items() -> List[Dict[str, Any]]:
    """按严重程度倒序、同级按次数倒序。"""
    with _lock:
        return sorted((dict(v) for v in _items.values()),
                      key=lambda x: (-_RANK.get(str(x.get("level")), 1),
                                     -int(x.get("n") or 0), str(x.get("where"))))


def worst_level() -> str:
    """本轮最严重的一级；没记录返回空串。"""
    its = items()
    if not its:
        return ""
    return str(its[0].get("level") or RETRY)


def count_by_level() -> Dict[str, int]:
    out = {RETRY: 0, MANUAL: 0, FATAL: 0}
    for it in items():
        lvl = str(it.get("level") or RETRY)
        out[lvl] = out.get(lvl, 0) + int(it.get("n") or 0)
    return out


_LABEL = {RETRY: "可重试", MANUAL: "需人工", FATAL: "致命"}


def summary(limit: int = 8) -> List[str]:
    """给跑品结束时用的人话清单；没有异常返回空列表。

    致命和需人工的排前面，可重试的折在后面——真正要看的是前两类。
    """
    its = items()
    if not its:
        return []
    counts = count_by_level()
    total = sum(int(i.get("n") or 0) for i in its)
    head = "本轮有 %d 处异常被自动忽略（涉及 %d 个位置）" % (total, len(its))
    detail = "，其中 需人工 %d 处、致命 %d 处、可重试 %d 处" % (
        counts.get(MANUAL, 0), counts.get(FATAL, 0), counts.get(RETRY, 0))
    out = [head + detail + "，数据可能不全："]
    for it in its[:limit]:
        msg = ("：" + it["msg"]) if it.get("msg") else ""
        out.append("  · [%s] %s ×%d（%s）%s" % (
            _LABEL.get(str(it.get("level")), "可重试"), it["where"], it["n"], it["kind"], msg))
    if len(its) > limit:
        out.append("  · 其余 %d 个位置已记入 runtime/logs/swallowed.json" % (len(its) - limit))
    return out


def alert_lines() -> List[str]:
    """只挑「必须让人看见」的那些（致命 / 需人工），给界面弹提示用。"""
    out = []
    for it in items():
        if str(it.get("level")) in (FATAL, MANUAL):
            out.append("[%s] %s：%s ×%d" % (
                _LABEL.get(str(it.get("level")), "需人工"), it["where"],
                it.get("msg") or it.get("kind"), it.get("n")))
    return out


def dump(round_tag: str = "") -> str:
    """落盘一份，便于事后追。返回文件路径，失败返回空串。"""
    import json
    from pathlib import Path

    try:
        path = Path(__file__).resolve().parent.parent / "runtime" / "logs" / "swallowed.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"round": round_tag, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "counts": count_by_level(), "items": items()},
                                   ensure_ascii=False, indent=1), "utf-8")
        return str(path)
    except Exception:
        return ""


def replay_hint(where: str) -> str:
    """给出「怎么复现这次异常」的提示：位置 + 对应的单测命令。

    清单里"没有失败样本回放，现场只在 JSON 里留一行"——至少先能一键定位到位置。
    """
    w = str(where or "")
    mod = w.split(":")[0].split(".")[0]
    if mod == "selection_pipeline":
        return "复现：py\\python.exe -m unittest tests.test_pipeline_ui -v"
    if mod == "selection_store":
        return "复现：py\\python.exe -m unittest tests.test_store -v"
    if mod == "gateway":
        return "复现：py\\python.exe -m unittest tests.test_gateway_auth -v"
    return "复现：看 runtime/logs/swallowed.json 里这条的 where，再按该模块的单测跑一遍"