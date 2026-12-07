# -*- coding: utf-8 -*-
"""严格出处模式：默认关，开了才拦；只拦「认不出是什么商品」的行。"""
import unittest
from unittest import mock

from xiaoying import data_source


class StrictGateConfigTests(unittest.TestCase):
    def test_default_is_off(self):
        with mock.patch("xiaoying.config.load_config", return_value={}):
            self.assertFalse(data_source.strict_gate())

    def test_explicit_true_turns_on(self):
        cfg = {"data_source": {"strict_gate": True}}
        with mock.patch("xiaoying.config.load_config", return_value=cfg):
            self.assertTrue(data_source.strict_gate())

    def test_string_forms(self):
        for text, expect in (("on", True), ("yes", True), ("0", False), ("", False)):
            cfg = {"data_source": {"strict_gate": text}}
            with mock.patch("xiaoying.config.load_config", return_value=cfg):
                self.assertEqual(data_source.strict_gate(), expect)

    def test_config_error_means_off(self):
        with mock.patch("xiaoying.config.load_config", side_effect=RuntimeError("bad")):
            self.assertFalse(data_source.strict_gate())


class ShouldBlockTests(unittest.TestCase):
    def test_good_row_never_blocked(self):
        blocked, why = data_source.should_block(
            {"平台": "FastMoss", "商品ID": "1", "抓取时间": "2026-12-07 10:00:00"})
        self.assertFalse(blocked)
        self.assertEqual(why, "")

    def test_row_without_id_but_with_title_is_kept(self):
        blocked, why = data_source.should_block({"平台": "FastMoss", "标题": "指甲刀"})
        self.assertFalse(blocked)
        self.assertEqual(why, "")

    def test_unidentifiable_row_is_blocked(self):
        blocked, why = data_source.should_block({"平台": "FastMoss"})
        self.assertTrue(blocked)
        self.assertIn("无法定位", why)

    def test_garbage_input_is_blocked(self):
        blocked, _ = data_source.should_block("not a row")
        self.assertTrue(blocked)


if __name__ == "__main__":
    unittest.main()