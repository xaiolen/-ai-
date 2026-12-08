# -*- coding: utf-8 -*-
"""窗口元素表整理：纯函数——去重、限长、脏 rect 兜底，不调 Win32。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import screen_tree  # noqa: E402


class TestMakeElements(unittest.TestCase):
    def test_basic_element(self):
        rows = [{"text": "搜索", "cls": "Button", "rect": [10, 20, 110, 44], "idx": 0}]
        out = screen_tree.make_elements(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["name"], "搜索")
        self.assertEqual(out[0]["kind"], "Button")
        self.assertEqual(out[0]["source"], "uia")
        self.assertEqual(out[0]["control_id"], "Button#0")

    def test_dedup_by_name(self):
        rows = [
            {"text": "提交", "cls": "Button"},
            {"text": "提交", "cls": "Button"},
        ]
        self.assertEqual(len(screen_tree.make_elements(rows)), 1)

    def test_blank_name_skipped(self):
        rows = [{"text": "   ", "cls": "Button"}, {"name": "", "cls": "Edit"}]
        self.assertEqual(screen_tree.make_elements(rows), [])

    def test_dirty_rect_falls_back(self):
        rows = [{"text": "框", "cls": "Button", "rect": ["x", "y", "z", "w"]}]
        out = screen_tree.make_elements(rows)
        self.assertEqual(out[0]["rect"], [0, 0, 0, 0])

    def test_limit_respected(self):
        rows = [{"text": f"按钮{i}", "cls": "Button"} for i in range(5)]
        self.assertEqual(len(screen_tree.make_elements(rows, limit=2)), 2)

    def test_missing_rect_defaults(self):
        rows = [{"text": "无框", "cls": "Edit"}]
        out = screen_tree.make_elements(rows)
        self.assertEqual(out[0]["rect"], [0, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()
