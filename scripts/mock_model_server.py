# -*- coding: utf-8 -*-
r"""OpenAI 兼容 mock 模型服务，用于没有真实 GGUF/vLLM 时跑通全链路。

它不是「假装有模型」：只在 /v1/models、/v1/chat/completions 上返回结构化样例，
用来验证 5 个 CUA 节点、网关、SDK、动作协议和 UI 接线；真实模型接上后直接替换端点即可。

启动：
  py\python.exe scripts\mock_model_server.py --port 8080 --model ui-tars-2b
  py\python.exe scripts\mock_model_server.py --port 8081 --model qwen2.5-vl-3b
"""
from __future__ import annotations

import argparse
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _content(body: dict) -> tuple[str, bool]:
    text_parts = []
    has_image = False
    for m in body.get("messages") or []:
        c = m.get("content")
        if isinstance(c, str):
            text_parts.append(c)
        elif isinstance(c, list):
            for item in c:
                if item.get("type") == "text":
                    text_parts.append(str(item.get("text", "")))
                elif item.get("type") == "image_url":
                    has_image = True
    return "\n".join(text_parts), has_image


def _target(prompt: str) -> str:
    m = re.search(r"「(.+?)」", prompt)
    if m:
        return m.group(1)[:40]
    m = re.search(r"定位[：:]?\s*(\S{1,40})", prompt)
    return m.group(1) if m else "确定"


def decide(prompt: str) -> str:
    if "YES 或 NO" in prompt or "只回答 YES" in prompt:
        return "YES"
    if "验证码" in prompt and "只输出" in prompt:
        return "A1B2"
    if "\"rows\"" in prompt or "结构化数据" in prompt or "提取商品" in prompt:
        return json.dumps({"rows": [
            {"标题": "Mock 商品 A", "价格": "RM 19.90", "销量": "1,200"},
            {"标题": "Mock 商品 B", "价格": "RM 39.90", "销量": "860"},
        ], "note": "mock 数据，仅用于链路自测"}, ensure_ascii=False)
    if "动作 JSON" in prompt or "下一个动作" in prompt or "action" in prompt:
        return json.dumps({"thought": "mock：任务已完成", "action": "done",
                           "result": "mock 链路已完成"}, ensure_ascii=False)
    if "在这张屏幕截图里定位" in prompt or "\"found\"" in prompt:
        t = _target(prompt)
        return json.dumps({"found": True, "x": 100, "y": 120, "w": 160, "h": 36,
                           "label": t, "confidence": 0.92}, ensure_ascii=False)
    return "mock-ok"


class Handler(BaseHTTPRequestHandler):
    model = "mock-model"

    def log_message(self, fmt, *args):
        print(f"[mock:{self.model}] {fmt % args}")

    def _json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.rstrip("/") in ("/v1/models", "/models"):
            self._json(200, {"object": "list", "data": [
                {"id": self.model, "object": "model", "owned_by": "xiaoying-mock"}]})
        elif self.path.rstrip("/") in ("/health", "/v1/health"):
            self._json(200, {"status": "ok", "model": self.model, "mock": True})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path.rstrip("/") not in ("/v1/chat/completions", "/chat/completions"):
            self._json(404, {"error": "not found"})
            return
        n = int(self.headers.get("Content-Length", "0") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            self._json(400, {"error": "bad json"})
            return
        prompt, has_image = _content(body)
        content = decide(prompt)
        self._json(200, {
            "id": "chatcmpl-mock",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model") or self.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--model", default="mock-model")
    a = ap.parse_args()
    Handler.model = a.model
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"[mock] http://{a.host}:{a.port}/v1 model={a.model}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
