"""眼睛：页面结构指纹 + 值级校验。

这两件事是配套的：结构变了但值看着正常，人眼发现不了；
只有把"表头变了"和"这个值不可能是真的"都判出来，才不会把隔壁列的数当真数据。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from xiaoying import page_eye  # noqa: E402


class HeadDiffTest(unittest.TestCase):
    def test_same_heads_not_changed(self):
        info = page_eye.diff_heads(["商品", "店铺", "销量"], ["商品", "店铺", "销量"])
        self.assertFalse(info["changed"])

    def test_added_and_removed(self):
        info = page_eye.diff_heads(["商品", "店铺", "销量"], ["商品", "店铺", "销量", "佣金"])
        self.assertIn("佣金", info["added"])
        self.assertTrue(info["changed"])

    def test_moved_column(self):
        info = page_eye.diff_heads(["商品", "销量", "店铺"], ["商品", "店铺", "销量"])
        self.assertTrue(info["moved"])
        self.assertTrue(info["changed"])

    def test_describe_is_readable(self):
        info = page_eye.diff_heads(["商品", "店铺"], ["商品", "店铺", "佣金"])
        self.assertIn("佣金", page_eye.describe(info))


class RowCheckTest(unittest.TestCase):
    def test_bad_launch_time_is_cleared(self):
        row = {"上架时间": "4840"}
        bad = page_eye.check_row(row)
        self.assertEqual(row["上架时间"], "")
        self.assertEqual(bad[0]["field"], "上架时间")

    def test_good_launch_time_kept(self):
        row = {"上架时间": "2026-09-07 15:09:08"}
        self.assertEqual(page_eye.check_row(row), [])
        self.assertEqual(row["上架时间"], "2026-09-07 15:09:08")

    def test_commission_over_100_cleared(self):
        row = {"佣金比例": 6000.0}
        page_eye.check_row(row)
        self.assertEqual(row["佣金比例"], "")

    def test_commission_in_range_kept(self):
        row = {"佣金比例": 8.0}
        page_eye.check_row(row)
        self.assertEqual(row["佣金比例"], 8.0)

    def test_seven_day_over_total_clears_total(self):
        row = {"近7天销量": 17700, "总销量": 1000}
        page_eye.check_row(row)
        self.assertEqual(row["总销量"], "")
        self.assertEqual(row["近7天销量"], 17700)

    def test_empty_values_not_touched(self):
        row = {"上架时间": "", "佣金比例": "", "总销量": ""}
        self.assertEqual(page_eye.check_row(row), [])

    def test_new_ratio_field_over_100_cleared(self):
        for key in ("视频占比", "直播占比", "广告流量占比", "成交占比可信"):
            row = {key: 120.0}
            page_eye.check_row(row)
            self.assertEqual(row[key], "")

    def test_rating_over_5_cleared(self):
        row = {"评分": 4.9}
        self.assertEqual(page_eye.check_row(row), [])
        row = {"评分": 9.8}
        bad = page_eye.check_row(row)
        self.assertEqual(row["评分"], "")
        self.assertEqual(bad[0]["field"], "评分")

    def test_negative_count_cleared(self):
        for key in ("评论数", "库存", "视频数"):
            row = {key: -3}
            page_eye.check_row(row)
            self.assertEqual(row[key], "")


if __name__ == "__main__":
    unittest.main()