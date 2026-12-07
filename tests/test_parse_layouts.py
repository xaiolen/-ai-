# -*- coding: utf-8 -*-
"""详情页两种版式的取值口径（不依赖 golden 文件，单独钉住成因）。

背景：FastMoss 详情页把数值放在标签**上方**，只看下一行会把
「库存」读成后面那条「总销量」。v3.24.35 之前这里就是错的。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying.selection_data import parse_detail_text  # noqa: E402


class TestValueLayouts(unittest.TestCase):
    def test_value_above_label(self):
        text = "\n".join([
            "商品详情", "测试商品一条比较长的标题",
            "价格：RM 9.90",
            "300", "库存",
            "1,204", "总销量",
            "8.5%", "佣金率",
        ])
        row = parse_detail_text(text, platform="fastmoss")
        self.assertEqual(row["库存"], "300")          # 不是 1,204
        self.assertEqual(row["佣金比例"], 8.5)         # 不是 0
        self.assertEqual(row["总销量"], 1204)

    def test_label_colon_same_line(self):
        text = "\n".join([
            "商品详情", "测试商品一条比较长的标题",
            "价格：RM 12.90 - 18.50",
            "库存：1,200",
            "佣金率：12%",
        ])
        row = parse_detail_text(text, platform="fastmoss")
        self.assertEqual(row["库存"], "1,200")
        self.assertEqual(row["佣金比例"], 12.0)
        self.assertEqual((row["售价下限"], row["售价上限"]), (12.9, 18.5))

    def test_placeholder_share_is_distrusted(self):
        """18/34/48 + 71/11 + 0 是 FastMoss 会员占位图，必须判未采信并清零。"""
        text = "\n".join([
            "商品详情", "测试商品一条比较长的标题",
            "成交渠道占比",
            "商品卡", "18%", "店铺自营", "34%", "达人分销", "48%",
            "成交占比",
            "视频", "71%", "直播", "11%",
            "成交投放占比",
            "广告流量", "0%",
        ])
        row = parse_detail_text(text, platform="fastmoss")
        self.assertEqual(row["成交占比可信"], 0)
        for key in ("商品卡占比", "店铺自营占比", "达人分销占比",
                    "视频占比", "直播占比", "广告流量占比"):
            self.assertEqual(row[key], 0.0, key)

    def test_real_share_is_kept(self):
        text = "\n".join([
            "商品详情", "测试商品一条比较长的标题",
            "成交渠道占比",
            "商品卡", "22%", "店铺自营", "31%", "达人分销", "47%",
            "成交占比",
            "视频", "60%", "直播", "25%",
            "成交投放占比",
            "广告流量", "3%",
        ])
        row = parse_detail_text(text, platform="fastmoss")
        self.assertEqual(row["成交占比可信"], 1)
        self.assertEqual(row["达人分销占比"], 47.0)
        self.assertEqual(row["广告流量占比"], 3.0)


if __name__ == "__main__":
    unittest.main()