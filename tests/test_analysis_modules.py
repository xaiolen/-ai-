# -*- coding: utf-8 -*-
"""生命周期 / 风险标签 / 去重聚类 / 趋势方向 / 评论词云 的纯函数回归。

默认不联网，全走可复现的本地规则路径。
跑法： py\\python.exe -m unittest discover -s tests -t .
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import (lifecycle, risk_tag, duplicate, trend, reviews_sentiment,  # noqa: E402
                      selection_pipeline)


class LifecycleTests(unittest.TestCase):
    def test_insufficient_data(self):
        self.assertEqual(lifecycle.stage_of({}), "数据不足")

    def test_stale_zero_sales(self):
        self.assertEqual(lifecycle.stage_of({"近7天销量": 0}), "滞销")

    def test_new_arrival(self):
        row = {"近7天销量": 5, "上架时间": "2026-12-01"}
        self.assertEqual(lifecycle.stage_of(row), "新品")

    def test_rising(self):
        row = {"近7天销量": 10, "近7天销量增量": 3, "排名变化": -2}
        self.assertEqual(lifecycle.stage_of(row), "上升")

    def test_declining(self):
        row = {"近7天销量": 10, "近7天销量增量": -2, "排名变化": 3}
        self.assertEqual(lifecycle.stage_of(row), "衰退")

    def test_mature(self):
        row = {"近7天销量": 10, "近7天销量增量": 0, "排名变化": 0}
        self.assertEqual(lifecycle.stage_of(row), "成熟")


class RiskTagTests(unittest.TestCase):
    def test_ip_risk(self):
        res = risk_tag.evaluate({"标题": "迪士尼 卡通联名 T恤"})
        self.assertIn("侵权嫌疑", res["tags"])
        self.assertEqual(res["level"], "risk")

    def test_fragile_watch(self):
        res = risk_tag.evaluate({"标题": "玻璃 玻璃杯 水杯"})
        self.assertIn("易碎", res["tags"])
        self.assertEqual(res["level"], "watch")

    def test_non_dict(self):
        res = risk_tag.evaluate(None)
        self.assertEqual(res["tags"], [])
        self.assertEqual(res["level"], "none")


class DuplicateTests(unittest.TestCase):
    def test_normalize_stops_punct(self):
        self.assertEqual(
            duplicate.normalize_title(" 新款-爆款 纯棉T恤!! "),
            duplicate.normalize_title("纯棉t恤"),
        )

    def test_similar_equal(self):
        self.assertTrue(duplicate.similar("纯棉短袖T恤", "纯棉短袖T恤"))

    def test_similar_unrelated(self):
        self.assertFalse(duplicate.similar("橡胶手套耐磨", "女士连衣裙碎花"))

    def test_find_groups_same_pid(self):
        rows = [
            {"_key": "a", "标题": "A 款上衣", "商品ID": "P1"},
            {"_key": "b", "标题": "A 款上衣 重复", "商品ID": "P1"},
            {"_key": "c", "标题": "完全不同的杯子", "商品ID": "P2"},
        ]
        groups = duplicate.find_groups(rows)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["members"]), 2)

    def test_guards_non_list_and_non_dict(self):
        for bad in (None, 0, -1, "abc", True, False, 10**9):
            self.assertEqual(duplicate.find_groups(bad), [])
        # 混入非字典元素时跳过，不抛异常
        rows = ["x", None, {"_key": "a", "标题": "杯子", "商品ID": "P1"}]
        self.assertEqual(duplicate.find_groups(rows), [])


class TrendDirectionTests(unittest.TestCase):
    def test_direction(self):
        self.assertEqual(trend._direction(3.0), "上升")
        self.assertEqual(trend._direction(-1.0), "下降")
        self.assertEqual(trend._direction(0.0), "平稳")
        self.assertEqual(trend._direction(None), "未知")
        self.assertEqual(trend._direction("abc"), "未知")


class ReviewsCloudTests(unittest.TestCase):
    def test_empty_rows(self):
        self.assertEqual(reviews_sentiment.bad_word_cloud([]), [])

    def test_bad_review_topic(self):
        rows = [{"rating": 1, "body": "质量差，容易坏，掉色严重"}]
        cloud = reviews_sentiment.bad_word_cloud(rows)
        words = [x["word"] for x in cloud]
        self.assertIn("质量差", words)

    def test_guards_non_list_and_non_dict(self):
        for bad in (None, 0, -1, "abc", True, False):
            self.assertEqual(reviews_sentiment.bad_word_cloud(bad), [])
        rows = ["x", None, {"rating": 1, "body": "质量差容易坏"}]
        cloud = reviews_sentiment.bad_word_cloud(rows)
        self.assertTrue(any(x["word"] == "质量差" for x in cloud))
        # sentiment_summary 同样对非标量入参兜底
        self.assertEqual(reviews_sentiment.sentiment_summary(None)["bad_cloud"], [])


class ClassifyReviewsTests(unittest.TestCase):
    def test_guards_non_list_and_non_dict(self):
        for bad in (None, 0, "abc", True, False):
            res = selection_pipeline.classify_reviews(bad)
            self.assertEqual(res["good"], 0)
            self.assertEqual(res["bad"], 0)
            self.assertEqual(res["total"], 0)
        rows = ["x", None, {"rating": 1, "body": "质量差"}, {"rating": 5, "body": "很好"}]
        res = selection_pipeline.classify_reviews(rows)
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["bad"], 1)
        self.assertEqual(res["good"], 1)


if __name__ == "__main__":
    unittest.main()
