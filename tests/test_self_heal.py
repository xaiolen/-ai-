# -*- coding: utf-8 -*-
"""自愈智能体：界面改了要能认出来并找回来，不能抛异常。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from xiaoying import self_heal


def _page(text="", nodes=None, url=""):
    return {"url": url, "text": text, "nodes": nodes or []}


class TestFingerprint(unittest.TestCase):
    def test_rank_page(self):
        fp = self_heal.fingerprint(_page("热销榜 排行 商品 销量"))
        self.assertEqual(fp["kind"], "rank_list")

    def test_unknown_when_empty(self):
        self.assertEqual(self_heal.fingerprint(_page(""))["kind"], "unknown")


class TestLocate(unittest.TestCase):
    def test_exact_hit(self):
        page = _page("以图搜款", [{"text": "以图搜款", "sel": "#pic"}])
        hit = self_heal.locate(page, "img_search_entry")
        self.assertTrue(hit["ok"])
        self.assertEqual(hit["by"], "exact")

    def test_alias_hit_when_renamed(self):
        # 平台把"以图搜款"改名成"按图搜索"
        page = _page("按图搜索", [{"text": "按图搜索", "sel": ".x"}])
        hit = self_heal.locate(page, "img_search_entry")
        self.assertTrue(hit["ok"])
        self.assertEqual(hit["by"], "alias")

    def test_field_renamed_to_ratio(self):
        # "佣金" 变 "佣金比例"
        page = _page("佣金比例 12%", [{"text": "佣金比例", "sel": ".c"}])
        hit = self_heal.locate(page, "detail_commission")
        self.assertTrue(hit["ok"])

    def test_stored_selector_wins(self):
        page = _page("", [{"text": "甲", "sel": "#a"}, {"text": "以图搜款", "sel": "#b"}])
        hit = self_heal.locate(page, "img_search_entry", stored="#a")
        self.assertEqual(hit["node"]["sel"], "#a")

    def test_missing_returns_not_ok(self):
        hit = self_heal.locate(_page("完全无关的内容", [{"text": "登录", "sel": "#l"}]), "img_search_entry")
        self.assertFalse(hit["ok"])

    def test_no_nodes_does_not_raise(self):
        self.assertFalse(self_heal.locate({}, "detail_price")["ok"])
        self.assertFalse(self_heal.locate("乱传的东西", "detail_price")["ok"])


class TestDiagnose(unittest.TestCase):
    def test_ok_state(self):
        page = _page("商品详情 佣金 销量", [{"text": "佣金", "sel": ".c"}])
        res = self_heal.diagnose(page, intent="detail_commission", expect="detail")
        self.assertEqual(res["state"], "ok")
        self.assertEqual(res["do"], "continue")

    def test_login_required(self):
        res = self_heal.diagnose(_page("请扫码登录"), intent="rank_tab")
        self.assertEqual(res["state"], "login_required")
        self.assertEqual(res["do"], "relogin")

    def test_captcha(self):
        res = self_heal.diagnose(_page("请拖动滑块完成安全验证"))
        self.assertEqual(res["state"], "captcha")

    def test_blocked(self):
        res = self_heal.diagnose(_page("访问频繁，请稍后再试"))
        self.assertEqual(res["state"], "blocked")

    def test_slow(self):
        res = self_heal.diagnose(_page("加载中"))
        self.assertEqual(res["state"], "slow")

    def test_wrong_page(self):
        res = self_heal.diagnose(_page("登录 扫码"), expect="detail")
        self.assertIn(res["state"], ("login_required", "wrong_page"))

    def test_version_changed_not_error(self):
        page = _page("商品详情 佣金 销量", [{"text": "别的东西", "sel": "#z"}])
        res = self_heal.diagnose(page, intent="img_search_entry", expect="detail")
        self.assertEqual(res["state"], "version_changed")
        self.assertEqual(res["do"], "refresh_selectors")

    def test_garbage_input_never_raises(self):
        for bad in (None, 0, [], {"nodes": "x"}, {"nodes": [None, 1, "s"]}):
            self.assertIn("state", self_heal.diagnose(bad, intent="detail_price"))


class TestAgentMemory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="xy_heal_")
        self.agent = self_heal.Agent(
            path=Path(self.dir) / "mem.json", log_path=Path(self.dir) / "log.jsonl"
        )

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_learn_then_hit_by_memory(self):
        page = _page("以图搜款", [{"text": "以图搜款", "sel": "#pic"}])
        res = self.agent.check(page, intent="img_search_entry")
        self.assertEqual(res["state"], "ok")
        self.assertEqual(self.agent.known("img_search_entry"), "#pic")
        self.assertEqual(self.agent.stats()["learned"], 1)

    def test_heal_records_alias(self):
        page = _page("按图搜索", [{"text": "按图搜索", "sel": ".new"}])
        res = self.agent.heal(page, intent="img_search_entry")
        self.assertEqual(res["state"], "renamed")
        self.assertEqual(self.agent.known("img_search_entry"), ".new")

    def test_memory_persists_to_disk(self):
        page = _page("以图搜款", [{"text": "以图搜款", "sel": "#pic"}])
        self.agent.check(page, intent="img_search_entry")
        raw = json.loads((Path(self.dir) / "mem.json").read_text(encoding="utf-8"))
        self.assertIn("img_search_entry", raw)

    def test_journal_written(self):
        self.agent.check(_page("请先登录"), intent="rank_tab")
        text = (Path(self.dir) / "log.jsonl").read_text(encoding="utf-8").strip()
        self.assertIn("login_required", text)

    def test_report_readable(self):
        self.agent.check(_page("以图搜款", [{"text": "以图搜款", "sel": "#p"}]), intent="img_search_entry")
        self.assertIn("自愈体", self.agent.report())


class TestExtraStates(unittest.TestCase):
    def test_empty_is_not_version_changed(self):
        res = self_heal.diagnose(_page("暂无数据 暂无结果"), intent="rank_tab")
        self.assertEqual(res["state"], "empty")
        self.assertEqual(res["do"], "continue")

    def test_quota_state(self):
        res = self_heal.diagnose(_page("今日次数已用完，开通会员继续"))
        self.assertEqual(res["state"], "quota")
        self.assertEqual(res["do"], "human")

    def test_forbidden_state(self):
        res = self_heal.diagnose(_page("暂无权限查看该店铺"))
        self.assertEqual(res["state"], "forbidden")
        self.assertEqual(res["do"], "skip")

    def test_new_captcha_words(self):
        for text in ("请完成图形验证", "拼图验证", "点选文字"):
            self.assertEqual(self_heal.diagnose(_page(text))["state"], "captcha")

    def test_blocked_new_words(self):
        for text in ("操作频繁", "请求过多", "网络繁忙"):
            self.assertEqual(self_heal.diagnose(_page(text))["state"], "blocked")

    def test_classify_body_pure_function(self):
        self.assertEqual(self_heal.classify_body("今日次数已用完")["state"], "quota")
        self.assertEqual(self_heal.classify_body("暂无权限查看")["state"], "forbidden")
        self.assertEqual(self_heal.classify_body("暂无数据")["state"], "empty")
        self.assertEqual(self_heal.classify_body("登录", url="https://x.com/login")["state"],
                         "login_required")
        self.assertEqual(self_heal.classify_body("正常的商品榜单内容")["state"], "")

    def test_classify_body_garbage_does_not_raise(self):
        for bad in (None, 0, [], {}, {"text": None}):
            self.assertEqual(self_heal.classify_body(bad)["state"], "")


class TestExtraIntents(unittest.TestCase):
    def test_search_box_hit(self):
        page = _page("搜索商品", [{"text": "搜索商品", "sel": ".q"}])
        hit = self_heal.locate(page, "search_box")
        self.assertTrue(hit["ok"])

    def test_filter_panel_alias(self):
        page = _page("高级筛选", [{"text": "高级筛选", "sel": ".f"}])
        hit = self_heal.locate(page, "filter_panel")
        self.assertTrue(hit["ok"])

    def test_click_bonus_does_not_lower_threshold(self):
        # 文本完全不相关，即使是 button 类型也不应被加权抬过线
        page = _page("别的东西", [{"text": "别的东西", "sel": "#z", "tag": "button"}])
        hit = self_heal.locate(page, "img_search_entry")
        self.assertFalse(hit["ok"])


if __name__ == "__main__":
    unittest.main()