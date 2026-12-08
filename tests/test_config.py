# -*- coding: utf-8 -*-
"""配置：字典深合并、类型守卫回落、档位选取，纯本地离线。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import config  # noqa: E402


class TestMerge(unittest.TestCase):
    def test_deep_merge(self):
        base = {"a": 1, "b": {"x": 1}}
        out = config._merge(base, {"b": {"y": 2}, "c": 3})
        self.assertEqual(out, {"a": 1, "b": {"x": 1, "y": 2}, "c": 3})
        self.assertEqual(base["b"], {"x": 1})  # 不改原字典

    def test_extra_none(self):
        self.assertEqual(config._merge({"a": 1}, None), {"a": 1})


class TestCoerce(unittest.TestCase):
    def test_type_fallback(self):
        notes = []
        default = {"n": 1, "flag": True, "s": "x"}
        raw = {"n": "xx", "flag": 1, "s": 5, "extra": 7}
        out = config._coerce_against_defaults(default, raw, "cfg", notes)
        self.assertEqual(out["n"], 1)
        self.assertTrue(out["flag"])
        self.assertEqual(out["s"], "x")
        self.assertEqual(out["extra"], 7)
        self.assertGreaterEqual(len(notes), 3)

    def test_raw_none_returns_default(self):
        notes = []
        out = config._coerce_against_defaults({"n": 1}, None, "cfg", notes)
        self.assertEqual(out, {"n": 1})

    def test_raw_not_dict(self):
        notes = []
        out = config._coerce_against_defaults({"n": 1}, "bad", "cfg", notes)
        self.assertEqual(out, {"n": 1})
        self.assertTrue(notes)


class TestPickProfile(unittest.TestCase):
    def test_active(self):
        cfg = {"active_profile": "B", "model_profiles": {"A": {"v": 1}, "B": {"v": 2}}}
        name, prof = config._pick_profile(cfg)
        self.assertEqual(name, "B")
        self.assertEqual(prof, {"v": 2})

    def test_unknown_falls_back(self):
        cfg = {"model_profiles": {"A": {"v": 1}, "B": {"v": 2}}}
        name, _ = config._pick_profile(cfg, "ZZ")
        self.assertEqual(name, "A")


if __name__ == "__main__":
    unittest.main()
