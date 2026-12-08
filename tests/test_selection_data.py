# -*- coding: utf-8 -*-
"""选品数据规则：数值清洗、版式取值、校验、利润估算、跟品判断，纯本地。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_data as sd  # noqa: E402


class TestNum(unittest.TestCase):
    def test_wan(self):
        self.assertEqual(sd.num("1.2万"), 12000.0)

    def test_yi_qian(self):
        self.assertEqual(sd.num("3亿"), 3e8)
        self.assertEqual(sd.num("5千"), 5000.0)

    def test_thousands(self):
        self.assertEqual(sd.num("1,234"), 1234.0)

    def test_placeholder_zero(self):
        self.assertEqual(sd.num("--"), 0.0)
        self.assertEqual(sd.num(""), 0.0)

    def test_pct(self):
        self.assertEqual(sd.pct("6.5%"), 6.5)
        self.assertEqual(sd.pct("120"), 120.0)

    def test_num_or_blank(self):
        self.assertIsNone(sd._num_or_blank("--"))
        self.assertEqual(sd._num_or_blank("12"), 12.0)


class TestLayoutExtract(unittest.TestCase):
    def test_value_after(self):
        self.assertEqual(sd.value_after(["销量", "120"], "销量"), "120")
        self.assertEqual(sd.value_after(["销量：120"], "销量"), "120")

    def test_value_before(self):
        self.assertEqual(sd.value_before(["120", "销量"], "销量"), "120")

    def test_metric_compat(self):
        self.assertEqual(sd.metric(["120", "销量"], "销量"), "120")

    def test_metric_pct_only_percent(self):
        self.assertEqual(sd.metric_pct(["6.5%", "佣金率"], "佣金率"), "6.5%")
        self.assertEqual(sd.metric_pct(["120", "佣金率"], "佣金率"), "")

    def test_metric_date(self):
        self.assertEqual(sd.metric_date(["2026-09-07", "上架时间"], "上架时间"), "2026-09-07")


class TestSplitPrice(unittest.TestCase):
    def test_range(self):
        self.assertEqual(sd._split_price("RM 12.90 - 18.50"), (12.9, 18.5))

    def test_single(self):
        self.assertEqual(sd._split_price("12.9"), (12.9, 12.9))


class TestProfitCfg(unittest.TestCase):
    def test_ratio_value(self):
        self.assertEqual(sd._ratio_value("18", 0.2), 0.18)
        self.assertEqual(sd._ratio_value("0.18", 0.2), 0.18)
        self.assertEqual(sd._ratio_value("150", 0.2), 1.0)
        self.assertEqual(sd._ratio_value("x", 0.2), 0.2)

    def test_money_value(self):
        self.assertEqual(sd._money_value("6.5", 0.0), 6.5)
        self.assertEqual(sd._money_value("-3", 0.0), 0.0)

    def test_normalize_cfg(self):
        out = sd.normalize_profit_cfg({"enabled": True, "platform_rate": "8"})
        self.assertTrue(out["enabled"])
        self.assertEqual(out["platform_rate"], 0.08)


class TestValidateRow(unittest.TestCase):
    def test_s7_over_total_blanked(self):
        row = {"近7天销量": 300, "总销量": 100, "标题": "A"}
        sd.validate_row(row)
        self.assertEqual(row["近7天销量"], "")
        self.assertEqual(row["数据可信度"], "低")

    def test_reverse_price(self):
        row = {"售价下限": 30, "售价上限": 20, "标题": "A"}
        sd.validate_row(row)
        self.assertEqual(row["售价下限"], "")
        self.assertIn("价格区间反向", row["数据校验"])

    def test_missing_title_warns(self):
        row = {"标题": ""}
        sd.validate_row(row)
        self.assertIn("标题为空", row["数据校验"])


class TestEstimateProfit(unittest.TestCase):
    def test_no_price_not_estimated(self):
        out = sd.estimate_profit({"售价下限": 0})
        self.assertFalse(out["可估算"])
        self.assertIn("缺失", out["利润口径"])

    def test_with_price(self):
        out = sd.estimate_profit({"售价下限": 30, "佣金比例": 10})
        self.assertTrue(out["可估算"])
        self.assertIsInstance(out["估算净利率"], float)


class TestAiJudge(unittest.TestCase):
    def test_empty_pending_detail(self):
        out = sd.ai_judge({})
        self.assertEqual(out["跟品建议"], "先补详情")

    def test_full_row_scores(self):
        row = {"近7天销量": 500, "近7天销售额": 8000, "总销量": 2000, "总销售额": 30000,
               "佣金比例": 12, "售价下限": 30, "售价上限": 40, "关联达人": 80,
               "商品卡占比": 50, "视频占比": 20, "商品简介": "好货", "SKU数": 5}
        out = sd.ai_judge(row)
        self.assertIsInstance(out["AI分"], float)
        self.assertIn(out["AI等级"], ("A", "B", "C", "D"))
        self.assertNotEqual(out["跟品建议"], "")


if __name__ == "__main__":
    unittest.main()
