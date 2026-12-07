# -*- coding: utf-8 -*-
"""卡顿采样器的统计口径测试（不依赖真实 Tk 界面）。"""
import unittest

from xiaoying import jank_probe


class StatsTest(unittest.TestCase):
    def test_均匀采样fps正确(self):
        t0 = 0.0
        samples = [t0 + i * 0.016 for i in range(1, 63)]
        s = jank_probe.stats(samples, t0)
        self.assertEqual(s["frames"], 61)   # 62 个采样点 = 61 个帧间隔
        self.assertAlmostEqual(s["fps"], 62.5, delta=1.5)
        self.assertAlmostEqual(s["p50_ms"], 16.0, delta=0.5)
        self.assertLessEqual(s["p95_ms"], 17.0)

    def test_单个超长帧计入max(self):
        samples = [0.016, 0.032, 0.032 + 0.12, 0.032 + 0.136]
        s = jank_probe.stats(samples, 0.0)
        self.assertGreaterEqual(s["max_ms"], 119.0)
        self.assertLess(s["fps"], 30)

    def test_样本太少也不炸(self):
        s = jank_probe.stats([0.05], 0.0)
        self.assertEqual(s["frames"], 1)
        self.assertGreater(s["fps"], 0)

    def test_p95不越界(self):
        samples = [i * 0.02 for i in range(1, 11)]
        s = jank_probe.stats(samples, 0.0)
        self.assertLessEqual(s["p95_ms"], s["max_ms"])


if __name__ == "__main__":
    unittest.main()