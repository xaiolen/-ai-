"""WebHost 求值回传通道的纯逻辑测试（不启动 WebView2 实例）。

只覆盖：req_id 配对、成功结果 JSON 解析、失败回传、未知 id 忽略。
真实起停/出帧/消息往返仍需真机冒烟。
"""
import unittest
from pathlib import Path

from xiaoying.web_host import WebHost, _normalize_url

ROOT = Path(__file__).resolve().parent.parent


class _FakeWidget:
    """假 Tk 控件：after 直接同步执行，避开事件循环。"""

    def after(self, _ms, fn):
        fn()


def _make_host() -> WebHost:
    return WebHost(_FakeWidget(), ROOT / "docs", ROOT / "runtime" / "webview2" / "_eval_test")


class EvalDeliverTest(unittest.TestCase):
    def test_success_result_is_json_parsed(self):
        host = _make_host()
        got = {}
        rid = host.eval_script("return {a: 1, b: 'x'}", lambda p: got.update(p))
        host._deliver_eval({"__eval": rid, "ok": True, "data": '{"a": 1, "b": "x"}'})
        self.assertTrue(got["ok"])
        self.assertEqual({"a": 1, "b": "x"}, got["result"])
        self.assertEqual("", got["error"])
        self.assertNotIn(rid, host._eval_pending)

    def test_error_payload_keeps_message(self):
        host = _make_host()
        got = {}
        rid = host.eval_script("return 1", lambda p: got.update(p))
        host._deliver_eval({"__eval": rid, "ok": False, "err": "boom"})
        self.assertFalse(got["ok"])
        self.assertEqual("boom", got["error"])
        self.assertIsNone(got["result"])

    def test_unknown_id_is_ignored(self):
        host = _make_host()
        host._deliver_eval({"__eval": 99999, "ok": True, "data": "1"})
        self.assertEqual({}, host._eval_pending)

    def test_non_string_result_passthrough(self):
        host = _make_host()
        got = {}
        rid = host.eval_script("return 2", lambda p: got.update(p))
        host._deliver_eval({"__eval": rid, "ok": True, "data": 7})
        self.assertTrue(got["ok"])
        self.assertEqual(7, got["result"])


class NavCommandsTest(unittest.TestCase):
    def test_nav_commands_enqueue(self):
        host = _make_host()
        host.back()
        host.forward()
        host.reload()
        host.navigate("https://example.com/")
        kinds = [k for k, _ in host._q.queue]
        self.assertEqual(["back", "forward", "reload", "nav"], kinds)


class ToolbarFlagTest(unittest.TestCase):
    def test_default_no_toolbar(self):
        host = _make_host()
        self.assertFalse(host._with_toolbar)
        self.assertIsNone(host._addr_box)
        self.assertIsNone(host._back_btn)
        self.assertIsNone(host._fwd_btn)

    def test_toolbar_enabled_flag(self):
        host = WebHost(_FakeWidget(), ROOT / "docs", ROOT / "runtime" / "webview2" / "_tb_test",
                       with_toolbar=True)
        self.assertTrue(host._with_toolbar)


class NormalizeUrlTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual("", _normalize_url(""))
        self.assertEqual("", _normalize_url("   "))

    def test_scheme_preserved(self):
        self.assertEqual("https://a.com/x", _normalize_url("https://a.com/x"))
        self.assertEqual("http://a.com", _normalize_url("http://a.com"))

    def test_bare_domain_gets_https(self):
        self.assertEqual("https://example.com", _normalize_url("example.com"))

    def test_non_domain_rejected(self):
        self.assertEqual("", _normalize_url("just a search phrase"))
        self.assertEqual("", _normalize_url("localhost"))


if __name__ == "__main__":
    unittest.main()