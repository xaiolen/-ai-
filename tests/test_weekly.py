# -*- coding: utf-8 -*-
"""周报：没数据就直说没数据，不许编数字。"""
import unittest

from xiaoying import weekly


class WeeklyRenderTests(unittest.TestCase):
    def test_empty_window_says_no_record(self):
        data = {"days": 7, "dates": ["2026-12-07", "2026-12-01"],
                "runs": [], "decisions": [], "outcomes": [], "error": ""}
        text = weekly.render(data)
        self.assertIn("本周没有记录", text)

    def test_error_is_shown_not_swallowed(self):
        data = {"days": 7, "dates": [], "runs": [], "decisions": [],
                "outcomes": [], "error": "OperationalError: no such table"}
        text = weekly.render(data)
        self.assertIn("读取失败", text)
        self.assertIn("no such table", text)

    def test_counts_come_from_rows(self):
        data = {"days": 7, "dates": ["2026-12-07", "2026-12-06"],
                "runs": [{"started_at": "2026-12-07 10:00:00", "platform": "fastmoss",
                          "status": "完成", "total": "40"},
                         {"started_at": "2026-12-06 10:00:00", "platform": "feigua",
                          "status": "中断", "total": "12"}],
                "decisions": [{"stage": "建议跟"}, {"stage": "建议跟"}, {"stage": "放弃"}],
                "outcomes": [], "error": ""}
        text = weekly.render(data)
        self.assertIn("跑了 2 场（完成 1 场）", text)
        self.assertIn("累计入库 52 行", text)
        self.assertIn("决定**：共 3 条", text)
        self.assertIn("建议跟 2", text)
        self.assertIn("本周没有回填结果", text)

    def test_success_rate_from_outcomes(self):
        data = {"days": 7, "dates": ["2026-12-07"],
                "runs": [], "decisions": [],
                "outcomes": [{"label": "A", "success": "1"}, {"label": "A", "success": "0"}],
                "error": ""}
        text = weekly.render(data)
        self.assertIn("回填 2 个，成功 1 个（50%）", text)
        self.assertIn("A：2 个，成功 1", text)

    def test_window_length(self):
        self.assertEqual(len(weekly._window(3, "2026-12-07")), 3)
        self.assertEqual(weekly._window(3, "2026-12-07")[0], "2026-12-07")

    def test_day_parsing(self):
        self.assertEqual(weekly._day("2026-12-07 21:04:00+08:00"), "2026-12-07")
        self.assertEqual(weekly._day(""), "")
        self.assertEqual(weekly._day(None), "")


if __name__ == "__main__":
    unittest.main()