# -*- coding: utf-8 -*-
"""节点安全：HMAC 签名、时间戳防重放、nonce 去重、IP 白名单；纯本地离线。"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import node_security  # noqa: E402


class TestSignHeaders(unittest.TestCase):
    def test_signs_when_token_present(self):
        h = node_security.sign_headers("tok", "POST", "/api", b"{}")
        self.assertIn(node_security.SIG_HEADER, h)
        self.assertIn(node_security.NONCE_HEADER, h)

    def test_empty_token_returns_empty(self):
        self.assertEqual(node_security.sign_headers("", "GET", "/api"), {})


class TestVerifyRequest(unittest.TestCase):
    def setUp(self):
        self.token = "secret-tok"
        self.cache = node_security.NonceCache()

    def _headers(self, **overrides):
        h = {"Authorization": "Bearer " + self.token}
        h.update(node_security.sign_headers(self.token, "POST", "/api", b"{}"))
        h.update(overrides)
        return h

    def test_valid_signature_ok(self):
        ok, reason = node_security.verify_request(self._headers(), "POST", "/api", b"{}",
                                                 self.token, self.cache)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

    def test_wrong_bearer_rejected(self):
        h = self._headers(Authorization="Bearer other")
        ok, reason = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertFalse(ok)
        self.assertEqual(reason, "unauthorized")

    def test_missing_signature_headers(self):
        h = {"Authorization": "Bearer " + self.token}
        ok, reason = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertFalse(ok)
        self.assertEqual(reason, "missing signature headers")

    def test_bad_timestamp(self):
        h = self._headers(**{node_security.TS_HEADER: "not-a-number"})
        ok, reason = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertFalse(ok)
        self.assertEqual(reason, "bad timestamp")

    def test_expired_timestamp(self):
        old = str(int(time.time()) - node_security.MAX_SKEW - 60)
        h = self._headers(**{node_security.TS_HEADER: old})
        ok, reason = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertFalse(ok)
        self.assertEqual(reason, "timestamp expired")

    def test_bad_signature(self):
        h = self._headers(**{node_security.SIG_HEADER: "deadbeef"})
        ok, reason = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertFalse(ok)
        self.assertEqual(reason, "bad signature")

    def test_replay_nonce_rejected(self):
        h = self._headers()
        ok1, _ = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertTrue(ok1)
        ok2, reason = node_security.verify_request(h, "POST", "/api", b"{}", self.token, self.cache)
        self.assertFalse(ok2)
        self.assertEqual(reason, "replay detected")


class TestNonceCache(unittest.TestCase):
    def test_first_then_duplicate(self):
        c = node_security.NonceCache()
        self.assertTrue(c.check_and_add("n1"))
        self.assertFalse(c.check_and_add("n1"))

    def test_distinct_nonces_allowed(self):
        c = node_security.NonceCache()
        self.assertTrue(c.check_and_add("n1"))
        self.assertTrue(c.check_and_add("n2"))


class TestIPAllowList(unittest.TestCase):
    def setUp(self):
        self.wl = node_security.IPAllowList(["10.0.0.0/8"], allow_local=True)

    def test_loopback_allowed(self):
        self.assertTrue(self.wl.allowed("127.0.0.1"))

    def test_whitelisted_allowed(self):
        self.assertTrue(self.wl.allowed("10.1.2.3"))

    def test_outside_rejected(self):
        self.assertFalse(self.wl.allowed("8.8.8.8"))

    def test_garbage_ip_rejected(self):
        self.assertFalse(self.wl.allowed("not-an-ip"))


if __name__ == "__main__":
    unittest.main()
