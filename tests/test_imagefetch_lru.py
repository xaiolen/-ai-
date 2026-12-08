# -*- coding: utf-8 -*-
"""缩略图内存缓存真 LRU 淘汰：命中刷新到最近使用，超上限先淘汰最久未用。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import imagefetch


def _make_png(d: Path, name: str) -> str:
    from PIL import Image
    p = d / name
    Image.new("RGB", (12, 12), (200, 120, 60)).save(p, "PNG")
    return str(p)


class ThumbLruTests(unittest.TestCase):
    def setUp(self):
        self._backup = dict(imagefetch._THUMB_MEM)
        self._backup_max = imagefetch._THUMB_MEM_MAX
        imagefetch._THUMB_MEM.clear()
        self.tmp = Path(tempfile.mkdtemp(prefix="xy-lru-"))

    def tearDown(self):
        imagefetch._THUMB_MEM.clear()
        imagefetch._THUMB_MEM.update(self._backup)
        imagefetch._THUMB_MEM_MAX = self._backup_max
        for f in self.tmp.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            self.tmp.rmdir()
        except OSError:
            pass

    def test_hit_moves_to_recent_and_evicts_oldest(self):
        a = _make_png(self.tmp, "a.png")
        b = _make_png(self.tmp, "b.png")
        c = _make_png(self.tmp, "c.png")
        self.assertIsNotNone(imagefetch.get_thumb(a, 12))
        self.assertIsNotNone(imagefetch.get_thumb(b, 12))
        self.assertIsNotNone(imagefetch.get_thumb(c, 12))
        # 命中最旧的 A，把它刷新为最近使用；此时最久未用是 B。
        self.assertIsNotNone(imagefetch.get_thumb(a, 12))

        imagefetch._THUMB_MEM_MAX = 3
        d = _make_png(self.tmp, "d.png")
        self.assertIsNotNone(imagefetch.get_thumb(d, 12))

        keys = set(imagefetch._THUMB_MEM.keys())
        self.assertNotIn(b, keys, "最久未用的 B 应被 LRU 淘汰")
        self.assertIn(a, keys)
        self.assertIn(c, keys)
        self.assertIn(d, keys)
        self.assertLessEqual(len(keys), 3)

    def test_limit_initialized_to_spec(self):
        imagefetch._ensure_limit()
        self.assertIn(imagefetch._THUMB_MEM_MAX, (300, imagefetch._THUMB_MEM_MAX_LOW))

    def test_miss_does_not_pollute_cache(self):
        before = len(imagefetch._THUMB_MEM)
        self.assertIsNone(imagefetch.get_thumb("", 12))
        self.assertIsNone(imagefetch.get_thumb(os.path.join(str(self.tmp), "nope.png"), 12))
        self.assertEqual(len(imagefetch._THUMB_MEM), before)


if __name__ == "__main__":
    unittest.main()
