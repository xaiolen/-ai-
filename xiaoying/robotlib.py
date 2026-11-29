# -*- coding: utf-8 -*-
"""Robot Framework 关键字库：把 6 个 AI 动作注册成原生 Robot 关键字。

用法（.robot 文件）：
    *** Settings ***
    Library    xiaoying.robotlib.XiaoyingLibrary    config.json
    *** Tasks ***
    示例
        AI 选择日期    +1    日期
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import ROOT, load_config
from .ops import Ctx, run_op
from .workflow import Workflow, Runner


def _keyword(name: str):
    """有 robotframework 就用官方装饰器，没有也能 import。"""
    try:
        from robot.api.deco import keyword as _k

        return _k(name)
    except Exception:
        def deco(fn):
            fn.robot_name = name
            return fn

        return deco


def _robot_log(msg: str, level: str = "INFO") -> None:
    try:
        from robot.api import logger

        logger.write(msg, level)
    except Exception:
        print(f"[{level}] {msg}")


def _fail(msg: str) -> None:
    raise AssertionError(msg)


class XiaoyingLibrary:
    ROBOT_LIBRARY_SCOPE = "GLOBAL"
    ROBOT_LIBRARY_DOC_FORMAT = "TEXT"

    def __init__(self, config_path: str = "config.json", dry_run: bool = False):
        p = Path(config_path)
        if not p.is_absolute():
            p = ROOT / p
        self.cfg = load_config(p)
        self.ctx = Ctx(self.cfg, log=_robot_log)
        self.ctx.cfg.setdefault("runtime", {})["dry_run"] = bool(dry_run)

    def _run(self, op: str, **params) -> Any:
        r = run_op(op, self.ctx, {k: v for k, v in params.items() if v != ""})
        if not r.ok:
            _fail(r.message)
        return r.message

    # ---------------- 关键字 ----------------
    @_keyword("AI 选择日期")
    def ai_select_date(self, date: str = "+1", anchor: str = "日期", use_calendar: bool = False) -> str:
        """在屏幕上定位日期控件并填入目标日期。date 支持 2026-11-24 / tomorrow / +3。"""
        return self._run("pick_date", date=date, anchor=anchor, use_calendar=use_calendar)

    @_keyword("AI 提取屏幕数据")
    def ai_extract_screen_data(self, instruction: str, keys: str = "", region: str = "full") -> str:
        """按描述读取屏幕内容并返回 JSON 字符串（rows 数组）。"""
        r = run_op("extract_data", self.ctx, {"instruction": instruction, "keys": keys, "region": region})
        if not r.ok:
            _fail(r.message)
        return json.dumps(r.data, ensure_ascii=False)

    @_keyword("AI 填写表单")
    def ai_fill_form(self, fields: str) -> str:
        """按「字段=值;字段=值」自动定位输入框并填写。"""
        return self._run("fill_form", fields=fields)

    @_keyword("AI 处理验证码")
    def ai_solve_captcha(self, mode: str = "auto", anchor: str = "验证码", length: str = "4", allow_manual: bool = True) -> str:
        """识别字符验证码或拖动滑块，失败可转人工。"""
        return self._run("captcha", mode=mode, anchor=anchor, length=length, allow_manual=allow_manual)

    @_keyword("AI 屏幕应满足条件")
    def ai_screen_should_match(self, expression: str, mode: str = "auto") -> bool:
        """判断屏幕是否满足条件，满足返回 True，不满足返回 False（不抛错）。"""
        r = run_op("condition", self.ctx, {"expression": expression, "mode": mode})
        if not r.ok:
            _fail(r.message)
        return bool((r.data or {}).get("matched"))

    @_keyword("AI 自定义操作")
    def ai_custom_action(self, instruction: str, max_steps: int = 15) -> str:
        """交给小莹执行一句自然语言指令。"""
        return self._run("custom", instruction=instruction, max_steps=max_steps)

    @_keyword("小莹 执行任务")
    def xiaoying_run_task(self, instruction: str, max_steps: int = 15) -> str:
        """同 AI 自定义操作，更直白的别名。"""
        return self._run("custom", instruction=instruction, max_steps=max_steps)

    @_keyword("运行流程文件")
    def run_workflow_file(self, path: str) -> str:
        wf = Workflow.load(path)
        res = Runner(self.ctx).run(wf)
        if not res.get("ok"):
            _fail(f"流程未全部成功：{res}")
        return f"完成 {len(res.get('results', []))} 步"

    @_keyword("等待")
    def wait_seconds(self, seconds: float = 1.0) -> None:
        import time

        time.sleep(float(seconds))
