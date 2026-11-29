# -*- coding: utf-8 -*-
"""低配机器优化：按 CPU/内存/显卡自动降截图与 OCR 分辨率、放慢动作、减少步数。

不改变任何系统设置，只调整本程序的内存配置。工作电脑（i3/UHD630/16GB）会自动命中；
5060 机器有 NVIDIA 时不会降档。
"""
from __future__ import annotations

import os
from typing import Any, Dict

from . import gpu


def _ram_gb() -> float:
    try:
        import psutil
        return round(psutil.virtual_memory().total / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        import ctypes

        class _MEMSTAT(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                ("total_virt", ctypes.c_ulonglong), ("avail_virt", ctypes.c_ulonglong),
                ("avail_ext", ctypes.c_ulonglong),
            ]

        ms = _MEMSTAT()
        ms.length = ctypes.sizeof(_MEMSTAT)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        return round(ms.total_phys / (1024 ** 3), 1)
    except Exception:
        return 0.0


def detect() -> Dict[str, Any]:
    cpu = os.cpu_count() or 1
    ram = _ram_gb()
    g = gpu.detect()
    low = (not g.get("available")) or (ram and ram < 12) or cpu <= 4
    return {"cpu": cpu, "ram_gb": ram, "gpu": g, "low_spec": bool(low)}


def apply(cfg: Dict[str, Any]) -> Dict[str, Any]:
    mode = str((cfg.get("runtime") or {}).get("low_spec", "auto")).lower()
    info = detect()
    if mode == "off":
        info["applied"] = False
        return info
    if mode == "on" or (mode == "auto" and info["low_spec"]):
        rt = cfg.setdefault("runtime", {})
        rt["screenshot_max_width"] = min(int(rt.get("screenshot_max_width", 1280)), 1024)
        rt["ocr_max_side"] = min(int(rt.get("ocr_max_side", 1280)), 1024)
        rt["action_delay"] = max(float(rt.get("action_delay", 0.35)), 0.5)
        rt["max_agent_steps"] = min(int(rt.get("max_agent_steps", 12)), 8)
        rt["ui_poll_ms"] = max(int(rt.get("ui_poll_ms", 120)), 160)
        rt["type_interval"] = max(float(rt.get("type_interval", 0.02)), 0.03)
        ocr = cfg.setdefault("ocr", {})
        rapid = ocr.setdefault("rapidocr", {})
        rapid["max_side"] = min(int(rapid.get("max_side", 1600)), 1024)
        llm = cfg.setdefault("llm", {})
        llm["max_image_width"] = min(int(llm.get("max_image_width", 1280)), 1024)
        a = cfg.setdefault("autopilot", {})
        a["max_steps"] = min(int(a.get("max_steps", 20)), 12)
        info["applied"] = True
    else:
        info["applied"] = False
    return info


def summary(cfg: Dict[str, Any]) -> str:
    d = detect()
    g = d.get("gpu") or {}
    name = g.get("name") or "无 NVIDIA"
    return f"CPU {d['cpu']} 线程 / 内存 {d['ram_gb']}GB / {name} / 低配模式 {'开' if d['low_spec'] else '关'}"
