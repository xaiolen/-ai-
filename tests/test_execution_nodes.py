# -*- coding: utf-8 -*-
"""execution_nodes：步骤归类、配置合并、节点键、变量清洗纯函数回归。

只覆盖不触节点网络、不写锁文件的规则函数；route/submit 依赖外部节点，不在本测内。
"""
import sys
import unittest
from types import SimpleNamespace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import execution_nodes as en


class DefaultsMergeTests(unittest.TestCase):
    def test_defaults_keys(self):
        d = en.defaults()
        self.assertIn("mode", d)
        self.assertIn("windows", d)
        self.assertIn("github", d)
        self.assertIn("concurrency", d)

    def test_merged_nested(self):
        merged = en.merged({"execution": {"windows": {"enabled": True}}})
        self.assertTrue(merged["windows"]["enabled"])
        self.assertEqual(merged["windows"]["url"], "")

    def test_merged_scalar_override(self):
        merged = en.merged({"execution": {"mode": "windows"}})
        self.assertEqual(merged["mode"], "windows")


class StepBlockTests(unittest.TestCase):
    def test_yingdao_block(self):
        step = SimpleNamespace(type="yingdao_run", params={"block": "win32.click"})
        self.assertEqual(en._step_block(step), "win32.click")

    def test_plain_type(self):
        step = SimpleNamespace(type="click_at", params={})
        self.assertEqual(en._step_block(step), "click_at")

    def test_exception_empty(self):
        self.assertEqual(en._step_block(object()), "")


class ClassifyStepTests(unittest.TestCase):
    def test_desktop_op(self):
        self.assertEqual(en.classify_step(SimpleNamespace(type="click_at", params={})), "windows")

    def test_cloud_op(self):
        self.assertEqual(en.classify_step(SimpleNamespace(type="browser_open", params={})), "cloud")

    def test_yingdao_desktop(self):
        step = SimpleNamespace(type="yingdao_run", params={"block": "win32.click"})
        self.assertEqual(en.classify_step(step), "windows")

    def test_yingdao_browser(self):
        step = SimpleNamespace(type="yingdao_run", params={"block": "web.open"})
        self.assertEqual(en.classify_step(step), "cloud")

    def test_yingdao_cloud(self):
        step = SimpleNamespace(type="yingdao_run", params={"block": "file.read"})
        self.assertEqual(en.classify_step(step), "pure")

    def test_yingdao_unknown_conservative(self):
        step = SimpleNamespace(type="yingdao_run", params={"block": "mystery.cmd"})
        self.assertEqual(en.classify_step(step), "windows")

    def test_unknown_plain_pure(self):
        self.assertEqual(en.classify_step(SimpleNamespace(type="some_other", params={})), "pure")


class NodeKeyTests(unittest.TestCase):
    def test_strip_trailing_slash(self):
        self.assertEqual(en._node_key("https://a.com/"), en._node_key("https://a.com"))

    def test_key_length(self):
        self.assertEqual(len(en._node_key("https://a.com")), 12)


class IsoTsTests(unittest.TestCase):
    def test_valid(self):
        self.assertGreater(en._iso_ts("2026-01-01T00:00:00Z"), 0)

    def test_invalid(self):
        self.assertEqual(en._iso_ts("not-a-time"), 0.0)


class SafeVarsTests(unittest.TestCase):
    def test_skip_dunder(self):
        self.assertEqual(en._safe_vars({"__secret": 1, "name": "x"}), {"name": "x"})

    def test_unserializable_to_str(self):
        out = en._safe_vars({"fn": lambda: 1})
        self.assertIsInstance(out["fn"], str)

    def test_serializable_kept(self):
        self.assertEqual(en._safe_vars({"n": 5}), {"n": 5})


if __name__ == "__main__":
    unittest.main()
