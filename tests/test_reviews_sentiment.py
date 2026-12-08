# -*- coding: utf-8 -*-
"""评论情感：主题命中与差评评级，纯本地规则。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import reviews_sentiment as rs  # noqa: E402


class TestTopics(unittest.TestCase):
    def test_quality_topic(self):
        self.assertIn("质量差", rs._topics_from_body("质量很差，容易坏"))

    def test_pack_topic(self):
        self.assertIn("包装差", rs._topics_from_body("包装破了压扁"))

    def test_no_topic(self):
        self.assertEqual(rs._topics_from_body("整体还可以"), [])


class TestRatingBad(unittest.TestCase):
    def test_low_rating(self):
        self.assertTrue(rs._rating_bad({"rating": 2}))

    def test_high_rating(self):
        self.assertFalse(rs._rating_bad({"rating": 4}))

    def test_dirty_rating(self):
        self.assertFalse(rs._rating_bad({"rating": "x"}))
        self.assertFalse(rs._rating_bad({}))


if __name__ == "__main__":
    unittest.main()
