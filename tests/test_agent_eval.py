# -*- coding: utf-8 -*-
"""样本判定比对：动作/目标/归因命中与打分，纯规则离线。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import agent_eval as ae  # noqa: E402

CASE = {"id": "c1", "expect_action": ["click"], "expect_target": ["提交"], "expect_verdict": "ok"}


class TestJudgeCase(unittest.TestCase):
    def test_all_hit(self):
        out = ae.judge_case(CASE, {"action": "Click", "target_text": "提交订单", "verdict": "ok"})
        self.assertTrue(out["action_hit"])
        self.assertTrue(out["target_hit"])
        self.assertTrue(out["verdict_hit"])
        self.assertEqual(out["score"], 1.0)
        self.assertTrue(out["passed"])

    def test_action_miss(self):
        out = ae.judge_case(CASE, {"action": "input", "target_text": "提交订单", "verdict": "ok"})
        self.assertFalse(out["action_hit"])
        self.assertFalse(out["passed"])
        self.assertEqual(out["score"], 0.5)

    def test_target_miss(self):
        out = ae.judge_case(CASE, {"action": "click", "target_text": "取消", "verdict": "ok"})
        self.assertFalse(out["target_hit"])
        self.assertFalse(out["passed"])

    def test_verdict_miss(self):
        out = ae.judge_case(CASE, {"action": "click", "target_text": "提交", "verdict": "weak_ok"})
        self.assertFalse(out["verdict_hit"])

    def test_no_expect_action_counts_hit(self):
        case = {"id": "c2", "expect_target": ["提交"], "expect_verdict": "ok"}
        out = ae.judge_case(case, {"action": "input", "target_text": "提交", "verdict": "ok"})
        self.assertTrue(out["action_hit"])

    def test_verdict_inferred_from_result(self):
        out = ae.judge_case(CASE, {"action": "click", "target_text": "提交订单", "result": "已保存 12 条商品"})
        self.assertTrue(out["verdict_hit"])


if __name__ == "__main__":
    unittest.main()
