# -*- coding: utf-8 -*-
"""长期记忆纯逻辑：脱敏、抽词、同场景去重合并、命中打分排序；临时路径隔离。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import memory_store  # noqa: E402


class TestScrub(unittest.TestCase):
    def test_password_redacted(self):
        out = memory_store._scrub("密码=abc123")
        self.assertNotIn("abc123", out)
        self.assertIn("已脱敏", out)

    def test_token_redacted(self):
        out = memory_store._scrub("token=abcxyz9")
        self.assertNotIn("abcxyz9", out)

    def test_id_card_redacted(self):
        out = memory_store._scrub("身份证号 11010119900101123X")
        self.assertNotIn("11010119900101123X", out)

    def test_plain_text_kept(self):
        self.assertEqual(memory_store._scrub("  正常偏好  "), "正常偏好")


class TestKeywords(unittest.TestCase):
    def test_extract_cjk_and_filter_stopwords(self):
        kws = memory_store._keywords("这个 迪士尼 联名 短袖 怎么 选")
        self.assertIn("迪士尼", kws)
        self.assertIn("联名", kws)
        self.assertNotIn("这个", kws)
        self.assertNotIn("怎么", kws)


class TestLessons(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "runtime" / "tmp" / "mem_test.json"
        self.store = memory_store.MemoryStore(self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)

    def test_dedup_merge_same_scene(self):
        self.store.add_lesson("选品页", "优先看销量高的", query="销量")
        self.store.add_lesson("选品页", "优先看销量高的", query="销量")
        data = self.store._load()
        self.assertEqual(len(data["lessons"]), 1)
        self.assertEqual(data["lessons"][0]["count"], 2)

    def test_relevant_scores_and_orders(self):
        self.store.add_lesson("广告位", "广告流量占比高的谨慎跟", query="广告")
        self.store.add_lesson("标题", "标题含联名款转化好", query="标题")
        rel = self.store.relevant_lessons("广告流量", limit=4)
        self.assertTrue(rel)
        self.assertEqual(rel[0]["scene"], "广告位")

    def test_blank_conclusion_rejected(self):
        res = self.store.add_lesson("场景", "   ")
        self.assertFalse(res["ok"])

    def test_no_query_returns_recent(self):
        self.store.add_lesson("场景甲", "结论甲", ok=True)
        rel = self.store.relevant_lessons("", limit=4)
        self.assertEqual(len(rel), 1)


if __name__ == "__main__":
    unittest.main()
