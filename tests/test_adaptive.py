# -*- coding: utf-8 -*-
"""自适应规则库：改版表头对比三态、失败降权/成功恢复；临时路径隔离。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_adaptive  # noqa: E402


class TestCompareBaseline(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "runtime" / "tmp" / "adaptive_test.json"
        self.rules = selection_adaptive.AdaptiveRules(self.path)

    def tearDown(self):
        self.path.unlink(missing_ok=True)

    def test_first_run_not_changed(self):
        res = self.rules.compare_baseline("fm", ["标题", "价格"])
        self.assertFalse(res["changed"])
        self.assertEqual(res["baseline"], [])

    def test_same_heads_not_changed(self):
        self.rules.record_success("fm", ["标题", "价格", "店铺"])
        res = self.rules.compare_baseline("fm", ["标题", "价格", "店铺"])
        self.assertFalse(res["changed"])
        self.assertEqual(res["added"], [])
        self.assertEqual(res["removed"], [])

    def test_major_shift_detected(self):
        self.rules.record_success("fm", ["标题", "价格", "店铺"])
        res = self.rules.compare_baseline("fm", ["商品名", "售价", "店铺"])
        self.assertTrue(res["changed"])
        self.assertIn("标题", res["removed"])
        self.assertIn("商品名", res["added"])


class TestRecordDegrade(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "runtime" / "tmp" / "adaptive_rec.json"
        self.rules = selection_adaptive.AdaptiveRules(self.path)
        data = self.rules._read()
        plat = self.rules._platform(data, "fm")
        plat["entries"].append({
            "key": "alias:标题", "head": "标题", "to": "标题",
            "status": "active", "ok": 1, "fail": 0,
        })
        self.rules._write(data)

    def tearDown(self):
        self.path.unlink(missing_ok=True)

    def test_three_failures_degrade(self):
        for _ in range(3):
            self.rules.record("fm", "标题", ok=False)
        self.assertEqual(self.rules.entries("fm")[0]["status"], "degraded")

    def test_success_reactivates(self):
        self.rules.record("fm", "标题", ok=True)
        self.assertEqual(self.rules.entries("fm")[0]["status"], "active")

    def test_unknown_head_no_raise(self):
        self.rules.record("fm", "不存在的表头", ok=False)


if __name__ == "__main__":
    unittest.main()
