# -*- coding: utf-8 -*-
"""页面结构摘要：纯函数——标题/表头/亮点提取，脏输入一律退回空摘要。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import observation  # noqa: E402


def _box(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


SAMPLE = [
    {"text": "热销榜单", "box": _box(10, 10, 120, 34), "score": 0.9},
    {"text": "标题", "box": _box(10, 60, 60, 74), "score": 0.8},
    {"text": "价格", "box": _box(120, 60, 170, 74), "score": 0.8},
    {"text": "店铺", "box": _box(230, 60, 280, 74), "score": 0.8},
]


class TestSummarizeOcr(unittest.TestCase):
    def test_title_is_top_largest(self):
        s = observation.summarize_ocr(SAMPLE, img_w=400, img_h=300)
        self.assertEqual(s["title"], "热销榜单")

    def test_header_is_short_words_row(self):
        s = observation.summarize_ocr(SAMPLE, img_w=400, img_h=300)
        self.assertIn("标题", s["header"])
        self.assertIn("价格", s["header"])
        self.assertIn("店铺", s["header"])

    def test_highlights_pick_large_confident(self):
        s = observation.summarize_ocr(SAMPLE, img_w=400, img_h=300)
        self.assertIn("热销榜单", s["highlights"])

    def test_empty_input_returns_blank(self):
        for bad in ([], None, [{"text": "  ", "box": []}]):
            s = observation.summarize_ocr(bad)
            self.assertEqual(s["title"], "")
            self.assertEqual(s["header"], "")
            self.assertEqual(s["lines"], [])
            self.assertEqual(s["highlights"], [])

    def test_brief_blank_when_no_content(self):
        self.assertEqual(observation.observation_brief(None), "")
        self.assertEqual(observation.observation_brief([]), "")

    def test_brief_has_sections(self):
        brief = observation.observation_brief(SAMPLE, img_w=400, img_h=300)
        self.assertIn("【页面结构摘要】", brief)
        self.assertIn("热销榜单", brief)


if __name__ == "__main__":
    unittest.main()
