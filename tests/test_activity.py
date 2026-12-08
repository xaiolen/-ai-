# -*- coding: utf-8 -*-
"""用户在场检测：空闲时间戳判定，纯本地离线。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import activity  # noqa: E402


class TestActivity(unittest.TestCase):
    def setUp(self):
        activity._last = 0.0

    def test_idle_initial(self):
        self.assertEqual(activity.idle_seconds(), 1e9)

    def test_touch_refreshes(self):
        activity.touch()
        self.assertLess(activity.idle_seconds(), 1e9)

    def test_touch_accepts_event(self):
        activity.touch(None)
        self.assertLess(activity.idle_seconds(), 1e9)


if __name__ == "__main__":
    unittest.main()
