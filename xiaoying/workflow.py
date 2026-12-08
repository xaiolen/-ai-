# -*- coding: utf-8 -*-
"""流程图模型 + 执行器（对应 OpenRPA 的 workflow / 影刀的流程）。"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .ops import OP_MAP, Ctx, Result, run_op, substitute_vars
from . import step_guard
from . import swallow
from . import backoff
from . import retry_policy


@dataclass
class Step:
    type: str
    name: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def display(self) -> str:
        meta = OP_MAP.get(self.type, {})
        return self.name or meta.get("name", self.type)

    def summary(self) -> str:
        p = self.params
        t = self.type
        if t == "custom":
            return str(p.get("instruction", "")).strip()[:60]
        if t == "yingdao_run":
            from .yingdao_lib import get_block
            b = get_block(str(p.get("block") or "")) or {}
            extra = " · ".join(f"{k}={v}" for k, v in p.items() if k != "block" and str(v) != "")[:60]
            return f"{b.get('name','影刀指令')}（{b.get('category','')}）" + (f" · {extra}" if extra else "")
        if t in ("condition", "if_text"):
            return f"条件：{p.get('expression','')}"
        if t == "fill_form":
            return str(p.get("fields", ""))[:60]
        if t == "extract_data":
            return str(p.get("instruction", ""))[:60]
        if t == "pick_date":
            return f"日期 {p.get('date','')} · 锚点 {p.get('anchor','日期')}"
        if t == "captcha":
            return f"{'滑块' if str(p.get('mode'))=='slider' else '字符验证码'} · {p.get('length','4')} 位"
        if t == "open_url":
            return f"打开 {p.get('url','')}"
        if t == "wait":
            return f"等待 {p.get('seconds',1)} 秒"
        if t == "click_text":
            return f"点击「{p.get('text','')}」"
        if t == "input_text":
            return f"{p.get('label','')} ← {p.get('value','')}"
        if t == "loop_start":
            return f"循环 {p.get('times',1)} 次"
        if t == "type_text":
            return f"输入「{str(p.get('text',''))[:20]}」"
        if t == "click_at":
            return f"坐标 ({p.get('x')},{p.get('y')})"
        if t == "hotkey":
            return str(p.get("keys", ""))
        if t == "log":
            return str(p.get("message", ""))
        return ""

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "type": self.type, "name": self.display(),
                "params": self.params, "enabled": self.enabled}

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Step":
        t = d.get("type") or d.get("op") or "custom"
        return Step(type=t, name=d.get("name") or d.get("displayName") or "",
                    params=d.get("params") or {}, enabled=bool(d.get("enabled", True)),
                    id=d.get("id") or uuid.uuid4().hex[:10])


@dataclass
class Workflow:
    name: str = "主流程.flow"
    steps: List[Step] = field(default_factory=list)
    path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "$schema": "opencore/workflow/v1",
            "name": self.name,
            "version": "1.1",
            "updatedAt": datetime.now().isoformat(timespec="seconds"),
            "steps": [s.to_dict() for s in self.steps],
            "meta": {"engine": "Robot Framework + RPA Framework", "orchestrator": "OpenCore"},
        }

    def save(self, path: str | Path) -> str:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        self.path = str(p)
        return str(p)

    @staticmethod
    def load(path: str | Path) -> "Workflow":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        wf = Workflow(name=data.get("name") or Path(path).stem)
        wf.steps = [Step.from_dict(s) for s in data.get("steps", [])]
        wf.path = str(path)
        return wf


class Runner:
    """顺序执行 + IF 分支 + 循环块（循环开始/结束）+ 每步回调。"""

    BRANCH_TYPES = ("condition", "if_text")
    IF_OPEN = ("workflow.if", "workflow.multiple_conditions_if")
    IF_BRANCH = ("workflow.elseif", "workflow.multiple_conditions_elseif", "workflow.else")
    IF_CLOSE = "workflow.endif"
    LOOP_OPEN = ("workflow.for", "workflow.forin", "workflow.while",
                 "workflow.infinite_loop", "workflow.loop_dict")
    LOOP_CLOSE = "workflow.endloop"

    @staticmethod
    def _yd(step: Step) -> str:
        """影刀标准指令步骤返回指令 ID，其余返回空串。"""
        if step.type != "yingdao_run":
            return ""
        return str((step.params or {}).get("block") or "")

    def __init__(self, ctx: Ctx, on_step: Optional[Callable[[int, Step, Result], None]] = None,
                 debug: Optional[Any] = None, store: Optional[Any] = None,
                 run_key: str = "", trigger: str = "ui", idem: bool = True):
        self.ctx = ctx
        self.on_step = on_step or (lambda i, s, r: None)
        self.debug = debug
        self.store = store
        self.run_key = run_key
        self.trigger = trigger
        self.idem = bool(idem)
        self._wf: Optional[Workflow] = None
        self.run_id = ""
        self._done_steps = 0
        self._t0 = 0.0
        self._stop_reason = ""
        self._last_error: Optional[Dict[str, Any]] = None
        self._backoff = backoff.BackoffPolicy.from_cfg(ctx.cfg)
        self._cooldown = backoff.SiteCooldown.from_cfg(ctx.cfg)

    def _diagnose(self, idx: int, step: Step, res: Result, results: List[Dict[str, Any]]) -> None:
        """集成点四：失败现场 → 诊断 + 白名单建议（只展示，不自动执行）。"""
        assistant = getattr(self.ctx, "assistant", None)
        if assistant is None or not getattr(assistant, "available", False):
            self.ctx.log("    恢复建议：重试一次 / 换锚点 / 转人工", "warn")
            return
        try:
            from .ai_recovery import Recovery, collect
            scene = collect(str(idx + 1), step.display(),
                            {"type": step.type, "target": "", "params": dict(step.params)},
                            {"status": "fail", "message": res.message},
                            recent=[{"name": r["name"], "status": "pass" if r["ok"] else "fail"} for r in results[-3:]],
                            subgoal=step.display())
            rec = Recovery(assistant).diagnose(scene, {"step_type": step.type, "params": step.params})
            if rec.get("status") == "ok":
                self.ctx.log("    诊断：" + str(rec.get("user_message")), "warn")
                self.ctx.log("    建议：" + " / ".join(rec.get("actions") or []) +
                             ("（需人工确认后执行）" if rec.get("need_human") else ""), "info")
                res.extra["recovery"] = rec
        except Exception as e:
            self.ctx.log(f"    诊断不可用：{e}", "warn")

    def _find_if_end(self, steps: List[Step], start: int) -> int:
        depth = 0
        for i in range(start, len(steps)):
            if self._yd(steps[i]) in self.IF_OPEN:
                depth += 1
            elif self._yd(steps[i]) == self.IF_CLOSE:
                depth -= 1
                if depth == 0:
                    return i
        return -1

    def _find_loop_end(self, steps: List[Step], start: int) -> int:
        depth = 0
        for i in range(start, len(steps)):
            if self._yd(steps[i]) in self.LOOP_OPEN:
                depth += 1
            elif self._yd(steps[i]) == self.LOOP_CLOSE:
                depth -= 1
                if depth == 0:
                    return i
        return -1

    def _next_if_branch(self, steps: List[Step], start: int, end: int) -> int:
        """返回 start 之后、同一层级的下一个 elseif/else/endif。"""
        depth = 0
        for i in range(start + 1, end + 1):
            bid = self._yd(steps[i])
            if bid in self.IF_OPEN:
                depth += 1
            elif bid == self.IF_CLOSE:
                if depth == 0:
                    return i
                depth -= 1
            elif depth == 0 and bid in self.IF_BRANCH:
                return i
        return end

    def _eval(self, idx: int, step: Step, results: List[Dict[str, Any]]) -> Result:
        return self._exec_step(idx, step, results, self._wf or self.ctx)

    def _step_retries(self, step: Step) -> int:
        p = step.params or {}
        if p.get("retries") not in (None, ""):
            try:
                return max(0, int(float(p.get("retries"))))
            except Exception as e:
                swallow.note("workflow:218", e, level=swallow.MANUAL)
        rt = (self.ctx.cfg or {}).get("runtime") or {}
        try:
            return max(0, int(float(rt.get("step_retries", 1))))
        except Exception:
            return 1

    def _retry_delay(self, step: Step, attempt: int) -> float:
        p = step.params or {}
        base = p.get("retry_delay")
        base_v: Optional[float] = None
        if base not in (None, ""):
            try:
                base_v = max(0.0, float(base))
            except Exception:
                base_v = None
        return self._backoff.delay(attempt, base=base_v)

    def _exec_step(self, idx: int, step: Step, results: List[Dict[str, Any]],
                   wf: Any = None) -> Result:
        """统一执行入口：确认闸、幂等、重试、历史、调试回调。"""
        self.ctx.log(f"[{idx+1}] {step.display()}", "ai")
        try:
            self.ctx.current_step = {"index": idx + 1, "step_id": str(step.id),
                                     "step_name": step.display(), "type": step.type,
                                     "risk": step_guard.risk_level(step),
                                     "params": step_guard.redact(step.params or {})}
        except Exception as e:
            swallow.note("workflow:246", e, level=swallow.MANUAL)
        t_start = time.time()
        key = ""
        if self.store is not None and self.idem:
            key = step_guard.idem_key(step, wf, self.run_key,
                                      str((step.params or {}).get("idem_scope") or ""))
        window = step_guard.idem_window(step) if key else 0
        if key and window > 0 and self.store is not None:
            hit = self.store.idem_lookup(key, window)
            if hit:
                r = Result(True, f"幂等跳过：{hit.get('age_seconds', 0)}s 内已成功执行过 "
                                 f"{hit.get('step_name') or step.display()}",
                           data={"skipped": True, "idem": True, "previous_run": hit.get("run_id")})
                results.append({"index": idx + 1, "name": step.display(), "ok": True,
                                "message": r.message, "data": r.data, "skipped": True})
                self.ctx.log(f"    ↷ {r.message}", "warn")
                self._record_event(step, idx, "skipped", 1, t_start, r.message, key, True)
                self.on_step(idx, step, r)
                if self.debug is not None:
                    self.debug.after_step(idx, step, r)
                return r

        if step_guard.needs_confirm(step, self.ctx.cfg):
            prompt = (f"步骤「{step.display()}」被识别为高风险（支付/提交/发送/删除类）。\n"
                      f"参数：{step_guard.canonical_params(step.params)[:500]}\n\n确认执行？")
            if not self.ctx.confirm("高风险动作确认", prompt):
                r = Result(False, "高风险动作未确认，已跳过")
                results.append({"index": idx + 1, "name": step.display(), "ok": False,
                                "message": r.message, "data": r.data})
                self.ctx.log("    ✋ " + r.message, "warn")
                self._record_event(step, idx, "blocked", 1, t_start, r.message, key, False)
                self.on_step(idx, step, r)
                if self.debug is not None:
                    self.debug.after_step(idx, step, r)
                return r
            if step_guard.is_hard(step):
                if not self.ctx.confirm(
                        "二次确认 · 资金/删除类",
                        f"该步骤属于硬黑名单（支付/下单/退款/删除/卸载/格式化/提交订单）。\n"
                        f"再次确认执行「{step.display()}」？"):
                    r = Result(False, "硬黑名单动作二次确认未通过，已拦截")
                    results.append({"index": idx + 1, "name": step.display(), "ok": False,
                                    "message": r.message, "data": r.data})
                    self.ctx.log("    ⛔ " + r.message, "error")
                    self._record_event(step, idx, "blocked", 2, t_start, r.message, key, False)
                    self.on_step(idx, step, r)
                    if self.debug is not None:
                        self.debug.after_step(idx, step, r)
                    return r

        site = backoff.site_key(step.type, step.params)
        left = self._cooldown.remaining(site)
        if left > 0:
            r = Result(False, f"站点「{site}」冷却中，剩余 {left:.1f}s，已跳过本步")
            results.append({"index": idx + 1, "name": step.display(), "ok": False,
                            "message": r.message, "data": r.data})
            self.ctx.log("    ☕ " + r.message, "warn")
            self._record_event(step, idx, "cooldown", 1, t_start, r.message, key, False)
            self.on_step(idx, step, r)
            if self.debug is not None:
                self.debug.after_step(idx, step, r)
            return r

        retries = self._step_retries(step)
        r: Optional[Result] = None
        for attempt in range(1, retries + 2):
            self.ctx.check()
            try:
                r = run_op(step.type, self.ctx, dict(step.params))
            except Exception as e:
                r = Result(False, f"异常：{e}")
            if r.ok:
                break
            fatal = retry_policy.is_fatal_reason(r.message)
            if fatal:
                self.ctx.log(f"    第 {attempt} 次失败：{r.message}；属于不可重试原因，不再退避", "warn")
                self._record_event(step, idx, "retry", attempt, t_start, r.message, key, False)
                break
            if attempt <= retries:
                delay = self._retry_delay(step, attempt)
                self.ctx.log(f"    第 {attempt} 次失败：{r.message}；{delay:.1f}s 后重试"
                             f"（{attempt}/{retries}）", "warn")
                self._record_event(step, idx, "retry", attempt, t_start, r.message, key, False)
                if delay > 0:
                    self.ctx.abort.wait(delay)
            else:
                break
        if r is None:
            r = Result(False, "未执行")

        fail_shot: Dict[str, Any] = {}
        if not r.ok:
            try:
                from .failure_capture import capture_failure
                fail_shot = capture_failure(self.run_id, idx + 1, step, r.message, r.data)
                if fail_shot.get("path"):
                    r.data = {**(r.data or {}), "failure_screenshot": fail_shot["path"]}
                    self.ctx.log(f"    失败现场截图：{fail_shot['path']}", "warn")
            except Exception as e:
                self.ctx.log(f"失败截图未保存：{e}", "warn")

        if site:
            if r.ok:
                self._cooldown.record_success(site)
            else:
                self._cooldown.record_failure(site)

        results.append({"index": idx + 1, "name": step.display(), "ok": r.ok,
                        "message": r.message, "data": r.data})
        self.ctx.log(f"    {'✓' if r.ok else '✗'} {r.message}", "ok" if r.ok else "error")
        self._done_steps = len(results)
        if key and self.store is not None and r.ok:
            self.store.idem_commit(key, self.run_id, step, "success",
                                   {"message": r.message, "index": idx + 1})
        self._record_event(step, idx, "success" if r.ok else "failed", attempt, t_start,
                           r.message, key, False,
                           extra=({"failure": fail_shot} if fail_shot else None))
        self.on_step(idx, step, r)
        if self.debug is not None:
            self.debug.after_step(idx, step, r)
        return r

    def _record_event(self, step: Step, idx: int, status: str, attempt: int,
                      started: float, message: str, key: str = "", skipped: bool = False,
                      extra: Optional[Dict[str, Any]] = None) -> None:
        if self.store is None or not self.run_id:
            return
        try:
            self.store.event(self.run_id, idx, step, status, attempt, started, time.time(),
                             message, key, skipped, extra=extra)
        except Exception as e:
            self.ctx.log(f"运行历史写入失败：{e}", "warn")

    def _loop_frame(self, idx: int, step: Step, end: int, r: Result) -> Optional[Dict[str, Any]]:
        from .ops import substitute_vars
        bid = self._yd(step)
        p = substitute_vars(dict(step.params or {}), self.ctx.vars)
        frame: Dict[str, Any] = {"start": idx, "end": end, "pos": 0, "kind": bid}
        if bid == "workflow.for":
            try:
                start = int(float(p.get("start", 1) or 1))
                stop = int(float(p.get("stop", 1) or 1))
                stepv = int(float(p.get("step", 1) or 1)) or 1
            except Exception:
                return None
            frame["values"] = list(range(start, stop + 1, stepv))
        elif bid == "workflow.forin":
            vals = r.data.get("items") if isinstance(r.data, dict) else None
            frame["values"] = list(vals or [])
            try:
                a = int(float(p.get("loop_start_index", 0) or 0))
                b = int(float(p.get("loop_end_index", 0) or 0))
                if b > 0:
                    frame["values"] = frame["values"][a:b]
            except Exception as e:
                swallow.note("workflow:396", e, level=swallow.MANUAL)
        elif bid == "workflow.loop_dict":
            frame["values"] = list((r.data or {}).get("items") or [])
        elif bid == "workflow.while":
            if not bool((r.data or {}).get("matched")):
                return None
            frame["values"] = [True]
            frame["step"] = step
            frame["iter"] = 0
        else:
            frame["values"] = [True]
            frame["iter"] = 0
        return frame

    def _set_loop_vars(self, frame: Dict[str, Any]) -> bool:
        kind = frame.get("kind")
        if kind in ("workflow.while", "workflow.infinite_loop"):
            self.ctx.vars["loop_index"] = frame.get("iter", 0)
            return True
        vals = frame.get("values") or []
        pos = frame.get("pos", 0)
        if pos >= len(vals):
            return False
        item = vals[pos]
        if kind == "workflow.for":
            self.ctx.vars["loop_index"] = item
        elif kind == "workflow.forin":
            self.ctx.vars["loop_item"] = item
            self.ctx.vars["loop_item_index"] = pos
        elif kind == "workflow.loop_dict":
            try:
                k, v = item
            except Exception:
                k, v = pos, item
            self.ctx.vars["loop_key"] = k
            self.ctx.vars["loop_value"] = v
        else:
            self.ctx.vars["loop_index"] = pos
        return True

    def _advance_loop(self, frame: Dict[str, Any]) -> bool:
        kind = frame.get("kind")
        if kind == "workflow.infinite_loop":
            frame["iter"] = frame.get("iter", 0) + 1
            return self._set_loop_vars(frame)
        if kind == "workflow.while":
            step = frame.get("step")
            if step is not None:
                r = run_op(step.type, self.ctx, substitute_vars(dict(step.params), self.ctx.vars))
                if not bool((r.data or {}).get("matched")):
                    return False
            frame["iter"] = frame.get("iter", 0) + 1
            return self._set_loop_vars(frame)
        frame["pos"] = frame.get("pos", 0) + 1
        return self._set_loop_vars(frame)

    def _snapshot(self, idx: int, results: List[Dict[str, Any]], stack: List[Dict[str, Any]],
                  if_stack: List[Dict[str, Any]], loop_stack: List[Dict[str, Any]],
                  skip_next: bool) -> Dict[str, Any]:
        def _frame(f: Dict[str, Any]) -> Dict[str, Any]:
            d = {k: v for k, v in f.items() if k != "step"}
            if "step" in f and isinstance(f["step"], Step):
                d["step"] = f["step"].to_dict()
            return d
        return {
            "idx": int(idx),
            "results": step_guard.redact(results),
            "stack": list(stack),
            "if_stack": list(if_stack),
            "loop_stack": [_frame(f) for f in loop_stack],
            "skip_next": bool(skip_next),
            "vars": step_guard.redact(self.ctx.vars),
        }

    def _restore(self, state: Dict[str, Any]) -> Dict[str, Any]:
        self.ctx.vars.update(state.get("vars") or {})
        idx = int(state.get("idx") or 0)
        results = [r for r in (state.get("results") or [])
                   if int(r.get("index") or 0) <= idx]
        stack = list(state.get("stack") or [])
        if_stack = list(state.get("if_stack") or [])
        loop_stack = []
        for f in state.get("loop_stack") or []:
            f = dict(f)
            if isinstance(f.get("step"), dict):
                f["step"] = Step.from_dict(f["step"])
            loop_stack.append(f)
        return {"idx": int(state.get("idx") or 0), "results": results, "stack": stack,
                "if_stack": if_stack, "loop_stack": loop_stack,
                "skip_next": bool(state.get("skip_next"))}

    def _save_checkpoint(self, idx: int, results: List[Dict[str, Any]],
                         stack: List[Dict[str, Any]], if_stack: List[Dict[str, Any]],
                         loop_stack: List[Dict[str, Any]], skip_next: bool) -> None:
        if self.store is None or not self.run_id:
            return
        try:
            state = self._snapshot(idx, results, stack, if_stack, loop_stack, skip_next)
            self.store.checkpoint(self.run_id, idx, len(results), state,
                                  self.ctx.vars, results)
        except Exception as e:
            self.ctx.log(f"检查点写入失败：{e}", "warn")

    def _finalize(self, status: str, ok: bool, results: List[Dict[str, Any]],
                  error: Optional[Dict[str, Any]] = None) -> None:
        if self.store is None or not self.run_id:
            return
        try:
            self.store.finish(self.run_id, status, ok,
                              (error or {}).get("index"), (error or {}).get("step", ""),
                              (error or {}).get("message", ""),
                              round(time.time() - self._t0, 1))
        except Exception as e:
            self.ctx.log(f"运行历史收尾失败：{e}", "warn")

    def run(self, wf: Workflow, resume_state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self._wf = wf
        self._t0 = time.time()
        self._stop_reason = ""
        self._last_error = None
        if self.store is None:
            try:
                from .run_state import get_store
                self.store = get_store()
            except Exception as e:
                self.ctx.log(f"运行历史不可用：{e}", "warn")
                self.store = None
        self.run_key = str(self.run_key or getattr(wf, "path", "") or getattr(wf, "name", "") or "")
        if self.debug is not None:
            try:
                if getattr(self.debug, "wf", None) is not wf:
                    self.debug.bind(wf, self.ctx, enabled=bool(getattr(self.debug, "enabled", True)))
            except Exception as e:
                swallow.note("workflow:529", e, level=swallow.MANUAL)
        try:
            return self._run_impl(wf, resume_state)
        except Exception as e:
            self.ctx.log("运行异常中止：" + str(e), "error")
            self._finalize("failed", False, [],
                           {"index": self._last_error.get("index") if self._last_error else None,
                            "step": (self._last_error or {}).get("step", ""),
                            "message": str(e)})
            return {"ok": False, "results": [], "seconds": round(time.time() - self._t0, 1),
                    "error": str(e), "run_id": self.run_id}

    def _run_impl(self, wf: Workflow, resume_state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        results: List[Dict[str, Any]] = []
        stack: List[Dict[str, int]] = []       # 旧式 loop_start/loop_end
        if_stack: List[Dict[str, Any]] = []
        loop_stack: List[Dict[str, Any]] = []
        skip_next = False
        idx = 0
        total = len(wf.steps)
        run = None
        if self.store is not None:
            try:
                run = self.store.start(wf, self.trigger, self.run_key,
                                       resume_of=str((resume_state or {}).get("run_id") or ""),
                                       idem=self.idem)
                self.run_id = str(run.get("id") or "")
            except Exception as e:
                self.ctx.log(f"运行历史创建失败：{e}", "warn")
        if resume_state:
            st = self._restore(resume_state)
            idx, results = st["idx"], st["results"]
            stack, if_stack, loop_stack = st["stack"], st["if_stack"], st["loop_stack"]
            skip_next = st["skip_next"]
            self.ctx.log(f"↺ 从第 {idx + 1} 步继续（尝试 {int(resume_state.get('attempt') or 1)}）", "warn")
        self.ctx.log(f"▶ 开始执行「{wf.name}」，共 {total} 步", "ok")
        if run:
            self.ctx.log(f"运行 ID：{self.run_id}｜历史：runtime/run_history.db", "info")

        while idx < total:
            if self.ctx.abort.is_set():
                self.ctx.log("已中止", "warn")
                self._stop_reason = "cancelled"
                break
            step = wf.steps[idx]

            if not step.enabled:
                idx += 1
                self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)
                continue

            if skip_next:
                skip_next = False
                self.ctx.log(f"[{idx+1}] {step.display()} 因 IF 判定跳过", "warn")
                idx += 1
                self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)
                continue

            if self.debug is not None and not self.debug.before_step(idx, step):
                self.ctx.log("调试已停止", "warn")
                self._stop_reason = "stopped"
                break
            self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)

            bid = self._yd(step)

            # ---- 影刀 IF 块 ----
            if bid in self.IF_OPEN:
                end = self._find_if_end(wf.steps, idx)
                r = self._eval(idx, step, results)
                if not r.ok and bool(step.params.get("stop_on_fail", True)):
                    self._stop_reason = "failed"
                    self._last_error = {"index": idx + 1, "step": step.display(), "message": r.message}
                    self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)
                    break
                matched = bool((r.data or {}).get("matched"))
                if end < 0:
                    if not matched:
                        idx += 1
                    else:
                        idx += 1
                    continue
                if_stack.append({"end": end, "taken": matched})
                if matched:
                    idx += 1
                else:
                    nxt = self._next_if_branch(wf.steps, idx, end)
                    if self._yd(wf.steps[nxt]) in ("workflow.elseif", "workflow.multiple_conditions_elseif"):
                        idx = nxt
                    elif self._yd(wf.steps[nxt]) == "workflow.else":
                        if_stack[-1]["taken"] = True
                        idx = nxt + 1
                    else:
                        if_stack.pop()
                        idx = end + 1
                continue

            if bid in ("workflow.elseif", "workflow.multiple_conditions_elseif"):
                if not if_stack:
                    idx += 1
                    continue
                frame = if_stack[-1]
                if frame["taken"]:
                    if_stack.pop()
                    idx = frame["end"] + 1
                    continue
                r = self._eval(idx, step, results)
                if bool((r.data or {}).get("matched")):
                    frame["taken"] = True
                    idx += 1
                else:
                    nxt = self._next_if_branch(wf.steps, idx, frame["end"])
                    if self._yd(wf.steps[nxt]) == "workflow.else":
                        frame["taken"] = True
                        idx = nxt + 1
                    else:
                        if_stack.pop()
                        idx = frame["end"] + 1
                continue

            if bid == "workflow.else":
                if not if_stack:
                    idx += 1
                    continue
                frame = if_stack[-1]
                if frame["taken"]:
                    if_stack.pop()
                    idx = frame["end"] + 1
                else:
                    frame["taken"] = True
                    self.ctx.log(f"[{idx+1}] ELSE 分支", "info")
                    idx += 1
                continue

            if bid == self.IF_CLOSE:
                if if_stack:
                    if_stack.pop()
                self.ctx.log(f"[{idx+1}] End IF", "info")
                idx += 1
                continue

            # ---- 影刀循环块 ----
            if bid in self.LOOP_OPEN:
                end = self._find_loop_end(wf.steps, idx)
                r = self._eval(idx, step, results)
                if not r.ok and bool(step.params.get("stop_on_fail", True)):
                    self._stop_reason = "failed"
                    self._last_error = {"index": idx + 1, "step": step.display(), "message": r.message}
                    self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)
                    break
                if end < 0:
                    self.ctx.log("循环没有匹配的 EndLoop，已忽略", "warn")
                    idx += 1
                    continue
                frame = self._loop_frame(idx, step, end, r)
                if not frame or not self._set_loop_vars(frame):
                    self.ctx.log(f"循环 0 次，跳过块", "info")
                    idx = end + 1
                    continue
                loop_stack.append(frame)
                idx += 1
                continue

            if bid == self.LOOP_CLOSE:
                if not loop_stack:
                    idx += 1
                    continue
                frame = loop_stack[-1]
                if self._advance_loop(frame):
                    idx = frame["start"] + 1
                else:
                    loop_stack.pop()
                    idx += 1
                continue

            if bid == "workflow.break":
                self._eval(idx, step, results)
                if loop_stack:
                    frame = loop_stack.pop()
                    idx = frame["end"] + 1
                else:
                    idx += 1
                self.ctx.vars.pop("__yd_break", None)
                continue

            if bid == "workflow.continue":
                self._eval(idx, step, results)
                if loop_stack:
                    idx = loop_stack[-1]["end"]
                else:
                    idx += 1
                self.ctx.vars.pop("__yd_continue", None)
                continue

            # ---- 旧式循环块 ----
            if step.type == "loop_start":
                end = self._find_end(wf.steps, idx)
                try:
                    times = int(float(step.params.get("times", 1) or 1))
                except Exception:
                    times = 1
                if end < 0:
                    self.ctx.log("循环开始没有匹配的循环结束，已忽略", "warn")
                    idx += 1
                    continue
                if times > 1:
                    stack.append({"start": idx, "end": end, "left": times - 1})
                self.ctx.log(f"循环 ×{times}", "info")
                results.append({"index": idx + 1, "name": step.display(), "ok": True,
                                "message": f"循环 {times} 次"})
                idx += 1
                continue

            if step.type == "loop_end":
                if stack:
                    top = stack[-1]
                    if top["left"] > 0:
                        top["left"] -= 1
                        idx = top["start"] + 1
                        continue
                    stack.pop()
                idx += 1
                continue

            # ---- 普通步骤 ----
            r = self._exec_step(idx, step, results, wf)

            # ---- IF 分支 ----
            if step.type in self.BRANCH_TYPES and isinstance(r.data, dict) and "matched" in r.data:
                verdict = r.data.get("verdict")
                if verdict == "unknown":
                    policy = str(step.params.get("on_unknown", "stop"))
                    self.ctx.log(f"    IF 无法判定（{r.data.get('reason','')}），按配置：{policy}", "warn")
                    if policy != "continue":
                        self.ctx.log("    已暂停，等待人工接管", "warn")
                        self._stop_reason = "stopped"
                        break
                elif not r.data.get("matched"):
                    on_false = str(step.params.get("on_false", "continue"))
                    if on_false == "stop":
                        self.ctx.log("    IF 不满足，按配置终止流程", "warn")
                        self._stop_reason = "stopped"
                        break
                    if on_false == "skip_next":
                        skip_next = True
            elif step.type == "stop":
                self._stop_reason = "stopped"
                break
            elif not r.ok and bool(step.params.get("stop_on_fail", True)):
                self._diagnose(idx, step, r, results)
                self.ctx.log("    步骤失败，流程停止（可关掉 stop_on_fail 继续）", "error")
                self._stop_reason = "failed"
                self._last_error = {"index": idx + 1, "step": step.display(), "message": r.message}
                self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)
                break

            idx += 1
            self._save_checkpoint(idx, results, stack, if_stack, loop_stack, skip_next)

        cost = round(time.time() - self._t0, 1)
        ok_count = sum(1 for r in results if r["ok"])
        self.ctx.log(f"■ 流程结束：{ok_count}/{len(results)} 步成功，用时 {cost}s", "ok")
        all_ok = bool(results) and ok_count == len(results)
        if self.ctx.abort.is_set() or self._stop_reason == "cancelled":
            status, all_ok = "cancelled", False
        elif self._stop_reason in ("failed", "stopped"):
            status = "failed" if self._stop_reason == "failed" else "stopped"
            all_ok = False
        else:
            status = "done" if all_ok else "failed"
        self._finalize(status, bool(all_ok), results, self._last_error)
        return {"ok": bool(all_ok), "results": results, "seconds": cost,
                "status": status, "run_id": self.run_id}
