"""桌面常驻悬浮球：点一下用系统默认浏览器打开小莹当前所在的页面。

- 44px 圆球，无边框、置顶、不占任务栏；颜色跟驾驶舱同一套深底 + 青边
- 按住可以拖，松手时位移小于 5px 才算“点击”，拖完不会误触
- 位置记在 runtime/float_ball.json，下次开在同一个地方
- 右键出菜单：打开当前页 / 隐藏小球（只隐藏这一次，重启还会出现）
"""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path

from . import swallow

SIZE = 44
EDGE = 10
_BG = "#010203"          # 透明色抠底用的键色，避免圆球外圈出现方块
_FILL = "#0b1418"
_RING = "#2fe3c4"
_RING_HOT = "#7bffe6"
_INK = "#d9fbf4"


class FloatBall:
    """一个球：单击回调，拖动改位置，右键出菜单。"""

    def __init__(self, master, on_click=None, state_path=None):
        self.master = master
        self.on_click = on_click
        self.state_path = Path(state_path) if state_path else None
        self._drag = None
        self._moved = 0

        win = tk.Toplevel(master)
        self.win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-transparentcolor", _BG)
        except Exception as exc:                 # 老系统不支持抠底也不影响外观
            swallow.note("float_ball.transparent", exc)
        win.configure(bg=_BG)

        cv = tk.Canvas(win, width=SIZE, height=SIZE, bg=_BG,
                       highlightthickness=0, bd=0, cursor="hand2")
        cv.pack()
        self.canvas = cv
        self._halo = cv.create_oval(2, 2, SIZE - 2, SIZE - 2, fill="", outline="", width=0)
        self._disc = cv.create_oval(5, 5, SIZE - 5, SIZE - 5, fill=_FILL, outline=_RING, width=1)
        cv.create_text(SIZE / 2, SIZE / 2 - 1, text="莹", fill=_INK,
                       font=("Microsoft YaHei UI", 14, "bold"))

        for w in (win, cv):
            w.bind("<ButtonPress-1>", self._press)
            w.bind("<B1-Motion>", self._motion)
            w.bind("<ButtonRelease-1>", self._release)
            w.bind("<Button-3>", self._menu)
        cv.bind("<Enter>", self._hot)
        cv.bind("<Leave>", self._cool)

        self._place()

    # ---------- 摆放 ----------
    def _screen_box(self):
        """虚拟桌面范围：多显示器时球也能夹在可见区域内。"""
        try:
            import ctypes
            u = ctypes.windll.user32
            x = u.GetSystemMetrics(76)
            y = u.GetSystemMetrics(77)
            w = u.GetSystemMetrics(78)
            h = u.GetSystemMetrics(79)
            if w > 0 and h > 0:
                return x, y, x + w, y + h
        except Exception as exc:
            swallow.note("float_ball.screen_box", exc)
        return 0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight()

    def _clamp(self, x: int, y: int):
        x0, y0, x1, y1 = self._screen_box()
        x = max(x0 + 2, min(x, x1 - SIZE - 2))
        y = max(y0 + 2, min(y, y1 - SIZE - 2))
        return x, y

    def _place(self):
        pos = None
        if self.state_path is not None:
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                pos = (int(data["x"]), int(data["y"]))
            except FileNotFoundError:
                pos = None
            except Exception as exc:             # 位置文件坏了就当没记过
                swallow.note("float_ball.restore", exc)
                pos = None
        if pos is None:
            _, _, x1, y1 = self._screen_box()
            pos = (x1 - SIZE - EDGE - 6, y1 - SIZE - 150)
        x, y = self._clamp(*pos)
        self.win.geometry("%dx%d+%d+%d" % (SIZE, SIZE, x, y))

    def _remember(self):
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(
                json.dumps({"x": self.win.winfo_x(), "y": self.win.winfo_y()},
                           ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            swallow.note("float_ball.save", exc)

    # ---------- 交互 ----------
    def _hot(self, _e=None):
        self.canvas.itemconfigure(self._disc, outline=_RING_HOT, width=2)
        self.canvas.itemconfigure(self._halo, fill="#0d3a34", outline="")
        self.canvas.tag_lower(self._halo, self._disc)

    def _cool(self, _e=None):
        self.canvas.itemconfigure(self._disc, outline=_RING, width=1)
        self.canvas.itemconfigure(self._halo, fill="", outline="")

    def _press(self, e):
        self._drag = (e.x_root, e.y_root, self.win.winfo_x(), self.win.winfo_y())
        self._moved = 0

    def _motion(self, e):
        if not self._drag:
            return
        dx = e.x_root - self._drag[0]
        dy = e.y_root - self._drag[1]
        self._moved = max(self._moved, abs(dx) + abs(dy))
        x, y = self._clamp(self._drag[2] + dx, self._drag[3] + dy)
        self.win.geometry("+%d+%d" % (x, y))

    def _release(self, _e=None):
        dragged = self._moved
        self._drag = None
        if dragged >= 5:
            self._remember()
            return
        self.click()

    def click(self):
        try:
            self.win.attributes("-topmost", True)
        except Exception as exc:
            swallow.note("float_ball.raise", exc)
        cb = self.on_click
        if callable(cb):
            try:
                cb()
            except Exception as exc:
                swallow.note("float_ball.on_click", exc)

    def _menu(self, e):
        m = tk.Menu(self.win, tearoff=0, bg="#101a1f", fg="#d9e6e6",
                    activebackground="#17313a", activeforeground="#ffffff", bd=0)
        m.add_command(label="打开当前页", command=self.click)
        m.add_command(label="隐藏小球", command=self.hide)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    # ---------- 生死 ----------
    def hide(self):
        self.win.withdraw()

    def show(self):
        self.win.deiconify()
        self.win.attributes("-topmost", True)

    def destroy(self):
        try:
            self.win.destroy()
        except Exception as exc:
            swallow.note("float_ball.destroy", exc)