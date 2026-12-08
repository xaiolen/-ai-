# -*- coding: utf-8 -*-
"""模型分层路由：纯规则判定，离线不联网。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import model_router as r  # noqa: E402


class TestRouteTask(unittest.TestCase):
    def test_simple_short_keeps_base(self):
        self.assertEqual(r.route_task("点击这个按钮"), "vision")

    def test_complex_keyword(self):
        self.assertEqual(r.route_task("提取商品价格"), r.COMPLEX_TASK)
        self.assertEqual(r.route_task("summarize the list"), r.COMPLEX_TASK)

    def test_replanned_complex(self):
        self.assertEqual(r.route_task("点击", replanned=True), r.COMPLEX_TASK)

    def test_fail_streak_complex(self):
        self.assertEqual(r.route_task("点击", fail_streak=1), r.COMPLEX_TASK)

    def test_long_prompt_complex(self):
        self.assertEqual(r.route_task("点击", prompt_len=61), r.COMPLEX_TASK)


class TestEndpointConfigured(unittest.TestCase):
    def test_configured(self):
        cfg = {"llm": {"endpoints": {"complex": {"base_url": "http://x", "model": "m"}}}}
        self.assertTrue(r.complex_endpoint_configured(cfg))

    def test_missing_model(self):
        cfg = {"llm": {"endpoints": {"complex": {"base_url": "http://x"}}}}
        self.assertFalse(r.complex_endpoint_configured(cfg))

    def test_empty(self):
        self.assertFalse(r.complex_endpoint_configured({}))


if __name__ == "__main__":
    unittest.main()
