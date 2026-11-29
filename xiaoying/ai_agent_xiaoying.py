# -*- coding: utf-8 -*-
"""小莹 - 自定义 AI 操作屏幕：看屏幕 → 决策一步 → 执行 → 再看屏幕。

与旧 `agent.run` 的区别：
1. 每一步的 thought 会实时回传（写到运行日志），不是跑完才给结论；
2. 点击走 `HybridDesktopEngine`（UIA 原生控件优先，OCR 坐标兜底）；
3. 支持 `done.result` 作为 extracted_data 交给流程变量；
4. 遇到支付 / 提交 / 删除等敏感目标，或需要用户确认时，返回 ask 而不是硬点。
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Dict, List, Optional

from .ops import Aborted, Ctx
from .rpa_engine import HybridDesktopEngine
from .vision import LLMError
from .action_protocol import (ActionError, execute as execute_action,
                              is_sensitive as action_is_sensitive,
                              parse as parse_action,
                              validate as validate_action)

SYSTEM = """你是「小莹」，一个桌面 RPA 视觉操作智能体，正在替用户操作真实的 Windows 屏幕。
每次你会收到：当前屏幕截图、屏幕 OCR 文字及真实坐标表、任务指令、已执行动作。

每次只输出一个 JSON，不要 Markdown，不要解释：
{
  "thought": "一句话说明你看到什么、为什么做这一步",
  "action": "click | double_click | right_click | type | key | hotkey | scroll | drag | wait | write_file | done | ask",
  "target_text": "要点击的文字（优先填，能走系统控件就不靠坐标）",
  "x": 0, "y": 0,
  "text": "", "press_enter": false,
  "keys": ["ctrl", "w"], "key": "enter", "amount": -600, "seconds": 1,
  "path": "桌面相对文件名，如 动画.html", "content": "要写入文件的完整内容",
  "result": "", "question": ""
}

规则：
1. 优先填 target_text 做控件/OCR 文字点击；没有文字（如图标 ×）才用 x/y。
   x/y 是 0-1000 归一化坐标，相对整块屏幕。
2. type 只用于短文本（标题、关键词、账号等几十字以内）。
3. 生成 HTML / SVG / 代码 / 文档 / 表格等整段内容时，禁止用 type 往命令行或输入框里敲大段代码；
   必须用 action=write_file：path 填文件名（相对桌面），content 填完整文件内容，由系统直接写盘。
4. 数据提取类任务：读取截图与 OCR 文本，整理成清晰文本，放在 done 的 result。
5. 涉及支付、转账、提交订单、删除、发送等不可逆动作，必须用 ask 让用户确认。
6. 完成就立刻 done，不要多加动作；只输出 JSON。
7. 复杂任务首轮可在 JSON 里加 "subgoals": ["子目标1", "子目标2"] 把任务拆成有序小目标；
   当前子目标做完后，可在 JSON 里加 "subgoal_done": true 推进到下一个。"""

EXEC_SYSTEM = SYSTEM

DENY = ("绕过验证码", "破解验证码", "破解密码", "盗取密码", "窃取", "盗号", "免密支付")


def _friendly(e: Exception) -> str:
    """把底层模型/接口异常翻译成用户能看懂的人话；翻译不了就退回原文。"""
    try:
        import doctor  # type: ignore
        return doctor.friendly_error(e)
    except Exception:
        return str(e)


def clamp_steps(v: Any, default: int = 10) -> int:
    try:
        n = int(float(v))
    except Exception:
        n = default
    return max(1, min(50, n))


def _trail_brief(logs: List[Dict[str, Any]], recent: int = 6) -> str:
    """把已执行步骤整理成喂模型的轨迹段。

    最近 `recent` 步保留明细；更早的步骤不直接丢弃，压成一行「更早 N 步已完成：动作序列」
    概览，保留进度感又不撑爆提示词。纯本地字符串处理，空历史返回占位文案。
    """
    if not logs:
        return "（还没有动作）"
    recent_rows = logs[-recent:]
    lines = [f"第{x.get('step')}步 {x.get('action')}：{x.get('result')}" for x in recent_rows]
    older = logs[:-recent]
    if older:
        seq = "→".join(str(x.get("action") or "?") for x in older[-8:])
        lines.insert(0, f"（更早 {len(older)} 步已完成：{seq}）")
    return "\n".join(lines)


def _success_conclusion(result: Any, logs: List[Dict[str, Any]]) -> str:
    """拼成功经验结论摘要；结果为空或无成功动作时返回空串（不回写）。纯函数。"""
    result = str(result or "").strip()
    ok_steps = [x for x in logs if x.get("ok")]
    if not result or not ok_steps:
        return ""
    path = "→".join(str(x.get("action") or "?") for x in ok_steps[:6])
    return f"成功：{result[:100]}；路径：{path}"


class XiaoYingScreenAgent:
    def __init__(self, ctx: Ctx, engine: Optional[HybridDesktopEngine] = None,
                 on_thought: Optional[Callable[[str, str], None]] = None):
        self.ctx = ctx
        self.engine = engine or HybridDesktopEngine(log=ctx.log)
        self.on_thought = on_thought or (lambda m, l="info": ctx.log(m, l))

    # ------------------------------------------------------------ 主循环
    def run_custom_ai_task(self, user_prompt: str, max_steps: int = 10) -> Dict[str, Any]:
        prompt = str(user_prompt or "").strip()
        if not prompt:
            return {"success": False, "status": "error", "message": "指令为空",
                    "extracted_data": "", "logs": []}
        if any(w in prompt for w in DENY):
            self.on_thought("该指令涉及绕过安全机制，已拒绝执行。", "error")
            return {"success": False, "status": "refuse",
                    "message": "涉及绕过验证码/密码等安全机制，我不能执行。",
                    "extracted_data": "", "logs": []}
        if not self.ctx.llm.ready:
            return {"success": False, "status": "error",
                    "message": "未配置大模型：自定义 AI 操作需要视觉模型（config.json -> llm.api_key）",
                    "extracted_data": "", "logs": []}

        steps = clamp_steps(max_steps)
        logs: List[Dict[str, Any]] = []
        from .task_state import TaskStateMachine
        from . import agent_review
        sm = TaskStateMachine()
        t0 = time.time()

        def _record(status: str, result: str, message: str, nsteps: int) -> None:
            try:
                rv = agent_review.review(status, result, message)
                agent_review.record_run(
                    self.ctx.cfg, prompt, status, result=result, message=message,
                    steps=nsteps, elapsed_ms=int((time.time() - t0) * 1000), caller="cua")
                # 顺带存一条待标注回放候选，供后续补期望动作进入回归基准。
                from . import agent_eval
                last = next((x for x in reversed(logs) if x.get("action")), None)
                agent_eval.save_candidate(
                    self.ctx.cfg, prompt, observation="",
                    action=str(last.get("action") or "") if last else "",
                    target_text=str(last.get("thought") or "")[:80] if last else "",
                    result=str(result or ""), verdict=rv["verdict"])
            except Exception:
                pass

        self.on_thought(f"开始执行：{prompt}（最多 {steps} 步）", "ai")
        try:
            from . import memory_store
            mem_seg = memory_store.get_memory().segment(query=prompt, limit=4)
        except Exception:
            mem_seg = ""
        try:
            from . import knowledge_repo
            kn_seg = knowledge_repo.retrieve(self.ctx.cfg, query=prompt)
        except Exception:
            kn_seg = ""

        for i in range(1, steps + 1):
            try:
                self.ctx.check()
            except Aborted:
                _record("stopped", "", "已被用户停止", i - 1)
                return {"success": False, "status": "stopped", "message": "已被用户停止",
                        "extracted_data": "", "logs": logs, "steps": i - 1}

            shot = self.ctx.shot()
            ocr_items = self.engine.get_all_screen_texts(shot.image)
            trail = _trail_brief(logs, recent=6)
            ocr_brief = [{"text": t["text"], "x": t["x"], "y": t["y"]}
                         for t in ocr_items[:45]]
            try:
                from .observation import observation_brief
                iw, ih = shot.image.size
                obs = observation_brief(ocr_items, img_w=iw, img_h=ih)
            except Exception:
                obs = ""

            # ---- 状态机：卡住检测 → 重规划兜底，重规划耗尽才中止 ----
            stall = sm.stall_reason()
            replan_seg = ""
            if stall:
                if not sm.can_replan():
                    msg = f"多次重规划仍卡住：{stall}"
                    self.on_thought(msg, "error")
                    self._remember_fail(prompt, msg, logs)
                    _record("stall", "", msg, i - 1)
                    return {"success": False, "status": "stall", "message": msg,
                            "extracted_data": "", "logs": logs, "steps": i - 1}
                sm.mark_replanned()
                replan_seg = sm.replan_brief(stall)
                self.on_thought(f"⚠ 检测到卡住（{stall}），进入重规划", "warn")

            goal_seg = sm.progress_brief()
            user_text = (
                (mem_seg + "\n\n" if mem_seg else "") +
                (kn_seg + "\n\n" if kn_seg else "") +
                f"【任务指令】：{prompt}\n"
                f"【当前步数】：第 {i}/{steps} 步\n"
                + goal_seg +
                f"【已执行】：\n{trail}\n"
                + (obs + "\n" if obs else "") +
                (replan_seg + "\n" if replan_seg else "") +
                f"【OCR文字坐标表】（x/y 为屏幕绝对像素，可参考）："
                f"{json.dumps(ocr_brief, ensure_ascii=False)}"
            )
            try:
                from .model_router import route_task
                route = route_task(prompt, base_task="vision",
                                   replanned=sm.replans > 0,
                                   fail_streak=sm.fail_streak)
                raw = self.ctx.llm.vision(shot.image, user_text, system=SYSTEM,
                                          max_tokens=1500, task=route)
                act = parse_action(raw)
                errs = validate_action(act)
                if errs:
                    raise ValueError("；".join(errs))
                raw_obj = act.get("raw") or {}
                sm.note_subgoals(raw_obj.get("subgoals"))
                if i == 1 and not sm.subgoals:
                    from .task_state import split_subgoals
                    sm.note_subgoals(split_subgoals(prompt))
            except (LLMError, ValueError, ActionError) as e:
                msg = f"模型决策失败：{_friendly(e)[:200]}"
                self.on_thought(msg, "error")
                self._remember_fail(prompt, msg, logs)
                _record("error", "", msg, i - 1)
                return {"success": False, "status": "error", "message": msg,
                        "extracted_data": "", "logs": logs}
            except Exception as e:
                msg = f"动作解析失败：{str(e)[:200]}"
                self._remember_fail(prompt, msg, logs)
                _record("error", "", msg, i - 1)
                return {"success": False, "status": "error", "message": msg,
                        "extracted_data": "", "logs": logs}

            action = str(act.get("action") or "").strip().lower()
            thought = str(act.get("thought") or "").strip()
            target = str((act.get("params") or {}).get("target_text") or "").strip()
            if thought:
                self.on_thought(f"💭 {thought}", "ai")

            if action == "done":
                result = act.get("answer", "任务执行完成")
                if not isinstance(result, str):
                    result = json.dumps(result, ensure_ascii=False)
                self.on_thought(f"完成：{result}", "ok")
                logs.append({"step": i, "action": "done", "thought": thought, "result": result})
                self._remember_success(prompt, result, logs)
                _record("ok", result, result, i)
                return {"success": True, "status": "ok", "message": result,
                        "extracted_data": result, "logs": logs}

            if action == "ask":
                q = str((act.get("params") or {}).get("question") or "需要你确认后继续")
                self.on_thought(f"需要确认：{q}", "warn")
                _record("ask", "", q, i - 1)
                return {"success": False, "status": "ask", "message": q,
                        "need_confirm": True, "extracted_data": "", "logs": logs}

            if action_is_sensitive(act):
                sens_msg = f"目标「{target or action}」涉及支付/提交/删除，需要你手动确认"
                self.on_thought(f"「{target or action}」属于敏感动作，已暂停等你确认", "warn")
                _record("ask", "", sens_msg, i - 1)
                return {"success": False, "status": "ask",
                        "message": sens_msg,
                        "need_confirm": True, "extracted_data": "", "logs": logs}

            try:
                detail = execute_action(act, self.engine, shot)
            except Exception as e:
                detail = {"status": "failed", "reason": str(e)}
            ok = detail.get("status") == "success"
            self.on_thought(("  ✓ " if ok else "  ✗ ") + self._detail_text(detail), "info" if ok else "error")
            logs.append({"step": i, "action": action, "thought": thought,
                         "result": self._detail_text(detail), "ok": ok})
            sm.note_action(action, target, ok)
            if ok:
                # 模型显式标记优先；未标记时用保守规则兜底，核心词命中才推进子目标。
                if raw_obj.get("subgoal_done"):
                    sm.note_subgoal_done()
                elif sm.rule_goal_done(self._detail_text(detail), thought, obs):
                    prev_goal = sm.current_subgoal()
                    sm.note_subgoal_done()
                    self.on_thought(f"✔ 规则判断子目标「{prev_goal}」已完成，推进到下一个", "ai")
            time.sleep(0.6)

        msg = f"超过 {steps} 步仍未完成，建议把指令拆小一点"
        self.on_thought("达到最大步数，任务中止", "warn")
        self._remember_fail(prompt, msg, logs)
        _record("max_steps", "", msg, steps)
        return {"success": False, "status": "max_steps",
                "message": msg, "extracted_data": "", "logs": logs}

    def _remember_fail(self, prompt: str, reason: str, logs: List[Dict[str, Any]]) -> None:
        """任务失败时把教训写回长期记忆（auto 来源，供下次同类场景避开）。"""
        try:
            from . import memory_store
            last = next((x for x in reversed(logs) if not x.get("ok")), None)
            concl = str(reason or "")[:200]
            if last and last.get("action"):
                concl += f"；失败动作：{last['action']}"
            memory_store.get_memory().add_lesson(
                scene=str(prompt or "")[:80], conclusion=concl,
                ok=False, source="auto", query=str(prompt or ""))
        except Exception:
            pass

    def _remember_success(self, prompt: str, result: str,
                          logs: List[Dict[str, Any]]) -> None:
        """任务成功后把有效做法回写经验库（auto 来源，ok=True）。

        保守回写：必须有非空结果与至少一步成功动作；结论记录结果摘要 + 成功动作路径，
        同场景同结论由记忆层去重累计，不堆重复条目。
        """
        try:
            from . import memory_store
            concl = _success_conclusion(result, logs)
            if not concl:
                return
            memory_store.get_memory().add_lesson(
                scene=str(prompt or "")[:80], conclusion=concl,
                ok=True, source="auto", query=str(prompt or ""))
        except Exception:
            pass

    @staticmethod
    def _detail_text(detail: Dict[str, Any]) -> str:
        if detail.get("status") == "success":
            if detail.get("method") == "wait":
                return "等待界面响应"
            pos = detail.get("pos")
            tgt = detail.get("target")
            if tgt:
                return f"已操作「{tgt}」 via {detail.get('method', '')}"
            return f"完成 via {detail.get('method', '')}" + (f" {pos}" if pos else "")
        return str(detail.get("reason") or "执行失败")
