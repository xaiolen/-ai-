# -*- coding: utf-8 -*-
"""条件判定纯规则：三态可判，非法表达式/操作符必须落 unknown，不得抛异常。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ai_condition  # noqa: E402

SCREEN = {
    "elements": [{"name": "搜索框", "control_id": "kw", "value": "T恤"}],
    "ocr_blocks": [{"text": "搜索结果页"}],
    "colors": {"btn": "#1f6feb"},
}


class TestEvaluate(unittest.TestCase):
    def test_element_exists_pass(self):
        res = ai_condition.evaluate(
            {"expr_type": "element_exists", "target": "搜索框", "operator": "exists"}, SCREEN)
        self.assertEqual(res["verdict"], "pass")

    def test_text_contains_pass(self):
        res = ai_condition.evaluate(
            {"expr_type": "text_contains", "target": "页", "operator": "contains",
             "expected": "搜索"}, SCREEN)
        self.assertEqual(res["verdict"], "pass")

    def test_text_empty_is_unknown(self):
        res = ai_condition.evaluate(
            {"expr_type": "text_contains", "target": "页", "operator": "contains",
             "expected": "x"}, {"elements": [], "ocr_blocks": []})
        self.assertEqual(res["verdict"], "unknown")

    def test_count_gt(self):
        res = ai_condition.evaluate(
            {"expr_type": "count", "target": "搜索框", "operator": "gt", "expected": 0}, SCREEN)
        self.assertEqual(res["verdict"], "pass")

    def test_unknown_operator_does_not_raise(self):
        res = ai_condition.evaluate(
            {"expr_type": "count", "target": "搜索框", "operator": "约等于", "expected": 1}, SCREEN)
        self.assertEqual(res["verdict"], "unknown")

    def test_unknown_expr_type_does_not_raise(self):
        res = ai_condition.evaluate(
            {"expr_type": "全息投影", "target": "x", "operator": "exists"}, SCREEN)
        self.assertEqual(res["verdict"], "unknown")

    def test_state_truthy(self):
        res = ai_condition.evaluate(
            {"expr_type": "state", "target": "搜索框", "operator": "truthy", "field": "value"}, SCREEN)
        self.assertEqual(res["verdict"], "pass")

    def test_garbage_assertion(self):
        res = ai_condition.evaluate(None, SCREEN)
        self.assertEqual(res["verdict"], "unknown")


if __name__ == "__main__":
    unittest.main()
