# -*- coding: utf-8 -*-
"""采购价回填的命令行参数：纯数字商品ID 不能被当成价格。"""
import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "set_cost.py"
_spec = importlib.util.spec_from_file_location("set_cost_script", _PATH)
set_cost = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(set_cost)


class PickArgsTests(unittest.TestCase):
    def test_numeric_id_then_price(self):
        key, price = set_cost._pick_args(["1729123456789012345", "18.5"])
        self.assertEqual(key, "1729123456789012345")
        self.assertEqual(price, 18.5)

    def test_price_then_numeric_id(self):
        key, price = set_cost._pick_args(["18.5", "1729123456789012345"])
        self.assertEqual(key, "1729123456789012345")
        self.assertEqual(price, 18.5)

    def test_letter_id_with_integer_price(self):
        key, price = set_cost._pick_args(["1729abc", "20"])
        self.assertEqual(key, "1729abc")
        self.assertEqual(price, 20.0)

    def test_numeric_id_with_integer_price(self):
        key, price = set_cost._pick_args(["1729123456789012345", "20"])
        self.assertEqual(key, "1729123456789012345")
        self.assertEqual(price, 20.0)

    def test_missing_argument_is_reported(self):
        self.assertEqual(set_cost._pick_args(["1729abc"]), ("1729abc", None))


if __name__ == "__main__":
    unittest.main()