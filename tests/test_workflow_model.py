# -*- coding: utf-8 -*-
"""流程模型：Step 展示名/摘要/序列化纯函数回归；指令目录一致性。

只覆盖不触文件、不进执行器的模型与配置函数。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying.workflow import Step, Workflow
from xiaoying import board_commands as bc


class StepDisplayTests(unittest.TestCase):
    def test_name_priority(self):
        self.assertEqual(Step(type="pick_date", name="选日期").display(), "选日期")

    def test_op_map_name_fallback(self):
        self.assertEqual(Step(type="pick_date").display(), "选择日期(AI)")

    def test_unknown_type_fallback(self):
        self.assertEqual(Step(type="mystery_op").display(), "mystery_op")


class StepSummaryTests(unittest.TestCase):
    def test_custom_instruction(self):
        s = Step(type="custom", params={"instruction": "整理商品列表"})
        self.assertEqual(s.summary(), "整理商品列表")

    def test_condition(self):
        s = Step(type="condition", params={"expression": "包含:美妆"})
        self.assertIn("包含:美妆", s.summary())

    def test_fill_form(self):
        s = Step(type="fill_form", params={"fields": "姓名=张三"})
        self.assertIn("姓名=张三", s.summary())

    def test_click_text(self):
        s = Step(type="click_text", params={"text": "商品列表"})
        self.assertIn("商品列表", s.summary())

    def test_input_text(self):
        s = Step(type="input_text", params={"label": "账号", "value": "abc"})
        self.assertIn("账号", s.summary())

    def test_unknown_summary_empty(self):
        self.assertEqual(Step(type="mystery_op").summary(), "")


class StepSerializeTests(unittest.TestCase):
    def test_from_dict_type(self):
        s = Step.from_dict({"type": "wait", "name": "等待", "params": {"seconds": 2}})
        self.assertEqual(s.type, "wait")
        self.assertEqual(s.name, "等待")
        self.assertEqual(s.params, {"seconds": 2})
        self.assertTrue(s.enabled)

    def test_from_dict_op_alias(self):
        s = Step.from_dict({"op": "wait"})
        self.assertEqual(s.type, "wait")

    def test_from_dict_enabled_default(self):
        self.assertTrue(Step.from_dict({"type": "wait"}).enabled)
        self.assertFalse(Step.from_dict({"type": "wait", "enabled": False}).enabled)

    def test_to_dict_shape(self):
        d = Step(type="wait", params={"seconds": 2}).to_dict()
        self.assertEqual(d["type"], "wait")
        self.assertEqual(d["params"], {"seconds": 2})
        self.assertIn("id", d)
        self.assertIn("name", d)

    def test_workflow_to_dict(self):
        wf = Workflow(name="demo.flow", steps=[Step(type="wait")])
        d = wf.to_dict()
        self.assertEqual(d["name"], "demo.flow")
        self.assertEqual(len(d["steps"]), 1)


class CommandCatalogTests(unittest.TestCase):
    def test_catalog_action_in_step_map(self):
        for item in bc.CATALOG:
            self.assertIn(item["action"], bc.STEP_MAP)

    def test_catalog_is_copy(self):
        out = bc.catalog()
        out[0]["name"] = "被改写"
        self.assertNotEqual(bc.CATALOG[0]["name"], "被改写")

    def test_prompt_context(self):
        ctx = bc.prompt_context()
        self.assertIn("policy", ctx)
        self.assertIn("commands", ctx)


if __name__ == "__main__":
    unittest.main()
