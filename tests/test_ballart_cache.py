# -*- coding: utf-8 -*-
"""小球球体缓存：容量封顶 + 命中刷新到最近使用（真 LRU）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ball_art


class BodyCacheTests(unittest.TestCase):
    def setUp(self):
        self._backup = dict(ball_art._BODY_CACHE)
        self._backup_max = ball_art._BODY_CACHE_MAX
        ball_art._BODY_CACHE.clear()

    def tearDown(self):
        ball_art._BODY_CACHE.clear()
        ball_art._BODY_CACHE.update(self._backup)
        ball_art._BODY_CACHE_MAX = self._backup_max

    def test_cap_evicts_oldest(self):
        for i in range(ball_art._BODY_CACHE_MAX + 3):
            ball_art._store_body((i, False), object())
        self.assertLessEqual(len(ball_art._BODY_CACHE), ball_art._BODY_CACHE_MAX)

    def test_hit_reorders_and_evicts_oldest(self):
        ball_art._BODY_CACHE_MAX = 3
        ball_art._store_body(("a", False), 1)
        ball_art._store_body(("b", False), 2)
        ball_art._store_body(("c", False), 3)
        # 命中最旧的 A：pop 再赋值末尾（与 _build_body 命中分支一致），最久未用变为 B。
        cached = ball_art._BODY_CACHE.pop(("a", False))
        ball_art._BODY_CACHE[("a", False)] = cached
        ball_art._store_body(("d", False), 4)
        keys = list(ball_art._BODY_CACHE.keys())
        self.assertNotIn(("b", False), keys)
        self.assertIn(("a", False), keys)
        self.assertIn(("c", False), keys)
        self.assertIn(("d", False), keys)
        self.assertLessEqual(len(keys), 3)


if __name__ == "__main__":
    unittest.main()
