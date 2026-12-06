"""异常账本：把「被忽略的异常」记下来，跑到最后给一张清单。

这个应用里到处是 `except Exception: return default`——它的好处是一条数据读失败
不会炸掉整轮采集，坏处是数据缺了你也看不出来，只看到「跑完了，但只有 37 条」。
这里不改那些兜底逻辑，只在兜底时记一笔：哪个位置、什么错、发生几次。

用法：
    from . import swallow
    try: ...
    except Exception as e:
        swallow.note("selection_pipeline._safe_eval", e)
        return default

    # 跑完一轮时
    lines = swallow.summary()   # 没有记录时返回 []

默认按「位置 + 异常类型」聚合去重，不会因为循环 500 次就写 500 条。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

_lock = threading.Lock()
_items: Dict[str, Dict[str, Any]] = {}
_budget = 300  # 单轮最多记 300 个不同位置，防止内存无限长


def reset() -> None:
    with _lock:
        _items.clear()


def note(where: str, exc: Optional[BaseException] = None) -> None:
    """记一次被忽略的异常。同一 where+类型 只累加次数。"""
    kind = type(exc).__name__ if exc is not None else "Exception"
    msg = str(exc)[:200] if exc is not None else ""
    key = "%s|%s" % (where, kind)
    with _lock:
        it = _items.get(key)
        if it is None:
            if len(_items) >= _budget:
                return
            _items[key] = {"where": where, "kind": kind, "msg": msg, "n": 1,
                           "first": time.time()}
        else:
            it["n"] += 1
            if msg and not it.get("msg"):
                it["msg"] = msg


def items() -> List[Dict[str, Any]]:
    with _lock:
        return sorted((dict(v) for v in _items.values()),
                      key=lambda x: (-int(x.get("n") or 0), x["where"]))


def summary(limit: int = 8) -> List[str]:
    """给跑品结束时用的人话清单；没有异常返回空列表。"""
    its = items()
    if not its:
        return []
    total = sum(int(i.get("n") or 0) for i in its)
    out = ["本轮有 %d 处异常被自动忽略（涉及 %d 个位置），数据可能不全：" % (total, len(its))]
    for it in its[:limit]:
        msg = ("：" + it["msg"]) if it.get("msg") else ""
        out.append("  · %s ×%d（%s）%s" % (it["where"], it["n"], it["kind"], msg))
    if len(its) > limit:
        out.append("  · 其余 %d 个位置已记入 runtime/logs/swallowed.json" % (len(its) - limit))
    return out


def dump(round_tag: str = "") -> str:
    """落盘一份，便于事后追。返回文件路径，失败返回空串。"""
    import json
    from pathlib import Path

    try:
        path = Path(__file__).resolve().parent.parent / "runtime" / "logs" / "swallowed.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"round": round_tag, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "items": items()}, ensure_ascii=False, indent=1), "utf-8")
        return str(path)
    except Exception:
        return ""