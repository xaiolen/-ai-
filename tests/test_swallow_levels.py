# -*- coding: utf-8 -*-
"""异常分级：可重试 / 需人工 / 致命，三级别要真的分开，不能糊成一锅。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import swallow  # noqa: E402


class TestLevels(unittest.TestCase):
    def setUp(self):
        swallow.reset()

    def tearDown(self):
        swallow.reset()

    def test_default_is_retry(self):
        swallow.note("pipeline.detail", TimeoutError("慢"))
        self.assertEqual(swallow.worst_level(), swallow.RETRY)

    def test_worst_level_tracks_severity(self):
        swallow.note("pipeline.detail", TimeoutError("慢"), level=swallow.RETRY)
        swallow.note("store.write", OSError("磁盘满"), level=swallow.MANUAL)
        self.assertEqual(swallow.worst_level(), swallow.MANUAL)
        swallow.note("run", MemoryError("炸"), level=swallow.FATAL)
        self.assertEqual(swallow.worst_level(), swallow.FATAL)

    def test_level_only_goes_up(self):
        """同一位置先记成可重试、后来又出现致命错误，不能还标成可重试。"""
        swallow.note("store.write", OSError("一次"), level=swallow.RETRY)
        swallow.note("store.write", OSError("二次"), level=swallow.FATAL)
        it = swallow.items()[0]
        self.assertEqual(it["level"], swallow.FATAL)
        self.assertEqual(it["n"], 2)

    def test_counts_split_by_level(self):
        swallow.note("a", ValueError("x"), level=swallow.RETRY)
        swallow.note("a", ValueError("x"), level=swallow.RETRY)
        swallow.note("b", OSError("y"), level=swallow.MANUAL)
        c = swallow.count_by_level()
        self.assertEqual(c[swallow.RETRY], 2)
        self.assertEqual(c[swallow.MANUAL], 1)
        self.assertEqual(c[swallow.FATAL], 0)

    def test_summary_mentions_levels(self):
        swallow.note("store.write", OSError("磁盘满"), level=swallow.MANUAL)
        text = " ".join(swallow.summary())
        self.assertIn("需人工", text)
        self.assertIn("store.write", text)

    def test_alert_only_for_manual_and_fatal(self):
        swallow.note("pipeline.detail", TimeoutError("慢"), level=swallow.RETRY)
        self.assertEqual(swallow.alert_lines(), [], "可重试的不该弹提示")
        swallow.note("store.write", OSError("磁盘满"), level=swallow.MANUAL)
        alerts = swallow.alert_lines()
        self.assertEqual(len(alerts), 1)
        self.assertIn("store.write", alerts[0])

    def test_replay_hint_maps_to_test_command(self):
        self.assertIn("test_store", swallow.replay_hint("selection_store:412"))
        self.assertIn("test_pipeline_ui", swallow.replay_hint("selection_pipeline.detail"))
        self.assertIn("swallowed.json", swallow.replay_hint("selection_brain:1"))

    def test_dump_contains_counts(self):
        swallow.note("store.write", OSError("磁盘满"), level=swallow.MANUAL)
        path = swallow.dump("unit-test")
        self.assertTrue(path)
        text = Path(path).read_text(encoding="utf-8")
        self.assertIn("counts", text)
        self.assertIn("manual", text)


if __name__ == "__main__":
    unittest.main()