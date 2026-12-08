# -*- coding: utf-8 -*-
"""数据抽取：数字提取、幻觉比对、截断与触发判定，纯本地不调模型。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ai_extract as ax  # noqa: E402


class TestNumbersIn(unittest.TestCase):
    def test_thousands(self):
        self.assertEqual(ax.numbers_in("1,234.5"), [1234.5])

    def test_number_value(self):
        self.assertEqual(ax.numbers_in(5), [5.0])

    def test_bool_excluded(self):
        self.assertEqual(ax.numbers_in(True), [])

    def test_no_number(self):
        self.assertEqual(ax.numbers_in("无数字"), [])


class TestAllowedNumbers(unittest.TestCase):
    def test_includes_row_numbers_and_index(self):
        rows = [{"销量": "120", "GMV": "3000"}]
        allowed = ax.allowed_numbers(rows)
        self.assertIn(120.0, allowed)
        self.assertIn(3000.0, allowed)
        self.assertIn(1.0, allowed)  # 计数 / 行号


class TestHallucinations(unittest.TestCase):
    def test_allowed_clean(self):
        rows = [{"销量": "120", "GMV": "3000"}]
        allowed = ax.allowed_numbers(rows)
        self.assertEqual(ax.find_hallucinations(["GMV 3000，销量 120"], allowed), [])

    def test_out_of_table_bad(self):
        rows = [{"销量": "120"}]
        allowed = ax.allowed_numbers(rows)
        self.assertEqual(ax.find_hallucinations(["GMV 9999"], allowed), ["9999"])


class TestTruncate(unittest.TestCase):
    def test_keep_and_stats(self):
        rows = [{"a": "1"}, {"b": "2"}, {"c": "3"}]
        kept, stats = ax.truncate_rows(rows, keep=2)
        self.assertEqual(len(kept), 2)
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["kept"], 2)

    def test_empty_rate(self):
        rows = [{"a": "", "b": "未识别"}, {"c": "5"}]
        self.assertEqual(ax._empty_rate(rows), round(2 / 3, 3))


class TestNeedsAssistant(unittest.TestCase):
    def test_want_notes(self):
        self.assertTrue(ax.needs_assistant([], [], want_notes=True))

    def test_low_conf(self):
        self.assertTrue(ax.needs_assistant([], [], low_conf=True))

    def test_many_fields(self):
        self.assertTrue(ax.needs_assistant([], ["1", "2", "3", "4", "5", "6"]))

    def test_long_text(self):
        self.assertTrue(ax.needs_assistant([{"x": "长" * 45}], ["f"]))

    def test_clean_short(self):
        self.assertFalse(ax.needs_assistant([{"x": "12"}], ["f"]))


if __name__ == "__main__":
    unittest.main()
