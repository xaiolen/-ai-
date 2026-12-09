# -*- coding: utf-8 -*-
"""旁听探针采集：平台域名判定、去重键与短路受理；纯本地逻辑，不触库断言。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import probe_collector as pc  # noqa: E402


def _reset():
    pc._seen.clear()
    pc._state.update({"posted": 0, "got": 0, "skipped": 0,
                      "last": "", "last_at": "", "error": ""})


class TestSellerPlatform(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_douyin_hosts(self):
        self.assertEqual(pc.seller_platform("jinritemai.com"), "douyin")
        self.assertEqual(pc.seller_platform("x.jinritemai.com"), "douyin")
        self.assertEqual(pc.seller_platform("douyinec.com"), "douyin")

    def test_tiktok_hosts(self):
        self.assertEqual(pc.seller_platform("tiktokglobalshop.com"), "tiktok")
        self.assertEqual(pc.seller_platform("a.b.tiktok.com"), "tiktok")

    def test_unknown_host(self):
        self.assertIsNone(pc.seller_platform("other-shop.com"))
        self.assertIsNone(pc.seller_platform(""))
        self.assertIsNone(pc.seller_platform(None))

    def test_suffix_not_partial(self):
        # jinritemai.com 不能被 jinritemai.com.evil.com 这类仿冒后缀误判。
        self.assertIsNone(pc.seller_platform("jinritemai.com.evil.com"))


class TestRecordShortCircuit(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_unknown_platform_skipped(self):
        r = pc.record_shop_probe(
            {"page_url": "https://other.com/shop", "metrics": {"gmv": 1}},
            source="https://other.com/shop")
        self.assertFalse(r["ok"])
        self.assertEqual(r["why"], "unknown_platform")
        self.assertEqual(pc._state["posted"], 0)

    def test_no_metrics_skipped(self):
        r = pc.record_shop_probe(
            {"page_url": "https://x.jinritemai.com/shop", "metrics": {}})
        self.assertFalse(r["ok"])
        self.assertEqual(r["why"], "no_metrics")
        self.assertEqual(pc._state["posted"], 0)

    def test_first_accepted_then_dedup(self):
        payload = {"page_url": "https://x.jinritemai.com/shop/order",
                   "title": "店", "metrics": {"gmv": 1000, "orders": 12}}
        first = pc.record_shop_probe(payload)
        self.assertTrue(first["ok"])
        self.assertEqual(first["platform"], "douyin")
        second = pc.record_shop_probe(payload)
        self.assertFalse(second["ok"])
        self.assertEqual(second["why"], "duplicate")

    def test_seen_key_stable(self):
        a = {"gmv": 1, "orders": 2}
        b = {"orders": 2, "gmv": 1}
        self.assertEqual(pc._seen_key("douyin", a), pc._seen_key("douyin", b))


if __name__ == "__main__":
    unittest.main()
