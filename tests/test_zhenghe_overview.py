# -*- coding: utf-8 -*-
"""郑和详情「商品概览 / 投流分析」指标解析的钉子。

样本来自真实页面导出文本（用户 2026-12-08 截图 + 详情正文），不是编的。
改动 _apply_zhenghe / _zh_overview 后必须仍然通过。
"""

import unittest

from xiaoying.selection_data import _zh_overview, parse_detail_text

TEXT = """
商品类目: 美妆个护 - 化妆品 - 口红与唇彩
更新时间: 2026-12-08 14:23:15
售价: RM4.35 RM19.90
总销量: 143.28万
评价数量: 21.63万
库存: 94361 SKU
总销售额: 623.29万(RM623.29万)
商品评分: 4.9 / 5.0
佣金: 5%
预估上架时间: 2026-09-07 15:09:08
商品概览 销售分析 投流分析 关联达人 关联视频 关联直播 商品评论
今日 近7天 近30天 近60天 近90天 近180天 近365天 近720天 周 月
2026-11-08 ~ 2026-12-07
关联视频55.92万RM621.56万RM2.153,716.86万1.39%3,674/1.23万1.47万/4.35万1,926/6,315
销售趋势
投流分析
视频播放量 32.73万 素材数 4,011 销量 0 销售额 RM0.00 预估广告消耗 RM0.00 ROAS 0.00
"""


class ZhengheOverviewTest(unittest.TestCase):
    def test_overview_metrics(self):
        d = {}
        _zh_overview(d, TEXT)
        self.assertEqual(d["sales30"], "55.92万")
        self.assertEqual(d["gmv30"], "RM621.56万")
        self.assertEqual(d["low_price"], "RM2.15")
        self.assertEqual(d["impressions"], "3,716.86万")
        self.assertEqual(d["cvr"], "1.39%")
        self.assertEqual(d["creators_new"], "3,674")
        self.assertEqual(d["creators"], "1.23万")
        self.assertEqual(d["videos_new"], "1.47万")
        self.assertEqual(d["videos"], "4.35万")
        self.assertEqual(d["lives_new"], "1,926")
        self.assertEqual(d["lives"], "6,315")

    def test_ad_metrics(self):
        d = {}
        _zh_overview(d, TEXT)
        self.assertEqual(d["ad_play"], "32.73万")
        self.assertEqual(d["ad_materials"], "4,011")
        self.assertEqual(d["ad_spend"], "RM0.00")
        self.assertEqual(d["ad_roi"], "0.00")

    def test_tab_word_does_not_break_it(self):
        """页签里也有「关联视频」，不能把它当成卡片起点。"""
        d = {}
        _zh_overview(d, "关联视频 关联直播 商品评论 关联视频99 RM1 RM2 1.5万 0.5% 5/6 7/8 9/10")
        self.assertEqual(d["impressions"], "1.5万")
        self.assertEqual(d["cvr"], "0.5%")

    def test_missing_stays_empty(self):
        d = {}
        _zh_overview(d, "商品类目: 女装\n总销量: 12")
        self.assertNotIn("impressions", d)
        self.assertNotIn("sales30", d)

    def test_end_to_end_numbers(self):
        row = parse_detail_text(TEXT, platform="zhenghe", url="", title="测试")
        self.assertEqual(row["曝光量"], 37168600)
        self.assertAlmostEqual(row["转化率"], 1.39, places=2)
        self.assertEqual(row["达人新增"], 3674)
        self.assertEqual(row["达人总数"], 12300)
        self.assertEqual(row["视频新增"], 14700)
        self.assertEqual(row["视频总数"], 43500)
        self.assertEqual(row["直播新增"], 1926)
        self.assertEqual(row["直播总数"], 6315)
        self.assertAlmostEqual(row["投流播放量"], 327300, delta=1)
        self.assertEqual(row["投流素材数"], 4011)


if __name__ == "__main__":
    unittest.main()
