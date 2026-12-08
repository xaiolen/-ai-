# -*- coding: utf-8 -*-
"""选品大脑：空值/数字/JSON 清洗、模型黑名单、关闭态降级，纯本地。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_brain as sb  # noqa: E402


class TestBlank(unittest.TestCase):
    def test_blanks(self):
        for v in ("", "--", "-", "—", "n/a", "N/A", "null", "未识别"):
            self.assertTrue(sb._blank(v), v)

    def test_nonblank(self):
        self.assertFalse(sb._blank("12"))
        self.assertFalse(sb._blank("标题"))


class TestNumbers(unittest.TestCase):
    def test_thousands(self):
        self.assertEqual(sb._numbers_in("1,234 件"), [1234.0])

    def test_bool_excluded(self):
        self.assertEqual(sb._numbers_in(True), [])

    def test_allowed_aggregates(self):
        allowed = sb._allowed_numbers({"a": "10"}, ["20"], "30")
        self.assertEqual(allowed, {10.0, 20.0, 30.0})


class TestParseJson(unittest.TestCase):
    def test_extract_object(self):
        self.assertEqual(sb._parse_json('前缀 {"a": 1} 后缀'), {"a": 1})

    def test_dict_passthrough(self):
        self.assertEqual(sb._parse_json({"x": 2}), {"x": 2})

    def test_no_brace(self):
        self.assertIsNone(sb._parse_json("没有括号"))

    def test_invalid_json(self):
        self.assertIsNone(sb._parse_json("{bad"))


class TestBlacklist(unittest.TestCase):
    def test_lite(self):
        self.assertTrue(sb.blacklisted_model("qwen-lite"))

    def test_pro(self):
        self.assertTrue(sb.blacklisted_model("qwen-pro-7b"))

    def test_clean(self):
        self.assertFalse(sb.blacklisted_model("qwen3"))


class TestMissingCount(unittest.TestCase):
    def test_count(self):
        row = {"标题": "A", "店铺": "", "近7天销量": "--"}
        self.assertEqual(sb.SelectionBrain._missing_count(row, ["标题", "店铺", "近7天销量"]), 2)


class TestDegrade(unittest.TestCase):
    def setUp(self):
        self.brain = sb.SelectionBrain(cfg={})

    def test_unavailable(self):
        self.assertFalse(self.brain.available)

    def test_diagnose_fallback(self):
        out = self.brain.diagnose("榜单首屏", "MY", ["销量"], 5)
        self.assertEqual(out["verdict"], "unknown")

    def test_head_mapping_fallback(self):
        out = self.brain.propose_head_mapping(["销量"], [["12"]], "MY")
        self.assertEqual(out["mapping"], {})

    def test_fill_row_empty(self):
        self.assertEqual(self.brain.fill_list_row({"标题": "A"}, ["销量"], ["12"], "MY"), [])

    def test_fill_detail_empty(self):
        self.assertEqual(self.brain.fill_detail({"标题": "A"}, "详情正文", "MY"), [])


if __name__ == "__main__":
    unittest.main()
