"""本地页面服务 + 当前页映射的单元测试。"""
import unittest
import urllib.request
from pathlib import Path

from xiaoying import web_shell, local_web

ROOT = Path(__file__).resolve().parent.parent


class LocalWebTest(unittest.TestCase):
    def tearDown(self):
        local_web.stop()

    def test_serve_docs_over_loopback(self):
        port = local_web.ensure(ROOT / "docs")
        self.assertGreater(port, 0)
        home = local_web.url("shell.html")
        self.assertTrue(home.startswith("http://127.0.0.1:%d/" % port))
        with urllib.request.urlopen(home, timeout=8) as r:
            body = r.read().decode("utf-8", "ignore")
            self.assertIn("no-store", r.headers.get("Cache-Control", ""))
        self.assertIn("<html", body.lower())

        # 站点根路径的资源也要拿得到：这正是 file:// 打开会 404 的那一类
        with urllib.request.urlopen(local_web.url("pages/pick.html"), timeout=8) as r:
            self.assertEqual(200, r.status)

    def test_missing_docs_returns_zero(self):
        local_web.stop()
        self.assertEqual(0, local_web.ensure(ROOT / "definitely-missing"))
        self.assertEqual("", local_web.url("shell.html"))


class CurrentPageTest(unittest.TestCase):
    def test_shell_page_exists_and_hosts_three_pages(self):
        """外壳页只承载三业务页：入口在、三个 iframe 都在、旧大屏不再被引用。"""
        from xiaoying import web_shell
        shell = ROOT / "docs" / web_shell.SHELL
        self.assertTrue(shell.exists(), "docs/%s 缺失" % web_shell.SHELL)
        body = shell.read_text(encoding="utf-8")
        for rel in web_shell._PAGE_URL.values():
            self.assertIn(rel, body)
        self.assertNotIn("cockpit", body.lower())
        self.assertFalse((ROOT / "docs" / "cockpit" / "cockpit.html").exists())

    def test_page_rel_maps_and_falls_back(self):
        self.assertEqual("pages/profit.html", web_shell.page_rel("profit"))
        self.assertEqual("pages/pick.html", web_shell.page_rel("selection"))
        self.assertEqual("pages/pick.html", web_shell.page_rel("home"))
        self.assertEqual("pages/pick.html", web_shell.page_rel("不存在"))

    class _UI:
        _web_shell_state = {"page": "products"}

    def test_current_page_reads_state(self):
        self.assertEqual("products", web_shell.current_page(self._UI()))

    def test_current_page_without_state_is_selection(self):
        class Bare:
            pass

        self.assertEqual("selection", web_shell.current_page(Bare()))

    def test_business_pages_expose_toast(self):
        """五个业务页都要暴露 window.__xyToast，后端回灌提示才有着落。"""
        for rel in web_shell._PAGE_URL.values():
            page = ROOT / "docs" / rel
            self.assertTrue(page.exists(), "缺页面 %s" % rel)
            self.assertIn("window.__xyToast =", page.read_text(encoding="utf-8"),
                           "%s 未定义 __xyToast" % rel)

    def test_toast_routes_through_page_call(self):
        """toast 注入跑在顶层 shell，函数在 iframe 内，必须经 xyPageCall 转发，
        不能再在顶层直调 window.__xyToast（那样永远 undefined，提示静默落空）。"""
        src = (ROOT / "xiaoying" / "web_actions.py").read_text(encoding="utf-8")
        self.assertIn("xyPageCall('__xyToast'", src)
        self.assertNotIn("window.__xyToast&&window.__xyToast", src)

    def test_notify_silent_when_shell_not_ready(self):
        """壳未就绪时后端通知入口静默返回，不抛异常、不强行建浮层。"""
        web_shell._UI = None
        web_shell.notify("需登录：仅采榜单行")  # 不应抛



if __name__ == "__main__":
    unittest.main()