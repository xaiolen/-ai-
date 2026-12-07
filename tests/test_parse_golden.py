# -*- coding: utf-8 -*-
"""parse_detail_text 的 golden 快照测试。

为什么要有这个：站点一改版，字段解析会悄悄变——数值变成 0、佣金变成空，
界面上看不出来，只有下游利润算错才知道。把拆分前的输出钉在这里，
以后任何改动只要动了结果，这一条就红。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xiaoying.selection_data import parse_detail_text  # noqa: E402

GOLDEN = ROOT / "tests" / "golden" / "parse_detail_text.json"


class TestParseGolden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(GOLDEN.read_text(encoding="utf-8"))

    def _run(self, name):
        case = self.cases[name]
        row = parse_detail_text(case["text"], **case["input"])
        row.pop("采集时间", None)
        return row

    def test_fixture_is_not_empty(self):
        self.assertGreaterEqual(len(self.cases), 5)

    def test_field_set_unchanged(self):
        """字段集合也不许偷偷增减——少一个字段下游就会取到 None。"""
        for name, case in self.cases.items():
            with self.subTest(case=name):
                self.assertEqual(sorted(self._run(name).keys()),
                                 sorted(case["output"].keys()))

    def test_outputs_match_golden(self):
        for name, case in self.cases.items():
            with self.subTest(case=name):
                got = self._run(name)
                for key, want in case["output"].items():
                    self.assertEqual(got.get(key), want, f"{name}.{key} 与快照不一致")


if __name__ == "__main__":
    unittest.main()