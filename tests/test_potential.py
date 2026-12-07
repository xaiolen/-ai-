# -*- coding: utf-8 -*-
"""五维潜力和解：缺数据就缺，不许补 0，不许编理由。"""
import datetime as dt
import unittest

from xiaoying import potential

TODAY = dt.date(2026, 12, 7)

FULL = {
    "近7天销量": 1200, "佣金比例": 18, "售价下限": 39.9, "售价上限": 59.9,
    "商品卡占比": 45, "视频占比": 20, "广告流量占比": 5,
    "关联达人": 60, "上架时间": "2026-10-01",
}


class SubscoreTests(unittest.TestCase):
    def test_full_row_scores_all_five(self):
        parts = potential.subscores(FULL, TODAY)
        self.assertEqual([p["维度"] for p in parts], ["需求", "利润", "流量", "竞争", "可持续"])
        self.assertTrue(all(p["得分"] is not None for p in parts))

    def test_empty_row_scores_nothing(self):
        parts = potential.subscores({}, TODAY)
        self.assertEqual([p["得分"] for p in parts], [None] * 5)
        self.assertEqual([p["缺失"] for p in parts],
                         ["近7天销量", "佣金比例", "商品卡占比", "关联达人", "上架时间"])

    def test_no_zero_filling_for_missing_commission(self):
        row = {k: v for k, v in FULL.items() if k != "佣金比例"}
        profit = [p for p in potential.subscores(row, TODAY) if p["维度"] == "利润"][0]
        self.assertIsNone(profit["得分"])
        self.assertIn("佣金", profit["依据"])

    def test_ad_traffic_is_penalised(self):
        low_ad = dict(FULL, 广告流量占比=0)
        high_ad = dict(FULL, 广告流量占比=40)
        get = lambda r: [p for p in potential.subscores(r, TODAY) if p["维度"] == "流量"][0]["得分"]
        self.assertGreater(get(low_ad), get(high_ad))

    def test_competition_grows_with_creators(self):
        few = dict(FULL, 关联达人=50)
        many = dict(FULL, 关联达人=5000)
        get = lambda r: [p for p in potential.subscores(r, TODAY) if p["维度"] == "竞争"][0]["得分"]
        self.assertGreater(get(few), get(many))

    def test_launch_date_in_future_is_rejected(self):
        row = dict(FULL, 上架时间="2027-01-01")
        sus = [p for p in potential.subscores(row, TODAY) if p["维度"] == "可持续"][0]
        self.assertIsNone(sus["得分"])
        self.assertIn("可疑", sus["依据"])

    def test_bad_launch_text_is_not_guessed(self):
        row = dict(FULL, 上架时间="上周")
        sus = [p for p in potential.subscores(row, TODAY) if p["维度"] == "可持续"][0]
        self.assertIsNone(sus["得分"])


class TotalTests(unittest.TestCase):
    def test_total_renormalises_over_available_weights(self):
        parts = potential.subscores(FULL, TODAY)
        score, missing = potential.total(parts)
        self.assertIsNotNone(score)
        self.assertLessEqual(score, 100.0)
        self.assertEqual(missing, [])

    def test_total_does_not_drop_missing_to_zero(self):
        # 只有「需求」有数据时，总分应等于需求分，而不是被其它缺失维度拉低。
        parts = potential.subscores({"近7天销量": 900}, TODAY)
        score, missing = potential.total(parts)
        demand = [p for p in parts if p["维度"] == "需求"][0]["得分"]
        self.assertAlmostEqual(score, demand, places=1)
        self.assertIn("利润", missing)

    def test_total_is_none_when_nothing_scored(self):
        score, missing = potential.total(potential.subscores({}, TODAY))
        self.assertIsNone(score)
        self.assertEqual(len(missing), 5)


class ExplainTests(unittest.TestCase):
    def test_reasons_are_numbers_not_slogans(self):
        data = potential.explain(FULL, TODAY)
        self.assertTrue(data["理由"])
        self.assertLessEqual(len(data["理由"]), 3)
        joined = "".join(data["理由"])
        self.assertRegex(joined, r"\d")

    def test_empty_row_says_complete_detail_first(self):
        data = potential.explain({}, TODAY)
        self.assertEqual(data["建议"], "先补详情")
        self.assertIn("先补详情", data["理由文本"])
        self.assertEqual(len(data["缺失维度"]), 5)

    def test_risk_flags_missing_freight(self):
        data = potential.explain(FULL, TODAY)
        self.assertTrue(any("运费" in r for r in data["风险"]))

    def test_source_is_reported_not_invented(self):
        self.assertEqual(potential.explain({}, TODAY)["出处"], "无商品链接")
        row = dict(FULL, 商品链接="https://www.tiktok.com/view/product/1")
        self.assertEqual(potential.explain(row, TODAY)["出处"], row["商品链接"])

    def test_single_dimension_is_not_enough_to_judge(self):
        data = potential.explain({"近7天销量": 5000}, TODAY)
        self.assertEqual(data["建议"], "先补详情")

    def test_brief_marks_missing_dimensions(self):
        text = potential.brief({}, TODAY)
        self.assertIn("缺", text)
        self.assertIn("先补详情", text)


class IntegrationTests(unittest.TestCase):
    def test_ai_judge_uses_breakdown_without_losing_verdict(self):
        from xiaoying import selection_data
        row = selection_data.normalize_row(dict(FULL), "fastmoss")
        judged = selection_data.ai_judge(row)
        self.assertIn("五维", judged["AI评分口径"])
        self.assertTrue(judged["跟品建议"])
        self.assertTrue(judged["跟品理由"])

    def test_ai_judge_still_says_fill_detail_when_empty(self):
        from xiaoying import selection_data
        judged = selection_data.ai_judge(selection_data.normalize_row({}, "fastmoss"))
        self.assertEqual(judged["跟品建议"], "先补详情")


if __name__ == "__main__":
    unittest.main()