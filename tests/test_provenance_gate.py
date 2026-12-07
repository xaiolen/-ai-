# -*- coding: utf-8 -*-
"""出处闸门：别名要对、缺什么要写清楚、不许拿 0 顶。"""
import unittest

from xiaoying import data_source


class ProvenanceGapTests(unittest.TestCase):
    def test_full_row_has_no_gap(self):
        row = {"平台": "FastMoss", "商品ID": "1729", "抓取时间": "2026-12-07 10:00:00"}
        self.assertEqual(data_source.provenance_gap(row), [])

    def test_store_columns_count_as_provenance(self):
        # 选品库写的是 采集时间 / product_id，别因为叫法不同就当成没出处。
        row = {"platform": "fastmoss", "product_id": "1729",
               "最近采集时间": "2026-12-07 10:00:00"}
        self.assertEqual(data_source.provenance_gap(row), [])

    def test_missing_id_is_reported(self):
        row = {"平台": "FastMoss", "抓取时间": "2026-12-07 10:00:00"}
        self.assertEqual(data_source.provenance_gap(row), ["商品ID"])

    def test_zero_placeholder_is_not_provenance(self):
        row = {"平台": "FastMoss", "商品ID": 0, "抓取时间": ""}
        self.assertEqual(data_source.provenance_gap(row), ["商品ID", "抓取时间"])

    def test_non_dict_is_gap(self):
        self.assertEqual(data_source.provenance_gap(None), ["平台", "商品ID", "抓取时间"])

    def test_stamp_is_idempotent(self):
        row = {"平台": "FastMoss"}
        first = data_source.stamp_provenance(row)
        self.assertIn("出处缺", first)
        row["数据校验"] = first
        self.assertEqual(data_source.stamp_provenance(row), first)

    def test_stamp_keeps_existing_note(self):
        row = {"平台": "FastMoss", "数据校验": "GMV校验:通过"}
        text = data_source.stamp_provenance(row)
        self.assertTrue(text.startswith("GMV校验:通过"))
        self.assertIn("出处缺", text)

    def test_require_valid_rows_drops_gap_rows(self):
        rows = [
            {"平台": "FastMoss", "商品ID": "1", "抓取时间": "2026-12-07 10:00:00", "来源": "api"},
            {"平台": "FastMoss", "抓取时间": "2026-12-07 10:00:00"},
            "not a dict",
        ]
        kept, dropped = data_source.require_valid_rows(rows, key="fastmoss")
        self.assertEqual(len(kept), 1)
        self.assertEqual(dropped, 2)

    def test_require_valid_rows_needs_source_when_key_given(self):
        rows = [{"平台": "FastMoss", "商品ID": "1", "抓取时间": "2026-12-07 10:00:00"}]
        kept, dropped = data_source.require_valid_rows(rows, key="fastmoss")
        self.assertEqual((len(kept), dropped), (0, 1))


if __name__ == "__main__":
    unittest.main()