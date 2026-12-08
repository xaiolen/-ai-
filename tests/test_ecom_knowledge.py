# -*- coding: utf-8 -*-
"""电商知识库：本地 JSON 关键词匹配与摘要拼装，离线不联网。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ecom_knowledge as ek  # noqa: E402


class TestSections(unittest.TestCase):
    def test_sections_loaded(self):
        self.assertGreater(len(ek.sections()), 0)

    def test_digest_nonempty(self):
        d = ek.digest()
        self.assertIn("知识库", d)
        self.assertIn("开店", d)

    def test_outline_join(self):
        o = ek.outline()
        self.assertIn("、", o)
        self.assertNotIn("一、", o)


class TestMatchFocus(unittest.TestCase):
    def test_match_select(self):
        hit = ek._match("我想找爆品")
        self.assertTrue(any(s.get("id") == "select" for s in hit))

    def test_match_empty(self):
        self.assertEqual(ek._match(""), [])

    def test_focus_expands_steps(self):
        f = ek.focus("选什么品好卖")
        self.assertIn("【", f)
        self.assertRegex(f, r"1\)")

    def test_focus_empty_text(self):
        self.assertEqual(ek.focus(""), "")

    def test_segment_combines(self):
        s = ek.segment("爆品")
        self.assertIn("知识库", s)
        self.assertIn("【", s)


if __name__ == "__main__":
    unittest.main()
