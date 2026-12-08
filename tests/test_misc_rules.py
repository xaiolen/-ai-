# -*- coding: utf-8 -*-
"""杂项规则：节日日期补齐、资源体积汇总/格式化、诊断包脱敏纯函数回归。

只覆盖不触库、不联网、不写文件的规则函数。
"""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import festival
from xiaoying import remote_assets
from xiaoying import diag_pack


class FestivalDateTests(unittest.TestCase):
    def test_full_date_prefixes_year(self):
        year = time.strftime("%Y")
        self.assertEqual(festival._full_date("06-01"), f"{year}-06-01")

    def test_full_date_empty(self):
        year = time.strftime("%Y")
        self.assertEqual(festival._full_date(""), f"{year}-")


class RemoteBytesTests(unittest.TestCase):
    def test_total_bytes(self):
        pkgs = [{"zip_bytes": 1024}, {"zip_bytes": 2048}, {}]
        self.assertEqual(remote_assets.total_bytes(pkgs), 3072)

    def test_human_size_units(self):
        self.assertEqual(remote_assets.human_size(0), "0 B")
        self.assertEqual(remote_assets.human_size(1023), "1023 B")
        self.assertEqual(remote_assets.human_size(1024), "1.0 KB")
        self.assertEqual(remote_assets.human_size(1048576), "1.0 MB")
        self.assertEqual(remote_assets.human_size(1073741824), "1.0 GB")


class DiagMaskTests(unittest.TestCase):
    def test_mask_empty(self):
        self.assertEqual(diag_pack._mask(""), "(空)")

    def test_mask_short(self):
        self.assertEqual(diag_pack._mask("abc"), "***")

    def test_mask_long(self):
        self.assertEqual(diag_pack._mask("abcdefgh"), "abc****fgh")

    def test_secret_key(self):
        self.assertTrue(diag_pack._secret_key("api_key"))
        self.assertTrue(diag_pack._secret_key("access_token"))
        self.assertFalse(diag_pack._secret_key("name"))
        self.assertFalse(diag_pack._secret_key("base_url"))

    def test_redact_bearer(self):
        out = diag_pack._redact_text("Authorization: Bearer abc123XYZ")
        self.assertNotIn("abc123XYZ", out)

    def test_redact_userinfo(self):
        out = diag_pack._redact_text("https://user:pass@host/x")
        self.assertNotIn("pass", out)
        self.assertIn("***:***@", out)


if __name__ == "__main__":
    unittest.main()
