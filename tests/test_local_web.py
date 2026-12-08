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


class FloatBallTest(unittest.TestCase):
    """小球本体：点一下要回调、拖过 5px 不能算点击、位置夹在屏幕内。"""

    @classmethod
    def setUpClass(cls):
        import tkinter as tk
        cls.root = tk.Tk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def _ball(self, hits):
        from xiaoying.float_ball import FloatBall
        return FloatBall(self.root, on_click=lambda: hits.append(1),
                         state_path=None)

    def test_click_fires_callback_once(self):
        hits = []
        b = self._ball(hits)
        try:
            b.click()
            self.assertEqual(1, len(hits))
        finally:
            b.destroy()

    def test_drag_does_not_click(self):
        hits = []
        b = self._ball(hits)
        try:
            b._press(type("E", (), {"x_root": 100, "y_root": 100})())
            b._moved = 30
            b._release()
            self.assertEqual([], hits)
        finally:
            b.destroy()

    def test_position_clamped_inside_screen(self):
        b = self._ball([])
        try:
            x, y = b._clamp(-9999, -9999)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            x, y = b._clamp(999999, 999999)
            x0, y0, x1, y1 = b._screen_box()
            self.assertLessEqual(x + 44, x1)
            self.assertLessEqual(y + 44, y1)
        finally:
            b.destroy()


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


if __name__ == "__main__":
    unittest.main()