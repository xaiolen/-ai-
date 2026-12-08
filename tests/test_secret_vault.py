# -*- coding: utf-8 -*-
"""密钥库：键名判定、明文/密文计数、掩码；纯函数，不调 DPAPI 加解密。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import secret_vault as sv  # noqa: E402


class TestIsSealed(unittest.TestCase):
    def test_sealed(self):
        self.assertTrue(sv.is_sealed("enc:v1:xx"))

    def test_plain(self):
        self.assertFalse(sv.is_sealed("plain"))


class TestSecretKey(unittest.TestCase):
    def test_sensitive(self):
        for k in ("api_key", "client_secret", "access_key", "token", "password"):
            self.assertTrue(sv._is_secret_key(k), k)

    def test_non_secret(self):
        for k in ("base_url", "token_file", "stop_hotkey", "secret_file", "name"):
            self.assertFalse(sv._is_secret_key(k), k)


class TestShouldSeal(unittest.TestCase):
    def test_long_value(self):
        self.assertTrue(sv._should_seal("abcdef"))

    def test_skip_value(self):
        self.assertFalse(sv._should_seal("local"))

    def test_short_value(self):
        self.assertFalse(sv._should_seal("abc"))


class TestCount(unittest.TestCase):
    def test_plaintext_count(self):
        cfg = {"api_key": "abcdef123", "llm": {"token": "secret123"}}
        self.assertEqual(sv.count_plaintext(cfg), 2)

    def test_sealed_not_plaintext(self):
        self.assertEqual(sv.count_plaintext({"api_key": "enc:v1:xx"}), 0)

    def test_sealed_count(self):
        self.assertEqual(sv.count_sealed({"api_key": "enc:v1:xx"}), 1)
        self.assertEqual(sv.count_sealed({"api_key": "plain"}), 0)

    def test_non_secret_not_counted(self):
        self.assertEqual(sv.count_plaintext({"name": "店铺名"}), 0)


class TestMask(unittest.TestCase):
    def test_long(self):
        self.assertEqual(sv.mask("1234567890"), "1234••••7890")

    def test_short_all_dots(self):
        self.assertEqual(sv.mask("1234"), "••••")

    def test_empty(self):
        self.assertEqual(sv.mask(""), "")


if __name__ == "__main__":
    unittest.main()
