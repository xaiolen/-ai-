# -*- coding: utf-8 -*-
"""按钮体检：没人接线的按钮必须能被找出来并接上反馈。"""
import unittest

from xiaoying import button_audit


class TestButtonAudit(unittest.TestCase):
    def setUp(self):
        try:
            import tkinter as tk
        except Exception as e:  # 无显示环境时跳过，不让门禁红
            self.skipTest("没有 tkinter：%r" % (e,))
        self.tk = tk
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            self.root = None

    def test_dead_plain_button_found(self):
        btn = self.tk.Button(self.root, text="导出报表")
        dead = button_audit.find_dead(self.root)
        self.assertEqual([d["text"] for d in dead], ["导出报表"])
        self.assertIn("Button", dead[0]["cls"])
        btn.destroy()

    def test_wired_button_not_reported(self):
        self.tk.Button(self.root, text="有接线", command=lambda: None)
        self.assertEqual(button_audit.find_dead(self.root), [])

    def test_glass_button_without_command_found(self):
        from xiaoying import glass

        glass.GlassButton(self.root, text="开始跑榜")
        dead = button_audit.find_dead(self.root)
        self.assertEqual([d["text"] for d in dead], ["开始跑榜"])

    def test_wire_gives_feedback(self):
        got = []
        self.tk.Button(self.root, text="点我")
        dead = button_audit.wire(self.root, on_hit=got.append)
        self.assertEqual(len(dead), 1)
        self.assertEqual(button_audit.find_dead(self.root), [])
        self.assertIn("点我", button_audit.summary(dead))

    def test_summary_clean(self):
        self.assertIn("全部", button_audit.summary([]))


if __name__ == "__main__":
    unittest.main()