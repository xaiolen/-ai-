# -*- coding: utf-8 -*-
"""NVIDIA 探测与档位建议。

只读 nvidia-smi / 环境变量，不安装驱动、不修改系统。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional

NVIDIA_PATHS = (
    r"C:\Windows\System32\nvidia-smi.exe",
    r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
)

_UNSET = object()
_SMI_CACHE: Any = _UNSET      # nvidia-smi 路径（None 也缓存，表示确实没有）
_DETECT_CACHE: Any = None     # (时间戳, 探测结果)


def _run(cmd: List[str]) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=12,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode == 0:
            return (p.stdout or "").strip()
    except Exception:
        pass
    return ""


def nvidia_smi() -> Optional[str]:
    """定位 nvidia-smi。结果缓存在模块级别。

    以前每次都走 shutil.which：它会把 PATH 里几百个目录挨个 stat 一遍（实测
    800+ 次系统调用、40ms），而启动流程里 perf/gpu 探测会连着调好几次，
    光找一个 exe 就吃掉 80ms 的首屏时间。先查两个固定安装位置（各一次
    exists），都没有才退回 which，并且结果只算一次。
    """
    global _SMI_CACHE
    if _SMI_CACHE != _UNSET:
        return _SMI_CACHE
    exe = None
    for p in NVIDIA_PATHS:
        if os.path.exists(p):
            exe = p
            break
    if not exe:
        exe = shutil.which("nvidia-smi")
    _SMI_CACHE = exe
    return exe


def detect(force: bool = False) -> Dict[str, Any]:
    """返回第一块 NVIDIA 显卡信息；没有则 available=False。

    显卡不会在运行中换，结果缓存 30 秒即可，避免启动阶段重复拉起
    nvidia-smi 子进程（每次 30ms 起）。
    """
    global _DETECT_CACHE
    now = time.time()
    if not force and _DETECT_CACHE and now - _DETECT_CACHE[0] < 30.0:
        return _DETECT_CACHE[1]
    info = _detect_now()
    _DETECT_CACHE = (now, info)
    return info


def _detect_now() -> Dict[str, Any]:
    exe = nvidia_smi()
    if not exe:
        return {"available": False, "reason": "未找到 nvidia-smi", "gpus": []}
    raw = _run([exe, "--query-gpu=index,name,memory.total,driver_version,compute_cap",
                "--format=csv,noheader,nounits"])
    gpus: List[Dict[str, Any]] = []
    for line in raw.splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < 5:
            continue
        try:
            idx = int(float(parts[0]))
            mem = int(float(parts[2]))
        except Exception:
            continue
        gpus.append({
            "index": idx,
            "name": parts[1],
            "memory_mb": mem,
            "memory_gb": round(mem / 1024.0, 1),
            "driver": parts[3],
            "compute_cap": parts[4],
        })
    if not gpus:
        return {"available": False, "reason": "nvidia-smi 无输出", "gpus": []}
    return {"available": True, "exe": exe, "gpus": gpus, "primary": gpus[0]}


def recommend(profile: Optional[str] = None) -> Dict[str, Any]:
    info = detect()
    if not info.get("available"):
        return {"profile": "A", "mode": "cpu", "reason": "无 NVIDIA，走 CPU 档或 mock",
                "gpu": None, "warnings": []}
    gpu = info["primary"]
    mem = int(gpu["memory_mb"])
    warnings: List[str] = []
    if mem >= 22 * 1024:
        name, mode = "B24", "dual-7b-bf16"
    elif mem >= 13 * 1024:
        name, mode = "B16", "dual-7b-awq-or-7b+3b"
    elif mem >= 7 * 1024:
        name, mode = "B8", "single-7b-q4"
        warnings.append("8GB 显存只能单模型：Qwen2.5-VL-7B 同时负责定位与读屏，不要再起第二个 7B。")
    else:
        name, mode = "A", "cpu-or-3b"
        warnings.append("显存不足 7GB，建议 CPU 3B 档。")
    return {"profile": profile or name, "mode": mode, "gpu": gpu,
            "all_gpus": info["gpus"], "warnings": warnings}

