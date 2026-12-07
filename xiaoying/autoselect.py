# -*- coding: utf-8 -*-
"""启动时按本机硬件自动挑选模型档位。

只读探测（nvidia-smi / CPU / 内存 / 本地模型文件 / 端点可达性），
不安装驱动、不拉模型、不改系统设置。

选档规则（全部走内置 Ollama，避免再依赖 vLLM 端口）：
- NVIDIA 显存 ≥22GB：B24（7B 常驻）
- NVIDIA 显存 ≥15GB：B16（7B + 3B 双模型）
- NVIDIA 显存 ≥11GB：B（单 7B）
- NVIDIA 显存 ≥7GB ：B8（单 3B，包内已带）
- 无 N 卡 / 显存不足：CPU 路线
  - A 档 GGUF 已就位且 8081 本地服务可达：A（CPU 双 GGUF）
  - 否则回退 B8（Ollama 3B 本地档，无 N 卡机器的兜底）
- cloud 不自动选择（需要 API Key，由用户手动切换）。
"""
from __future__ import annotations

import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import endpoints, gpu, perf
from .config import ROOT

A_VISION_URL = endpoints.a_model_v1()


def _port_up(base_url: str, timeout: float = 1.5) -> bool:
    """GET /models 判断本地模型服务是否在监听。"""
    if not base_url:
        return False
    url = str(base_url).rstrip("/") + "/models"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except Exception:
        return False


def _gguf_in_place() -> bool:
    """A 档需要的两个 GGUF 是否都在 models/ 目录。"""
    d = ROOT / "models"
    if not d.exists():
        return False
    names = [p.name.lower() for p in d.glob("*.gguf")]
    if not names:
        return False
    has_ground = any(("ui-tars" in n or "uitars" in n) for n in names)
    has_vision = any(("qwen" in n and ("vl" in n or "3b" in n)) for n in names)
    return has_ground and has_vision


def assess(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """探测硬件并给出推荐档位，不落盘。"""
    hw = perf.detect()
    g = hw.get("gpu") or {}
    primary = g.get("primary") if g.get("available") else None
    vram_gb = float(primary.get("memory_gb") or 0) if primary else 0.0
    warnings: List[str] = []
    profile = ""
    mode = ""

    if g.get("available") and primary:
        if vram_gb >= 22:
            profile, mode = "B24", "ollama-7b"
        elif vram_gb >= 15:
            profile, mode = "B16", "ollama-7b+3b"
        elif vram_gb >= 11:
            profile, mode = "B", "ollama-7b"
        elif vram_gb >= 7:
            profile, mode = "B8", "ollama-3b"
            warnings.append("8GB 显存选 3B 单模型，避免 7B 显存吃紧导致卡顿。")
        else:
            warnings.append(f"显存 {vram_gb}GB 不足 7GB，改走 CPU / 3B 路线。")

    if not profile:
        # CPU 路线统一走 Ollama 3B（B8）。A 档依赖 8080/8081 两个 GGUF 服务，
        # 安装包不再随包启动，自动选档若选 A 会出现“8081 拒绝连接”的假故障。
        profile, mode = "B8", "cpu-ollama-3b"
        warnings.append("未检测到可用 NVIDIA 显存，改用 Ollama 3B（B8）；"
                        "A 档 8081 服务已停用自动选择。")

    return {
        "profile": profile,
        "mode": mode,
        "vram_gb": vram_gb,
        "hardware": hw,
        "warnings": warnings,
    }


def select(cfg: Dict[str, Any], persist: bool = True) -> Dict[str, Any]:
    """按探测结果把推荐档位落到 cfg['llm']；档位不在配置里则跳过。

    返回 {"changed": bool, "profile": str, "assess": dict}。
    """
    from .config import apply_active_profile, save_config

    a = assess(cfg)
    target = a["profile"]
    available = list((cfg.get("model_profiles") or {}).keys())
    if target not in available:
        target = "A" if "A" in available else next(iter(available))
        a["profile"] = target

    current = str(cfg.get("active_profile") or "A")
    changed = target != current
    if changed:
        apply_active_profile(cfg, target)

    sel = cfg.setdefault("model_selection", {})
    sel["last_profile"] = target
    sel["last_reason"] = a["mode"]
    sel["hardware"] = a.get("hardware") or {}
    if persist:
        save_config(cfg)
    return {"changed": changed, "profile": target, "assess": a}
