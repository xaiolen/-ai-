# -*- coding: utf-8 -*-
"""店铺基线价格适配：币种归一、取值、打分、离带、只补空缺；纯本地不触库。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import shop_baseline as sb  # noqa: E402

PROF = {"ok": True, "aov": 100.0, "currency": "MYR", "shop": "店A",
        "country": "马来西亚", "cvr": 3.2, "price_min": 55.0, "price_max": 220.0,
        "scope": "today", "trend": {"ok": False}}


class TestCurrencyNormalize(unittest.TestCase):
    def test_alias(self):
        self.assertEqual(sb._norm_cur("RM"), "MYR")
        self.assertEqual(sb._norm_cur("rm"), "MYR")
        self.assertEqual(sb._norm_cur("¥"), "CNY")
        self.assertEqual(sb._norm_cur("$"), "USD")

    def test_unknown_kept(self):
        self.assertEqual(sb._norm_cur("XYZ"), "XYZ")


class TestRowPrice(unittest.TestCase):
    def test_price_field(self):
        self.assertEqual(sb._row_price({"价格": 22}), 22.0)
        self.assertEqual(sb._row_price({"售价": 19}), 19.0)

    def test_range_average(self):
        self.assertEqual(sb._row_price({"售价下限": 10, "售价上限": 30}), 20.0)

    def test_blank_zero(self):
        self.assertEqual(sb._row_price({}), 0.0)


class TestFit(unittest.TestCase):
    def test_matched_score_high(self):
        res = sb.fit(PROF, {"价格": 100, "币种": "MYR"})
        self.assertGreater(res["店铺适配"], 90.0)

    def test_mismatch_currency_note(self):
        res = sb.fit(PROF, {"价格": 100, "币种": "USD"})
        self.assertNotIn("店铺适配", res)
        self.assertIn("币种不一致", res["店铺适配说明"])

    def test_missing_price_empty(self):
        self.assertEqual(sb.fit(PROF, {}), {})

    def test_profile_not_ok_empty(self):
        self.assertEqual(sb.fit({"ok": False}, {"价格": 100}), {})


class TestOutOfBand(unittest.TestCase):
    def test_in_band(self):
        self.assertFalse(sb.out_of_band(PROF, {"价格": 100}))

    def test_too_low(self):
        self.assertTrue(sb.out_of_band(PROF, {"价格": 20}))

    def test_too_high(self):
        self.assertTrue(sb.out_of_band(PROF, {"价格": 400}))

    def test_mismatch_currency_unknown(self):
        self.assertIsNone(sb.out_of_band(PROF, {"价格": 100, "币种": "USD"}))


class TestApplyToCfg(unittest.TestCase):
    def test_fills_empty_band(self):
        out = sb.apply_to_cfg(PROF, {})
        self.assertEqual(out["price_min"], 55.0)
        self.assertEqual(out["price_max"], 220.0)

    def test_keeps_explicit(self):
        out = sb.apply_to_cfg(PROF, {"price_min": 10})
        self.assertEqual(out["price_min"], 10)
        self.assertEqual(out["price_max"], 220.0)

    def test_bad_profile_keeps_cfg(self):
        self.assertEqual(sb.apply_to_cfg({"ok": False}, {"price_min": 1}), {"price_min": 1})


class TestDescribe(unittest.TestCase):
    def test_no_data_message(self):
        s = sb.describe({"ok": False, "why": "no_shop_data"})
        self.assertIn("还没有真实店铺数据", s)

    def test_no_aov_message(self):
        s = sb.describe({"ok": False, "why": "no_aov"})
        self.assertIn("真实客单价取不到", s)

    def test_profile_ok(self):
        s = sb.describe(PROF)
        self.assertIn("客单价", s)


if __name__ == "__main__":
    unittest.main()
