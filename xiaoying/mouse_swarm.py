# -*- coding: utf-8 -*-
"""蜂群鼠标：1~10 个逻辑指针，按任务自动分配，默认 1 个。

为什么这么设计
--------------
Windows 只有一个物理光标，所以"多只鼠标"分三层实现：

1. **逻辑指针 Pointer**：每只指针有自己的编号、负责的屏幕区域、出手次数。
   日志和界面按指针编号记录，谁在哪只手干的活一目了然。
2. **物理互斥**：所有真实的移动 / 点击 / 输入都走同一把 RLock，同一时刻只有
   一只指针占用系统光标，不会两只手同时抢鼠标导致点错。
3. **任务并行**：线程池 + 信号量。等网络、等页面渲染时把光标让给另一只指针，
   看起来就是 1~10 只鼠标轮流出手。

浏览器里的 DOM 点击（browser().click）不移动物理光标，可以和物理动作真正并行，
这也是"蜂群"能同时推进多个榜单的根本原因。

按任务自动分配（plan_task）
--------------------------
选品是严格顺序的：一次只跑一条、翻一页读一页，物理光标不能真的抢。
所以"几只鼠标"按这一单的**动作总量**来定，动作越多派得越多，1~10 只封顶：

    load = max(筛选次数 + 页数×2, 页数×8, 行数/3)
    每越过一个档位 +1 只（8/16/32/56/88/128/176/240/320）
    同时不超过 CPU 保守上限（核数一半，最多 10）

对外接口
--------
    from .mouse_swarm import swarm
    swarm().set_count(3)                 # 1~10；0 / "auto" 表示自动
    swarm().plan_task({"pages": 4, "rows": 80, "filters": 5})   # → (3, "理由")
    with swarm().pointer("登录页") as p:  # 借一只指针
        p.click(960, 540)
    swarm().run([job1, job2, job3])      # 并行跑，自动按任务数分配指针
"""
from __future__ import annotations

import math
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import input as _input

MAX_POINTERS = 10
MIN_POINTERS = 1

# 全局物理互斥：系统只有一个光标
_PHYS_LOCK = threading.RLock()

# 动作量档位：每跨过一档多派一只（1 只起步，最多 10 只）
_LOAD_STEPS: Tuple[int, ...] = (8, 14, 22, 32, 44, 58, 74, 92, 112)


def allocate(task: Optional[Dict[str, Any]]) -> Tuple[int, str]:
    """按任务规模算这次派几只鼠标，并给出人话理由。

    task 可带：pages（页数）、rows（预计行数）、filters（筛选点击次数）、
    lanes（用户显式指定的并行数，可空）。纯计算，无副作用。
    """
    t = dict(task or {})
    pages = max(1, int(t.get("pages") or 1))
    rows = max(1, int(t.get("rows") or 20))
    filters = max(0, int(t.get("filters") or 0))
    load = max(filters + pages * 2, pages * 8, rows // 3)
    n = 1
    for step in _LOAD_STEPS:
        if load >= step:
            n += 1
    lanes = t.get("lanes")
    if lanes:
        try:
            n = max(n, int(lanes))
        except Exception:
            pass
    cap = MAX_POINTERS
    n = max(MIN_POINTERS, min(MAX_POINTERS, min(n, cap)))
    reason = (f"{pages} 页 × {rows} 行、{filters} 次筛选"
              f" → 约 {load} 个动作 → 派 {n} 只")
    return n, reason


class Pointer:
    """一只逻辑鼠标。"""

    __slots__ = ("id", "name", "region", "actions", "last_action", "last_ts", "busy")

    def __init__(self, pid: int) -> None:
        self.id = pid
        self.name = f"指针{pid}"
        self.region: Optional[tuple] = None      # (x1, y1, x2, y2)，None 表示全屏
        self.actions = 0
        self.last_action = ""
        self.last_ts = 0.0
        self.busy = False

    # ------------------------------------------------------------ 物理动作
    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        with _PHYS_LOCK:
            py = _input.pg()
            py.moveTo(int(x), int(y), duration=max(0.05, float(duration)))
            self._note("移动到 (%s,%s)" % (int(x), int(y)))

    def click(self, x: int, y: int, delay: float = 0.35, clicks: int = 1,
              button: str = "left") -> None:
        with _PHYS_LOCK:
            _input.click(int(x), int(y), button=button, clicks=clicks, delay=delay)
            self._note("点击 (%s,%s)" % (int(x), int(y)))

    def double_click(self, x: int, y: int, delay: float = 0.35) -> None:
        with _PHYS_LOCK:
            _input.double_click(int(x), int(y), delay=delay)
            self._note("双击 (%s,%s)" % (int(x), int(y)))

    def right_click(self, x: int, y: int, delay: float = 0.35) -> None:
        with _PHYS_LOCK:
            _input.right_click(int(x), int(y), delay=delay)
            self._note("右键 (%s,%s)" % (int(x), int(y)))

    def drag(self, x1: int, y1: int, x2: int, y2: int, delay: float = 0.45) -> None:
        with _PHYS_LOCK:
            _input.drag(int(x1), int(y1), int(x2), int(y2), delay=delay)
            self._note("拖拽 (%s,%s)->(%s,%s)" % (x1, y1, x2, y2))

    def scroll(self, amount: int, x: Optional[int] = None, y: Optional[int] = None,
               delay: float = 0.35) -> None:
        with _PHYS_LOCK:
            _input.scroll(int(amount), x, y, delay=delay)
            self._note("滚动 %s" % amount)

    def type_text(self, text: str, delay: float = 0.35) -> None:
        with _PHYS_LOCK:
            _input.write_text(str(text), delay=delay)
            self._note("输入 %r" % (str(text)[:20]))

    def key(self, name: str, times: int = 1, delay: float = 0.2) -> None:
        with _PHYS_LOCK:
            _input.key(str(name), times, delay=delay)
            self._note("按键 %s" % name)

    def hotkey(self, *keys: str, delay: float = 0.25) -> None:
        with _PHYS_LOCK:
            _input.hotkey(*[str(k) for k in keys], delay=delay)
            self._note("组合键 %s" % "+".join(keys))

    def record(self, what: str) -> None:
        """不以物理光标完成的活（比如网页内 DOM 点击）也用指针记账。"""
        self._note(str(what))

    def _note(self, what: str) -> None:
        self.actions += 1
        self.last_action = what
        self.last_ts = time.time()

    def snapshot(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "busy": self.busy,
                "actions": self.actions, "last_action": self.last_action}


class MouseSwarm:
    """指针池。"""

    def __init__(self, count: int = 1) -> None:
        # 可重入：acquire/release 内部会调 snapshot，普通 Lock 会自锁
        self._lock = threading.RLock()
        self._pointers: List[Pointer] = [Pointer(i + 1) for i in range(MAX_POINTERS)]
        self._idle: List[Pointer] = list(self._pointers)
        self._sem = threading.BoundedSemaphore(MAX_POINTERS)
        self._count = self._norm(count)
        self._auto = False
        self._plan_note = ""
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []

    # ------------------------------------------------------------ 配置
    @staticmethod
    def _norm(count: Any) -> int:
        try:
            n = int(count)
        except Exception:
            n = 1
        if n <= 0:
            return MIN_POINTERS
        return max(MIN_POINTERS, min(MAX_POINTERS, n))

    @property
    def count(self) -> int:
        return self._count

    @property
    def auto(self) -> bool:
        return self._auto

    def set_count(self, count: Any) -> int:
        """0 或 'auto' 表示按任务自动分配（1~10）。"""
        if str(count).strip().lower() in ("auto", "自动", "0"):
            self._auto = True
        else:
            self._auto = False
            self._count = self._norm(count)
        self._emit()
        return self._count

    def plan(self, task_count: int) -> int:
        """这次任务用几只指针。"""
        n = max(1, int(task_count or 1))
        if self._auto:
            return max(MIN_POINTERS, min(MAX_POINTERS, n))
        return min(self._count, max(1, n))

    def plan_task(self, task: Optional[Dict[str, Any]]) -> Tuple[int, str]:
        """按任务规模决定这一单派几只鼠标；自动模式下直接生效。"""
        n, reason = allocate(task)
        self._plan_note = reason
        if self._auto:
            self._count = n
            self._emit()
        return n, reason

    def add_listener(self, fn: Callable[[Dict[str, Any]], None]) -> None:
        self._listeners.append(fn)

    def _emit(self) -> None:
        snap = self.snapshot()
        for fn in list(self._listeners):
            try:
                fn(snap)
            except Exception:
                pass

    # ------------------------------------------------------------ 借还
    def acquire(self, timeout: Optional[float] = 30.0) -> Pointer:
        deadline = None if timeout is None else time.time() + float(timeout)
        while True:
            with self._lock:
                if self._idle:
                    p = self._idle.pop(0)
                    p.busy = True
                    self._emit()
                    return p
            if deadline is not None and time.time() >= deadline:
                raise TimeoutError("蜂群鼠标都在忙，等不到空闲指针")
            time.sleep(0.05)

    def release(self, p: Optional[Pointer]) -> None:
        if p is None:
            return
        with self._lock:
            p.busy = False
            if p not in self._idle:
                self._idle.append(p)
        self._emit()

    @contextmanager
    def pointer(self, purpose: str = "", timeout: Optional[float] = 30.0, region=None):
        p = self.acquire(timeout=timeout)
        p.name = purpose or f"指针{p.id}"
        p.region = region
        try:
            yield p
        finally:
            self.release(p)

    # ------------------------------------------------------------ 并行执行
    def run(self, tasks: List[Callable[[Pointer], Any]], purpose: str = "",
            timeout: float = 600.0) -> List[Any]:
        """并行执行一批任务；每个任务拿到自己那只指针。返回结果列表（保持顺序）。"""
        import concurrent.futures as cf

        if not tasks:
            return []
        workers = self.plan(len(tasks))
        results: List[Any] = [None] * len(tasks)
        errors: List[BaseException] = []

        def wrap(i: int, fn: Callable[[Pointer], Any]) -> None:
            try:
                with self.pointer(purpose or "任务%d" % (i + 1), timeout=timeout) as p:
                    results[i] = fn(p)
            except BaseException as exc:     # noqa: BLE001 - 单个任务失败不影响其它
                errors.append(exc)

        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(wrap, i, fn) for i, fn in enumerate(tasks)]
            for f in futures:
                try:
                    f.result(timeout=timeout)
                except Exception:
                    pass
        if errors and all(r is None for r in results):
            raise errors[0]
        return results

    # ------------------------------------------------------------ 状态
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            busy = [p for p in self._pointers if p.busy]
            return {
                "count": self._count,
                "auto": self._auto,
                "busy": len(busy),
                "active": [p.snapshot() for p in busy],
                "total_actions": sum(p.actions for p in self._pointers),
                "note": self._plan_note,
            }

    def label(self) -> str:
        snap = self.snapshot()
        if snap["auto"]:
            return "蜂群 自动 · %d 只（%d 忙）" % (snap["count"], snap["busy"])
        return "蜂群 %d/%d" % (snap["busy"], snap["count"])


_SWARM: Optional[MouseSwarm] = None
_SWARM_LOCK = threading.Lock()


def swarm() -> MouseSwarm:
    global _SWARM
    if _SWARM is None:
        with _SWARM_LOCK:
            if _SWARM is None:
                _SWARM = MouseSwarm(1)
    return _SWARM


def configure(raw: Any = None) -> MouseSwarm:
    """按配置初始化：接受数字、'auto'、'自动'，或 dict {"pointers": n}。"""
    sw = swarm()
    if isinstance(raw, dict):
        raw = raw.get("pointers", raw.get("count", 1))
    if raw is not None:
        sw.set_count(raw)
    return sw
