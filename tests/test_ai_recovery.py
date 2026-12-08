# -*- coding: utf-8 -*-
"""恢复诊断白名单：额度不足可被放行，越界原因/动作仍必须被拒绝。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ai_recovery  # noqa: E402


class TestValidateOutput(unittest.TestCase):
    def test_quota_cause_is_allowed(self):
        out = {
            "diagnosis": "账号套餐到期",
            "root_cause_candidates": [{"cause": "额度不足"}],
            "suggested_actions": ["human"],
            "need_human": True,
            "user_message": "请先续费套餐",
        }
        self.assertEqual(ai_recovery.validate_output(out), [])

    def test_unknown_cause_rejected(self):
        out = {
            "diagnosis": "x",
            "root_cause_candidates": ["玄学故障"],
            "suggested_actions": ["human"],
            "need_human": True,
            "user_message": "x",
        }
        errs = ai_recovery.validate_output(out)
        self.assertTrue(any("原因分类" in e for e in errs))

    def test_unknown_action_rejected(self):
        out = {
            "diagnosis": "x",
            "root_cause_candidates": ["超时"],
            "suggested_actions": ["重装机"],
            "need_human": True,
            "user_message": "x",
        }
        errs = ai_recovery.validate_output(out)
        self.assertTrue(any("动作不在白名单" in e for e in errs))

    def test_non_bool_need_human_and_empty_message(self):
        base = {
            "root_cause_candidates": ["超时"],
            "suggested_actions": ["human"],
        }
        errs = ai_recovery.validate_output({**base, "need_human": "yes", "user_message": "x"})
        self.assertTrue(any("布尔" in e for e in errs))
        errs = ai_recovery.validate_output({**base, "need_human": True, "user_message": "  "})
        self.assertTrue(any("user_message" in e for e in errs))

    def test_ui_view_keeps_quota_cause(self):
        rec = {"causes": [{"cause": "额度不足"}], "actions": ["human"], "need_human": True}
        view = ai_recovery.ui_view(rec, "采集", 2)
        self.assertTrue(any("额度不足" in line for line in view["lines"]))


if __name__ == "__main__":
    unittest.main()
