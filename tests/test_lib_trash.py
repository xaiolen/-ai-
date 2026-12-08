# -*- coding: utf-8 -*-
"""商品库删除 → 回收站 → 恢复 的闭环。

这条链是真出过事故的：26 条商品被一次「删除选中」清空，products 没有第二份，
只能翻导出文件手工补。现在删除前必须先归档整行。
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_store  # noqa: E402

ROW = {
    "平台": "郑和",
    "商品ID": "1730857349865244284",
    "标题": "测试商品 A",
    "店铺": "BZB & Co",
    "国家/地区": "全球",
    "榜单": "畅销商品榜",
    "售价下限": 0.21,
    "总销量": 17700,
    "总销售额": 3735.0,
    "采集时间": "2026-12-08 15:53:20",
}


class LibTrashTest(unittest.TestCase):
    def setUp(self):
        self._df = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._old_path = selection_store.DB_PATH
        self._old_done = selection_store._DB_INIT_DONE
        selection_store.DB_PATH = Path(self._df.name)
        selection_store._DB_INIT_DONE = None
        selection_store.init_db()
        st = selection_store.SelectionStore("zhenghe", "t-trash")
        st.upsert(dict(ROW))
        st.commit()
        st.close()

    def tearDown(self):
        selection_store.DB_PATH = self._old_path
        selection_store._DB_INIT_DONE = self._old_done
        try:
            Path(self._df.name).unlink()
        except OSError:
            pass

    def _count(self, sql):
        conn = selection_store._connect()
        try:
            return conn.execute(sql).fetchone()[0]
        finally:
            conn.close()

    def test_delete_then_restore(self):
        keys = [r["_key"] for r in selection_store.latest_rows("zhenghe", limit=0)]
        self.assertEqual(len(keys), 1)
        selection_store.delete_products([("zhenghe", keys[0])])
        self.assertEqual(self._count("SELECT COUNT(*) FROM products"), 0)
        self.assertEqual(self._count("SELECT COUNT(*) FROM deleted_products"), 1)

        n = selection_store.restore_deleted()
        self.assertEqual(n, 1)
        self.assertEqual(self._count("SELECT COUNT(*) FROM products"), 1)
        self.assertEqual(self._count("SELECT COUNT(*) FROM deleted_products"), 0)
        row = selection_store.latest_rows("zhenghe", limit=0)[0]
        self.assertEqual(row["标题"], "测试商品 A")
        self.assertEqual(int(float(row["总销量"])), 17700)

    def test_restore_empty_is_zero(self):
        self.assertEqual(selection_store.restore_deleted(), 0)


if __name__ == "__main__":
    unittest.main()