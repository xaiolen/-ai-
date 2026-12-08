# -*- coding: utf-8 -*-
"""ops 执行层：坐标/日期/字段/条件/变量替换纯函数回归。

只覆盖不构造 Ctx、不触截图/OCR/键鼠的规则函数；run_* 动作依赖运行上下文，不在本测内。
"""
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ops


class ParseRegionTests(unittest.TestCase):
    def test_full_returns_none(self):
        self.assertIsNone(ops.parse_region(None))
        self.assertIsNone(ops.parse_region("full"))
        self.assertIsNone(ops.parse_region("全屏"))
        self.assertIsNone(ops.parse_region("all"))

    def test_string_four(self):
        self.assertEqual(ops.parse_region("1,2,3,4"), (1, 2, 3, 4))

    def test_list_and_dict(self):
        self.assertEqual(ops.parse_region([1, 2, 3, 4]), (1, 2, 3, 4))
        self.assertEqual(ops.parse_region({"x": 1, "y": 2, "w": 3, "h": 4}), (1, 2, 3, 4))

    def test_invalid(self):
        self.assertIsNone(ops.parse_region("1,2"))
        self.assertIsNone(ops.parse_region("abc"))


class ResolveDateTests(unittest.TestCase):
    def test_today(self):
        self.assertEqual(ops.resolve_date("today"), date.today().strftime("%Y-%m-%d"))
        self.assertEqual(ops.resolve_date("今天"), date.today().strftime("%Y-%m-%d"))

    def test_tomorrow_yesterday(self):
        self.assertEqual(ops.resolve_date("明天"), (date.today() + timedelta(days=1)).strftime("%Y-%m-%d"))
        self.assertEqual(ops.resolve_date("昨天"), (date.today() - timedelta(days=1)).strftime("%Y-%m-%d"))

    def test_relative(self):
        self.assertEqual(ops.resolve_date("+3"), (date.today() + timedelta(days=3)).strftime("%Y-%m-%d"))

    def test_iso_passthrough(self):
        self.assertEqual(ops.resolve_date("2026-11-24"), "2026-11-24")

    def test_md_prefixed_year(self):
        out = ops.resolve_date("11-24")
        self.assertTrue(out.startswith(f"{date.today().year}-"))

    def test_unparsed_passthrough(self):
        self.assertEqual(ops.resolve_date("不是日期"), "不是日期")


class CenterTests(unittest.TestCase):
    def test_center(self):
        self.assertEqual(ops._center((0, 0, 10, 20)), (5, 10))


class ParseFieldsTests(unittest.TestCase):
    def test_dict(self):
        self.assertEqual(ops._parse_fields({"姓名": "张三"}), [("姓名", "张三")])

    def test_list_of_dict(self):
        self.assertEqual(ops._parse_fields([{"label": "电话", "value": "138"}]), [("电话", "138")])

    def test_string_separated(self):
        fields = ops._parse_fields("姓名=张三;电话：13800000000")
        self.assertEqual(fields, [("姓名", "张三"), ("电话", "13800000000")])

    def test_anonymous_segment(self):
        self.assertEqual(ops._parse_fields("备注"), [("备注", "")])


class FilterCodeTests(unittest.TestCase):
    def test_strip_non_alnum(self):
        self.assertEqual(ops._filter_code("A1！B2?"), "A1B2")

    def test_truncate(self):
        self.assertEqual(ops._filter_code("ABCDE", length=3), "ABC")


class EvalTextExprTests(unittest.TestCase):
    def test_contains(self):
        self.assertTrue(ops._eval_text_expr("今日美妆专场", "包含:美妆"))
        self.assertFalse(ops._eval_text_expr("今日美妆专场", "包含:手机"))

    def test_not_contains(self):
        self.assertTrue(ops._eval_text_expr("今日美妆专场", "不包含:手机"))
        self.assertFalse(ops._eval_text_expr("今日美妆专场", "不包含:美妆"))

    def test_regex(self):
        self.assertTrue(ops._eval_text_expr("订单12345", r"正则: \d{5}"))
        self.assertIsNone(ops._eval_text_expr("x", r"正则: ["))

    def test_empty(self):
        self.assertTrue(ops._eval_text_expr("   ", "为空"))
        self.assertFalse(ops._eval_text_expr("abc", "为空"))

    def test_unrecognized(self):
        self.assertIsNone(ops._eval_text_expr("abc", "随便什么"))


class SubstituteVarsTests(unittest.TestCase):
    def test_replace_defined(self):
        out = ops.substitute_vars({"url": "https://{{host}}/x"}, {"host": "a.com"})
        self.assertEqual(out["url"], "https://a.com/x")

    def test_undefined_kept(self):
        out = ops.substitute_vars({"url": "/{{nope}}"}, {})
        self.assertEqual(out["url"], "/{{nope}}")

    def test_non_string_passthrough(self):
        out = ops.substitute_vars({"n": 5}, {"n": 9})
        self.assertEqual(out["n"], 5)


if __name__ == "__main__":
    unittest.main()
