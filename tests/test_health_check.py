# -*- coding: utf-8 -*-
"""体检模块的边界测试：只读不出错、白名单不许越界、首次打开利润页有默认平台。"""
import re
import unittest
from pathlib import Path

from xiaoying import health_check

ROOT = Path(__file__).resolve().parent.parent


class HealthCheckTest(unittest.TestCase):
    def test_run_is_readonly_and_complete(self):
        res = health_check.run(auto_fix=False, write_report=False)
        self.assertIn("items", res)
        self.assertGreaterEqual(len(res["items"]), 10)
        for it in res["items"]:
            self.assertIn("name", it)
            self.assertIn("ok", it)
            self.assertIsInstance(it["ok"], bool)

    def test_never_autofix_user_data(self):
        # 商品库、依赖、WebView2、磁盘这些一旦自动“修”就可能伤数据，必须只报不改
        for must_not in ("db", "deps", "webview", "disk", "logs", "backup", "proc"):
            self.assertNotIn(must_not, health_check.FIXABLE)

    def test_report_is_markdown_table(self):
        res = health_check.run(auto_fix=False, write_report=True)
        path = Path(res.get("report") or "")
        self.assertTrue(path.exists(), "体检报告没落盘")
        text = path.read_text(encoding="utf-8")
        self.assertIn("| 检查项 | 结果 | 说明 | 处理 |", text)
        self.assertIn("只修可逆", text)


class ProfitFirstRunTest(unittest.TestCase):
    """新机第一次打开利润页：平台/国家必须有默认值，否则扣项、汇率全是 0。"""

    def test_boot_sets_default_platform_before_fillsample(self):
        js = (ROOT / "docs" / "js" / "profit-core.js").read_text(encoding="utf-8")
        boot = js[js.index("function boot()"):]
        boot = boot[:boot.index("function applyTax")] if "function applyTax" in boot else boot
        self.assertIn("PLAT.filter", boot, "boot 里没给默认平台")
        self.assertLess(boot.index("PLAT.filter"), boot.index("fillPlatforms()"),
                        "默认平台必须在 build 下拉之前定好，否则下拉还是空的")
        self.assertIn("S.country = byId[S.plat].cs[0].n", boot,
                      "默认国家没带出来，汇率会是 0")


if __name__ == "__main__":
    unittest.main()