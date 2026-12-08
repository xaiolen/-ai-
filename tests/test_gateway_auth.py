# -*- coding: utf-8 -*-
"""网关鉴权：起一个真服务，用真 HTTP 请求验，不靠读代码猜。

覆盖三件必须成立的事：
1. 没有 token 一律进不来（不是"文件不存在就不校验"）；
2. 浏览器 eval 默认关，开着也必须是拿 token 才谈得上；
3. /api/profiles 这类会暴露端点信息的接口不再匿名可读。
"""
import json
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class GatewayFixture:
    def __init__(self, allow_eval: bool = False, allow_actions: bool = False):
        import tempfile
        from xiaoying.gateway import GatewayServer

        self.dir = Path(tempfile.mkdtemp(prefix="xy_gw_"))
        port = _free_port()
        cfg = {
            "_path": str(self.dir / "config.json"),
            "gateway": {
                "host": "127.0.0.1",
                "port": port,
                "token_file": "runtime/gateway_token.txt",
                "allow_desktop_actions": allow_actions,
                "allow_browser_eval": allow_eval,
            },
            "active_profile": "B8",
            "llm": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5vl:3b"},
        }
        self.server = GatewayServer(cfg)
        self.base = self.server.start()

    def token(self) -> str:
        return self.server.token

    def get(self, path: str, token: str = ""):
        req = urllib.request.Request(self.base + path)
        if token:
            req.add_header("X-Xiaoying-Token", token)
        try:
            # 本机回环请求；机器上同时跑着多个 python 时，5 秒会偶发超时，
            # 放宽到 15 秒只是给调度让路，校验逻辑一条没改。
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    def post(self, path: str, body: dict, token: str = ""):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Xiaoying-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    def close(self):
        self.server.stop()
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)


class TestGatewayAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = GatewayFixture(allow_eval=False)

    @classmethod
    def tearDownClass(cls):
        cls.fx.close()

    def test_token_file_is_created_automatically(self):
        """token 文件不存在时自动生成——不是"没文件就不校验"。"""
        path = self.fx.server.token_file
        self.assertTrue(path.exists(), "首次启动应自动生成 token 文件")
        self.assertTrue(self.fx.token(), "内存里必须有 token 才能校验")

    def test_post_without_token_is_401(self):
        code, data = self.fx.post("/api/browser/open", {"url": "https://example.com"})
        self.assertEqual(code, 401)
        self.assertFalse(data.get("ok"))

    def test_profiles_requires_token(self):
        code, _ = self.fx.get("/api/profiles")
        self.assertEqual(code, 401)
        code, data = self.fx.get("/api/profiles", self.fx.token())
        self.assertEqual(code, 200)
        self.assertIn("profiles", data)

    def test_health_stays_open_and_reports_real_version(self):
        from xiaoying import __version__

        code, data = self.fx.get("/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(data.get("version"), __version__)
        self.assertFalse(data["gateway"]["allow_browser_eval"])
        self.assertIn("token_file", data["gateway"])

    def test_eval_blocked_by_default(self):
        code, data = self.fx.post("/api/browser/eval", {"js": "1+1"}, self.fx.token())
        self.assertEqual(code, 403)
        self.assertIn("eval", data.get("error", ""))

    def test_eval_action_hidden_from_capabilities(self):
        _code, data = self.fx.get("/api/capabilities")
        self.assertNotIn("eval", data["capabilities"]["browser_actions"])


class TestGatewayEvalEnabled(unittest.TestCase):
    """显式打开 allow_browser_eval 时，capabilities 里才出现 eval。"""

    @classmethod
    def setUpClass(cls):
        cls.fx = GatewayFixture(allow_eval=True)

    @classmethod
    def tearDownClass(cls):
        cls.fx.close()

    def test_eval_listed_when_enabled(self):
        _code, data = self.fx.get("/api/capabilities")
        self.assertIn("eval", data["capabilities"]["browser_actions"])


class TestGatewayPortFallback(unittest.TestCase):
    """首选端口被占用时，网关应顺延到下一可用端口，而不是直接起不来。"""

    def test_port_falls_when_first_occupied(self):
        import tempfile
        from xiaoying.gateway import GatewayServer

        held = socket.socket()
        held.bind(("127.0.0.1", 0))
        first = held.getsockname()[1]
        d = Path(tempfile.mkdtemp(prefix="xy_gw_fb_"))
        cfg = {
            "_path": str(d / "config.json"),
            "gateway": {"host": "127.0.0.1", "port": first,
                        "token_file": "runtime/gateway_token.txt",
                        "allow_desktop_actions": False, "allow_browser_eval": False},
            "active_profile": "B8",
            "llm": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5vl:3b"},
        }
        srv = GatewayServer(cfg)
        base = srv.start()
        try:
            self.assertNotEqual(srv.port, first, "首选端口被占应顺延到下一可用端口")
            self.assertIn(str(srv.port), base, "返回地址应带真实顺延端口")
            with urllib.request.urlopen(base + "/api/health", timeout=10) as r:
                self.assertEqual(r.status, 200)
        finally:
            srv.stop()
            held.close()
            import shutil
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()