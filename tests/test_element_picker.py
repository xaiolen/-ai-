# -*- coding: utf-8 -*-
"""元素拾取：元素库条目 → 步骤参数纯数据转换回归。

只覆盖不触 UIA / Tk / 截图的转换函数；start_pick / probe_element 依赖屏幕与界面，不在本测内。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import element_picker as ep


class MakeElementTests(unittest.TestCase):
    def test_label_from_name(self):
        el = ep.make_element({"name": "商品列表", "source": "win32",
                              "selector": {}, "window": {}, "rect": [10, 20, 110, 60],
                              "anchor": [10, 20]})
        self.assertEqual(el["name"], "商品列表")
        self.assertEqual(el["source"], "win32")
        self.assertEqual(el["hits"], 1)
        self.assertTrue(el["id"].startswith("el_"))

    def test_label_fallback_coord(self):
        el = ep.make_element({"rect": [10, 20, 30, 40]})
        self.assertEqual(el["name"], "坐标元素 (10,20)")


class MakeWebElementTests(unittest.TestCase):
    def test_text_label(self):
        el = ep.make_web_element({"text": "提交", "tag": "button", "css": "#submit",
                                  "rect": [5, 6, 100, 30], "title": "t", "url": "u"})
        self.assertEqual(el["name"], "提交")
        self.assertEqual(el["source"], "web")
        self.assertEqual(el["rect"], [5, 6, 105, 36])
        self.assertEqual(el["window"]["url"], "u")

    def test_tag_label_when_no_text(self):
        el = ep.make_web_element({"tag": "a", "rect": [0, 0, 10, 10]})
        self.assertEqual(el["name"], "网页 a")


class WebStepParamsTests(unittest.TestCase):
    def test_click_with_css(self):
        item = {"id": "el1", "selector": {"css": "#a"}, "window": {"url": "u"}}
        p = ep.web_click_step_params(item)
        self.assertEqual(p["selector_ref"], "el1")
        self.assertEqual(p["selector"], "#a")
        self.assertEqual(p["text"], "")
        self.assertEqual(p["url"], "u")

    def test_click_text_when_no_css(self):
        item = {"id": "el1", "selector": {"text": "提交"}, "window": {"url": "u"}}
        p = ep.web_click_step_params(item)
        self.assertEqual(p["selector"], "")
        self.assertEqual(p["text"], "提交")

    def test_input_params(self):
        item = {"id": "el2", "selector": {"aria_label": "账号"}, "window": {"url": "u"}}
        p = ep.web_input_step_params(item, text="abc")
        self.assertEqual(p["label"], "账号")
        self.assertEqual(p["value"], "abc")
        self.assertEqual(p["clear"], "True")


class SelectorForStepTests(unittest.TestCase):
    def test_selector_merges_rect_anchor(self):
        sel = ep.selector_for_step({"selector": {"css": "#a"},
                                    "rect": [1, 2, 3, 4], "anchor": [1, 2]})
        self.assertEqual(sel["css"], "#a")
        self.assertEqual(sel["rect"], [1, 2, 3, 4])
        self.assertEqual(sel["anchor"], [1, 2])
        self.assertEqual(sel["index"], 0)


class NativeStepParamsTests(unittest.TestCase):
    def test_click_params(self):
        item = {"id": "el3", "selector": {"css": "#b"}, "window": {"title": "w"},
                "rect": [1, 2, 3, 4], "anchor": [1, 2]}
        p = ep.click_step_params(item)
        self.assertEqual(p["block"], "win32.element.click")
        self.assertEqual(p["selector_ref"], "el3")
        self.assertEqual(p["element"]["css"], "#b")

    def test_input_params(self):
        item = {"id": "el4", "selector": {}, "window": {}, "rect": [1, 2, 3, 4], "anchor": [1, 2]}
        p = ep.input_step_params(item, text="x")
        self.assertEqual(p["block"], "win32.element.input")
        self.assertEqual(p["text"], "x")

    def test_coord_click_center(self):
        p = ep.coord_click_params({"rect": [0, 0, 100, 200]})
        self.assertEqual(p["type"], "click_at")
        self.assertEqual((p["x"], p["y"]), (50, 100))

    def test_coord_click_text_for_ocr(self):
        p = ep.coord_click_params({"source": "ocr", "rect": [0, 0, 100, 200]}, text="商品")
        self.assertEqual(p["type"], "click_text")
        self.assertEqual(p["text"], "商品")


if __name__ == "__main__":
    unittest.main()
