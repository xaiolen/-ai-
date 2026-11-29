# -*- coding: utf-8 -*-
"""把流程导出成 Robot Framework 用例，并可直接用 robot 命令跑。

设计：6 个 AI 动作 -> xiaoying.robotlib 原生关键字；
同时给出 RPA Framework（RPA.Windows / RPA.Browser.Selenium）的接驳注释，
方便你把纯桌面/浏览器的步骤替换成官方库实现。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any, List

from .workflow import Step, Workflow

SEP = "    "  # Robot Framework 参数分隔符：4 个空格


def _esc(v: Any) -> str:
    s = "" if v is None else str(v)
    return s.replace("\n", " ").replace(SEP, " ").strip()


def _kw(step: Step) -> str:
    p = step.params or {}
    t = step.type
    if t == "pick_date":
        return SEP.join([
            "AI 选择日期",
            _esc(p.get("date", "+1")),
            _esc(p.get("anchor", "日期")),
            _esc(bool(str(p.get("use_calendar", "False")).lower() in ("true", "1", "是"))),
        ])
    if t == "extract_data":
        return SEP.join([
            "${数据}=", "AI 提取屏幕数据",
            _esc(p.get("instruction", "")),
            _esc(p.get("keys", "")),
        ])
    if t == "fill_form":
        return SEP.join(["AI 填写表单", _esc(p.get("fields", ""))])
    if t == "captcha":
        return SEP.join([
            "AI 处理验证码", _esc(p.get("mode", "auto")),
            _esc(p.get("anchor", "验证码")), _esc(p.get("length", "4")),
        ])
    if t == "condition":
        return SEP.join(["${命中}=", "AI 屏幕应满足条件", _esc(p.get("expression", ""))])
    if t == "custom":
        return SEP.join([
            "AI 自定义操作", _esc(p.get("instruction", "")),
            _esc(p.get("max_steps", 15)),
        ])
    return SEP.join(["Log", _esc(f"未支持的动作 {t}")])


def export_robot(wf: Workflow, path: str | Path, config_name: str = "config.json") -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines: List[str] = [
        "*** Settings ***",
        f"Documentation     由「小莹 CUA 工作室」导出：{wf.name}",
        f"Library           xiaoying.robotlib.XiaoyingLibrary{SEP}{config_name}",
        "Library           Collections",
        "# 需要纯桌面/浏览器能力时，取消下面两行的注释（需 pip install rpaframework）",
        "# Library         RPA.Windows",
        "# Library         RPA.Browser.Selenium",
        "",
        "*** Tasks ***",
        wf.name,
    ]
    if not wf.steps:
        lines.append(f"Log{SEP}空流程")
    for i, step in enumerate(wf.steps, 1):
        if not step.enabled:
            lines.append(f"# [{i}] {step.display()} （已禁用）")
            continue
        lines.append(f"# [{i}] {step.display()}  params={_esc(step.params)}")
        lines.append(_kw(step))
        if step.type == "condition":
            lines.append(f"Run Keyword If{SEP}not ${{命中}}{SEP}Log{SEP}条件不满足，按需在此加分支{SEP}WARN")
        lines.append("")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


def run_robot(path: str | Path, cwd: str | Path | None = None, extra: List[str] | None = None) -> subprocess.CompletedProcess:
    outdir = Path(path).parent / "robot_output"
    cmd = [sys.executable, "-m", "robot", "--outputdir", str(outdir), str(path)]
    if extra:
        cmd.extend(extra)
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                          encoding="utf-8", errors="ignore")
