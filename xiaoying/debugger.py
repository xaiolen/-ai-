# -*- coding: utf-8 -*-
"""断点调试控制器：断点、暂停、单步、变量查看/编辑。"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parent.parent
BP_PATH = ROOT / "runtime" / "breakpoints.json"


class BreakpointStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else BP_PATH
        self._lock = threading.RLock()
        self._data: Dict[str, List[str]] = {}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data = {str(k): [str(x) for x in (v or [])] for k, v in raw.items()}
        except Exception:
            self._data = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def key(self, wf: Any) -> str:
        return str(getattr(wf, "path", "") or getattr(wf, "name", "") or "未命名流程")

    def ids(self, wf: Any) -> Set[str]:
        with self._lock:
            return set(self._data.get(self.key(wf), []))

    def toggle(self, wf: Any, step_id: str) -> bool:
        k = self.key(wf)
        with self._lock:
            cur = set(self._data.get(k, []))
            if step_id in cur:
                cur.discard(step_id)
                on = False
            else:
                cur.add(step_id)
                on = True
            self._data[k] = sorted(cur)
            self._save()
            return on

    def set(self, wf: Any, step_ids: List[str]) -> None:
        with self._lock:
            self._data[self.key(wf)] = sorted(set(str(x) for x in step_ids))
            self._save()


class DebugController:
    """Runner 线程与 UI 线程之间的调试闸门。"""

    def __init__(self, on_state: Optional[Callable[[Dict[str, Any]], None]] = None,
                 store: Optional[BreakpointStore] = None):
        self.on_state = on_state or (lambda s: None)
        self.store = store or BreakpointStore()
        self.enabled = False
        self.wf: Any = None
        self.ctx: Any = None
        self.breakpoints: Set[str] = set()
        self._pause_requested = False
        self._pause_after_step = False
        self._step_budget = 0
        self._cmd = threading.Event()
        self._stopped = False
        self._paused = False
        self._lock = threading.RLock()
        self.current_index = 0
        self.current_step: Any = None
        self.last_result: Any = None
        self._vars_snapshot: Dict[str, Any] = {}
        self._started = 0.0

    # ---------------------------------------------------------- 绑定
    def bind(self, wf: Any, ctx: Any, enabled: bool = True) -> None:
        self.wf = wf
        self.ctx = ctx
        self.enabled = bool(enabled)
        self.breakpoints = self.store.ids(wf)
        self._pause_requested = False
        self._pause_after_step = False
        self._step_budget = 0
        self._stopped = False
        self._paused = False
        self._cmd.clear()
        self.current_index = 0
        self.current_step = None
        self.last_result = None
        self._vars_snapshot = dict(getattr(ctx, "vars", {}) or {})
        self._started = time.time()
        self._emit("ready")

    def step_ids(self) -> Set[str]:
        return set(self.breakpoints)

    def toggle_breakpoint(self, step_id: str) -> bool:
        if self.wf is None:
            return False
        on = self.store.toggle(self.wf, step_id)
        self.breakpoints = self.store.ids(self.wf)
        self._emit("breakpoints")
        return on

    def clear_breakpoints(self) -> None:
        if self.wf is not None:
            self.store.set(self.wf, [])
        self.breakpoints = set()
        self._emit("breakpoints")

    # ---------------------------------------------------------- 闸门
    def before_step(self, idx: int, step: Any) -> bool:
        if self._stopped or not self.enabled:
            return not self._stopped
        with self._lock:
            self.current_index = idx
            self.current_step = step
        hit = idx in self.breakpoints or getattr(step, "id", "") in self.breakpoints
        if self._pause_requested or hit:
            self._pause(idx, step, "breakpoint" if hit else "pause")
        return not self._stopped

    def after_step(self, idx: int, step: Any, result: Any) -> None:
        with self._lock:
            self.current_index = idx
            self.current_step = step
            self.last_result = result
            self._vars_snapshot = dict(getattr(self.ctx, "vars", {}) or {})
        if self._pause_after_step:
            self._step_budget -= 1
            if self._step_budget <= 0:
                self._pause_after_step = False
                self._pause_requested = True
        self._emit("step")

    def _pause(self, idx: int, step: Any, reason: str) -> None:
        with self._lock:
            self._paused = True
            self._pause_requested = False
            self._vars_snapshot = dict(getattr(self.ctx, "vars", {}) or {})
        self._cmd.clear()
        self._emit("pause", reason=reason)
        while self._paused and not self._stopped:
            if self._cmd.wait(0.1):
                break
        self._paused = False
        self._emit("resume")

    def pause(self) -> None:
        with self._lock:
            self._pause_requested = True
        self._emit("pause_requested")

    def resume(self) -> None:
        with self._lock:
            self._pause_requested = False
            self._pause_after_step = False
            self._step_budget = 0
            self._paused = False
        self._cmd.set()
        self._emit("resume")

    def step(self) -> None:
        with self._lock:
            self._step_budget = 1
            self._pause_after_step = True
            self._pause_requested = False
            self._paused = False
        self._cmd.set()
        self._emit("step_once")

    def stop(self) -> None:
        self._stopped = True
        self._paused = False
        self._cmd.set()
        self._emit("stopped")

    # ---------------------------------------------------------- 变量
    def get_vars(self) -> Dict[str, Any]:
        return dict(getattr(self.ctx, "vars", {}) or self._vars_snapshot)

    def set_var(self, key: str, value: Any) -> None:
        if self.ctx is not None:
            self.ctx.vars[str(key)] = value
        self._vars_snapshot[str(key)] = value
        self._emit("vars")

    def delete_var(self, key: str) -> None:
        if self.ctx is not None:
            self.ctx.vars.pop(str(key), None)
        self._vars_snapshot.pop(str(key), None)
        self._emit("vars")

    def state(self) -> Dict[str, Any]:
        step = self.current_step
        return {
            "enabled": self.enabled,
            "paused": self._paused,
            "stopped": self._stopped,
            "index": self.current_index,
            "index_1": self.current_index + 1,
            "step_id": str(getattr(step, "id", "")),
            "step_name": (str(getattr(step, "display", "")() if callable(getattr(step, "display", None))
                             else getattr(step, "name", ""))),
            "step_type": str(getattr(step, "type", "")),
            "vars": _safe(getattr(self.ctx, "vars", {}) or self._vars_snapshot),
            "last": _safe(getattr(self.last_result, "message", "")),
            "seconds": round(time.time() - self._started, 1) if self._started else 0,
        }

    def _emit(self, event: str, reason: str = "") -> None:
        try:
            s = self.state()
            s["event"] = event
            s["reason"] = reason
            self.on_state(s)
        except Exception:
            pass


def _safe(obj: Any) -> Any:
    from .step_guard import redact
    return redact(obj)
