# -*- coding: utf-8 -*-
"""本机端点集中定义：Ollama、A 档本地模型服务、网关、代理。

以前 127.0.0.1:11434 散在 27 处、:7890 散在 8 处、:8081 散在 8 处，
换端口要全仓搜、漏一处就"服务在跑但应用连不上"。现在只在这里写一次，
其余模块一律问它要；用户改端口只改 config.json 的 endpoints 段。

config.json:
    "endpoints": {"ollama_host": "127.0.0.1", "ollama_port": 11434, "a_model_port": 8081}
"""
from __future__ import annotations

import re
from typing import Any, Dict

# ---- 出厂默认（改端口改这里，别再改调用方）----
DEFAULT_OLLAMA_HOST = "127.0.0.1"
DEFAULT_OLLAMA_PORT = 11434
DEFAULT_A_MODEL_PORT = 8081      # A 档 GGUF 本地服务（OpenAI 兼容 /v1）
DEFAULT_GATEWAY_PORT = 8766
DEFAULT_PROXY_PORT = 7890        # 只是 UI 里的示例值，不参与实际连接

_STATE: Dict[str, Any] = {
    "ollama_host": DEFAULT_OLLAMA_HOST,
    "ollama_port": DEFAULT_OLLAMA_PORT,
    "a_model_port": DEFAULT_A_MODEL_PORT,
    "gateway_port": DEFAULT_GATEWAY_PORT,
    "applied": False,
}


def _port(value: Any, fallback: int) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return n if 1 <= n <= 65535 else fallback


def apply(cfg: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """把配置里的 endpoints 段读进来；重复调用幂等。

    返回本次生效的值，方便日志里写"当前 Ollama 端口 = x"。
    """
    ep = (cfg or {}).get("endpoints") or {}
    if not isinstance(ep, dict):
        ep = {}
    gw = (cfg or {}).get("gateway") or {}
    _STATE["ollama_host"] = str(ep.get("ollama_host") or DEFAULT_OLLAMA_HOST).strip() or DEFAULT_OLLAMA_HOST
    _STATE["ollama_port"] = _port(ep.get("ollama_port"), DEFAULT_OLLAMA_PORT)
    _STATE["a_model_port"] = _port(ep.get("a_model_port"), DEFAULT_A_MODEL_PORT)
    _STATE["gateway_port"] = _port(gw.get("port"), DEFAULT_GATEWAY_PORT)
    _STATE["applied"] = True
    return dict(_STATE)


def ollama_host() -> str:
    return str(_STATE["ollama_host"])


def ollama_port() -> int:
    return int(_STATE["ollama_port"])


def ollama_netloc() -> str:
    """`host:port`，给 OLLAMA_HOST 环境变量这类要裸 netloc 的地方。"""
    return f"{ollama_host()}:{ollama_port()}"


def ollama_base() -> str:
    """不带 /v1 的根地址，如 http://127.0.0.1:11434（/api/tags 用它）。"""
    return f"http://{ollama_netloc()}"


def ollama_v1() -> str:
    """OpenAI 兼容地址，如 http://127.0.0.1:11434/v1。"""
    return ollama_base() + "/v1"


def a_model_port() -> int:
    return int(_STATE["a_model_port"])


def a_model_base() -> str:
    return f"http://{ollama_host()}:{a_model_port()}"


def a_model_v1() -> str:
    return a_model_base() + "/v1"


def gateway_port() -> int:
    return int(_STATE["gateway_port"])


def is_loopback(url: str) -> bool:
    return str(url or "").startswith(("http://127.0.0.1", "http://localhost"))


_PORT_RE = re.compile(r"(https?://(?:127\.0\.0\.1|localhost)):(\d+)")


def rewrite_local_url(url: str) -> str:
    """把指向本机默认端口的地址改写成当前配置的端口。

    只动 127.0.0.1 / localhost 且端口等于出厂默认值的地址；
    用户手填的 8080、8000 之类一律不动 —— 那是他有意配的。
    """
    text = str(url or "")
    if not text:
        return text

    def _sub(m: "re.Match[str]") -> str:
        host, port = m.group(1), int(m.group(2))
        if port == DEFAULT_OLLAMA_PORT and ollama_port() != DEFAULT_OLLAMA_PORT:
            return f"{host}:{ollama_port()}"
        if port == DEFAULT_A_MODEL_PORT and a_model_port() != DEFAULT_A_MODEL_PORT:
            return f"{host}:{a_model_port()}"
        return m.group(0)

    return _PORT_RE.sub(_sub, text)


def describe() -> Dict[str, Any]:
    return {
        "ollama": ollama_base(),
        "a_model": a_model_base(),
        "gateway_port": gateway_port(),
        "changed_from_default": (ollama_port() != DEFAULT_OLLAMA_PORT
                                 or a_model_port() != DEFAULT_A_MODEL_PORT),
    }


def reset() -> None:
    """测试用：回到出厂默认。"""
    _STATE.update({"ollama_host": DEFAULT_OLLAMA_HOST, "ollama_port": DEFAULT_OLLAMA_PORT,
                   "a_model_port": DEFAULT_A_MODEL_PORT, "gateway_port": DEFAULT_GATEWAY_PORT,
                   "applied": False})