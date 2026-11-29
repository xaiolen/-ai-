# -*- coding: utf-8 -*-
"""v2.0 链路自测：动作协议 → 5 个 CUA 节点 → 网关 → SDK。

不点击真实屏幕：节点里的鼠标/键盘调用全部替换为 no-op；
网关的节点调用使用 image_b64，执行分支不碰桌面。
"""
from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image

from xiaoying import action_protocol as ap
from xiaoying import ops
from xiaoying.config import load_config
from xiaoying.screen import Shot
from xiaoying.vision import OcrWord


PASS = []
FAIL = []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if detail and not cond else ""))


# ---------------------------------------------------------------- fake 环境
class FakeLLM:
    ready = True
    model = "fake-vl"

    def endpoint(self, task="chat"):
        return {"model": "fake", "base_url": "http://127.0.0.1:1/v1"}

    def ground(self, image, target, hint=""):
        return {"found": True, "x": 20, "y": 30, "w": 160, "h": 40, "label": target}

    def vision_json(self, image, prompt, system=None, max_tokens=1200, task="vision"):
        return {"rows": [{"标题": "测试商品", "价格": "RM 9.90", "销量": "10"}], "note": "fake"}

    def vision(self, image, prompt, system=None, max_tokens=1200, task="vision"):
        return "A1B2"

    def ask_yes_no(self, image, question):
        return True


class FakeOCR:
    available = True
    engine = "FakeOCR"

    def find(self, image, needle, exact=False):
        return OcrWord(str(needle), 20, 30, 80, 24, 90)

    def read(self, image, scale=2.0):
        return [OcrWord("日期", 20, 30, 80, 24, 90),
                OcrWord("2026-11-24", 120, 30, 100, 24, 90),
                OcrWord("已保存", 20, 80, 80, 24, 90)]

    def read_text(self, image):
        if image.width > 500:
            return "A1B2"
        return "日期 2026-11-24 已保存"


class FakeCtx:
    def __init__(self):
        self.cfg = load_config()
        self.llm = FakeLLM()
        self.ocr = FakeOCR()
        self.vars = {}
        self.assistant = None
        self.logs = []

    def log(self, msg, level="info"):
        self.logs.append((level, msg))

    def check(self):
        return None

    def shot(self, region=None):
        img = Image.new("RGB", (400, 300), "white")
        return Shot(img, 0, 0, 400, 300)

    def locate(self, shot, target, hint=""):
        return (60, 50, 260, 80)

    def find_word(self, shot, needle, exact=False):
        return self.ocr.find(shot.image, needle, exact=exact)


# ---------------------------------------------------------------- 动作协议
def test_action_protocol():
    a = ap.parse(json.dumps({"thought": "点搜索", "action": "click", "target_text": "搜索"}))
    check("动作解析 click", a["action"] == "click" and a["params"]["target_text"] == "搜索", str(a))
    b = ap.parse(json.dumps({"action": "input", "target_text": "关键词", "text": "车载支架"}))
    check("input 归一化为 type", b["action"] == "type" and b["params"]["text"] == "车载支架", str(b))
    c = ap.parse(json.dumps({"action": "hotkey", "keys": "ctrl+s"}))
    check("hotkey 字符串拆分", c["params"]["keys"] == ["ctrl", "s"], str(c))
    d = {"action": "click", "params": {"x": 1200, "y": 20}}
    errs = ap.validate(d)
    check("坐标越界被拒绝", bool(errs), str(errs))
    out = ap.execute({"action": "done", "params": {}, "answer": "完成"}, object(), None, dry_run=True)
    check("done 返回结果", out.get("status") == "success" and out.get("result") == "完成", str(out))
    out2 = ap.execute({"action": "click", "params": {"x": 10, "y": 20}}, object(), None, dry_run=True)
    check("dry_run 不点击", out2.get("status") == "success" and out2.get("method") == "dry_run", str(out2))


# ---------------------------------------------------------------- 5 个节点
def test_nodes():
    ctx = FakeCtx()
    old = (ops.inp.click, ops.inp.clear_field, ops.inp.type_text, ops.inp.key, ops.inp.drag)
    ops.inp.click = lambda *a, **k: None
    ops.inp.clear_field = lambda *a, **k: None
    ops.inp.type_text = lambda *a, **k: None
    ops.inp.key = lambda *a, **k: None
    ops.inp.drag = lambda *a, **k: None
    try:
        r = ops.run_pick_date(ctx, {"date": "2026-11-24", "anchor": "日期"})
        check("节点 pick_date", r.ok and r.data.get("date") == "2026-11-24", r.message)

        r = ops.run_extract_data(ctx, {"instruction": "提取商品", "keys": "标题,价格,销量"})
        check("节点 extract_data", r.ok and len(r.data.get("rows", [])) == 1, r.message)

        r = ops.run_fill_form(ctx, {"fields": "姓名=张三;电话=13800000000"})
        check("节点 fill_form", r.ok, r.message)

        r = ops.run_captcha(ctx, {"mode": "image", "anchor": "验证码", "length": "4"})
        check("节点 captcha", r.ok and r.data.get("code") == "A1B2", r.message)

        old_screen = ops._condition_screen
        ops._condition_screen = lambda ctx, shot: {"elements": [], "ocr_blocks": [], "colors": {},
                                                   "values": {}, "window": {}, "tree_ok": False}
        try:
            r = ops.run_condition(ctx, {"expression": "包含:已保存"})
            check("节点 condition", r.ok and r.data.get("matched") is True, r.message)
        finally:
            ops._condition_screen = old_screen
    finally:
        ops.inp.click, ops.inp.clear_field, ops.inp.type_text, ops.inp.key, ops.inp.drag = old


# ---------------------------------------------------------------- 网关 + SDK
def _get(url: str, token: str = "") -> dict:
    req = urllib.request.Request(url, headers={"X-Xiaoying-Token": token} if token else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(url: str, body: dict, token: str = "") -> dict:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Xiaoying-Token"] = token
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def _wait(url: str, timeout: float = 10.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            _get(url)
            return True
        except Exception:
            time.sleep(0.2)
    return False


def _b64_png() -> str:
    im = Image.new("RGB", (640, 400), "white")
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_gateway_sdk():
    cfg = load_config()
    cfg["model_profiles"]["A"]["endpoints"] = {
        "ground": {"base_url": "http://127.0.0.1:18080/v1", "api_key": "local", "model": "ui-tars-2b", "timeout": 10},
        "vision": {"base_url": "http://127.0.0.1:18081/v1", "api_key": "local", "model": "qwen2.5-vl-3b", "timeout": 10},
        "chat": {"base_url": "http://127.0.0.1:18081/v1", "api_key": "local", "model": "qwen2.5-vl-3b", "timeout": 10},
    }
    cfg["llm"]["endpoints"] = cfg["model_profiles"]["A"]["endpoints"]
    cfg["gateway"]["port"] = 18766
    cfg["gateway"]["allow_desktop_actions"] = True
    cfg["gateway"]["token_file"] = str(ROOT / "runtime" / "selftest_gateway_token.txt")
    cfg["_path"] = str(ROOT / "config.json")

    mocks = []
    for port, model in ((18080, "ui-tars-2b"), (18081, "qwen2.5-vl-3b")):
        p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "mock_model_server.py"),
                              "--port", str(port), "--model", model],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        mocks.append(p)
    try:
        if not (_wait("http://127.0.0.1:18080/v1/models") and _wait("http://127.0.0.1:18081/v1/models")):
            check("mock 模型端点可访问", False, "18080/18081 未起来")
            return
        check("mock 模型端点可访问", True)

        from xiaoying.gateway import GatewayServer
        srv = GatewayServer(cfg)
        url = srv.start()
        try:
            token = srv.token
            h = _get(url + "/api/health")
            check("网关 health", h.get("ok") and h.get("active_profile") == "A", str(h)[:300])
            p = _get(url + "/api/profiles")
            check("网关 profiles", "A" in p.get("profiles", {}) and p["profiles"]["A"]["endpoints"]["ground"]["api_key"] != "local",
                  str(p)[:300])
            t = _post(url + "/api/profiles/test", {"name": "A", "timeout": 2}, token)
            check("网关端点自检", t.get("ok") is True, str(t)[:400])
            g = _post(url + "/api/cua/ground", {"image_b64": _b64_png(), "target": "搜索框"}, token)
            check("网关 ground", g.get("ok") and g.get("box", {}).get("found"), str(g)[:300])
            e = _post(url + "/api/cua/extract", {"image_b64": _b64_png(), "instruction": "提取商品",
                                                 "keys": "标题,价格,销量"}, token)
            check("网关 extract", e.get("ok") and len(e.get("data", {}).get("rows", [])) >= 1, str(e)[:400])
            d = _post(url + "/api/cua/decide", {"image_b64": _b64_png(), "instruction": "完成任务"}, token)
            check("网关 decide", d.get("ok") and d.get("action", {}).get("action") == "done", str(d)[:300])
            a = _post(url + "/api/cua/action", {"action": {"action": "done", "result": "完成"}, "dry_run": False}, token)
            check("网关 action", a.get("ok"), str(a)[:300])
            n = _post(url + "/api/nodes/run", {"type": "extract_data", "params": {
                "instruction": "提取商品", "keys": "标题,价格,销量"}, "image_b64": _b64_png()}, token)
            check("网关节点 extract_data", n.get("ok") and len(n.get("data", {}).get("rows", [])) >= 1, str(n)[:400])
            nd = _post(url + "/api/nodes/run", {"type": "pick_date", "params": {"date": "+1"}, "dry_run": True}, token)
            check("网关节点 dry_run", nd.get("ok") and nd.get("dry_run"), str(nd)[:300])

            from xiaoying.sdk import XiaoyingClient
            c = XiaoyingClient(url, token_file=str(ROOT / "runtime" / "selftest_gateway_token.txt"))
            check("SDK health", c.health().get("ok"), "")
            check("SDK test_profile", c.test_profile("A").get("ok"), "")
            check("SDK extract_data", c.node("extract_data", {"instruction": "提取", "keys": "标题"},
                                              image_b64=_b64_png()).get("ok"), "")
            check("SDK condition(dry_run)", c.node("condition", {"expression": "包含:已保存"},
                                                   dry_run=True).get("ok"), "")
        finally:
            srv.stop()
    finally:
        for p in mocks:
            p.terminate()
        for p in mocks:
            try:
                p.wait(timeout=2)
            except Exception:
                p.kill()


def main() -> int:
    test_action_protocol()
    test_nodes()
    test_gateway_sdk()
    print(f"\n结果：{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
