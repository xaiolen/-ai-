# -*- coding: utf-8 -*-
"""模型档位管理：纯字典/字符串操作，persist=False 不落盘。"""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import model_profiles as mp  # noqa: E402

TEMPLATE = {
    "active_profile": "A",
    "model_profiles": {
        "A": {"label": "档A", "base_url": "http://127.0.0.1:11434", "model": "qwen:3b"},
        "B": {"label": "档B", "base_url": "http://127.0.0.1:11435", "model": "qwen:7b"},
    },
}


class TestNamesActiveGet(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(TEMPLATE)

    def test_names(self):
        self.assertEqual(mp.names(self.cfg), ["A", "B"])

    def test_active_default(self):
        self.assertEqual(mp.active(self.cfg), "A")
        self.assertEqual(mp.active({}), "A")

    def test_get_deepcopy(self):
        g = mp.get(self.cfg, "A")
        g["model"] = "changed"
        self.assertEqual(mp.get(self.cfg, "A")["model"], "qwen:3b")

    def test_get_unknown_empty(self):
        self.assertEqual(mp.get(self.cfg, "ZZ"), {})


class TestActivate(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(TEMPLATE)

    def test_activate_ok(self):
        out = mp.activate(self.cfg, "B", persist=False)
        self.assertEqual(out["active"], "B")

    def test_activate_unknown_raises(self):
        with self.assertRaises(ValueError):
            mp.activate(self.cfg, "ZZ", persist=False)


class TestUpdate(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(TEMPLATE)

    def test_whitelist_fields(self):
        out = mp.update(self.cfg, "A", {"label": "新标签", "model": "qwen:4b"}, persist=False)
        self.assertEqual(out["label"], "新标签")
        self.assertEqual(out["model"], "qwen:4b")

    def test_unknown_rejected(self):
        with self.assertRaises(ValueError):
            mp.update(self.cfg, "ZZ", {}, persist=False)


class TestModelsUrl(unittest.TestCase):
    def test_append(self):
        self.assertEqual(mp._models_url("http://x:11434"), "http://x:11434/models")

    def test_strip_trailing(self):
        self.assertEqual(mp._models_url("http://x/"), "http://x/models")

    def test_already_has_models(self):
        self.assertEqual(mp._models_url("http://x/models"), "http://x/models")


if __name__ == "__main__":
    unittest.main()
