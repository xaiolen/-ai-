# -*- coding: utf-8 -*-
"""任务状态机：子目标拆分、关键词抽取、卡住检测，纯规则离线。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import task_state as ts  # noqa: E402


class TestSplitSubgoals(unittest.TestCase):
    def test_split_by_marks(self):
        parts = ts.split_subgoals("打开链接，然后填表单，最后提交")
        self.assertGreaterEqual(len(parts), 2)

    def test_empty(self):
        self.assertEqual(ts.split_subgoals(""), [])

    def test_dedup_and_limit(self):
        parts = ts.split_subgoals("选品，选品，采集，导出，上架，复盘", limit=3)
        self.assertLessEqual(len(parts), 3)
        self.assertEqual(len(parts), len(set(parts)))


class TestGoalKeywords(unittest.TestCase):
    def test_ascii_and_zh(self):
        kws = ts.goal_keywords("打开 qwen 商品链接")
        self.assertIn("qwen", kws)

    def test_stopwords_removed(self):
        kws = ts.goal_keywords("点击这个按钮")
        self.assertNotIn("按钮", kws)


class TestStateMachine(unittest.TestCase):
    def setUp(self):
        self.m = ts.TaskStateMachine(fail_threshold=2, repeat_threshold=3, replan_limit=2)

    def test_note_subgoals(self):
        self.m.note_subgoals(["选品", "采集", ""])
        self.assertEqual(self.m.subgoals, ["选品", "采集"])
        self.m.note_subgoals("不是列表")
        self.assertEqual(self.m.subgoals, ["选品", "采集"])

    def test_current_and_advance(self):
        self.m.note_subgoals(["选品", "采集"])
        self.assertEqual(self.m.current_subgoal(), "选品")
        self.m.note_subgoal_done()
        self.assertEqual(self.m.current_subgoal(), "采集")

    def test_fail_streak(self):
        self.m.note_action("click", "a", ok=False)
        self.m.note_action("click", "a", ok=False)
        self.assertEqual(self.m.fail_streak, 2)
        self.m.note_action("click", "a", ok=True)
        self.assertEqual(self.m.fail_streak, 0)

    def test_stall_fail_streak(self):
        for _ in range(2):
            self.m.note_action("click", "a", ok=False)
        self.assertIsNotNone(self.m.stall_reason())

    def test_stall_repeat_target(self):
        for _ in range(3):
            self.m.note_action("click", "同一个按钮", ok=True)
        self.assertIsNotNone(self.m.stall_reason())

    def test_replan(self):
        self.assertTrue(self.m.can_replan())
        self.m.mark_replanned()
        self.m.mark_replanned()
        self.assertFalse(self.m.can_replan())

    def test_rule_goal_done(self):
        self.m.note_subgoals(["找 qwen 商品"])
        self.assertTrue(self.m.rule_goal_done("结果里出现 qwen 商品"))
        self.assertFalse(self.m.rule_goal_done(""))

    def test_progress_brief(self):
        self.m.note_subgoals(["选品", "采集"])
        self.assertIn("子目标进度", self.m.progress_brief())
        self.assertEqual(ts.TaskStateMachine().progress_brief(), "")

    def test_replan_brief(self):
        self.assertIn("进度自检", self.m.replan_brief("连续 2 步失败"))


if __name__ == "__main__":
    unittest.main()
