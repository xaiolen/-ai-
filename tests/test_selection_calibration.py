# -*- coding: utf-8 -*-
"""选品校准纯口径：数值兜底、平台键、特征向量、成功标签、sigmoid/auc；不触结果库。"""
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_calibration as cal  # noqa: E402


class TestNum(unittest.TestCase):
    def test_plain_number(self):
        self.assertEqual(cal._num(5.5), 5.5)
        self.assertEqual(cal._num("1,234"), 1234.0)

    def test_blank_placeholders_zero(self):
        for v in (None, "", "--", "-", "—", "N/A", "n/a", "abc"):
            self.assertEqual(cal._num(v), 0.0, v)


class TestPlatformKey(unittest.TestCase):
    def test_zhenghe(self):
        self.assertEqual(cal._platform_key("郑和"), "zhenghe")
        self.assertEqual(cal._platform_key("zhenghe"), "zhenghe")

    def test_fastmoss_default(self):
        self.assertEqual(cal._platform_key("fastmoss"), "fastmoss")
        self.assertEqual(cal._platform_key(""), "fastmoss")


class TestFeatureVector(unittest.TestCase):
    def test_empty_row_all_zero(self):
        vec = cal.feature_vector({})
        self.assertEqual(len(vec), len(cal.FEATURE_NAMES))
        self.assertTrue(all(abs(v) < 1e-9 for v in vec))

    def test_sales_log_and_ratio(self):
        row = {"近7天销量": 100, "佣金比例": 20, "商品卡占比": 30, "视频占比": 10}
        vec = cal.feature_vector(row)
        self.assertAlmostEqual(vec[0], math.log1p(100), places=4)
        self.assertEqual(vec[2], 20.0)
        self.assertAlmostEqual(vec[5], 0.4, places=4)


class TestLabelSuccess(unittest.TestCase):
    def test_profit_wins_for_non_negative_label(self):
        self.assertEqual(cal.label_success("值得跟", profit=12.0), 1)
        self.assertEqual(cal.label_success("值得跟", profit=-3.0), 0)

    def test_negative_label_takes_priority(self):
        # 既有口径：负标签优先于利润回填
        self.assertEqual(cal.label_success("亏损", profit=12.0), 0)

    def test_label_without_profit(self):
        self.assertEqual(cal.label_success("值得跟"), 1)
        self.assertEqual(cal.label_success("出单好"), 1)
        self.assertEqual(cal.label_success("亏损"), 0)
        self.assertEqual(cal.label_success("一般"), 0)
        self.assertEqual(cal.label_success(""), 0)

    def test_dirty_profit_falls_back_to_label(self):
        self.assertEqual(cal.label_success("值得跟", profit="坏值"), 1)


class TestSigmoid(unittest.TestCase):
    def test_midpoint(self):
        self.assertAlmostEqual(cal._sigmoid(0.0), 0.5, places=6)

    def test_bounds(self):
        self.assertGreater(cal._sigmoid(50.0), 0.999)
        self.assertLess(cal._sigmoid(-50.0), 0.001)


class TestAuc(unittest.TestCase):
    def test_good_ranking(self):
        self.assertEqual(cal._auc([1, 0], [0.8, 0.3]), 1.0)

    def test_bad_ranking(self):
        self.assertEqual(cal._auc([1, 0], [0.2, 0.7]), 0.0)

    def test_single_class_zero(self):
        self.assertEqual(cal._auc([1, 1], [0.8, 0.6]), 0.0)


if __name__ == "__main__":
    unittest.main()
