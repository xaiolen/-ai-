# -*- coding: utf-8 -*-
"""页面数据口径纯函数：佣金区间、上架日期、本地图转域名、趋势点阵清洗。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import web_actions  # noqa: E402


class TestOkPct(unittest.TestCase):
    def test_in_range_kept(self):
        self.assertEqual(web_actions._ok_pct("60"), "60")
        self.assertEqual(web_actions._ok_pct("0"), "0")

    def test_out_of_range_blank(self):
        self.assertEqual(web_actions._ok_pct("6000.0"), "")
        self.assertEqual(web_actions._ok_pct("-5"), "")

    def test_blank(self):
        self.assertEqual(web_actions._ok_pct(""), "")


class TestOkLaunch(unittest.TestCase):
    def test_date_kept(self):
        self.assertEqual(web_actions._ok_launch("2026-05-01 12:00"), "2026-05-01")

    def test_non_date_blank(self):
        self.assertEqual(web_actions._ok_launch("4840"), "")
        self.assertEqual(web_actions._ok_launch("1.20万"), "")
        self.assertEqual(web_actions._ok_launch(""), "")


class TestImgUrl(unittest.TestCase):
    def test_remote_passthrough(self):
        self.assertEqual(web_actions._img_url("https://a.com/1.jpg"), "https://a.com/1.jpg")
        self.assertEqual(web_actions._img_url("data:image/png;base64,xx"), "data:image/png;base64,xx")

    def test_local_to_virtual_domain(self):
        url = web_actions._img_url("D:\\runtime\\selection\\images\\rank001_abc.jpg")
        self.assertEqual(url, "https://xiaoying.img/rank001_abc.jpg")

    def test_blank(self):
        self.assertEqual(web_actions._img_url(""), "")
        self.assertEqual(web_actions._img_url(None), "")


class TestTrendPoints(unittest.TestCase):
    def test_clean_number_pairs(self):
        raw = {"sales": [["2026-01-01", 12.5], ["2026-01-02", 8]]}
        self.assertEqual(web_actions._trend_points(raw),
                         [["2026-01-01", 12.5], ["2026-01-02", 8]])

    def test_garbage_pair_skipped(self):
        raw = {"sales": [["x", "bad"], ["2026-01-03", 3]]}
        self.assertEqual(web_actions._trend_points(raw), [["2026-01-03", 3]])

    def test_non_dict_returns_empty(self):
        self.assertEqual(web_actions._trend_points(None), [])
        self.assertEqual(web_actions._trend_points("nope"), [])
        self.assertEqual(web_actions._trend_points({}), [])


class TestSettingsSections(unittest.TestCase):
    EXPECTED = {"images", "exports", "logs", "failures", "tmp", "browser_cache"}

    def test_sections_complete_and_inside_runtime(self):
        from xiaoying.config import RUNTIME_DIR
        secs = web_actions._storage_sections()
        keys = {s["key"] for s in secs}
        self.assertEqual(keys, self.EXPECTED)
        base = RUNTIME_DIR.resolve()
        for s in secs:
            self.assertTrue(s["label"])
            self.assertTrue(s["clean"])
            self.assertTrue(s["dir"])
            self.assertTrue(Path(s["dir"]).resolve().is_relative_to(base))

    def test_payload_shape(self):
        data = web_actions._settings_payload()
        self.assertEqual({s["key"] for s in data["sections"]}, self.EXPECTED)
        for s in data["sections"]:
            self.assertIsInstance(s["files"], float)
            self.assertIsInstance(s["mb"], float)
        for key in ("proxy", "profile", "user_agent", "call_timeout"):
            self.assertIn(key, data["browser"])


if __name__ == "__main__":
    unittest.main()
