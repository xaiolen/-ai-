# -*- coding: utf-8 -*-
"""MiniMind 动作小脑：目标定位、意图归类、不可逆防错纯函数回归。

仅覆盖不触网络、不写 trace 文件的规则函数；health/_chat/decide 依赖外部端点，不在本测内。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying import minimind as mm


class ExtractJsonTests(unittest.TestCase):
    def test_plain_object(self):
        self.assertEqual(mm._extract_json('{"action": "click"}'), {"action": "click"})

    def test_strip_fence(self):
        obj = mm._extract_json('```json\n{"action": "type"}\n```')
        self.assertEqual(obj, {"action": "type"})

    def test_missing_json(self):
        self.assertIsNone(mm._extract_json("没有可解析的内容"))

    def test_non_dict(self):
        self.assertIsNone(mm._extract_json("[1, 2, 3]"))


class CleanTextsTests(unittest.TestCase):
    def test_non_list(self):
        self.assertEqual(mm._clean_texts("not-a-list"), [])

    def test_extract_dict_and_drop_long(self):
        texts = ["商品A", {"text": "商品B"}, {"content": "商品C"}, "", "x" * 121]
        self.assertEqual(mm._clean_texts(texts), ["商品A", "商品B", "商品C"])


class QuotedTests(unittest.TestCase):
    def test_cn_quote(self):
        self.assertEqual(mm._quoted("点「确认订单」按钮"), "确认订单")

    def test_en_quote(self):
        self.assertEqual(mm._quoted('输入"账号"'), "账号")

    def test_no_quote(self):
        self.assertEqual(mm._quoted("点击购物车"), "")


class ResolveTargetTests(unittest.TestCase):
    def test_quoted_priority(self):
        self.assertEqual(mm.resolve_target('点"详情"按钮', ["查看详情", "首页"]), "查看详情")

    def test_after_verb(self):
        self.assertEqual(mm.resolve_target("点击商品列表", ["商品列表", "首页"]), "商品列表")

    def test_missing_returns_empty(self):
        self.assertEqual(mm.resolve_target("点击不存在", ["首页"]), "")

    def test_char_overlap(self):
        self.assertEqual(mm.resolve_target("美妆口红", ["今日美妆口红专场", "天气"]), "今日美妆口红专场")


class ResolveTypeTextTests(unittest.TestCase):
    def test_quoted(self):
        self.assertEqual(mm.resolve_type_text('输入"账号"'), "账号")

    def test_after_verb(self):
        self.assertEqual(mm.resolve_type_text("填写手机号"), "手机号")


class IntentActionTests(unittest.TestCase):
    def test_irreversible_is_ask(self):
        self.assertEqual(mm.intent_action("支付订单")["action"], "ask")

    def test_wait(self):
        self.assertEqual(mm.intent_action("等待加载")["action"], "wait")

    def test_scroll(self):
        self.assertEqual(mm.intent_action("向下滚动")["action"], "scroll")

    def test_enter_key(self):
        act = mm.intent_action("按回车")
        self.assertEqual(act["action"], "key")
        self.assertEqual(act["key"], "Enter")

    def test_copy_hotkey(self):
        self.assertEqual(mm.intent_action("复制链接")["action"], "hotkey")

    def test_type_text(self):
        act = mm.intent_action("输入用户名")
        self.assertEqual(act["action"], "type")
        self.assertEqual(act["text"], "用户名")

    def test_done(self):
        self.assertEqual(mm.intent_action("任务完成")["action"], "done")

    def test_click(self):
        self.assertEqual(mm.intent_action("点击购物车")["action"], "click")

    def test_neutral_returns_none(self):
        self.assertIsNone(mm.intent_action("浏览一下页面"))


class HeuristicActionTests(unittest.TestCase):
    def test_irreversible_ask(self):
        self.assertEqual(mm.heuristic_action("删除这条记录", [])["action"], "ask")

    def test_done_phrase(self):
        self.assertEqual(mm.heuristic_action("读取并结束", [])["action"], "done")

    def test_click_when_target(self):
        act = mm.heuristic_action("点击商品列表", ["商品列表", "首页"])
        self.assertEqual(act["action"], "click")

    def test_ask_when_no_target(self):
        self.assertEqual(mm.heuristic_action("随便看看", ["首页"])["action"], "ask")


if __name__ == "__main__":
    unittest.main()
