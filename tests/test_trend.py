# -*- coding: utf-8 -*-
"""类目趋势：数值清洗与环比方向，纯本地规则。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import trend  # noqa: E402


class TestNum(unittest.TestCase):
    def test_thousands(self):
        self.assertEqual(trend._num("1,234"), 1234.0)

    def test_blank_none(self):
        self.assertIsNone(trend._num(""))
        self.assertIsNone(trend._num(None))

    def test_dirty_none(self):
        self.assertIsNone(trend._num("abc"))


class TestDirection(unittest.TestCase):
    def test_up(self):
        self.assertEqual(trend._direction(5), "上升")

    def test_down(self):
        self.assertEqual(trend._direction(-3), "下降")

    def test_flat(self):
        self.assertEqual(trend._direction(0), "平稳")

    def test_unknown(self):
        self.assertEqual(trend._direction(None), "未知")
        self.assertEqual(trend._direction("x"), "未知")


if __name__ == "__main__":
    unittest.main()
