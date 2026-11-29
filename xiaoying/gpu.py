# -*- coding: utf-8 -*-
"""NVIDIA 探测与档位建议。

只读 nvidia-smi / 环境变量，不安装驱动、不修改系统。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any, Dict, List, Optional

NVIDIA_PATHS = (
    r"C:\Windows\System32\nvidia-smi.exe",
    r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
)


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
    exe = shutil.which("nvidia-smi")
    if exe:
        return exe
    for p in NVIDIA_PATHS:
        if os.path.exists(p):
            return p
    return None


def detect() -> Dict[str, Any]:
    """返回第一块 NVIDIA 显卡信息；没有则 available=False。"""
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

