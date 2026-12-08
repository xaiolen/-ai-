# -*- coding: utf-8 -*-
"""前端脚本语法门：item.js 曾在 3.24.80 因为少一个收尾引号 + 括号，
整个详情抽屉模块在浏览器里加载失败，而 Python 那三道门一个都拦不住。
这里用 node --check 把 docs/js 下每个脚本过一遍；机器上没有 node 就跳过（不假报通过）。"""
import glob
import os
import shutil
import subprocess
import unittest


def _read(rel: str) -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, rel), encoding="utf-8") as f:
        return f.read()


class FrontendSyntaxTest(unittest.TestCase):
    def test_table_destroy_unbinds_listeners(self):
        """xy-table 必须保存监听引用并在 destroy 时解绑 host 滚动与窗口尺寸监听。"""
        js = _read(os.path.join("docs", "js", "xy-table.js"))
        for token in ("prototype.destroy", "_onScroll", "_onResize",
                      "removeEventListener('scroll'", "removeEventListener('resize'"):
            self.assertIn(token, js, "xy-table 缺少：%s" % token)

    def test_pages_destroy_old_table_before_rebuild(self):
        """重建表格前先销毁旧实例，避免 host scroll / window resize 监听累积。"""
        for rel in (os.path.join("docs", "pages", "lib.html"),
                    os.path.join("docs", "pages", "pick.html")):
            html = _read(rel)
            self.assertIn(".destroy()", html, "%s 重建前未调用 destroy()" % rel)

    def test_docs_js_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("本机没有 node，跳过 JS 语法门")
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "docs", "js")
        files = sorted(glob.glob(os.path.join(root, "*.js")))
        self.assertTrue(files, "docs/js 下没有脚本？")
        bad = []
        for path in files:
            r = subprocess.run([node, "--check", path], capture_output=True, text=True,
                               timeout=30)
            if r.returncode != 0:
                bad.append("%s: %s" % (os.path.basename(path),
                                       (r.stderr or "").strip().splitlines()[0:3]))
        self.assertEqual([], bad, "有前端脚本语法错误：%s" % bad)


if __name__ == "__main__":
    unittest.main()