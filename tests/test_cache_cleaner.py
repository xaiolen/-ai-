# -*- coding: utf-8 -*-
"""缓存清理：保留天数白名单判定纯函数回归。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import cache_cleaner as cc


class KeepDaysTests(unittest.TestCase):
    def test_default_when_none(self):
        self.assertEqual(cc._keep_days(None), cc.DEFAULT_KEEP_DAYS)

    def test_valid_choice_kept(self):
        self.assertEqual(cc._keep_days({"cache": {"keep_days": 7}}), 7)
        self.assertEqual(cc._keep_days({"cache": {"keep_days": 30}}), 30)

    def test_invalid_value_falls_back(self):
        self.assertEqual(cc._keep_days({"cache": {"keep_days": 3}}), cc.DEFAULT_KEEP_DAYS)
        self.assertEqual(cc._keep_days({"cache": {"keep_days": "abc"}}), cc.DEFAULT_KEEP_DAYS)


if __name__ == "__main__":
    unittest.main()
