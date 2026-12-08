# -*- coding: utf-8 -*-
"""三平台多级类目树：种子兜底、缓存覆盖、路径定位、重建与同步状态。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from xiaoying import category_tree as ct


class _Var:
    """记录 set 值的假 Tk 变量，供筛选映射用例断言。"""

    def __init__(self, v: str = "全部"):
        self.v = v

    def set(self, x: str) -> None:
        self.v = str(x)

    def get(self) -> str:
        return self.v


class TestCategoryTree(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="xy_cat_"))
        self.cache = self.dir / "categories.json"
        self.patch_dir = mock.patch.object(ct, "CACHE_DIR", self.dir)
        self.patch_file = mock.patch.object(ct, "CACHE_FILE", self.cache)
        self.patch_dir.start()
        self.patch_file.start()

    def tearDown(self):
        self.patch_dir.stop()
        self.patch_file.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_seed_level1_nonempty(self):
        for plat in ("fastmoss", "zhenghe", "feigua"):
            self.assertTrue(ct.level1(plat), "%s 一级类目为空" % plat)
            self.assertEqual(ct.level1_with_all(plat)[0], "全部")

    def test_fastmoss_level2_level3(self):
        l1 = ct.level1("fastmoss")
        self.assertIn("美妆个护", l1)
        l2 = ct.children("fastmoss", "美妆个护")
        self.assertIn("护肤", l2)
        l3 = ct.children("fastmoss", "美妆个护", "护肤")
        self.assertIn("面部护理", l3)

    def test_find_path_skips_all(self):
        node = ct.find("fastmoss", ["全部", "美妆个护", "全部", "护肤"])
        self.assertIsNotNone(node)
        self.assertEqual(node["name"], "护肤")
        self.assertIsNone(ct.find("fastmoss", ["不存在的一级"]))

    def test_cache_overrides_seed(self):
        ct.save("zhenghe", [{"name": "测试一级", "id": "",
                             "children": [{"name": "测试二级", "id": "z9", "children": []}]}])
        self.assertEqual(ct.level1("zhenghe"), ["测试一级"])
        self.assertEqual(ct.children("zhenghe", "测试一级"), ["测试二级"])
        self.assertEqual(ct.category_id("zhenghe", ["测试一级", "测试二级"]), "z9")

    def test_broken_cache_falls_back_seed(self):
        self.cache.write_text("{坏 json", encoding="utf-8")
        self.assertTrue(ct.level1("zhenghe"))  # 不抛错，回退种子

    def test_rebuild_tree_levels(self):
        flat = [
            {"name": "A", "id": "1", "level": "1"},
            {"name": "A1", "id": "2", "level": "2"},
            {"name": "A1x", "id": "3", "level": "3"},
            {"name": "B", "id": "4", "level": "1"},
        ]
        tree = ct._rebuild_tree(flat)
        self.assertEqual([n["name"] for n in tree], ["A", "B"])
        a = tree[0]
        self.assertEqual(a["children"][0]["name"], "A1")
        self.assertEqual(a["children"][0]["children"][0]["name"], "A1x")

    def test_sync_fastmoss_no_key(self):
        import xiaoying.fastmoss_api as fm
        with mock.patch.object(fm, "fetch_categories",
                               return_value={"ok": False, "categories": [], "error": "未配置 API Key"}):
            res = ct.sync_fastmoss()
        self.assertFalse(res["ok"])
        self.assertEqual(res["count"], 0)

    def test_sync_fastmoss_ok_writes_cache(self):
        fake = {"ok": True, "categories": [
            {"name": "数码", "id": "10", "level": "1"},
            {"name": "手机", "id": "11", "level": "2"},
        ]}
        import xiaoying.fastmoss_api as fm
        with mock.patch.object(fm, "fetch_categories", return_value=fake):
            res = ct.sync_fastmoss(key="x")
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(ct.level1("fastmoss"), ["数码"])

    def test_sync_web_pending(self):
        for plat in ("zhenghe", "feigua"):
            res = ct.sync_web(plat)
            self.assertFalse(res["ok"])
            self.assertTrue(res["pending"])
        self.assertFalse(ct.sync_web("fastmoss")["ok"])

    def test_to_frontend_slim(self):
        slim = ct.to_frontend("fastmoss")
        self.assertIsInstance(slim, list)
        if slim:
            self.assertNotIn("id", slim[0])
            self.assertIn("children", slim[0])


class TestWebActionsMeta(unittest.TestCase):
    def test_platform_meta_exposes_tree(self):
        from xiaoying import web_actions
        ui = SimpleNamespace(current_platform="fastmoss")
        meta = web_actions._platform_meta(ui)
        self.assertIn("category_tree", meta)
        self.assertEqual(meta["categories"][0], "全部")
        self.assertTrue(meta["category_tree"])

    def test_sync_action_registered(self):
        from xiaoying import web_actions
        self.assertIn("sync_categories", web_actions._ACTIONS)

    def test_sync_categories_no_key_safe(self):
        from xiaoying import web_actions
        ui = SimpleNamespace(current_platform="fastmoss")
        # 无 Key 时不抛错，走 warn 降级
        web_actions._sync_categories(ui, {"platform": "fastmoss"})
        web_actions._sync_categories(ui, {"platform": "zhenghe"})

    def test_apply_filters_maps_subcategory(self):
        from xiaoying import web_actions
        ui = SimpleNamespace(
            current_platform="fastmoss",
            rank_var=_Var(), country_var=_Var(), category_var=_Var(),
            shop_type_var=_Var(), subcategory_var=_Var(), subsubcategory_var=_Var(),
            period_var=_Var(), start_var=_Var(), end_var=_Var(),
            page_start_var=_Var(), page_end_var=_Var(), page_mode_var=_Var())
        web_actions._apply_filters(ui, {"platform": "fastmoss", "cat": "美妆个护",
                                        "cat2": "护肤", "cat3": "面部护理"})
        self.assertEqual(ui.category_var.get(), "美妆个护")
        self.assertEqual(ui.subcategory_var.get(), "护肤")
        self.assertEqual(ui.subsubcategory_var.get(), "面部护理")

    def test_apply_filters_clears_missing_subcategory(self):
        from xiaoying import web_actions
        ui = SimpleNamespace(
            current_platform="fastmoss",
            rank_var=_Var(), country_var=_Var(), category_var=_Var(),
            shop_type_var=_Var(), subcategory_var=_Var("旧二级"),
            subsubcategory_var=_Var("旧三级"),
            period_var=_Var(), start_var=_Var(), end_var=_Var(),
            page_start_var=_Var(), page_end_var=_Var(), page_mode_var=_Var())
        # 只带一级、不带二三级：旧子类目必须清成「全部」，不能残留
        web_actions._apply_filters(ui, {"platform": "fastmoss", "cat": "美妆个护"})
        self.assertEqual(ui.subcategory_var.get(), "全部")
        self.assertEqual(ui.subsubcategory_var.get(), "全部")


if __name__ == "__main__":
    unittest.main()
