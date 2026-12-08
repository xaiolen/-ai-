# -*- coding: utf-8 -*-
"""任务自评归因：空话判定、状态归一、弱成功标记、成功率统计；临时隔离。"""
import json
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import agent_review  # noqa: E402


class TestIsEmptyResult(unittest.TestCase):
    def test_blank_is_empty(self):
        self.assertTrue(agent_review.is_empty_result(""))
        self.assertTrue(agent_review.is_empty_result(None))

    def test_pleasantry_only_is_empty(self):
        self.assertTrue(agent_review.is_empty_result("已完成"))
        self.assertTrue(agent_review.is_empty_result("好的，收到"))

    def test_substance_not_empty(self):
        self.assertFalse(agent_review.is_empty_result("记录前5名：车载支架 RM12.90"))


class TestReview(unittest.TestCase):
    def test_ok_with_output(self):
        r = agent_review.review("ok", "列出 3 个商品")
        self.assertEqual(r["verdict"], "ok")
        self.assertFalse(r["weak"])
        self.assertTrue(r["has_output"])

    def test_ok_empty_becomes_weak(self):
        r = agent_review.review("ok", "已完成")
        self.assertEqual(r["verdict"], "weak_ok")
        self.assertTrue(r["weak"])
        self.assertFalse(r["has_output"])

    def test_status_mapping(self):
        cases = {
            "ask": "fail_ask",
            "stall": "fail_stall",
            "max_steps": "fail_max_steps",
            "error": "fail_error",
            "refuse": "fail_error",
            "stopped": "stopped",
        }
        for st, verdict in cases.items():
            self.assertEqual(agent_review.review(st, "")["verdict"], verdict, st)

    def test_unknown_status_falls_back_error(self):
        self.assertEqual(agent_review.review("weird", "")["verdict"], "fail_error")


class TestRunStats(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "runtime" / "tmp" / "review_test"
        self.cfg = {"_root": str(self.tmp)}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stats_aggregates(self):
        agent_review.record_run(self.cfg, "任务甲", "ok", "有实质结果", steps=3)
        agent_review.record_run(self.cfg, "任务乙", "ok", "已完成", steps=5)
        stats = agent_review.run_stats(self.cfg)
        self.assertEqual(stats["runs"], 2)
        self.assertEqual(stats["success_rate"], 100.0)
        self.assertEqual(stats["weak_rate"], 50.0)
        self.assertEqual(stats["avg_steps"], 4.0)

    def test_empty_stats(self):
        self.assertEqual(agent_review.run_stats(self.cfg), {"runs": 0})


if __name__ == "__main__":
    unittest.main()
