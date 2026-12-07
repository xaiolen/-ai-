# -*- coding: utf-8 -*-
"""快捷键：键位校验、配置覆盖、重复键、重复安装不叠加。

这里不建 Tk 窗口：绑定层用一个只记录调用的假 root 顶替，
真正的派发逻辑（动作 id → 方法）单独测。
"""
import unittest

from xiaoying import hotkeys


class FakeApp:
    """够用的假根窗口：记下 bind_all 的序列，act_* 记调用。"""

    def __init__(self, cfg=None):
        self.cfg = cfg or {}
        self.bound = []
        self.calls = []

    def bind_all(self, seq, func=None, add=None):
        if func is not None:
            self.bound.append(seq)
        return seq

    def act_settings(self):
        self.calls.append("settings")

    def act_doctor_report(self, days=0):
        self.calls.append(("doctor", days))

    def act_weekly_report(self, days=0):
        self.calls.append(("weekly", days))

    def log(self, msg, level="info"):
        self.calls.append(("log", level, msg))


class ParseTests(unittest.TestCase):
    def test_normalises_case_and_order(self):
        self.assertEqual(hotkeys.parse("ctrl+alt+d"), "Ctrl+Alt+D")
        self.assertEqual(hotkeys.parse("Shift+Ctrl+2"), "Ctrl+Shift+2")
        self.assertEqual(hotkeys.parse(" Alt + , "), "Alt+,")

    def test_empty_means_disabled(self):
        self.assertEqual(hotkeys.parse(""), "")
        self.assertEqual(hotkeys.parse(None), "")

    def test_rejects_bad_specs(self):
        for bad in ("Ctrl+", "Ctrl", "D", "Ctrl+D+E", "Ctrl+Meta+D", "Ctrl+F13"):
            self.assertIsNone(hotkeys.parse(bad), bad)

    def test_bare_key_rejected(self):
        # 不绑裸键：会和输入抢字符
        self.assertIsNone(hotkeys.parse("K"))

    def test_to_sequence(self):
        self.assertEqual(hotkeys.to_sequence("Ctrl+Alt+D"), "<Control-Alt-d>")
        self.assertEqual(hotkeys.to_sequence("Ctrl+Shift+D"), "<Control-Shift-D>")
        self.assertEqual(hotkeys.to_sequence("Ctrl+,"), "<Control-comma>")
        self.assertEqual(hotkeys.to_sequence("Ctrl+Enter"), "<Control-Return>")
        self.assertIsNone(hotkeys.to_sequence("nope"))


class EventToSpecTests(unittest.TestCase):
    class Ev:
        def __init__(self, keysym, state):
            self.keysym = keysym
            self.state = state

    def test_ctrl_alt_letter(self):
        ev = self.Ev("d", 0x0004 | 0x20000)
        self.assertEqual(hotkeys.event_to_spec(ev), "Ctrl+Alt+D")

    def test_punctuation(self):
        self.assertEqual(hotkeys.event_to_spec(self.Ev("comma", 0x0004)), "Ctrl+,")

    def test_no_modifier_ignored(self):
        self.assertEqual(hotkeys.event_to_spec(self.Ev("d", 0)), "")


class KeysOfTests(unittest.TestCase):
    def test_defaults_when_config_empty(self):
        conf = hotkeys.keys_of({})
        self.assertEqual(conf["settings"], "Ctrl+,")
        self.assertEqual(set(conf), set(hotkeys.ACTION_IDS))

    def test_config_overrides_and_disable(self):
        conf = hotkeys.keys_of({"hotkeys": {"settings": "Ctrl+Alt+S", "weekly": ""}})
        self.assertEqual(conf["settings"], "Ctrl+Alt+S")
        self.assertEqual(conf["weekly"], "")          # 主动关掉
        self.assertEqual(conf["doctor"], "Ctrl+Alt+D")  # 没动的仍走默认

    def test_broken_value_falls_back(self):
        conf = hotkeys.keys_of({"hotkeys": {"settings": "Ctrl+"}})
        self.assertEqual(conf["settings"], "Ctrl+,")
        self.assertEqual(hotkeys.conflicts_of({"hotkeys": {"settings": "Ctrl+"}}), [])


class InstallTests(unittest.TestCase):
    def setUp(self):
        hotkeys._STATE["bound"] = set()
        hotkeys._STATE["map"] = {}

    def test_installs_default_sequences(self):
        app = FakeApp()
        seq_map = hotkeys.install(app, app.cfg)
        self.assertEqual(seq_map["<Control-comma>"], "settings")
        self.assertEqual(len(seq_map), len(hotkeys.ACTION_IDS))
        self.assertEqual(len(app.bound), len(seq_map))

    def test_reinstall_does_not_stack(self):
        app = FakeApp()
        hotkeys.install(app, app.cfg)
        first = len(app.bound)
        hotkeys.install(app, app.cfg)
        self.assertEqual(len(app.bound), first)

    def test_rebind_adds_only_new_sequences(self):
        app = FakeApp()
        hotkeys.install(app, app.cfg)
        before = len(app.bound)
        app.cfg = {"hotkeys": {"settings": "Ctrl+Alt+J"}}
        seq_map = hotkeys.install(app, app.cfg)
        self.assertEqual(seq_map["<Control-Alt-j>"], "settings")
        self.assertNotIn("<Control-comma>", seq_map)
        self.assertEqual(len(app.bound), before + 1)

    def test_disabled_action_not_bound(self):
        app = FakeApp({"hotkeys": {"weekly": ""}})
        seq_map = hotkeys.install(app, app.cfg)
        self.assertNotIn("weekly", seq_map.values())

    def test_duplicate_keys_first_wins(self):
        app = FakeApp({"hotkeys": {"home": "Ctrl+Alt+D"}})
        seq_map = hotkeys.install(app, app.cfg)
        self.assertEqual(seq_map["<Control-Alt-d>"], "home")
        self.assertEqual(hotkeys.conflicts_of(app.cfg), ["Ctrl+Alt+D"])


class WebBridgeTests(unittest.TestCase):
    """网页报上来的组合键要按配置判，不能自己写死一套。"""

    def setUp(self):
        hotkeys._STATE["bound"] = set()
        hotkeys._STATE["map"] = {}
        hotkeys._STATE["by_spec"] = {}

    def test_known_combo_maps_to_action(self):
        hotkeys.install(FakeApp(), {})
        self.assertEqual(hotkeys.spec_to_action("Ctrl+2"), "selection")
        self.assertEqual(hotkeys.spec_to_action("ctrl+alt+p"), "cost")

    def test_unknown_or_bare_combo_ignored(self):
        hotkeys.install(FakeApp(), {})
        self.assertEqual(hotkeys.spec_to_action("Ctrl+F9"), "")
        self.assertEqual(hotkeys.spec_to_action("d"), "")

    def test_follows_config_change(self):
        app = FakeApp()
        hotkeys.install(app, {})
        app.cfg = {"hotkeys": {"weekly": "Ctrl+Alt+J", "selection": ""}}
        hotkeys.install(app, app.cfg)
        self.assertEqual(hotkeys.spec_to_action("Ctrl+Alt+J"), "weekly")
        self.assertEqual(hotkeys.spec_to_action("Ctrl+2"), "")
        self.assertEqual(hotkeys.spec_to_action("Ctrl+Alt+W"), "")


class RunActionTests(unittest.TestCase):
    def test_settings_action(self):
        app = FakeApp()
        hotkeys.run_action(app, "settings")
        self.assertIn("settings", app.calls)

    def test_doctor_passes_nothing_extra(self):
        app = FakeApp()
        hotkeys.run_action(app, "doctor")
        self.assertIn(("doctor", 0), app.calls)

    def test_unknown_action_is_noop(self):
        app = FakeApp()
        self.assertIsNone(hotkeys.run_action(app, "nope"))
        # 只留一行「按了什么」，不能真的执行什么
        self.assertEqual([c for c in app.calls if c[0] != "log"], [])

    def test_failure_is_logged_not_raised(self):
        class Boom(FakeApp):
            def act_settings(self):
                raise RuntimeError("boom")
        app = Boom()
        self.assertEqual(hotkeys._dispatch(app, "settings"), "break")
        self.assertTrue(any(isinstance(c, tuple) and c[0] == "log" for c in app.calls))


class PipelineHotkeyTests(unittest.TestCase):
    """执行类热键：只代按页面按钮，不能自己另跑一套采集。"""

    class FakeWB:
        def __init__(self, alive=False):
            self.worker = None
            if alive:
                class T:
                    def is_alive(self):
                        return True
                self.worker = T()
            self.shown = 0
            self.after_calls = []

        def show_selection(self):
            self.shown += 1

        def after(self, ms, fn):
            self.after_calls.append((ms, fn))

    class FakeApp2(FakeApp):
        def __init__(self, wb):
            super().__init__()
            self._workbench = wb

    def test_defaults_bound_and_unique(self):
        conf = hotkeys.defaults()
        self.assertEqual(conf["start"], "Ctrl+Alt+S")
        self.assertEqual(conf["stop"], "Ctrl+Alt+X")
        self.assertEqual(len(set(conf.values())), len(conf))

    def test_start_switches_page_then_dispatches(self):
        from unittest.mock import patch
        wb = self.FakeWB()
        app = self.FakeApp2(wb)
        with patch("xiaoying.web_actions.dispatch") as d:
            hotkeys.run_action(app, "start")
            self.assertEqual(wb.shown, 1)
            self.assertTrue(wb.after_calls, "没等页面切完就派发了")
            wb.after_calls[0][1]()
            d.assert_called_once_with(wb, "act:pick_start")

    def test_start_refuses_when_running(self):
        from unittest.mock import patch
        wb = self.FakeWB(alive=True)
        app = self.FakeApp2(wb)
        with patch("xiaoying.web_actions.dispatch") as d:
            self.assertIsNone(hotkeys.run_action(app, "start"))
            d.assert_not_called()

    def test_stop_when_idle_does_nothing(self):
        from unittest.mock import patch
        wb = self.FakeWB()
        app = self.FakeApp2(wb)
        with patch("xiaoying.web_actions.dispatch") as d:
            self.assertIsNone(hotkeys.run_action(app, "stop"))
            d.assert_not_called()

    def test_stop_when_running_dispatches(self):
        from unittest.mock import patch
        wb = self.FakeWB(alive=True)
        app = self.FakeApp2(wb)
        with patch("xiaoying.web_actions.dispatch") as d:
            self.assertTrue(hotkeys.run_action(app, "stop"))
            d.assert_called_once_with(wb, "act:pick_stop")


if __name__ == "__main__":
    unittest.main()