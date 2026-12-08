# -*- coding: utf-8 -*-
"""动作协议：宽松解析、归一校验、敏感判定、路径安全；坐标脏值不抛异常。"""
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import action_protocol  # noqa: E402
from xiaoying.action_protocol import ActionError, parse, normalize, validate  # noqa: E402


class TestParseJsonLoose(unittest.TestCase):
    def test_plain_json(self):
        d = action_protocol.parse_json_loose('{"action":"click","target_text":"搜索"}')
        self.assertEqual(d["action"], "click")

    def test_fenced_code_block(self):
        d = action_protocol.parse_json_loose('```json\n{"action":"done"}\n```')
        self.assertEqual(d["action"], "done")

    def test_balances_truncated_brackets(self):
        d = action_protocol.parse_json_loose('{"action":"click","x":1')
        self.assertEqual(d["action"], "click")

    def test_bare_newline_escaped(self):
        d = action_protocol.parse_json_loose('{"action":"type","text":"line1\nline2"}')
        self.assertEqual(d["action"], "type")

    def test_non_object_raises(self):
        with self.assertRaises(ActionError):
            action_protocol.parse_json_loose("[1,2,3]")

    def test_regex_fallback(self):
        d = action_protocol.parse_json_loose('看着 {"action":"click","target_text":"提交"} 就行')
        self.assertEqual(d["action"], "click")
        self.assertEqual(d["target_text"], "提交")


class TestNormalize(unittest.TestCase):
    def test_click_with_text(self):
        out = normalize({"action": "click", "target_text": "搜索"})
        self.assertEqual(out["action"], "click")
        self.assertEqual(out["params"]["target_text"], "搜索")

    def test_click_needs_text_or_xy(self):
        with self.assertRaises(ActionError):
            normalize({"action": "click"})

    def test_type_needs_text(self):
        with self.assertRaises(ActionError):
            normalize({"action": "type"})

    def test_action_alias(self):
        out = normalize({"action": "doubleclick", "x": 1, "y": 2})
        self.assertEqual(out["action"], "double_click")

    def test_unsupported_action(self):
        with self.assertRaises(ActionError):
            normalize({"action": "reboot"})

    def test_confidence_clamped(self):
        out = normalize({"action": "done", "confidence": 1.7})
        self.assertEqual(out["confidence"], 1.0)
        out = normalize({"action": "done", "confidence": -0.2})
        self.assertEqual(out["confidence"], 0.0)

    def test_drag_needs_all_points(self):
        with self.assertRaises(ActionError):
            normalize({"action": "drag", "x1": 1, "y1": 2})

    def test_hotkey_keys_string_split(self):
        out = normalize({"action": "hotkey", "keys": "ctrl+c"})
        self.assertEqual(out["params"]["keys"], ["ctrl", "c"])

    def test_wait_seconds_clamped(self):
        out = normalize({"action": "wait", "seconds": 99})
        self.assertLessEqual(out["params"]["seconds"], 10.0)


class TestValidate(unittest.TestCase):
    def test_valid_click(self):
        out = normalize({"action": "click", "x": 500, "y": 300})
        self.assertEqual(validate(out), [])

    def test_out_of_range(self):
        out = normalize({"action": "click", "x": 1500, "y": 300})
        self.assertTrue(any("超出" in e for e in validate(out)))

    def test_dirty_coord_does_not_raise(self):
        bad = {"action": "click", "params": {"x": None, "y": "abc"}}
        errs = validate(bad)
        self.assertEqual(len(errs), 2)

    def test_nan_coord_flagged(self):
        bad = {"action": "click", "params": {"x": math.nan, "y": 300}}
        self.assertTrue(any("超出" in e for e in validate(bad)))

    def test_unknown_action(self):
        self.assertTrue(validate({"action": "reboot"}))


class TestSensitive(unittest.TestCase):
    def test_sensitive_target(self):
        out = normalize({"action": "click", "target_text": "支付订单"})
        self.assertTrue(action_protocol.is_sensitive(out))

    def test_negated_thought_not_sensitive(self):
        out = normalize({"action": "click", "target_text": "按钮", "thought": "不要点支付"})
        self.assertFalse(action_protocol.is_sensitive(out))

    def test_sensitive_thought_without_negation(self):
        out = normalize({"action": "click", "target_text": "按钮", "thought": "点击删除按钮"})
        self.assertTrue(action_protocol.is_sensitive(out))

    def test_non_click_not_sensitive(self):
        out = normalize({"action": "type", "text": "删除", "target_text": "输入框"})
        self.assertFalse(action_protocol.is_sensitive(out))


class TestSafeWritePath(unittest.TestCase):
    def test_system_dir_blocked(self):
        with self.assertRaises(ActionError):
            action_protocol._safe_write_path(r"C:\Windows\System32\a.txt")

    def test_relative_under_desktop(self):
        p = action_protocol._safe_write_path("note.txt")
        self.assertIn("Desktop", str(p))


if __name__ == "__main__":
    unittest.main()
