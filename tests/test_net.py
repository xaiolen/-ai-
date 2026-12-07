# -*- coding: utf-8 -*-
"""统一出网层的边界测试：超时档位、请求头合并、字节上限。

不打真实网络：把 urlopen 换成假的响应对象，只验"我们自己的逻辑"。
"""
import io
import unittest
from unittest.mock import patch

from xiaoying import net


class FakeResp(io.BytesIO):
    """够用的假响应：支持 with 语句，read(n) 按 BytesIO 走。"""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TimeoutTests(unittest.TestCase):
    def test_known_kinds(self):
        self.assertEqual(net.timeout("probe"), 2.0)
        self.assertEqual(net.timeout("image"), 6.0)
        self.assertEqual(net.timeout("HTML"), 12.0)

    def test_unknown_kind_falls_back(self):
        self.assertEqual(net.timeout("nope", 5.0), 5.0)
        self.assertEqual(net.timeout("", 7.0), 7.0)

    def test_table_covers_every_value(self):
        for k, v in net.TIMEOUTS.items():
            self.assertGreater(v, 0, k)
            self.assertLessEqual(v, 60, k)


class HeaderTests(unittest.TestCase):
    def test_default_ua_is_browser_like(self):
        h = net.headers()
        self.assertIn("Mozilla/5.0", h["User-Agent"])
        self.assertEqual(h["User-Agent"], net.BROWSER_UA)

    def test_extra_overrides_and_drops_none(self):
        h = net.headers({"Accept": "text/html", "Referer": None})
        self.assertEqual(h["Accept"], "text/html")
        self.assertNotIn("Referer", h)

    def test_does_not_mutate_input(self):
        src = {"X-Test": "1"}
        net.headers(src)
        self.assertEqual(src, {"X-Test": "1"})


class FetchTests(unittest.TestCase):
    def test_reads_all_when_under_cap(self):
        with patch("urllib.request.urlopen", return_value=FakeResp(b"hello")):
            self.assertEqual(net.fetch_bytes("http://x/", max_bytes=100), b"hello")

    def test_stops_at_cap(self):
        payload = b"a" * 500
        with patch("urllib.request.urlopen", return_value=FakeResp(payload)):
            out = net.fetch_bytes("http://x/", max_bytes=128)
        self.assertEqual(len(out), 128)

    def test_text_decode_is_forgiving(self):
        raw = "中文".encode("utf-8") + b"\xff"
        with patch("urllib.request.urlopen", return_value=FakeResp(raw)):
            out = net.fetch_text("http://x/")
        self.assertTrue(out.startswith("中文"))

    def test_timeout_kind_reaches_urlopen(self):
        with patch("urllib.request.urlopen", return_value=FakeResp(b"")) as u:
            net.fetch_bytes("http://x/", kind="image")
        self.assertEqual(u.call_args.kwargs.get("timeout"), 6.0)


if __name__ == "__main__":
    unittest.main()