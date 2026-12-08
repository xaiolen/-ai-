# -*- coding: utf-8 -*-
"""任务规划：助手触发判定与草案校验，纯本地不调模型。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import ai_planner as ap  # noqa: E402


class TestNeedsAssistant(unittest.TestCase):
    def test_empty(self):
        self.assertFalse(ap.needs_assistant(""))

    def test_structured_short_circuit(self):
        self.assertFalse(ap.needs_assistant("帮我导出", has_structured=True))

    def test_long_text(self):
        self.assertTrue(ap.needs_assistant("查一下" + "详细" * 20))

    def test_fuzzy_word(self):
        self.assertTrue(ap.needs_assistant("帮我看看"))

    def test_variable(self):
        self.assertTrue(ap.needs_assistant("打开 {{shop}} 页面"))

    def test_plain_short(self):
        self.assertFalse(ap.needs_assistant("打开页面"))


class TestAllowedSteps(unittest.TestCase):
    def test_nonempty(self):
        self.assertTrue(ap.allowed_steps())


class TestValidatePlan(unittest.TestCase):
    def _ok(self, **over):
        t0 = ap.allowed_steps()[0]
        struct = {"steps": [{"step_type": t0, "params": {}, "depends_on": []}],
                  "variables": [], "summary": "摘要"}
        struct.update(over)
        return struct

    def test_valid(self):
        self.assertEqual(ap.validate_plan(self._ok()), [])

    def test_unknown_step_type(self):
        errs = ap.validate_plan(self._ok(steps=[{"step_type": "nope", "params": {}, "depends_on": []}]))
        self.assertTrue(any("不在可用清单" in e for e in errs))

    def test_depends_out_of_range(self):
        t0 = ap.allowed_steps()[0]
        struct = {"steps": [{"step_type": t0, "params": {}, "depends_on": [5]}], "summary": "x"}
        self.assertTrue(any("越界" in e for e in ap.validate_plan(struct)))

    def test_depends_future(self):
        t0 = ap.allowed_steps()[0]
        struct = {"steps": [{"step_type": t0, "params": {}, "depends_on": [1]}], "summary": "x"}
        self.assertTrue(any("前置步骤" in e for e in ap.validate_plan(struct)))

    def test_undeclared_variable(self):
        t0 = ap.allowed_steps()[0]
        struct = {"steps": [{"step_type": t0, "params": {"url": "{{shop}}"}, "depends_on": []}],
                  "variables": [], "summary": "x"}
        self.assertTrue(any("不存在的变量" in e for e in ap.validate_plan(struct)))

    def test_summary_empty(self):
        self.assertTrue(any("summary 为空" in e for e in ap.validate_plan(self._ok(summary=""))))

    def test_steps_not_array(self):
        self.assertEqual(ap.validate_plan({"steps": "x", "summary": "x"}), ["steps 不是数组"])


if __name__ == "__main__":
    unittest.main()
