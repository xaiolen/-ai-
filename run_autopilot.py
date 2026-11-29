# -*- coding: utf-8 -*-
"""小莹 Autopilot 命令行。

示例：
  py\\python.exe run_autopilot.py --goal "打开记事本，输入小莹测试，保存到桌面"
  py\\python.exe run_autopilot.py --goal "在沙盒里打开计算器并算 12*34" --target sandbox
  py\\python.exe run_autopilot.py --goal "整理当前窗口里的订单数据" --target window --window "TikTok"
  py\\python.exe run_autopilot.py --probe
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from xiaoying.autopilot import Autopilot
from xiaoying.config import load_config, save_config
from xiaoying.desktop import (HostTarget, WindowTarget, launch_hyperv, launch_sandbox,
                              list_windows, probe, write_sandbox_config)
from xiaoying.local_runtime import deploy, health, list_models
from xiaoying.minimind import MiniMindPlanner
from xiaoying.vision import LLM


def main() -> int:
    ap = argparse.ArgumentParser(description="小莹 Autopilot")
    ap.add_argument("--goal", default="", help="任务目标")
    ap.add_argument("--target", default="host", choices=["host", "window", "sandbox", "hyperv"])
    ap.add_argument("--window", default="", help="窗口标题包含")
    ap.add_argument("--vm", default="", help="Hyper-V 虚拟机名")
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--seconds", type=int, default=600)
    ap.add_argument("--allow-sensitive", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--probe", action="store_true", help="只输出能力与模型状态")
    ap.add_argument("--list-windows", action="store_true")
    ap.add_argument("--ensure-model", default="", help="启动本地模型并确保该模型，例如 B8")
    ap.add_argument("--launch-vm", action="store_true", help="按 --target 启动沙盒/虚拟机")
    ap.add_argument("--minimind", action="store_true", help="启用 MiniMind 动作小脑")
    ap.add_argument("--minimind-prefer", action="store_true", help="优先用 MiniMind 决策，视觉模型只做兜底")
    args = ap.parse_args()

    cfg = load_config()
    if args.minimind or args.minimind_prefer:
        cfg.setdefault("minimind", {})["enabled"] = True
        cfg["minimind"]["prefer"] = bool(args.minimind_prefer)
    if args.ensure_model:
        r = deploy(ROOT, cfg, profile=args.ensure_model, do_pull=True,
                   log=lambda m, l="info": print(f"[{l}] {m}", file=sys.stderr))
        print(json.dumps({"ensure_model": r}, ensure_ascii=False, indent=2))
        if not r.get("ok"):
            return 2
        save_config(cfg)

    if args.probe:
        out = {"capabilities": probe(), "model": health(), "models": list_models(),
               "minimind": MiniMindPlanner(cfg, root=ROOT).health()}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.list_windows:
        print(json.dumps(list_windows(), ensure_ascii=False, indent=2))
        return 0

    if not args.goal:
        print("缺少 --goal", file=sys.stderr)
        return 2

    if args.target == "sandbox":
        a = cfg.get("autopilot") or {}
        sf = str((a.get("sandbox") or {}).get("shared_folder") or ROOT / "runtime" / "shared")
        wsb = write_sandbox_config(ROOT / "runtime" / "sandbox.wsb", sf)
        r = launch_sandbox(wsb) if args.launch_vm else {"ok": True}
        print(json.dumps({"sandbox": r, "wsb": wsb}, ensure_ascii=False), file=sys.stderr)
        if not r.get("ok"):
            return 3
        target = WindowTarget("Windows Sandbox", mode="sandbox")
    elif args.target == "hyperv":
        r = launch_hyperv(args.vm) if args.launch_vm else {"ok": True}
        print(json.dumps({"hyperv": r}, ensure_ascii=False), file=sys.stderr)
        if not r.get("ok"):
            return 3
        target = WindowTarget(args.vm, mode="hyperv")
    elif args.target == "window":
        if not args.window:
            print("window 模式需要 --window", file=sys.stderr)
            return 2
        target = WindowTarget(args.window, mode="window")
    else:
        target = HostTarget()

    from xiaoying.rpa_engine import HybridDesktopEngine
    engine = HybridDesktopEngine(log=lambda m, l="info": print(f"[{l}] {m}", file=sys.stderr))
    autopilot = Autopilot(cfg, llm=LLM(cfg), engine=engine, target=target,
                          log=lambda m, l="info": print(f"[{l}] {m}", file=sys.stderr),
                          root=ROOT)
    result = autopilot.run(args.goal, max_steps=args.steps, max_seconds=args.seconds,
                           allow_sensitive=args.allow_sensitive, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 4


if __name__ == "__main__":
    raise SystemExit(main())
