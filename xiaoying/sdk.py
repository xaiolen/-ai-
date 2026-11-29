# -*- coding: utf-8 -*-
"""小莹 v2.0 Python SDK（标准库，无第三方依赖）。

用法：
    from xiaoying.sdk import XiaoyingClient
    c = XiaoyingClient()          # 自动读 runtime/gateway_token.txt
    print(c.health())
    c.activate("A")
    c.pick_date("2026-11-24", anchor="日期")
    c.extract_data("提取商品标题、价格、销量", keys="标题,价格,销量")
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional


class XiaoyingClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8766", token: Optional[str] = None,
                 token_file: Optional[str] = None, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if token is None:
            p = Path(token_file) if token_file else Path(__file__).resolve().parent.parent / "runtime" / "gateway_token.txt"
            try:
                token = p.read_text(encoding="utf-8").strip() if p.exists() else ""
                if token.startswith("enc:v1:"):
                    from . import secret_vault
                    token = secret_vault.unseal_text(token)
            except Exception:
                token = ""
        self.token = token or ""

    def _req(self, path: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self.base_url + path
        body = None
        headers = {"Accept": "application/json"}
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-Xiaoying-Token"] = self.token
        req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                out = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")
            raise RuntimeError(f"网关 {e.code}: {detail}") from e
        if not isinstance(out, dict):
            raise RuntimeError("网关返回不是 JSON 对象")
        return out

    # ------------------------------------------------------------ 基础
    def health(self) -> Dict[str, Any]:
        return self._req("/api/health")

    def profiles(self) -> Dict[str, Any]:
        return self._req("/api/profiles")

    def activate(self, name: str, persist: bool = True) -> Dict[str, Any]:
        return self._req("/api/profiles/activate", {"name": name, "persist": persist})

    def test_profile(self, name: Optional[str] = None, timeout: float = 4.0) -> Dict[str, Any]:
        return self._req("/api/profiles/test", {"name": name, "timeout": timeout})

    def update_profile(self, name: str, patch: Dict[str, Any], persist: bool = True) -> Dict[str, Any]:
        return self._req("/api/profiles/update", {"name": name, "patch": patch, "persist": persist})

    # ------------------------------------------------------------ CUA
    def ground(self, image_b64: str, target: str, hint: str = "") -> Dict[str, Any]:
        return self._req("/api/cua/ground", {"image_b64": image_b64, "target": target, "hint": hint})

    def extract(self, image_b64: str, instruction: str, keys: str = "") -> Dict[str, Any]:
        return self._req("/api/cua/extract", {"image_b64": image_b64, "instruction": instruction, "keys": keys})

    def decide(self, image_b64: str, instruction: str, history: Optional[list] = None) -> Dict[str, Any]:
        return self._req("/api/cua/decide", {"image_b64": image_b64, "instruction": instruction,
                                             "history": history or []})

    def action(self, action: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
        return self._req("/api/cua/action", {"action": action, "dry_run": dry_run})

    def cua_run(self, instruction: str, max_steps: int = 10) -> Dict[str, Any]:
        return self._req("/api/cua/run", {"instruction": instruction, "max_steps": max_steps})

    def ocr(self, image_b64: str) -> Dict[str, Any]:
        return self._req("/api/ocr", {"image_b64": image_b64})

    # ------------------------------------------------------------ 5 个节点
    def node(self, node_type: str, params: Dict[str, Any], dry_run: bool = False,
             image_b64: Optional[str] = None) -> Dict[str, Any]:
        return self._req("/api/nodes/run", {"type": node_type, "params": params,
                                            "dry_run": dry_run, "image_b64": image_b64})

    def pick_date(self, date: str = "+1", anchor: str = "日期", **kw) -> Dict[str, Any]:
        return self.node("pick_date", {"date": date, "anchor": anchor, **kw})

    def extract_data(self, instruction: str, keys: str = "", **kw) -> Dict[str, Any]:
        return self.node("extract_data", {"instruction": instruction, "keys": keys, **kw})

    def fill_form(self, fields: Any, **kw) -> Dict[str, Any]:
        return self.node("fill_form", {"fields": fields, **kw})

    def captcha(self, mode: str = "auto", anchor: str = "验证码", length: str = "4", **kw) -> Dict[str, Any]:
        return self.node("captcha", {"mode": mode, "anchor": anchor, "length": length, **kw})

    def condition(self, expression: str, mode: str = "auto", on_false: str = "continue", **kw) -> Dict[str, Any]:
        return self.node("condition", {"expression": expression, "mode": mode, "on_false": on_false, **kw})

    def custom(self, instruction: str, max_steps: int = 10, **kw) -> Dict[str, Any]:
        return self.node("xiaoying_ai", {"instruction": instruction, "max_steps": str(max_steps), **kw})

    def run_workflow(self, workflow: str, dry_run: bool = False) -> Dict[str, Any]:
        return self._req("/api/workflows/run", {"workflow": workflow, "dry_run": dry_run})
