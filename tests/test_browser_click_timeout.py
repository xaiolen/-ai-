# -*- coding: utf-8 -*-
"""BrowserService.click 必须接受可选 timeout 形参并透传给 call。

回归背景：selection_pipeline 评论页签切换调用 b.click(text=kw, timeout=1.5)，
早期 click 签名没有 timeout，调用即抛 TypeError 被外层 except 吞掉，导致页签
切换静默失效。这里用桩替换 call，只校验签名与参数透传，不启动真实浏览器。
"""
import unittest

from xiaoying.browser import BrowserService


class TestBrowserClickTimeout(unittest.TestCase):
    def setUp(self):
        self.svc = BrowserService()
        self.calls = []

        def fake_call(cmd, args=None, timeout=None, auto_start=True):
            self.calls.append((cmd, dict(args or {}), timeout))
            return {"ok": True}

        self._orig_call = self.svc.call
        self.svc.call = fake_call

    def tearDown(self):
        self.svc.call = self._orig_call

    def test_click_accepts_timeout_and_passes_through(self):
        res = self.svc.click(text="Reviews", timeout=1.5)
        self.assertTrue(res.get("ok"))
        self.assertEqual(len(self.calls), 1)
        cmd, args, timeout = self.calls[0]
        self.assertEqual(cmd, "click")
        self.assertEqual(args["text"], "Reviews")
        self.assertEqual(args["selector"], "")
        self.assertEqual(args["index"], 0)
        self.assertEqual(timeout, 1.5)

    def test_click_default_timeout_is_used(self):
        self.svc.click(selector="button.login")
        _cmd, _args, timeout = self.calls[0]
        self.assertIsNotNone(timeout)

    def test_click_index_kept(self):
        self.svc.click(text="佣金", index=2, timeout=4.0)
        _cmd, args, timeout = self.calls[0]
        self.assertEqual(args["index"], 2)
        self.assertEqual(timeout, 4.0)


class TestBrowserWaitFor(unittest.TestCase):
    def setUp(self):
        self.svc = BrowserService()
        self.js_seen = []
        self.result = False

        def fake_call(cmd, args=None, timeout=None, auto_start=True):
            if cmd == "eval":
                self.js_seen.append((args or {}).get("js", ""))
            return {"result": self.result}

        self._orig_call = self.svc.call
        self.svc.call = fake_call

    def tearDown(self):
        self.svc.call = self._orig_call

    def test_wait_for_accepts_selector_list(self):
        self.result = True
        res = self.svc.wait_for(selector=["table tbody tr", "a[href]"], timeout=1.0)
        self.assertTrue(res["ok"])
        self.assertIn("table tbody tr", self.js_seen[0])
        self.assertIn("a[href]", self.js_seen[0])

    def test_wait_for_accepts_text_list(self):
        self.result = True
        res = self.svc.wait_for(text=["总GMV", "佣金"], timeout=1.0)
        self.assertTrue(res["ok"])
        self.assertIn("总GMV", self.js_seen[0])
        self.assertIn("佣金", self.js_seen[0])

    def test_wait_for_timeout_returns_structured_gap(self):
        self.result = False
        res = self.svc.wait_for(text="总GMV", timeout=0.2)
        self.assertFalse(res["ok"])
        self.assertFalse(res["found"])
        self.assertEqual(res["error"], "等待超时")
        self.assertEqual(res["text"], "总GMV")


if __name__ == "__main__":
    unittest.main()
