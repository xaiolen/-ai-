# -*- coding: utf-8 -*-
"""数据源能力表：没探测过的平台不许显示数字。"""
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from xiaoying import data_source


class TestCapability(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="xy_src_")
        self.patch = mock.patch.object(data_source, "STATE_PATH", Path(self.dir) / "sources.json")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_unprobed_cannot_show(self):
        ok, why = data_source.can_show_numbers("fastmoss")
        self.assertFalse(ok)
        self.assertIn("未做数据探测", why)

    def test_data_probe_ok_allows_numbers(self):
        data_source._write_state(
            {"fastmoss": {"ok": True, "at": time.time(), "ms": 120,
                          "data_ok": True, "data_at": time.time(), "data_sample": 12}}
        )
        ok, why = data_source.can_show_numbers("fastmoss")
        self.assertTrue(ok)
        self.assertIn("12", why)

    def test_site_only_probe_is_not_enough(self):
        # 首页能打开 ≠ 数据能取：这条专门防止把"站点可达"当成"数据真实"
        data_source._write_state({"fastmoss": {"ok": True, "at": time.time(), "ms": 120}})
        ok, why = data_source.can_show_numbers("fastmoss")
        self.assertFalse(ok)
        self.assertIn("数据探测", why)

    def test_probe_fail_blocks_numbers(self):
        data_source._write_state(
            {"feigua": {"ok": True, "at": time.time(), "why": "",
                        "data_ok": False, "data_at": time.time(), "data_why": "HTTP 403"}}
        )
        ok, why = data_source.can_show_numbers("feigua")
        self.assertFalse(ok)
        self.assertIn("取不到", why)

    def test_stale_blocks_numbers(self):
        old = time.time() - data_source.PROBE_TTL - 60
        data_source._write_state(
            {"kalodata": {"ok": True, "at": old, "ms": 90,
                          "data_ok": True, "data_at": old, "data_sample": 3}}
        )
        ok, why = data_source.can_show_numbers("kalodata")
        self.assertFalse(ok)
        self.assertIn("过期", why)

    def test_unknown_key_safe(self):
        cap = data_source.capability("不存在")
        self.assertEqual(cap["name"], "不存在")
        self.assertFalse(data_source.can_show_numbers("不存在")[0])


class TestRows(unittest.TestCase):
    def test_rows_without_provenance_dropped(self):
        rows = [
            {"平台": "fastmoss", "商品ID": "A1", "抓取时间": "2026-12-07 10:00", "来源": "api"},
            {"平台": "fastmoss", "商品ID": "", "抓取时间": "2026-12-07 10:00", "来源": "api"},
            {"平台": "fastmoss", "商品ID": "A2", "抓取时间": "", "来源": "api"},
            {"平台": "fastmoss", "商品ID": "A3", "抓取时间": "2026-12-07 10:00"},
            None,
        ]
        kept, dropped = data_source.require_valid_rows(rows, key="fastmoss")
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, 4)

    def test_all_good_rows_kept(self):
        rows = [{"平台": "feigua", "商品ID": "B1", "抓取时间": "t", "来源": "page"}]
        kept, dropped = data_source.require_valid_rows(rows, key="feigua")
        self.assertEqual((len(kept), dropped), (1, 0))


class TestTable(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="xy_src2_")
        self.patch = mock.patch.object(data_source, "STATE_PATH", Path(self.dir) / "sources.json")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_summary_mentions_both_sides(self):
        text = data_source.summary()
        self.assertIn("可显示真实数字", text)
        self.assertIn("未接通", text)

    def test_every_source_declares_mode(self):
        for key, src in data_source.SOURCES.items():
            self.assertIn(src["mode"], ("api", "page", "backstage"), key)
            self.assertTrue(src["ranks"], key)
            self.assertTrue(src["note"], key)


if __name__ == "__main__":
    unittest.main()