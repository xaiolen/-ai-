# -*- coding: utf-8 -*-
"""删商品时本地主图同步清理的纯逻辑测试（临时库 + 临时图片目录，不碰真实数据）。

覆盖：
- 图片字段解析：在线图/数据图/空值不认；相对名落到图片目录；越界路径拒绝。
- delete_products：在售商品删除后其本地图被删；仍被其它在售商品引用的同图保留。
- cleanup_orphan_images：未被引用的孤儿图删除，被在售/回收站引用的图保留。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import selection_store  # noqa: E402


class ImagePathTest(unittest.TestCase):
    def setUp(self):
        self._dir = Path(tempfile.mkdtemp(prefix="xy_img_"))
        self._old = selection_store.IMAGE_DIR
        selection_store.IMAGE_DIR = self._dir

    def tearDown(self):
        selection_store.IMAGE_DIR = self._old
        for p in self._dir.iterdir():
            p.unlink()
        self._dir.rmdir()

    def test_remote_and_data_rejected(self):
        self.assertIsNone(selection_store._image_local_path("https://a.com/x.jpg"))
        self.assertIsNone(selection_store._image_local_path("http://a.com/x.jpg"))
        self.assertIsNone(selection_store._image_local_path("data:image/jpeg;base64,xxx"))
        self.assertIsNone(selection_store._image_local_path(""))

    def test_bare_name_resolves_in_image_dir(self):
        f = self._dir / "rank001_abc.jpg"
        f.write_bytes(b"x")
        p = selection_store._image_local_path("rank001_abc.jpg")
        self.assertEqual(p, f.resolve())

    def test_outside_dir_rejected(self):
        outside = Path(tempfile.gettempdir()) / "xy_outside.jpg"
        try:
            self.assertIsNone(selection_store._image_local_path(str(outside)))
        finally:
            if outside.exists():
                outside.unlink()


class DeleteImagesTest(unittest.TestCase):
    def setUp(self):
        self._df = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._old_db = selection_store.DB_PATH
        self._old_done = selection_store._DB_INIT_DONE
        self._old_img = selection_store.IMAGE_DIR
        selection_store.DB_PATH = Path(self._df.name)
        selection_store._DB_INIT_DONE = None
        self._img = Path(tempfile.mkdtemp(prefix="xy_img_"))
        selection_store.IMAGE_DIR = self._img
        selection_store.init_db()

        self.a = self._img / "rank001_a.jpg"
        self.b = self._img / "rank002_b.jpg"
        self.a.write_bytes(b"aaa")
        self.b.write_bytes(b"bbb")

        conn = selection_store._connect()
        try:
            for key, img in (("k1", self.a), ("k2", self.b)):
                payload = json.dumps({"主图": str(img)}, ensure_ascii=False)
                conn.execute(
                    "INSERT INTO products(platform, product_key, image, payload_json)"
                    " VALUES(?,?,?,?)",
                    ("zp", key, str(img), payload))
            conn.commit()
        finally:
            conn.close()

    def tearDown(self):
        selection_store.DB_PATH = self._old_db
        selection_store._DB_INIT_DONE = self._old_done
        selection_store.IMAGE_DIR = self._old_img
        try:
            Path(self._df.name).unlink()
        except OSError:
            pass
        for p in self._img.iterdir():
            p.unlink()
        self._img.rmdir()

    def test_delete_removes_only_its_own_image(self):
        n = selection_store.delete_products([("zp", "k1")])
        self.assertEqual(n, 1)
        self.assertFalse(self.a.exists(), "被删商品的主图应一并删除")
        self.assertTrue(self.b.exists(), "另一在售商品的主图应保留")

    def test_orphan_cleanup_keeps_referenced(self):
        # k2 仍在售，b 被引用；目录里另放一张没人引用的孤儿图 c。
        c = self._img / "rank003_c.jpg"
        c.write_bytes(b"ccc")
        res = selection_store.cleanup_orphan_images()
        self.assertTrue(self.b.exists())
        self.assertFalse(c.exists())
        self.assertEqual(res["deleted"], 1)

    def test_shared_image_not_deleted_when_one_removed(self):
        # 两款复用同一张图：删掉 k1，图还被 k2 引用，不能删。
        shared = self._img / "shared.jpg"
        shared.write_bytes(b"shared")
        conn = selection_store._connect()
        try:
            conn.execute(
                "INSERT INTO products(platform, product_key, image, payload_json)"
                " VALUES(?,?,?,?)",
                ("zp", "k3", str(shared),
                 json.dumps({"主图": str(shared)}, ensure_ascii=False)))
            conn.commit()
        finally:
            conn.close()
        selection_store.delete_products([("zp", "k1")])
        self.assertTrue(shared.exists(), "复用图仍被 k3 引用，应保留")


if __name__ == "__main__":
    unittest.main()
