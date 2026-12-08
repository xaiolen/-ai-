# -*- coding: utf-8 -*-
"""本地模型运行时：Ollama 探测、启动、拉取与档位落地。

设计原则：
- 只使用 OpenAI 兼容端点，不把推理逻辑写死在某一个框架；
- 不自动安装 Ollama，不自动改系统环境；安装由用户显式运行 scripts/install_5060.ps1；
- 模型默认放 D:\\XiaoyingAI\\models，避免 C 盘被 6GB 权重撑满。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import endpoints

DEFAULT_HOST = endpoints.ollama_netloc()
DEFAULT_BASE = endpoints.ollama_v1()

PRESETS: Dict[str, Dict[str, Any]] = {
    "B8": {
        "label": "B8 · 5060 8GB 单模型",
        "description": "Qwen2.5-VL-7B（Q4）单模型，同时负责定位/读屏/判断；8GB 显存不要双开 7B。",
        "model": "qwen2.5vl:7b",
        "fallback": "qwen2.5vl:3b",
        "max_image_width": 1280,
        "timeout": 240,
        "vram_gb": 8,
    },
    "B16": {
        "label": "B16 · 16GB 双模型",
        "description": "UI-TARS-7B-AWQ 定位 + Qwen2.5-VL-3B 读屏；也可单开 7B。",
        "model": "qwen2.5vl:7b",
        "fallback": "qwen2.5vl:3b",
        "max_image_width": 1600,
        "timeout": 180,
        "vram_gb": 16,
    },
    "B24": {
        "label": "B24 · 24GB+ 双 7B",
        "description": "双 7B AWQ/BF16 常驻；适合 5090 / 4090 / 3090。",
        "model": "qwen2.5vl:7b",
        "fallback": "qwen2.5vl:3b",
        "max_image_width": 1800,
        "timeout": 150,
        "vram_gb": 24,
    },
    "A": {
        "label": "A · CPU 3B",
        "description": "CPU 小模型 / mock 端点；无 NVIDIA 时的兜底。",
        "model": "qwen2.5vl:3b",
        "fallback": "qwen2.5vl:3b",
        "max_image_width": 1024,
        "timeout": 300,
        "vram_gb": 0,
    },
}


def _win_paths() -> List[str]:
    local = os.environ.get("LOCALAPPDATA", "")
    program = os.environ.get("ProgramFiles", r"C:\Program Files")
    return [
        os.path.join(local, "Programs", "Ollama", "ollama.exe"),
        os.path.join(program, "Ollama", "ollama.exe"),
        r"C:\Program Files\Ollama\ollama.exe",
    ]


def find_ollama() -> Optional[str]:
    exe = shutil.which("ollama")
    if exe:
        return exe
    if sys.platform == "win32":
        for p in _win_paths():
            if os.path.exists(p):
                return p
    return None


def default_models_dir() -> str:
    if sys.platform == "win32":
        # 跟着安装目录走：原来写死 D:\XiaoyingAI\models，换盘或换目录就找不到模型
        from .config import ROOT
        return str(Path(ROOT) / "models")
    return str(Path.home() / ".xiaoying" / "models")


def health(host: str = None, timeout: float = 2.0) -> Dict[str, Any]:
    """GET /api/tags，判断 Ollama 是否在跑，并返回已有模型名。"""
    host = host or endpoints.ollama_netloc()
    url = f"http://{host}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        models = [str(m.get("name") or "") for m in data.get("models", [])]
        return {"ok": True, "url": url, "models": models}
    except Exception as e:
        return {"ok": False, "url": url, "models": [], "error": str(e)}


def wait_health(host: str = None, timeout: float = 45.0) -> Dict[str, Any]:
    host = host or endpoints.ollama_netloc()
    end = time.time() + max(1.0, timeout)
    last: Dict[str, Any] = {}
    while time.time() < end:
        last = health(host)
        if last.get("ok"):
            return last
        time.sleep(1.0)
    return last or {"ok": False, "error": "等待 Ollama 超时"}


def _env(models_dir: str) -> Dict[str, str]:
    env = dict(os.environ)
    env["OLLAMA_HOST"] = endpoints.ollama_netloc()
    env["OLLAMA_MODELS"] = str(models_dir)
    env["OLLAMA_KEEP_ALIVE"] = "30m"
    return env


def start_server(root: str | os.PathLike, models_dir: Optional[str] = None,
                 log_path: Optional[str] = None) -> Dict[str, Any]:
    """启动 `ollama serve`（已运行则直接复用），返回健康状态。"""
    host = endpoints.ollama_netloc()
    st = health(host)
    if st.get("ok"):
        return {"ok": True, "started": False, "health": st}
    exe = find_ollama()
    if not exe:
        return {"ok": False, "error": "未找到 ollama.exe，请先运行 scripts/install_5060.ps1"}
    models_dir = models_dir or default_models_dir()
    os.makedirs(models_dir, exist_ok=True)
    log_path = log_path or str(Path(root) / "runtime" / "ollama.log")
    os.makedirs(str(Path(log_path).parent), exist_ok=True)
    creation = 0
    if sys.platform == "win32":
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    f = None
    try:
        f = open(log_path, "ab", buffering=0)
        proc = subprocess.Popen([exe, "serve"], stdout=f, stderr=subprocess.STDOUT,
                                env=_env(models_dir), creationflags=creation)
    except Exception as e:
        if f is not None:
            try:
                f.close()
            except Exception:
                pass
        return {"ok": False, "error": f"启动 ollama serve 失败：{e}"}
    st = wait_health(host, timeout=45)
    return {"ok": bool(st.get("ok")), "started": True, "pid": proc.pid,
            "health": st, "log": log_path}


def list_models(host: str = None) -> List[str]:
    return list(health(host).get("models") or [])


def pull(model: str, timeout: int = 2400, log=None,
         models_dir: Optional[str] = None) -> Dict[str, Any]:
    """`ollama pull`，流式输出；模型已存在会很快返回。"""
    exe = find_ollama()
    if not exe:
        return {"ok": False, "error": "未找到 ollama.exe"}
    try:
        p = subprocess.run([exe, "pull", str(model)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, env=_env(models_dir or default_models_dir()),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (p.stdout or "")[-2000:]
        err = (p.stderr or "")[-2000:]
        if log:
            log(f"ollama pull {model} -> {p.returncode}", "ok" if p.returncode == 0 else "warn")
        return {"ok": p.returncode == 0, "model": model, "stdout": out, "stderr": err}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def ensure_model(model: str, host: str = None, pull_if_missing: bool = True,
                 log=None, models_dir: Optional[str] = None) -> Dict[str, Any]:
    names = list_models(host)
    base = model.split(":")[0]
    for n in names:
        if n == model or n.startswith(base + ":") or n.startswith(model):
            return {"ok": True, "model": n, "pulled": False, "models": names}
    if not pull_if_missing:
        return {"ok": False, "error": f"模型 {model} 不存在", "models": names}
    r = pull(model, log=log, models_dir=models_dir)
    return {"ok": bool(r.get("ok")), "model": model, "pulled": True, "pull": r,
            "models": list_models(host)}


def apply_profile(cfg: Dict[str, Any], profile: str = "B8", base_url: str = DEFAULT_BASE,
                  model: Optional[str] = None) -> Dict[str, Any]:
    """把 B8/B16/B24/A 写进 config 的 model_profiles，并激活。不改磁盘。"""
    p = PRESETS.get(profile) or PRESETS["B8"]
    model = model or p["model"]
    endpoints = {
        t: {"base_url": base_url, "api_key": "local", "model": model,
            "timeout": int(p["timeout"])}
        for t in ("ground", "vision", "chat")
    }
    prof = {
        "label": p["label"],
        "description": p["description"],
        "base_url": base_url,
        "api_key": "local",
        "model": model,
        "timeout": int(p["timeout"]),
        "require_api_key": False,
        "max_image_width": int(p["max_image_width"]),
        "models": {"ground": model, "vision": model, "chat": model},
        "endpoints": endpoints,
        "note": f"Ollama 本地模型 {model}；8GB 单模型，不双开 7B。",
        "vram_gb": p["vram_gb"],
    }
    cfg.setdefault("model_profiles", {})[profile] = prof
    cfg["active_profile"] = profile
    # config.apply_active_profile 会 materialize
    try:
        from .config import apply_active_profile
        apply_active_profile(cfg, profile)
    except Exception:
        pass
    return prof


def deploy(root: str | os.PathLike, cfg: Dict[str, Any], profile: str = "B8",
           models_dir: Optional[str] = None, do_pull: bool = True, log=None) -> Dict[str, Any]:
    """一条龙：启动服务 -> 确认模型 -> 改内存配置。"""
    server = start_server(root, models_dir=models_dir, log_path=str(Path(root) / "runtime" / "ollama.log"))
    out: Dict[str, Any] = {"server": server}
    if not server.get("ok"):
        return {"ok": False, "error": server.get("error"), **out}
    p = PRESETS.get(profile) or PRESETS["B8"]
    got = ensure_model(p["model"], pull_if_missing=do_pull, log=log, models_dir=models_dir)
    if not got.get("ok") and p.get("fallback"):
        out["fallback_from"] = p["model"]
        got = ensure_model(p["fallback"], pull_if_missing=do_pull, log=log, models_dir=models_dir)
        if got.get("ok"):
            profile = "B8" if profile == "B8" else profile
            apply_profile(cfg, profile, model=p["fallback"])
            out["used_model"] = p["fallback"]
    if not got.get("ok"):
        return {"ok": False, "error": got.get("error"), "model": got, **out}
    apply_profile(cfg, profile, model=got.get("model") or p["model"])
    out.update({"ok": True, "model": got.get("model") or p["model"],
                "profile": profile, "health": health()})
    return out
