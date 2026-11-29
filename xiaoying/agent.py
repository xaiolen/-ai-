# -*- coding: utf-8 -*-
"""小莹：CUA（Computer Use Agent）智能体。

模式一「执行」：给一句自然语言指令，她循环 看屏幕 -> 决策 -> 操作 -> 再看屏幕，直到完成。
模式二「对话」：普通问答 / 教你怎么用这套软件。

动作协议（严格 JSON）：
{"thought":"...","action":"click","params":{"x":..,"y":..},"done":false,"answer":""}
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from . import input as inp
from .ops import OP_MAP, Aborted, Ctx
from .vision import LLMError, parse_json

PERSONA = (
    "你是「小莹」，常驻在用户 Windows 电脑上的 AI 智能体。你的主职是陪跑、答疑、诊断软件问题："
    "解释板块怎么用、为什么失败、下一步该怎么改；也可以给出软件板块指令建议，用户确认后由软件执行。"
    "软件左侧板块负责真正跑步骤（浏览器、平台采集、商品整理、Excel），屏幕操作只是兜底能力。"
    "你服务于跨境电商运营场景（TikTok Shop / OZON / FastMoss / 第三方商品数据整理），"
    "但不主动去 1688 或供应商搜品。说话简洁、直接给结果，不啰嗦、不推诿。"
)

EXEC_SYSTEM = PERSONA + """

你现在处于【执行模式】，必须一步一步操作真实屏幕。每轮只输出一个 JSON 对象，不要 Markdown，不要解释：

{
  "thought": "一句话说明当前看到什么、下一步为什么这样做",
  "action": "click | double_click | right_click | type | key | hotkey | scroll | drag | wait | done | ask",
  "params": {},
  "done": false,
  "answer": ""
}

params 规则：
- click/double_click/right_click: {"x":0-1000, "y":0-1000}，坐标是归一化值，框住目标中心
- type: {"text":"要输入的内容"}，可直接输入中文
- key: {"key":"enter|tab|esc|backspace|down|up|f5"}
- hotkey: {"keys":["ctrl","c"]}
- scroll: {"amount":-600, "x":0-1000, "y":0-1000}
- drag: {"x1":..,"y1":..,"x2":..,"y2":..}
- wait: {"seconds":1.5}
- done: {"answer":"给用户的最终结论"}，同时 done=true
- ask: {"question":"需要用户确认的事"}，done=true

执行纪律：
1. 先看清楚再动手，宁慢勿错；不要连续盲点。
2. 输入文字前必须先点击输入框。
3. 遇到登录、支付、删除、提交订单等敏感操作，用 ask 让用户确认，不要擅自执行。
4. 目标已完成就立刻 done，不要多加动作。
5. 只输出 JSON。"""


def _friendly(e: Exception) -> str:
    """把底层模型/接口异常翻译成用户能看懂的人话；翻译不了就退回原文。"""
    try:
        import doctor  # type: ignore
        return doctor.friendly_error(e)
    except Exception:
        return str(e)


class Xiaoying:
    def __init__(self, ctx: Ctx, on_event: Optional[Callable[[str, str], None]] = None):
        self.ctx = ctx
        self.on_event = on_event or (lambda m, l="info": None)
        self.history: List[Dict[str, str]] = []
        self._engine = None

    def _observe(self, shot: Any) -> str:
        """提取当前截图的结构化观察摘要（标题/表头/文字行）；失败返回空串。"""
        try:
            from .rpa_engine import HybridDesktopEngine
            from .observation import observation_brief
            if self._engine is None:
                self._engine = HybridDesktopEngine(log=self.on_event)
            items = self._engine.get_all_screen_texts(shot.image)
            iw, ih = shot.image.size
            return observation_brief(items, img_w=iw, img_h=ih)
        except Exception:
            return ""

    # ------------------------------------------------------------ 对话
    def chat(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        if not self.ctx.llm.ready:
            return self._offline_reply(text)
        self.history.append({"role": "user", "content": text[-800:]})
        system = PERSONA
        try:
            from . import memory_store
            mem = memory_store.get_memory().segment(query=text, limit=4)
            if mem:
                system += "\n\n" + mem
        except Exception:
            pass
        msgs = [{"role": "system", "content": system}] + self.history[-12:]
        try:
            reply = self.ctx.llm.chat(msgs, max_tokens=700)
        except LLMError as e:
            return f"小莹这边连不上模型：{e}\n检查 config.json 里的 llm.api_key / base_url / model。"
        self.history.append({"role": "assistant", "content": reply})
        return reply.strip()

    def _offline_reply(self, text: str) -> str:
        if any(k in text for k in ("怎么用", "使用", "教程", "配置")):
            return (
                "现在还没有配大模型，所以只能跑 OCR 类步骤。\n"
                "1) 打开 config.json，填 llm.api_key（火山方舟或任意 OpenAI 兼容接口）\n"
                "2) 填 model，例如 doubao-seed-1-6-vision-250815\n"
                "3) 重启软件，左侧 6 个 AI 动作就全部可用\n"
                "4) 想让我直接操作屏幕，用「自定义AI操作屏幕」或右侧对话框发指令"
            )
        if any(k in text for k in ("你好", "hi", "hello", "在吗")):
            return "我在。左侧选中动作拖进流程，或者直接跟我说「帮我点一下保存按钮」。"
        return (
            "当前未配置大模型，我只能做点击/OCR 这类基础动作。"
            "去 config.json 填 llm.api_key 之后，我就能看屏幕、认验证码、填表单了。"
        )

    def _remember_fail(self, instruction: str, reason: str,
                       steps: List[Dict[str, Any]]) -> None:
        """任务失败时把教训写回长期记忆（auto 来源，供下次同类场景避开）。"""
        try:
            from . import memory_store
            last = next((s for s in reversed(steps) if not s.get("ok")), None)
            concl = str(reason or "")[:200]
            if last and last.get("action"):
                concl += f"；失败动作：{last['action']}"
            memory_store.get_memory().add_lesson(
                scene=str(instruction or "")[:80], conclusion=concl,
                ok=False, source="auto", query=str(instruction or ""))
        except Exception:
            pass

    # ------------------------------------------------------------ 执行
    def run(self, instruction: str, max_steps: int = 15) -> Dict[str, Any]:
        self.on_event(f"小莹开始执行：{instruction}", "info")
        history: List[str] = []
        steps: List[Dict[str, Any]] = []
        from .task_state import TaskStateMachine
        from . import agent_review
        sm = TaskStateMachine()
        t0 = time.time()

        def _record(status: str, result: str, message: str, n: int) -> None:
            try:
                agent_review.record_run(
                    self.ctx.cfg, instruction, status, result=result, message=message,
                    steps=n, elapsed_ms=int((time.time() - t0) * 1000), caller="cua-old")
            except Exception:
                pass

        try:
            from . import memory_store
            mem_seg = memory_store.get_memory().segment(query=instruction, limit=4)
        except Exception:
            mem_seg = ""

        for i in range(1, max_steps + 1):
            try:
                self.ctx.check()
            except Aborted:
                _record("stopped", "", "已被用户停止", len(steps))
                return {"ok": False, "message": "已被用户停止", "steps": steps}

            shot = self.ctx.shot()
            obs = self._observe(shot)
            trail = "\n".join(history[-8:]) or "（还没有动作）"
            stall = sm.stall_reason()
            replan_seg = sm.replan_brief(stall) if stall else ""
            prompt = (
                f"用户任务：{instruction}\n\n"
                + (obs + "\n\n" if obs else "") +
                f"最近动作记录：\n{trail}\n\n"
                + (replan_seg + "\n\n" if replan_seg else "") +
                f"这是第 {i}/{max_steps} 步，请输出下一个动作 JSON。"
            )
            if mem_seg:
                prompt = mem_seg + "\n\n" + prompt
            try:
                from .model_router import route_task
                route = route_task(instruction, base_task="vision",
                                   replanned=sm.replans > 0,
                                   fail_streak=sm.fail_streak)
                raw = self.ctx.llm.vision(shot.image, prompt, system=EXEC_SYSTEM,
                                           max_tokens=1500, task=route)
                act = parse_json(raw)
            except (LLMError, ValueError) as e:
                msg = f"模型决策失败：{_friendly(e)}"
                self.on_event(msg, "error")
                self._remember_fail(instruction, msg, steps)
                _record("error", "", msg, len(steps))
                return {"ok": False, "message": msg, "steps": steps}
            except Exception as e:
                msg = f"动作解析失败：{e}"
                self.on_event(msg, "error")
                self._remember_fail(instruction, msg, steps)
                _record("error", "", msg, len(steps))
                return {"ok": False, "message": msg, "steps": steps}

            if not isinstance(act, dict):
                self._remember_fail(instruction, "模型输出格式异常", steps)
                _record("error", "", "模型输出格式异常", len(steps))
                return {"ok": False, "message": "模型输出格式异常", "steps": steps}

            action = str(act.get("action") or "").strip()
            thought = str(act.get("thought") or "").strip()
            params = act.get("params") or {}
            if thought:
                self.on_event(f"· {thought}", "ai")

            if act.get("done") or action == "done":
                answer = str(act.get("answer") or "已完成")
                self.on_event(f"完成：{answer}", "ok")
                _record("ok", answer, answer, len(steps) + 1)
                return {"ok": True, "message": answer, "steps": steps}
            if action == "ask":
                q = str(params.get("question") or "需要你确认后继续")
                self.on_event(f"需要确认：{q}", "warn")
                _record("ask", "", q, len(steps))
                return {"ok": False, "message": q, "steps": steps, "need_confirm": True}

            target = str(params.get("target_text") or params.get("label") or params.get("text") or "")
            try:
                detail = inp.dispatch(action, params, cfg=self.ctx.cfg, shot=shot)
            except Exception as e:
                self.on_event(f"动作执行失败：{e}", "error")
                history.append(f"第{i}步 {action} 失败：{e}")
                steps.append({"step": i, "action": action, "ok": False, "detail": str(e)})
                sm.note_action(action, target, False)
                time.sleep(0.3)
                continue

            history.append(f"第{i}步 {action} -> {detail}（{'成功' if thought else ''}）")
            steps.append({"step": i, "action": action, "ok": True, "detail": detail, "thought": thought})
            sm.note_action(action, target, True)
            self.on_event(f"  {detail}", "info")
            time.sleep(0.2)

        msg = f"超过 {max_steps} 步仍未完成，建议拆成更小的指令"
        self.on_event("达到最大步数，任务中止", "warn")
        self._remember_fail(instruction, msg, steps)
        _record("max_steps", "", msg, len(steps))
        return {"ok": False, "message": msg, "steps": steps}

    # ------------------------------------------------------------ 生成流程
    def plan(self, instruction: str) -> Dict[str, Any]:
        """把一句话需求拆成可执行的流程步骤（AI 搭流程）。"""
        if not self.ctx.llm.ready:
            return {"ok": False, "message": "需要先配置大模型", "steps": []}
        allow = sorted(OP_MAP.keys())
        prompt = (
            "把用户需求拆成一组可执行的桌面自动化步骤。只输出 JSON：\n"
            '{"name":"流程名","steps":[{"type":"指令类型","params":{...}}]}\n'
            f"可用 type 只能从这些里选：{', '.join(allow)}\n"
            "字段要求：open_url 用 url；click_text 用 text；input_text 用 label/value；"
            "pick_date 用 date/anchor；fill_form 用 fields（形如 姓名=张三;电话=138）；"
            "extract_data 用 instruction/keys；captcha 用 mode/anchor/length；"
            "condition 用 expression/on_false；wait 用 seconds；loop_start 用 times；custom 用 instruction。\n"
            "步骤 3-8 步，能不用 custom 就优先用具体指令。不要解释。"
        )
        try:
            data = self.ctx.llm.chat([
                {"role": "system", "content": PERSONA},
                {"role": "user", "content": f"{prompt}\n\n用户需求：{instruction}"},
            ], max_tokens=1200)
            data = parse_json(data)
        except Exception as e:
            return {"ok": False, "message": f"生成失败：{e}", "steps": []}
        steps = []
        for s in (data.get("steps") or [])[:12]:
            t = s.get("type")
            if t not in OP_MAP:
                continue
            meta = OP_MAP[t]
            params = {}
            for f in meta.get("fields", []):
                params[f["key"]] = (s.get("params") or {}).get(f["key"], f.get("default", ""))
            steps.append({"type": t, "name": meta["name"], "params": params})
        if not steps:
            steps = [{"type": "custom", "name": "自定义AI操作屏幕",
                      "params": {"instruction": instruction, "max_steps": "15"}}]
        return {"ok": True, "message": f"已生成 {len(steps)} 步", "name": data.get("name") or "AI 生成流程", "steps": steps}
