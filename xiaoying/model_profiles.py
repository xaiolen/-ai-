# -*- coding: utf-8 -*-
"""A/B/cloud 模型档位管理与端点连通性测试。

设计目标：
- 切换档位只改配置，不改代码；
- ground / vision / chat 可以指向不同端口或不同机器；
- 本地端点允许空 Key，云端端点强制 Key；
- 任何档位都可被 custom 覆盖，方便以后接别人的 5090 / 5060 / 3060。
"""
from __future__ import annotations

import copy
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .config import apply_active_profile, save_config


def names(cfg: Dict[str, Any]) -> List[str]:
    return list((cfg.get("model_profiles") or {}).keys())


def active(cfg: Dict[str, Any]) -> str:
    return str(cfg.get("active_profile") or "A")


def get(cfg: Dict[str, Any], name: Optional[str] = None) -> Dict[str, Any]:
    name = str(name or active(cfg))
    return copy.deepcopy((cfg.get("model_profiles") or {}).get(name) or {})



def activate(cfg: Dict[str, Any], name: str, persist: bool = True) -> Dict[str, Any]:
    if name not in (cfg.get("model_profiles") or {}):
        raise ValueError(f"未知档位：{name}")
    apply_active_profile(cfg, name)
    if persist:
        save_config(cfg)
    return {"active": name, "llm": copy.deepcopy(cfg.get("llm") or {})}


def update(cfg: Dict[str, Any], name: str, patch: Dict[str, Any], persist: bool = True) -> Dict[str, Any]:
    if name not in (cfg.get("model_profiles") or {}):
        raise ValueError(f"未知档位：{name}")
    prof = cfg["model_profiles"][name]
    for key in ("label", "description", "base_url", "api_key", "model", "timeout",
                "require_api_key", "max_image_width", "models", "endpoints", "note"):
        if key in patch:
            prof[key] = copy.deepcopy(patch[key])
    if active(cfg) == name:
        apply_active_profile(cfg, name)
    if persist:
        save_config(cfg)
    return get(cfg, name)


def _models_url(base_url: str) -> str:
    base = str(base_url or "").rstrip("/")
    if base.endswith("/models"):
        return base
    return base + "/models"


def test_profile(cfg: Dict[str, Any], name: Optional[str] = None, timeout: float = 4.0) -> Dict[str, Any]:
    """GET /models，不发送任何用户数据。"""
    prof = get(cfg, name)
    if not prof:
        return {"ok": False, "error": "档位不存在"}
    results: List[Dict[str, Any]] = []
    endpoints = prof.get("endpoints") or {}
    if not endpoints:
        endpoints = {"default": {"base_url": prof.get("base_url"), "api_key": prof.get("api_key"),
                                 "model": prof.get("model")}}
    for task, ep in endpoints.items():
        url = _models_url(str(ep.get("base_url", "")))
        headers = {"Accept": "application/json"}
        if ep.get("api_key"):
            headers["Authorization"] = f"Bearer {ep.get('api_key')}"
        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(4096).decode("utf-8", "ignore")
            results.append({"task": task, "ok": True, "status": getattr(resp, "status", 200),
                            "url": url, "model": ep.get("model"), "body": body[:400]})
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")[:300]
            results.append({"task": task, "ok": False, "status": e.code, "url": url,
                            "model": ep.get("model"), "error": detail})
        except Exception as e:
            results.append({"task": task, "ok": False, "url": url,
                            "model": ep.get("model"), "error": str(e)})
    ok = all(x.get("ok") for x in results) if results else False
    return {"ok": ok, "profile": name or active(cfg), "label": prof.get("label"),
            "endpoints": results, "hint": "全部 /models 可访问才算健康；本地模型未启动时请跑 scripts/start_model_a/b.ps1"}
