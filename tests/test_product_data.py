# -*- coding: utf-8 -*-
"""第三方商品规整：数值清洗、别名映射、去重、筛选、汇总，纯本地。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import product_data as pd  # noqa: E402

RAW = {"title": "测试商品", "shop": "店", "category": "服饰", "price": "25",
       "commission": "10", "sales_7d": "120", "gmv_7d": "3000", "creator_count": "5"}


class TestNum(unittest.TestCase):
    def test_wan(self):
        self.assertEqual(pd._num("1.2万"), 12000.0)

    def test_k(self):
        self.assertEqual(pd._num("3k"), 3000.0)

    def test_percent(self):
        self.assertEqual(pd._num("12%"), 12.0)

    def test_currency_symbol(self):
        self.assertEqual(pd._num("￥9.9"), 9.9)
        self.assertEqual(pd._num("RM10"), 10.0)

    def test_dirty_zero(self):
        self.assertEqual(pd._num(""), 0.0)
        self.assertEqual(pd._num("abc"), 0.0)


class TestPick(unittest.TestCase):
    def test_alias(self):
        self.assertEqual(pd._pick(RAW, "标题"), "测试商品")
        self.assertEqual(pd._pick(RAW, "售价下限"), "25")

    def test_case_insensitive(self):
        self.assertEqual(pd._pick({"ProductId": "p1"}, "商品ID"), "p1")


class TestNormalize(unittest.TestCase):
    def test_mapping(self):
        out = pd.normalize([RAW], platform="MY")
        self.assertEqual(len(out), 1)
        item = out[0]
        self.assertEqual(item["标题"], "测试商品")
        self.assertEqual(item["售价下限"], 25.0)
        self.assertEqual(item["佣金比例"], 10.0)
        self.assertEqual(item["近7天销量"], 120)
        self.assertEqual(item["近7天GMV"], 3000.0)

    def test_blank_title_skipped(self):
        self.assertEqual(pd.normalize([{"price": "10"}, {"title": ""}]), [])

    def test_fraction_commission_scaled(self):
        out = pd.normalize([{**RAW, "commission": "0.08"}])
        self.assertEqual(out[0]["佣金比例"], 8.0)


class TestDedupe(unittest.TestCase):
    def test_keep_higher_gmv(self):
        rows = [{"商品ID": "p1", "标题": "A", "近7天GMV": 100},
                {"商品ID": "p1", "标题": "A", "近7天GMV": 300},
                {"商品ID": "p2", "标题": "B", "近7天GMV": 50}]
        out = pd.dedupe(rows)
        self.assertEqual(len(out), 2)
        p1 = [r for r in out if r["商品ID"] == "p1"][0]
        self.assertEqual(p1["近7天GMV"], 300)


class TestFilterRows(unittest.TestCase):
    def test_keyword(self):
        rows = pd.normalize([{**RAW, "title": "连衣裙"}])
        self.assertEqual(len(pd.filter_rows(rows, keyword="连衣裙")), 1)
        self.assertEqual(len(pd.filter_rows(rows, keyword="手机")), 0)

    def test_commission_min(self):
        rows = pd.normalize([{**RAW, "commission": "10"}])
        self.assertEqual(len(pd.filter_rows(rows, commission_min=8)), 1)
        self.assertEqual(len(pd.filter_rows(rows, commission_min=12)), 0)

    def test_price_range(self):
        rows = pd.normalize([{**RAW, "price": "25"}])
        self.assertEqual(len(pd.filter_rows(rows, price_min=10, price_max=30)), 1)
        self.assertEqual(len(pd.filter_rows(rows, price_min=30)), 0)


class TestSummary(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(pd.summary([]), {"数量": 0})

    def test_aggregates(self):
        rows = pd.normalize([{**RAW, "price": "20", "gmv_7d": "1000"},
                             {**RAW, "title": "另一件", "price": "30", "gmv_7d": "2000"}])
        s = pd.summary(rows)
        self.assertEqual(s["数量"], 2)
        self.assertEqual(s["均价"], 25.0)
        self.assertEqual(s["近7天GMV合计"], 3000.0)


if __name__ == "__main__":
    unittest.main()
