# -*- coding: utf-8 -*-
"""端点集中化：换端口只改一处，旧配置里的默认端口要自动跟着走。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import endpoints  # noqa: E402


class TestEndpoints(unittest.TestCase):
    def tearDown(self):
        endpoints.reset()

    def test_defaults(self):
        endpoints.reset()
        self.assertEqual(endpoints.ollama_port(), 11434)
        self.assertEqual(endpoints.ollama_netloc(), "127.0.0.1:11434")
        self.assertEqual(endpoints.ollama_base(),
                         "http://127.0.0.1:11434")
        self.assertEqual(endpoints.ollama_v1(),
                         "http://127.0.0.1:11434/v1")
        self.assertFalse(endpoints.describe()["changed_from_default"])

    def test_apply_custom_port(self):
        endpoints.apply({"endpoints": {"ollama_port": 11500, "a_model_port": 9090}})
        self.assertEqual(endpoints.ollama_v1(), "http://127.0.0.1:11500/v1")
        self.assertEqual(endpoints.a_model_v1(), "http://127.0.0.1:9090/v1")
        self.assertTrue(endpoints.describe()["changed_from_default"])

    def test_bad_port_falls_back(self):
        endpoints.apply({"endpoints": {"ollama_port": "abc"}})
        self.assertEqual(endpoints.ollama_port(), 11434)
        endpoints.apply({"endpoints": {"ollama_port": 99999}})
        self.assertEqual(endpoints.ollama_port(), 11434)

    def test_rewrite_only_default_ports(self):
        endpoints.apply({"endpoints": {"ollama_port": 11500}})
        self.assertEqual(endpoints.rewrite_local_url("http://127.0.0.1:11434/v1"),
                         "http://127.0.0.1:11500/v1")
        self.assertEqual(endpoints.rewrite_local_url("http://localhost:11434/api/tags"),
                         "http://localhost:11500/api/tags")
        # 用户自己填的端口不能动
        self.assertEqual(endpoints.rewrite_local_url("http://127.0.0.1:8000/v1"),
                         "http://127.0.0.1:8000/v1")
        # 非本机地址不能动
        self.assertEqual(endpoints.rewrite_local_url("https://api.volcengine.com/v1"),
                         "https://api.volcengine.com/v1")

    def test_rewrite_is_noop_at_defaults(self):
        endpoints.reset()
        url = "http://127.0.0.1:11434/v1"
        self.assertEqual(endpoints.rewrite_local_url(url), url)

    def test_config_load_migrates_old_profile(self):
        """老配置里写着 11434，改了 endpoints.ollama_port 后应当自动跟到新端口。"""
        from xiaoying import config as cfg_mod
        endpoints.reset()
        raw = {
            "endpoints": {"ollama_port": 11500},
            "model_profiles": {"B8": {"base_url": "http://127.0.0.1:11434/v1",
                                      "model": "qwen2.5vl:7b"}},
            "active_profile": "B8",
        }
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            Path(path).write_text(json.dumps(raw), encoding="utf-8")
            cfg = cfg_mod.load_config(path)
            self.assertIn("11500", cfg["model_profiles"]["B8"]["base_url"])
            self.assertIn("11500", cfg["llm"]["base_url"])
        finally:
            os.unlink(path)
            endpoints.reset()


if __name__ == "__main__":
    unittest.main()