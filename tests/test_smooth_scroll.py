# -*- coding: utf-8 -*-
"""滚动缓动器：只验证行为契约（会动、会收敛、会夹住边界、忙闲回调），不测像素。"""
from __future__ import annotations

import time
import unittest


class SmoothScrollerTest(unittest.TestCase):
    def setUp(self) -> None:
        try:
            import tkinter as tk
        except Exception:
            self.skipTest("没有 tkinter")
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except Exception:
            self.skipTest("没有图形环境")
        self.canvas = tk.Canvas(self.root, width=400, height=200)
        self.canvas.configure(scrollregion=(0, 0, 400, 2000))
        self.canvas.place(x=0, y=0)
        self.root.update_idletasks()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    def _pump(self, seconds: float = 0.45) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            self.root.update()
            time.sleep(0.004)

    def _scroller(self, **kw):
        from xiaoying.smooth_scroll import SmoothScroller
        return SmoothScroller(self.root, **kw)

    def test_wheel_moves_and_settles(self) -> None:
        sm = self._scroller()
        before = self.canvas.yview()[0]
        self.assertTrue(sm.scroll(self.canvas, 4))
        self._pump()
        after = self.canvas.yview()[0]
        self.assertGreater(after, before)
        self.assertIsNone(sm._job, "到位后不该继续排节拍")

    def test_bottom_clamped(self) -> None:
        sm = self._scroller()
        sm.scroll(self.canvas, 99999)
        self._pump(0.9)
        top, bottom = self.canvas.yview()
        self.assertAlmostEqual(bottom, 1.0, places=2)
        self.assertAlmostEqual(top, 0.9, places=2)
        self.assertIsNone(sm._job)

    def test_zero_units_ignored(self) -> None:
        sm = self._scroller()
        self.assertFalse(sm.scroll(self.canvas, 0))
        self.assertIsNone(sm._job)

    def test_busy_then_idle(self) -> None:
        marks = []
        sm = self._scroller(on_busy=lambda: marks.append("busy"),
                            on_idle=lambda: marks.append("idle"))
        sm.scroll(self.canvas, 4)
        self.assertEqual(marks, ["busy"])
        self._pump(0.9)
        self.assertIn("idle", marks)

    def test_stop_all_is_clean(self) -> None:
        sm = self._scroller()
        sm.scroll(self.canvas, 40)
        sm.stop_all()
        self.assertIsNone(sm._job)
        self.assertEqual(sm._targets, {})

    def _scrollbar(self):
        from tkinter import ttk
        bar = ttk.Scrollbar(self.root, orient="vertical")
        bar.place(x=402, y=0, height=200)
        self.root.update_idletasks()
        return bar

    def test_scrollbar_arrow_applies_at_once(self) -> None:
        """点一下箭头当帧就走一步（1:1 跟手）。

        旧行为是排进 16ms 节拍慢慢缓动，按一下要滑二三百毫秒才停——
        用户说的"按按钮上下滚动卡、黏"就是它。现在小步当帧生效，且不留残余缓动。
        """
        from xiaoying import smooth_scroll as smooth
        bar = self._scrollbar()
        self.assertTrue(smooth.bind_scrollbar(self.canvas, bar))
        before = self.canvas.yview()[0]
        bar.tk.call(bar.cget("command"), "scroll", 1, "units")
        moved = self.canvas.yview()[0]
        self.assertGreater(moved, before)
        self._pump(0.15)
        self.assertAlmostEqual(self.canvas.yview()[0], moved, places=3)

    def test_busy_hook_fires_and_releases(self) -> None:
        """滚动开始要通知"忙"，停手后必须通知"闲"——否则背景动画会一直停着。"""
        marks = []
        sm = self._scroller(on_busy=lambda: marks.append("busy"),
                            on_idle=lambda: marks.append("idle"))
        sm.scroll(self.canvas, 1)
        self.assertIn("busy", marks)
        self._pump(0.45)
        self.assertIn("idle", marks)

    def test_scrollbar_drag_tracks_target(self) -> None:
        from xiaoying import smooth_scroll as smooth
        bar = self._scrollbar()
        smooth.bind_scrollbar(self.canvas, bar)
        bar.tk.call(bar.cget("command"), "moveto", 0.5)
        self._pump(0.6)
        self.assertAlmostEqual(self.canvas.yview()[0], 0.5, places=1)


    def test_big_wheel_jumps_instead_of_crawling(self) -> None:
        """一次滚很远（连滚/翻页）要直接落位，不能拖一条长缓动让画面追手。"""
        sm = self._scroller()
        before = self.canvas.yview()[0]
        self.assertTrue(sm.scroll(self.canvas, 40))
        self._pump(0.2)
        after = self.canvas.yview()[0]
        self.assertGreater(after, before + 0.1)

    def test_drag_is_one_to_one(self) -> None:
        """拖滑块必须当帧到位，缓动会让滑块和视图脱节。"""
        from xiaoying import smooth_scroll as smooth
        bar = self._scrollbar()
        smooth.bind_scrollbar(self.canvas, bar)
        bar.tk.call(bar.cget("command"), "moveto", 0.6)
        self._pump(0.12)   # 一两个节拍就该到位，不能拖成长缓动
        self.assertAlmostEqual(self.canvas.yview()[0], 0.6, places=1)


if __name__ == "__main__":
    unittest.main()