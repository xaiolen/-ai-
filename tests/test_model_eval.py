# -*- coding: utf-8 -*-
"""模型评估：分位数取值纯函数，离线不触库。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import model_eval  # noqa: E402


class TestPct(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(model_eval._pct([], 0.5), 0.0)

    def test_median(self):
        self.assertEqual(model_eval._pct([1, 2, 3, 4, 5], 0.5), 3.0)

    def test_min_max(self):
        self.assertEqual(model_eval._pct([1, 2, 3, 4, 5], 0.0), 1.0)
        self.assertEqual(model_eval._pct([1, 2, 3, 4, 5], 1.0), 5.0)

    def test_unsorted(self):
        self.assertEqual(model_eval._pct([5, 1, 3], 0.5), 3.0)


if __name__ == "__main__":
    unittest.main()
