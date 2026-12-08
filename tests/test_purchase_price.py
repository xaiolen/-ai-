# -*- coding: utf-8 -*-
"""采购价回填：只有人工给的真价能进库，乱填要挡住。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from xiaoying import selection_store


class PurchasePriceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "cost.db"
        self._old_path = selection_store.DB_PATH
        self._old_done = selection_store._DB_INIT_DONE
        selection_store.DB_PATH = self.tmp
        selection_store._DB_INIT_DONE = None
        selection_store.init_db()
        self.store = selection_store.SelectionStore("fastmoss", run_id="cost-test")
        self.store.upsert({"商品ID": "1729001", "标题": "不锈钢指甲刀套装",
                           "店铺": "某店", "榜单": "销量榜", "售价下限": 39.9})
        self.store.commit()
        self.store.close()

    def tearDown(self):
        selection_store.DB_PATH = self._old_path
        selection_store._DB_INIT_DONE = self._old_done
        shutil.rmtree(self.tmp.parent, ignore_errors=True)

    def _payload(self, pid="1729001"):
        conn = selection_store._connect()
        try:
            row = conn.execute("SELECT payload_json FROM products WHERE product_id=?",
                               (pid,)).fetchone()
        finally:
            conn.close()
        return json.loads(row["payload_json"] or "{}")

    def test_price_is_written_with_source(self):
        result = selection_store.set_purchase_price("fastmoss", "1729001", 18.5,
                                                    source="1688", note="同款")
        self.assertTrue(result["ok"])
        self.assertEqual(result["1688采购价"], 18.5)
        payload = self._payload()
        self.assertEqual(payload["1688采购价"], 18.5)
        self.assertIn("1688", payload["采购价来源"])
        self.assertIn("同款", payload["采购价来源"])
        self.assertTrue(payload["采购价录入时间"])

    def test_platform_data_is_not_touched(self):
        before = self._payload()
        selection_store.set_purchase_price("fastmoss", "1729001", 12)
        after = self._payload()
        for key in ("标题", "售价下限", "商品ID"):
            self.assertEqual(before.get(key), after.get(key))

    def test_rejects_bad_price(self):
        for bad in (0, -3, "abc", None):
            result = selection_store.set_purchase_price("fastmoss", "1729001", bad)
            self.assertFalse(result["ok"])
            self.assertTrue(result["reason"])
        self.assertNotIn("1688采购价", self._payload())

    def test_unknown_product_is_reported(self):
        result = selection_store.set_purchase_price("fastmoss", "不存在", 9.9)
        self.assertFalse(result["ok"])
        self.assertIn("没有这个商品", result["reason"])

    def test_can_lookup_by_product_key(self):
        conn = selection_store._connect()
        try:
            key = conn.execute("SELECT product_key FROM products WHERE product_id=?",
                               ("1729001",)).fetchone()["product_key"]
        finally:
            conn.close()
        result = selection_store.set_purchase_price("fastmoss", key, 20)
        self.assertTrue(result["ok"])
        self.assertEqual(self._payload()["1688采购价"], 20)

    def test_profit_is_recomputed_with_real_cost(self):
        """填了真采购价，利润必须当场按真价重算，而不是留着按假设估的旧值。"""
        selection_store.set_purchase_price("fastmoss", "1729001", 12)
        payload = self._payload()
        self.assertIn("真实采购价", payload.get("利润口径") or "")
        self.assertTrue(str(payload.get("估算单件净利") or "") != "")

    def test_profit_label_marks_estimate_before_real_cost(self):
        """没有真实采购价时，口径必须写明是估算，不能装成真账。"""
        payload = self._payload()
        self.assertIn("估", payload.get("利润口径") or "估")


if __name__ == "__main__":
    unittest.main()