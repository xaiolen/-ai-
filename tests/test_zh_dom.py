# -*- coding: utf-8 -*-
"""郑和详情 DOM 读取的解析件测试。

用真实页面上抓回来的文本行和表格做基线：这几段就是从
https://zhenghedata.com/product/search/detail?id=1737157204719797891
的 DOM 里原样拷下来的，改解析就得先过这一关。
"""
import unittest

from xiaoying import zh_dom

# 真实详情页的正文行（商品头 + 概览卡片）。
# 注意「佣金:6%」「总销量: 119.28万」都挤在同一行里，这是页面原样。
HEAD_LINES = [
    "预览", "预览",
    "[Harga Spesial] MLAN Bulu Mata Palsu C Curl Natural Bold Serat Kapas Hitam Pekat",
    "采集商品主图", "|", "一键打包下载",
    "商品类目:美妆个护 - 化妆品 - 假睫毛与胶水",
    "更新时间: 2026-12-08 16:40:43",
    "售价:Rp1.29万-Rp2.70万Rp9.90万 ($0.72-$1.50$5.49)库存: 1018678 SKU佣金:6%"
    "总销量: 119.28万 总销售额:154.12亿($85.43万) 预估上架时间: 2026-08-24 12:35:08"
    "评价数量:8.31万商品评分:4.7 / 5.0",
    "MLAN Lash Studio", "店铺类型: 本土店",
    "商品概览", "销售分析", "投流分析", "关联达人", "关联视频", "关联直播", "商品评论",
    "商品概览", "今日", "近7天", "近30天", "近60天", "近90天",
    "2026-11-08 ~ 2026-12-07", "导出",
    "销量", "42.89万",
    "销售额", "Rp81.24亿", "($45.03万)",
    "最低售价", "Rp1.10万", "($0.61)",
    "曝光量", "2.20亿",
    "转化率", "0.19%",
    "关联达人", "2,413/6,140", "新增达人/ 总达人",
    "关联视频", "9,187/2.38万", "新增视频/ 总视频",
    "关联直播", "1,131/3,067", "新增直播/ 总直播",
    "销售趋势", " 查看表格",
]

TREND_TABLE = {
    "head": ["日期", "销量", "销售额", "售价", "曝光量", "转化率", "关联达人", "关联视频", "关联直播"],
    "rows": [
        ["2026-12-07", "1.75万 11.29%", "Rp4.02亿 ($2.23万)", "Rp2.30万 ($1.27)",
         "769.43万", "0.23%", "6,013", "2.32万", "3,035"],
        ["2026-12-06", "1.97万 14.69%", "Rp4.53亿 ($2.51万)", "Rp2.30万 ($1.27)",
         "1,369.89万", "0.14%", "5,877", "2.27万", "2,985"],
    ],
}

SPLIT_METHOD = {"head": ["来源", "占比", "销量"], "rows": [
    ["视频", "96.02%", "41.18万"], ["直播", "2.52%", "1.08万"], ["其他", "1.46%", "6,268"]]}
SPLIT_CHANNEL = {"head": ["来源", "占比", "销量"], "rows": [
    ["自营账号", "2.31%", "9,889"], ["带货达人", "96.24%", "41.28万"], ["商品卡", "1.45%", "6,237"]]}

ADS_TABLE = {"head": ["", "", "", "", "", "", "", ""], "rows": [
    ["Ads 7s", "Rp1.74万 ($0.96)", "5,916", "Rp1.36亿 ($7,541.73)", "2.89", "1",
     "11.44万", "2026-12-03 13:13:43"],
    ["Ads 14s #bulumata", "Rp6,326.35 ($0.35)", "2,864", "Rp6,586.91万 ($3,651.03)", "3.85", "1",
     "240.54万", "2026-12-04 19:17:24"],
]}

REVIEW_TABLE = {"head": ["", "", "", "", ""], "rows": [
    ["r**", "cakep banget bulmatnya, dapet hrga murah badai bgt", "", "好评", "2026-12-07 10:33:24"],
    ["i**s", "Bagus sih cuma di aku lem nya gk nempel", "", "中评", "2026-12-07 10:14:09"],
    ["x**", "barang rusak, tidak sesuai", "", "差评", "2026-12-06 09:00:00"],
]}

CREATOR_TABLE = {"head": ["", "", "", "", "", "", ""], "rows": [
    ["预览 Jandamu 💋 ID: enjelani5 简介: Happy shoping", "7.29万", "Rp14.25亿 ($7.90万)",
     "5,285", "7", "0", ""]]}


class NumberTest(unittest.TestCase):
    def test_cn_num_units(self):
        self.assertEqual(zh_dom.cn_num("1.75万"), 17500)
        self.assertAlmostEqual(zh_dom.cn_num("2.20亿"), 220000000)
        self.assertEqual(zh_dom.cn_num("2,413"), 2413)
        self.assertEqual(zh_dom.cn_num("769.43万"), 7694300)

    def test_cn_num_takes_first_only(self):
        # 括号里是美元折算，不能当主值
        self.assertAlmostEqual(zh_dom.cn_num("Rp4.02亿 ($2.23万)"), 402000000)

    def test_cn_num_junk(self):
        self.assertEqual(zh_dom.cn_num(""), 0.0)
        self.assertEqual(zh_dom.cn_num("预览"), 0.0)
        self.assertEqual(zh_dom.cn_num(None), 0.0)

    def test_pct_requires_percent(self):
        self.assertEqual(zh_dom._pct("0.19%"), 0.19)
        # 没有 % 的销量不能被当比例
        self.assertEqual(zh_dom._pct("1.08万"), 0.0)

    def test_pair(self):
        self.assertEqual(zh_dom._pair("2,413/6,140"), (2413, 6140))
        self.assertEqual(zh_dom._pair("6,140"), (6140, 6140))


class HeaderTest(unittest.TestCase):
    def test_header_fields(self):
        h = zh_dom.parse_header(HEAD_LINES)
        self.assertEqual(h["佣金比例"], 6.0)
        self.assertEqual(h["上架时间"], "2026-08-24")
        self.assertEqual(h["总销量"], 1192800)
        self.assertEqual(h["评价数量"], 83100)
        self.assertEqual(h["评分"], 4.7)
        self.assertEqual(h["类目"], "美妆个护 - 化妆品 - 假睫毛与胶水")

    def test_price_range(self):
        h = zh_dom.parse_header(HEAD_LINES)
        self.assertEqual(h["售价下限"], 12900)
        self.assertEqual(h["售价上限"], 27000)

    def test_scope_stops_at_overview(self):
        # 「商品概览」之后的数字属于卡片/表格，不能被头部分解到
        lines = ["商品类目:美妆", "商品概览", "总销量: 999万"]
        self.assertNotIn("总销量", zh_dom.parse_header(lines))


class CardTest(unittest.TestCase):
    def test_cards(self):
        c = zh_dom.parse_cards(HEAD_LINES)
        self.assertEqual(c["近30天销量"], 428900)
        self.assertEqual(c["曝光量"], 220000000)
        self.assertEqual(c["转化率"], 0.19)
        self.assertEqual(c["关联达人"], 6140)
        self.assertEqual(c["达人新增"], 2413)
        self.assertEqual(c["视频数"], 23800)
        self.assertEqual(c["直播总数"], 3067)

    def test_window(self):
        self.assertEqual(zh_dom.parse_cards(HEAD_LINES)["统计窗口"],
                         "2026-11-08~2026-12-07")

    def test_no_cards_no_crash(self):
        self.assertEqual(zh_dom.parse_cards(["什么都没有"]), {})


class TableTest(unittest.TestCase):
    def test_kind_by_head(self):
        self.assertEqual(zh_dom.table_kind(TREND_TABLE["head"]), "trend")
        self.assertEqual(zh_dom.table_kind(["来源", "占比", "销量"]), "split")
        self.assertEqual(zh_dom.table_kind(["日期", "随便"]), "")

    def test_trend(self):
        pts = zh_dom.parse_trend(TREND_TABLE)
        self.assertEqual(len(pts), 2)
        self.assertEqual(pts[0][0], "2026-12-06")   # 按日期升序
        self.assertEqual(pts[1][1], 17500)

    def test_trend_full(self):
        full = zh_dom.parse_trend_full(TREND_TABLE)
        self.assertEqual(full[-1]["impressions"], 7694300)
        self.assertEqual(full[-1]["cvr"], 0.23)
        self.assertEqual(full[-1]["creators"], 6013)

    def test_splits_two_tables(self):
        s = zh_dom.parse_splits([SPLIT_METHOD, SPLIT_CHANNEL])
        self.assertEqual(len(s["带货方式"]), 3)
        self.assertEqual(len(s["销售渠道"]), 3)
        self.assertEqual(s["带货方式"][0]["来源"], "视频")

    def test_ads_by_row_shape(self):
        ads = zh_dom.parse_ads([ADS_TABLE])
        self.assertEqual(len(ads), 2)
        self.assertEqual(ads[0]["素材"], "Ads 7s")
        self.assertEqual(ads[0]["ROAS"], 2.89)
        self.assertEqual(ads[0]["播放量"], 114400)

    def test_ads_ignores_non_ads_rows(self):
        self.assertEqual(zh_dom.parse_ads([CREATOR_TABLE]), [])

    def test_reviews_by_mood(self):
        rs = zh_dom.parse_reviews([REVIEW_TABLE])
        self.assertEqual(len(rs), 3)
        self.assertEqual([r["sentiment"] for r in rs], ["good", "mid", "bad"])
        self.assertTrue(rs[0]["review_id"].startswith("r**|"))

    def test_reviews_limit(self):
        self.assertEqual(len(zh_dom.parse_reviews([REVIEW_TABLE], limit=2)), 2)

    def test_creators(self):
        cs = zh_dom.parse_creators([CREATOR_TABLE])
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["达人"], "Jandamu 💋")
        self.assertEqual(cs[0]["粉丝数"], 5285)


class ToRowTest(unittest.TestCase):
    def test_row_merges_header_and_cards(self):
        row = zh_dom.to_row({"head_lines": HEAD_LINES}, "标题X")
        self.assertEqual(row["佣金比例"], 6.0)
        self.assertEqual(row["曝光量"], 220000000)
        self.assertEqual(row["标题"], "标题X")

    def test_impossible_total_dropped(self):
        lines = ["商品类目:美妆", "总销量: 1万", "商品概览", "近30天销量"]
        lines += ["销量", "50万", "销售趋势"]
        row = zh_dom.to_row({"head_lines": lines})
        self.assertNotIn("总销量", row)

    def test_summarize(self):
        s = zh_dom.summarize({"marks": {"表数": 9, "页签:投流分析": False},
                              "counts": {"投流": 5, "评论": 10}, "preview": 19})
        self.assertIn("投流 5 条", s)
        self.assertIn("没点到", s)
        self.assertIn("19", s)


class GuardTest(unittest.TestCase):
    """眼睛和鼠标的护栏：误点禁区、点击幂等、结构指纹。"""

    def setUp(self):
        # 去重缓存按对象 id 记，测试里对象会被回收复用同一 id，先清干净
        zh_dom._LAST_CLICK.clear()
        zh_dom._CLICK_COUNT.clear()

    def test_click_js_has_danger_list(self):
        js = zh_dom.JS_CLICK
        for w in ("删除", "清空", "注销", "购买", "解绑"):
            self.assertIn(w, js, "误点禁区少了 %s" % w)
        self.assertIn("blocked-danger", js)
        self.assertIn("ant-tabs-tab-active", js)

    def test_iife_constants_are_invoked(self):
        """踩过的坑：脚本写成 `(() => {...})` 忘了最后那对括号，
        页面里只是「定义了一个函数」从不执行，eval 回来永远是 {},
        于是弹层探测、Esc 关闭、关引导层全都在假跑而没人发现。"""
        for name in ("JS_SNAPSHOT", "JS_ROWS", "JS_ESCAPE", "JS_MODAL", "JS_DISMISS"):
            js = getattr(zh_dom, name).strip()
            self.assertTrue(js.startswith("("), "%s 不是 IIFE" % name)
            self.assertTrue(js.endswith(")()"), "%s 少了调用括号，页面里根本没执行" % name)
        for name in ("JS_CLICK", "JS_WAIT", "JS_PAGER", "JS_FOCUS_ENTER"):
            js = getattr(zh_dom, name).strip()
            self.assertTrue(js.startswith("(("), "%s 应该带参数" % name)
            self.assertTrue(js.endswith("})"), "%s 结尾不对" % name)

    def test_modal_check_ignores_hidden_wrap(self):
        """页头有个常驻隐藏搜索弹层，只看元素存在会把它当打开。"""
        js = zh_dom.JS_MODAL
        self.assertIn("getBoundingClientRect", js)
        self.assertIn("display", js)
        self.assertIn("width < 40", js)

    def test_repeat_click_is_skipped(self):
        class Fake:
            def __init__(self):
                self.n = 0

            def eval(self, _js):
                self.n += 1
                return {"result": {"ok": True, "tag": "SPAN"}}

        b = Fake()
        first = zh_dom._click(b, "投流分析")
        second = zh_dom._click(b, "投流分析")
        self.assertTrue(first.get("ok"))
        self.assertEqual(second.get("skipped"), "repeat")
        self.assertEqual(b.n, 1, "重复点击不该真的再点一次")

    def test_blocked_click_not_cached(self):
        class Fake:
            def __init__(self):
                self.n = 0

            def eval(self, _js):
                self.n += 1
                return {"result": {"ok": False, "why": "blocked-danger", "word": "删除"}}

        b = Fake()
        zh_dom._click(b, "删除整个店铺")
        self.assertFalse(zh_dom._LAST_CLICK, "被拦下的点击不能记成已点过")

    def test_click_off_site_is_refused(self):
        """地址跑出郑和/ FastMoss 就不点，防止点到广告页或支付页。"""
        class Fake:
            def eval(self, _js):
                raise AssertionError("站外不该发起点击")

            def state(self):
                return {"window": {"url": "https://example.com/pay"}}

        r = zh_dom._click(Fake(), "查看表格")
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("why"), "off-site")

    def test_click_has_cap(self):
        """同一个控件整轮点到上限就停，防死循环刷接口。"""
        class Fake:
            def eval(self, _js):
                return {"result": {"ok": True, "tag": "SPAN"}}

            def state(self):
                return {"window": {"url": "https://zhenghedata.com/home"}}

        b = Fake()
        zh_dom._LAST_CLICK.clear()
        zh_dom._CLICK_COUNT.clear()
        out = None
        for _ in range(zh_dom._CLICK_CAP + 2):
            zh_dom._LAST_CLICK.clear()      # 绕过 1.5 秒去重，只测次数上限
            out = zh_dom._click(b, "查看表格")
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("why"), "too-many-clicks")

    def test_ads_skips_total_row(self):
        tables = [{"head": ["广告信息"], "rows": [
            ["Ads 7s", "Rp1.74万", "5,916", "Rp1.36亿", "2.89", "1", "11.44万", "2026-12-03"],
            ["合计", "Rp2.79万", "7,874", "Rp2.34亿", "", "", "540.60万", ""],
        ]}]
        ads = zh_dom.parse_ads(tables)
        self.assertEqual(len(ads), 1)
        self.assertEqual(ads[0]["素材"], "Ads 7s")

    def test_ads_total_check(self):
        ads = [{"消耗": 17400.0}, {"消耗": 10500.0}]
        ok = zh_dom.check_ads_total(ads, "2.79万")
        self.assertTrue(ok["ok"])
        bad = zh_dom.check_ads_total(ads, "5.00万")
        self.assertFalse(bad["ok"])

    def test_escalate_needs_three_in_a_row(self):
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.jsonl")
            old = zh_dom._fp_history_path
            zh_dom._fp_history_path = lambda src="": p
            try:
                diff = ["页签少了 1 项（['投流分析']）"]
                # 没有历史：第一次发现，先观察不告警
                self.assertEqual(zh_dom.escalate_shift(diff)["level"], "watch")
                # 历史里一条同样变化：还在观察
                with open(p, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": "1", "diff": diff}, ensure_ascii=False) + "\n")
                self.assertEqual(zh_dom.escalate_shift(diff)["level"], "watch")
                # 两条：连续第三次，升级为告警
                with open(p, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": "2", "diff": diff}, ensure_ascii=False) + "\n")
                self.assertEqual(zh_dom.escalate_shift(diff)["level"], "alert")
            finally:
                zh_dom._fp_history_path = old

    def test_fingerprint_path_per_source(self):
        self.assertIn("zhenghe", zh_dom._fp_path("zhenghe"))
        self.assertIn("fastmoss", zh_dom._fp_path("fastmoss"))

    def test_fingerprint_shape(self):
        cap = {"marks": {"页签:投流分析": True, "页签:商品评论": True, "查看表格": True},
               "tables": [{"head": ["日期", "曝光量"]}, {"head": []}],
               "kinds": {"trend": 1}, "preview": 3}
        fp = zh_dom.fingerprint(cap)
        self.assertEqual(sorted(fp["tabs"]), sorted(["投流分析", "商品评论"]))
        self.assertEqual(fp["heads"], ["日期|曝光量"])
        self.assertTrue(fp["hasTableSwitch"])
        self.assertEqual(fp["previewBucket"], "few")

    def test_fingerprint_uses_full_tab_list(self):
        """页签清单要以点之前的全量快照为准，不能用「点过哪几个」当骨架。"""
        cap = {"tabs_all": ["商品概览", "销售分析", "投流分析", "商品评论"],
               "marks": {"页签:投流分析": True, "页签:商品评论": True, "查看表格": True},
               "tables": [{"head": ["日期", "曝光量"]}],
               "kinds": {"trend": 1}, "preview": 3}
        fp = zh_dom.fingerprint(cap)
        self.assertEqual(fp["tabs"],
                         sorted(["商品概览", "销售分析", "投流分析", "商品评论"]))
        # 少一个页签（改版）必须报出来
        import json
        import os
        import tempfile
        cap2 = dict(cap, tabs_all=["商品概览", "销售分析", "投流分析"])
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "fp.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(fp, f, ensure_ascii=False)
            diff = zh_dom.check_shift(zh_dom.fingerprint(cap2), path=p)
        self.assertIn("页签少了", " / ".join(diff))

    def test_check_shift_reports_changes(self):
        import tempfile
        import os
        old = {"tabs": ["投流分析", "商品评论"], "heads": ["日期|曝光量"],
               "kinds": ["trend"], "hasTableSwitch": True, "previewBucket": "few"}
        new = {"tabs": ["投流分析"], "heads": ["日期|曝光量", "广告|消耗"],
               "kinds": ["trend"], "hasTableSwitch": False, "previewBucket": "many"}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "fp.json")
            import json
            with open(p, "w", encoding="utf-8") as f:
                json.dump(old, f, ensure_ascii=False)
            diff = zh_dom.check_shift(new, path=p)
            joined = " / ".join(diff)
            self.assertIn("页签少了", joined)
            self.assertIn("表头多了", joined)
            self.assertIn("查看表格", joined)
            # 第二次比对同一个指纹，不该再报
            self.assertEqual(zh_dom.check_shift(new, path=p), [])


if __name__ == "__main__":
    unittest.main()