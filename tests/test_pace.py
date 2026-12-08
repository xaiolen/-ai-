# -*- coding: utf-8 -*-
"""节拍闸：在线/离开判定与帧率下界，纯时间戳逻辑。"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import pace  # noqa: E402


class TestPace(unittest.TestCase):
    def setUp(self):
        pace._LAST = 0.0
        pace._DEGRADE_UNTIL = 0.0
        pace._SLOW_HITS = 0

    def test_idle_initial(self):
        self.assertEqual(pace.idle_for(), 999.0)
        self.assertFalse(pace.busy())

    def test_touch_busy(self):
        pace.touch()
        self.assertTrue(pace.busy())
        self.assertEqual(pace.fps_cap(), pace.FULL_FPS)

    def test_interval_floor(self):
        pace.touch()
        self.assertEqual(pace.interval_ms(7), 11)
        self.assertEqual(pace.interval_ms(45), 45)

    def test_report_slow_degrades(self):
        for _ in range(6):
            pace.report_frame(100.0)
        self.assertTrue(pace.stats()["degraded"])

    def test_report_fast_decays(self):
        pace._SLOW_HITS = 3
        pace.report_frame(1.0)
        self.assertEqual(pace._SLOW_HITS, 2)


if __name__ == "__main__":
    unittest.main()
