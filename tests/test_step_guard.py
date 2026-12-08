# -*- coding: utf-8 -*-
"""步骤护栏：风险分级、硬黑名单、幂等键忽略参数、敏感字段脱敏。"""
import sys
import unittest
from types import SimpleNamespace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import step_guard  # noqa: E402


def _step(name="打开页面", params=None, stype="click"):
    return SimpleNamespace(type=stype, name=name, params=params or {}, id="s1")


class TestRiskLevel(unittest.TestCase):
    def test_high_word_is_high(self):
        self.assertEqual(step_guard.risk_level(_step("删除收藏夹")), "high")

    def test_normal_word_is_normal(self):
        self.assertEqual(step_guard.risk_level(_step("打开商品页")), "normal")

    def test_hard_block_is_true(self):
        self.assertTrue(step_guard.is_hard(_step("支付订单")))
        self.assertFalse(step_guard.is_hard(_step("查看详情")))

    def test_needs_confirm_hard(self):
        self.assertTrue(step_guard.needs_confirm(_step("提交订单")))
        self.assertFalse(step_guard.needs_confirm(_step("打开页面")))


class TestCanonicalParams(unittest.TestCase):
    def test_ignore_runtime_params(self):
        raw = {"标题": "T恤", "retries": 3, "debug": True, "idem_key": "x"}
        canon = step_guard.canonical_params(raw)
        self.assertIn("T恤", canon)
        self.assertNotIn("retries", canon)
        self.assertNotIn("debug", canon)


class TestRedact(unittest.TestCase):
    def test_secret_key_masked(self):
        out = step_guard.redact({"api_key": "abc123", "name": "x"})
        self.assertEqual(out["api_key"], "***")
        self.assertEqual(out["name"], "x")

    def test_nested_list_masked(self):
        out = step_guard.redact({"items": [{"token": "t1"}, {"v": 2}]})
        self.assertEqual(out["items"][0]["token"], "***")
        self.assertEqual(out["items"][1]["v"], 2)

    def test_plain_scalar_kept(self):
        self.assertEqual(step_guard.redact("普通文本"), "普通文本")
        self.assertIsNone(step_guard.redact(None))


class TestIdemWindow(unittest.TestCase):
    def test_high_default_300(self):
        self.assertEqual(step_guard.idem_window(_step("删除记录")), 300)

    def test_normal_default_0(self):
        self.assertEqual(step_guard.idem_window(_step("打开页面")), 0)

    def test_custom_seconds(self):
        self.assertEqual(step_guard.idem_window(_step("删除记录", {"idem_seconds": 60})), 60)


if __name__ == "__main__":
    unittest.main()
