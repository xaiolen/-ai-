# -*- coding: utf-8 -*-
"""选品库写入层：攒批提交、脏库重建、产品 key 稳定性。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_store  # noqa: E402


class TestBatchCommit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="xy_store_")
        self._db_backup = selection_store.DB_PATH
        selection_store.DB_PATH = Path(self._tmp.name) / "t.db"
        selection_store.init_db()

    def tearDown(self):
        selection_store.DB_PATH = self._db_backup
        self._tmp.cleanup()

    def _row(self, i, **kw):
        row = {"商品ID": f"P{i}", "标题": f"商品{i}", "国家/地区": "马来西亚",
               "榜单": "销量榜", "售价下限": 20 + i, "近7天销量": 100 + i}
        row.update(kw)
        return row

    def test_commit_false_then_commit(self):
        st = selection_store.SelectionStore("fastmoss", "run_a")
        for i in range(60):
            st.upsert(self._row(i), commit=False)
        self.assertEqual(st.stats()["products"], 60)
        st.commit()
        st.close()

        st2 = selection_store.SelectionStore("fastmoss", "run_b")
        self.assertEqual(st2.stats()["products"], 60, "提交后数据应仍在")
        st2.close()

    def test_upsert_returns_merged_row(self):
        st = selection_store.SelectionStore("fastmoss", "run_c")
        first = st.upsert(self._row(1, 近7天销量=100), commit=False)
        # 7 天数据必须有明确来源才允许覆盖旧值（库里的既有规则），这里带上来源
        second = st.upsert(self._row(1, 近7天销量=250, **{"7天数据来源": "详情近7天"}),
                           commit=False)
        st.close()
        self.assertEqual(first.get("更新状态"), "新增")
        self.assertEqual(second.get("更新状态"), "更新")
        self.assertGreaterEqual(selection_store.num(second.get("近7天销量")), 250)

    def test_seven_day_without_source_keeps_old(self):
        """没标来源的 7 天数据不能把旧真值冲成新值（也不能冲成 0）。"""
        st = selection_store.SelectionStore("fastmoss", "run_c2")
        st.upsert({"商品ID": "Q1", "标题": "q", "国家/地区": "马来西亚", "榜单": "销量榜",
                   "近7天销量": 300, "7天数据来源": "详情近7天"}, commit=False)
        merged = st.upsert({"商品ID": "Q1", "标题": "q", "国家/地区": "马来西亚",
                            "榜单": "销量榜", "近7天销量": 5}, commit=False)
        st.close()
        self.assertGreaterEqual(selection_store.num(merged.get("近7天销量")), 300)

    def test_platform_isolation(self):
        a = selection_store.SelectionStore("fastmoss", "run_d")
        a.upsert(self._row(1), commit=False)
        a.commit()
        a.close()
        b = selection_store.SelectionStore("zhenghe", "run_e")
        self.assertEqual(b.stats()["products"], 0, "不同平台不应互相看到数据")
        b.close()


class TestProductKey(unittest.TestCase):
    def test_same_product_same_key(self):
        a = {"商品ID": "1729", "标题": "A", "国家/地区": "马来西亚", "榜单": "销量榜", "类目": "美妆"}
        b = {**a, "近7天销量": 999}
        self.assertEqual(selection_store.product_key("fastmoss", a),
                         selection_store.product_key("fastmoss", b))

    def test_key_does_not_move_with_country_only(self):
        a = {"商品ID": "1729", "标题": "A", "国家/地区": "马来西亚", "榜单": "销量榜"}
        b = {**a, "国家/地区": "泰国"}
        self.assertNotEqual(selection_store.product_key("fastmoss", a),
                            selection_store.product_key("fastmoss", b))


class TestDecisions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="xy_dec_")
        self._db_backup = selection_store.DB_PATH
        selection_store.DB_PATH = Path(self._tmp.name) / "d.db"
        selection_store.init_db()

    def tearDown(self):
        selection_store.DB_PATH = self._db_backup
        self._tmp.cleanup()

    def test_bulk_write_and_query(self):
        items = [
            {"rank": 37, "title": "商品37", "stage": "净利率", "reason": "净利率 3% 低于 18%",
             "detail": {"margin": 0.03}},
            {"rank": 38, "title": "商品38", "stage": "重复", "reason": "本轮重复"},
            {"rank": 39, "title": "商品39", "stage": "净利率", "reason": "净利率 5% 低于 18%"},
        ]
        n = selection_store.record_decisions_bulk("run_x", "fastmoss", items)
        self.assertEqual(n, 3)

        rows = selection_store.list_decisions(run_id="run_x")
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["stage"] for r in rows}, {"净利率", "重复"})
        one = [r for r in rows if r["rank"] == 37][0]
        self.assertIn("3%", one["reason"])
        self.assertEqual(one["detail"].get("margin"), 0.03)

        stats = selection_store.decision_stats("run_x")
        self.assertEqual(stats.get("净利率"), 2)
        self.assertEqual(stats.get("重复"), 1)

    def test_empty_items_is_noop(self):
        self.assertEqual(selection_store.record_decisions_bulk("run_y", "fastmoss", []), 0)
        self.assertEqual(selection_store.list_decisions(run_id="run_y"), [])


if __name__ == "__main__":
    unittest.main()