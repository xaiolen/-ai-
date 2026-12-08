# -*- coding: utf-8 -*-
"""轻量首字母匹配：转换与命中口径回归。"""
import unittest

from xiaoying import pinyin_min


class TestInitials(unittest.TestCase):
    def test_to_initials_common_words(self):
        self.assertEqual(pinyin_min.to_initials("填写输入框"), "txsrk")
        self.assertEqual(pinyin_min.to_initials("打开网页"), "dkwy")
        self.assertEqual(pinyin_min.to_initials("循环开始"), "xhks")

    def test_english_alnum_kept_lower(self):
        self.assertEqual(pinyin_min.to_initials("Excel 123"), "excel123")
        self.assertEqual(pinyin_min.to_initials("OCR 区域"), "ocrqy")

    def test_match_by_initial_contains(self):
        self.assertTrue(pinyin_min.match_by_initial("填写输入框", "txs"))
        self.assertTrue(pinyin_min.match_by_initial("填写输入框", "txsrk"))
        self.assertTrue(pinyin_min.match_by_initial("打开网页", "dkw"))
        self.assertFalse(pinyin_min.match_by_initial("鼠标点击", "yyds"))

    def test_empty_keyword_matches(self):
        self.assertTrue(pinyin_min.match_by_initial("任意", ""))

    def test_unknown_char_skipped_not_crash(self):
        # 字典未收录的字跳过，不应抛异常
        self.assertEqual(pinyin_min.to_initials("龘龘"), "")


if __name__ == "__main__":
    unittest.main()
