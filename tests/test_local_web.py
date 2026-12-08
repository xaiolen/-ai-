"""本地页面服务 + 当前页映射的单元测试。"""
import unittest
import urllib.request
from pathlib import Path

from xiaoying import cockpit_web, local_web

ROOT = Path(__file__).resolve().parent.parent


class LocalWebTest(unittest.TestCase):
    def tearDown(self):
        local_web.stop()

    def test_serve_docs_over_loopback(self):
        port = local_web.ensure(ROOT / "docs")
        self.assertGreater(port, 0)
        home = local_web.url("cockpit/cockpit.html")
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
        self.assertEqual("", local_web.url("cockpit/cockpit.html"))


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
    def test_page_rel_maps_and_falls_back(self):
        self.assertEqual("pages/profit.html", cockpit_web.page_rel("profit"))
        self.assertEqual("pages/pick.html", cockpit_web.page_rel("selection"))
        self.assertEqual("cockpit/cockpit.html", cockpit_web.page_rel("home"))
        self.assertEqual("cockpit/cockpit.html", cockpit_web.page_rel("不存在"))

    class _UI:
        _cockpit_web_state = {"page": "products"}

    def test_current_page_reads_state(self):
        self.assertEqual("products", cockpit_web.current_page(self._UI()))

    def test_current_page_without_state_is_home(self):
        class Bare:
            pass

        self.assertEqual("home", cockpit_web.current_page(Bare()))


if __name__ == "__main__":
    unittest.main()