# -*- coding: utf-8 -*-
"""操作标准库：表格行数值清洗与商品行解析，纯本地离线。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ops  # noqa: F401 先加载以打破 ops/ops_std 循环引用
from xiaoying import ops_std as osd  # noqa: E402

CELLS = [
    "连衣裙 售价：RM 29.90 - 39.90 女装 4.8 佣金比例：12%",
    "美衣阁 店铺销量：1200",
    "8", "500", "15000", "2000", "40000", "60",
]


class TestNum(unittest.TestCase):
    def test_wan(self):
        self.assertEqual(osd._num("1.2万"), 12000.0)

    def test_yi(self):
        self.assertEqual(osd._num("3亿"), 3e8)

    def test_currency_strip(self):
        self.assertEqual(osd._num("RM10"), 10.0)

    def test_dirty_zero(self):
        self.assertEqual(osd._num("abc"), 0.0)


class TestCellNum(unittest.TestCase):
    def test_placeholder_none(self):
        self.assertIsNone(osd._cell_num(""))
        self.assertIsNone(osd._cell_num("--"))
        self.assertIsNone(osd._cell_num("暂无"))

    def test_value(self):
        self.assertEqual(osd._cell_num("120"), 120.0)


class TestParseProductRow(unittest.TestCase):
    def test_fields(self):
        row = osd._parse_product_row(CELLS)
        self.assertEqual(row["标题"], "连衣裙")
        self.assertEqual(row["售价下限"], 29.9)
        self.assertEqual(row["售价上限"], 39.9)
        self.assertEqual(row["佣金比例"], 12.0)
        self.assertEqual(row["评分"], 4.8)
        self.assertEqual(row["类目"], "女装")
        self.assertEqual(row["店铺"], "美衣阁")
        self.assertEqual(row["店铺销量"], 1200)
        self.assertEqual(row["近7天销量"], 500)
        self.assertEqual(row["近7天销售额"], 15000.0)
        self.assertEqual(row["关联达人数"], 60)

    def test_derived(self):
        row = osd._parse_product_row(CELLS)
        self.assertEqual(row["单件佣金估算"], 3.59)
        self.assertEqual(row["近7天佣金池估算"], 1795.0)
        self.assertIsInstance(row["选品分"], float)


if __name__ == "__main__":
    unittest.main()
