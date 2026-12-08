# -*- coding: utf-8 -*-
"""眼睛/鼠标：历史锚点坐标兜底。

OCR 与视觉都没命中时，用上次记下的相对坐标还原一个兜底框；
锚点只作最后手段，是否点中仍由点击后复核判断。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from xiaoying import eyes_hand  # noqa: E402


class _Shot:
    def __init__(self, width=1000, height=800, title="测试窗"):
        self.width = width
        self.height = height
        self.title = title
        self.image = None


class _CtxNoHit:
    """OCR/视觉都找不到的上下文。"""

    def find_word(self, shot, target):
        return None

    def ground(self, shot, target, hint=""):
        return None


class _CtxOcrHit:
    def find_word(self, shot, target):
        class W:
            left, top, right, bottom = 10, 20, 90, 40
        return W()

    def ground(self, shot, target, hint=""):
        return None


class AnchorFallbackTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="xy_eyes_")
        self.orig = eyes_hand._ANCHOR_PATH
        eyes_hand._ANCHOR_PATH = Path(self.dir) / "anchors.json"

    def tearDown(self):
        eyes_hand._ANCHOR_PATH = self.orig
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_anchor_restores_box_when_ocr_and_vision_miss(self):
        shot = _Shot()
        # 先记一条锚点：中心相对位置 (0.5, 0.5)
        eyes_hand._record(shot, "导出按钮", (460, 360, 540, 440))
        look = eyes_hand.eyes(_CtxNoHit(), shot, "导出按钮")
        self.assertIsNotNone(look["box"])
        self.assertEqual(look["source"], "anchor")
        x1, y1, x2, y2 = look["box"]
        self.assertAlmostEqual((x1 + x2) / 2, 500, delta=2)
        self.assertAlmostEqual((y1 + y2) / 2, 400, delta=2)

    def test_no_anchor_returns_none(self):
        look = eyes_hand.eyes(_CtxNoHit(), _Shot(), "不存在的目标")
        self.assertIsNone(look["box"])
        self.assertEqual(look["source"], "")

    def test_ocr_hit_preferred_over_anchor(self):
        shot = _Shot()
        eyes_hand._record(shot, "导出按钮", (460, 360, 540, 440))
        look = eyes_hand.eyes(_CtxOcrHit(), shot, "导出按钮")
        self.assertEqual(look["source"], "ocr")
        self.assertEqual(look["box"], (10, 20, 90, 40))


if __name__ == "__main__":
    unittest.main()
