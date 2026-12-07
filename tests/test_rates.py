# -*- coding: utf-8 -*-
"""汇率 / 费率 / 当日税率 的单元测试（默认不联网，全走可复现路径）。

跑法： py\\python.exe -m unittest discover -s tests -t .
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import rates  # noqa: E402


class TempCacheMixin:
    """把 rates 的缓存目录与税率表指到临时目录，测试不碰 runtime 真数据。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="xy_rates_")
        self.tmp = Path(self._tmp.name)
        self._cache_backup = rates._cache_dir
        rates._cache_dir = lambda: self.tmp  # type: ignore[assignment]

    def tearDown(self):
        rates._cache_dir = self._cache_backup  # type: ignore[assignment]
        self._tmp.cleanup()


class TestCountry(unittest.TestCase):
    def test_chinese_names(self):
        self.assertEqual(rates.country_code("马来西亚"), "MY")
        self.assertEqual(rates.country_code("越南"), "VN")   # 两位中文曾被误当 ISO 代码
        self.assertEqual(rates.country_code("泰国"), "TH")

    def test_iso_passthrough(self):
        self.assertEqual(rates.country_code("my"), "MY")

    def test_unknown_returns_empty(self):
        self.assertEqual(rates.country_code("火星"), "")
        self.assertEqual(rates.country_code(""), "")

    def test_currency(self):
        self.assertEqual(rates.currency_of("马来西亚"), "MYR")
        self.assertEqual(rates.currency_of("火星"), "")


class TestFx(TempCacheMixin, unittest.TestCase):
    def test_offline_table_when_no_network(self):
        out = rates.fx_rate("MYR", "CNY", allow_network=False)
        self.assertTrue(out["ok"])
        self.assertGreater(out["rate"], 0)
        self.assertTrue(out["stale"])
        self.assertIn("离线", out["source"])

    def test_network_result_is_cached(self):
        calls = {"n": 0}

        def fake_fetch(base, quote):
            calls["n"] += 1
            return {"rate": 1.2345, "as_of": "2026-12-07", "source": "fake"}

        orig = rates._fetch_fx
        rates._fetch_fx = fake_fetch
        try:
            a = rates.fx_rate("MYR", "CNY", ttl_hours=12)
            b = rates.fx_rate("MYR", "CNY", ttl_hours=12)
        finally:
            rates._fetch_fx = orig
        self.assertAlmostEqual(a["rate"], 1.2345)
        self.assertFalse(a["stale"])
        self.assertAlmostEqual(b["rate"], 1.2345)
        self.assertEqual(calls["n"], 1, "第二次应命中缓存，不再联网")

    def test_same_currency_is_one(self):
        out = rates.fx_rate("CNY", "CNY", allow_network=False)
        self.assertTrue(out["ok"])
        self.assertEqual(out["rate"], 1.0)

    def test_unknown_currency_not_invented(self):
        out = rates.fx_rate("XYZ", "CNY", allow_network=False)
        self.assertFalse(out["ok"])
        self.assertEqual(out["rate"], 0.0)


class TestFees(TempCacheMixin, unittest.TestCase):
    def test_builtin_table(self):
        fee = rates.fee_profile("tiktok", "马来西亚", allow_network=False)
        self.assertTrue(fee["ok"])
        self.assertAlmostEqual(fee["platform_rate"], 0.06)
        self.assertIn("内置", fee["source"])

    def test_tax_rate_not_double_charged_by_default(self):
        """内置表 tax_rate 必须是 0：VAT 已含在售价里，再扣一遍会把利润算成亏。"""
        for (plat, code), row in rates.DEFAULT_FEES.items():
            self.assertEqual(row["tax_rate"], 0.0, f"{plat}:{code} 的 tax_rate 应为 0")

    def test_manual_mode_keeps_hand_filled(self):
        cfg = {"platform_rate": 0.05, "rate_source": "manual"}
        out, _meta = rates.apply_to_profit_cfg(
            cfg, "tiktok", "马来西亚", allow_network=False)
        self.assertAlmostEqual(out["platform_rate"], 0.05)

    def test_auto_mode_applies_fee(self):
        out, meta = rates.apply_to_profit_cfg(
            {"enabled": True}, "tiktok", "马来西亚", allow_network=False)
        self.assertAlmostEqual(out["platform_rate"], 0.06)
        self.assertTrue(rates.describe(meta))


class TestLocalTax(unittest.TestCase):
    def test_reads_repo_table(self):
        t = rates.local_tax("马来西亚")
        self.assertTrue(t["ok"])
        self.assertAlmostEqual(t["rate"], 0.10)

    def test_unknown_country(self):
        self.assertFalse(rates.local_tax("火星")["ok"])

    def test_expired_window_rolls_to_next(self):
        """过了 to 就按 next 档算，不靠人记「今年该用几档」。"""
        data = {"updated": "2026-12-05", "rates": {
            "测试国": {"v": 0.08, "name": "VAT", "from": "2025-07-01",
                     "to": "2000-01-01", "next": 0.10, "src": "测试"}}}
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)  # 不关 fd 的话 Windows 上删不掉这个文件
        Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        orig = rates._tax_file
        rates._tax_file = lambda: Path(path)
        try:
            t = rates.local_tax("测试国")
        finally:
            rates._tax_file = orig
            Path(path).unlink(missing_ok=True)
        self.assertTrue(t["ok"])
        self.assertAlmostEqual(t["rate"], 0.10)
        self.assertIn("新档", t["note"])


if __name__ == "__main__":
    unittest.main()