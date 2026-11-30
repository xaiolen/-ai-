# -*- coding: utf-8 -*-
"""小莹宠物：AI 面板里会动的 Q 版女孩（纯 Canvas 绘制，无外部素材）。

齐刘海 + 双丸子头，浅色系小裙子；保留呼吸 / 眨眼 / 漂浮 / 蹦跳动画与
idle / think / happy / sleep 四态，并叠加 10 种动态特效：
  1 星光闪烁  2 爱心飘浮  3 单眼 wink  4 丸子晃动  5 腮红脉动
  6 双音符错落  7 影子呼吸变淡  8 星星眼高光  9 歪头摇摆  10 落地尘团
"""
from __future__ import annotations

import math
import random
import tkinter as tk

# 配色（贴小莹浅色主题，品牌蓝头发 + 青色点缀）
HAIR = "#1A2026"
HAIR_DK = "#183944"
SKIN = "#FFE9DE"
SKIN_SH = "#F7D7C9"
DRESS = "#FFFFFF"
DRESS_SH = "#EDF0F4"
EYE = "#1E2536"
BLUSH = "#FFC2D1"
BLUSH_SOFT = "#FFD9E2"
MOUTH = "#B56576"
ACCENT = "#22D6BE"
SPARK = "#FFD76A"
STAR_SOFT = "#FFE9A8"
HEART = "#FF9DB4"
DUST = "#D8DEEA"

# 常驻动画 33ms 一帧（约 30fps）：呼吸/眨眼顺滑，CPU 仍很低，呼吸/眨眼仍可见，持续 CPU 占用约减半。
PET_TICK_MS = 33


class PetCanvas(tk.Canvas):
    """一只会呼吸、眨眼、漂浮、偶尔蹦一下的 Q 版女孩。"""

    def __init__(self, master, size: int = 110, bg: str = "#ffffff", on_click=None, **kw):
        super().__init__(master, width=size, height=size, bg=bg,
                         highlightthickness=0, bd=0, **kw)
        self.size = size
        self.mode = "idle"          # idle / think / happy / sleep
        self.t = 0
        self.mode_until = 0
        self.idle_ticks = 0
        self.on_click = on_click
        self._job = None
        self._sparks = []
        self._hearts = []           # 特效 2：飘浮爱心
        self._dust = []            # 特效 10：落地尘团
        self.bind("<Button-1>", self._clicked)
        self.bind("<Destroy>", self._on_destroy)
        self._tick()

    # ------------------------------------------------------------ 对外接口
    def set_mode(self, mode: str, seconds: float = 0):
        self.mode = mode if mode in ("idle", "think", "happy", "sleep") else "idle"
        self.mode_until = self.t + int(seconds * 1000 / PET_TICK_MS) if seconds else 0
        self.idle_ticks = 0

    def _clicked(self, _e=None):
        self.set_mode("happy", 1.6)
        if callable(self.on_click):
            self.on_click()

    # ------------------------------------------------------------ 动画循环
    def _on_destroy(self, _e=None):
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _tick(self):
        self.t += 1
        if self.mode_until and self.t > self.mode_until:
            self.mode = "idle"
            self.mode_until = 0
        if self.mode in ("idle", "sleep"):
            self.idle_ticks += 1
            if self.mode == "idle" and self.idle_ticks > int(90 * 1000 / PET_TICK_MS):
                self.mode = "sleep"
        try:
            self._draw()
        except Exception:
            pass
        self._job = self.after(PET_TICK_MS, self._tick)

    # ------------------------------------------------------------ 小图形工具
    def _star(self, x, y, r, fill):
        """四角闪光星。"""
        self.create_polygon(x, y - r * 2, x + r * 0.6, y, x, y + r * 2, x - r * 0.6, y,
                            fill=fill, outline="")

    # ------------------------------------------------------------ 绘制
    def _draw(self):
        self.delete("all")
        s = self.size / 120.0
        cx = self.size / 2
        cy = self.size * 0.58
        t = self.t
        mode = self.mode

        bob = math.sin(t * 0.06) * 3
        squash = 1 + math.sin(t * 0.12) * 0.035
        if mode == "think":
            bob = math.sin(t * 0.22) * 4
            squash = 1 + math.sin(t * 0.22) * 0.05
        elif mode == "happy":
            bob = -abs(math.sin(t * 0.22)) * 9
            squash = 1 + math.sin(t * 0.44) * 0.06
        elif mode == "sleep":
            bob = math.sin(t * 0.04) * 2
            squash = 1 + math.sin(t * 0.08) * 0.02

        # 特效 9：歪头摇摆（仅待命态，头部整体水平微移）
        head_dx = math.sin(t * 0.05) * 2.0 * s if mode == "idle" else 0.0
        hx = cx + head_dx
        # 特效 4：丸子头随呼吸左右反向晃动
        sway = math.sin(t * 0.1) * 1.2 * s

        # ---- 特效 2：爱心飘浮（位置在帧间累积，向上飘升缩小）----
        if mode in ("idle", "happy") and random.random() < 0.06 and len(self._hearts) < 5:
            self._hearts.append((hx + random.uniform(-16, 16) * s,
                                 cy - 10 * s, random.uniform(2.2, 3.4) * s))
        self._hearts = [(x, y - 1.3 * s, r - 0.08 * s)
                        for x, y, r in self._hearts if r > 0.5 and y > cy - 44 * s]

        # ---- 特效 10：落地尘团（蹦跳落地帧脚下散开）----
        if mode == "happy" and abs(math.sin(t * 0.22)) < 0.15 and random.random() < 0.5:
            for k in (-1, 1):
                self._dust.append((cx + k * random.uniform(6, 14) * s,
                                   cy + 36 * s, random.uniform(1.5, 2.6) * s, 1.0))
        self._dust = [(x, y, r, life - 0.12) for x, y, r, life in self._dust if life > 0]

        # 特效 7：影子随浮动呼吸变淡、缩放
        sh_w = (22 - bob * 0.8) * s
        sh_fill = "#F0F3F9" if bob < -1 else "#E6EBF3"
        self.create_oval(cx - sh_w, cy + 38 * s, cx + sh_w, cy + 46 * s,
                         fill=sh_fill, outline="")

        # 特效 10：尘团（画在影子之上、脚之下）
        for dx, dy, dr, life in self._dust:
            self.create_oval(dx - dr, dy - dr * 0.6, dx + dr, dy + dr * 0.6,
                             fill=DUST, outline="")

        y = cy + bob * s

        # 腿
        self.create_oval(cx - 7 * s, y + 30 * s, cx - 3 * s, y + 38 * s,
                         fill=SKIN_SH, outline="")
        self.create_oval(cx + 3 * s, y + 30 * s, cx + 7 * s, y + 38 * s,
                         fill=SKIN_SH, outline="")

        # 后发（头后一圈，跟随歪头）
        self.create_oval(hx - 22 * s, y - 21 * s, hx + 22 * s, y + 19 * s,
                         fill=HAIR_DK, outline="")
        # 双丸子头（头顶两侧，额外晃动）
        self.create_oval(hx - 23 * s - sway, y - 20 * s, hx - 13 * s - sway, y - 9 * s,
                         fill=HAIR, outline=HAIR_DK, width=max(1, int(1 * s)))
        self.create_oval(hx + 13 * s + sway, y - 20 * s, hx + 23 * s + sway, y - 9 * s,
                         fill=HAIR, outline=HAIR_DK, width=max(1, int(1 * s)))

        # 身体（小裙子）
        self.create_oval(cx - 10 * s, y + 15 * s, cx + 10 * s, y + 26 * s,
                         fill=DRESS_SH, outline="")
        self.create_polygon(cx - 11 * s, y + 22 * s, cx + 11 * s, y + 22 * s,
                            cx + 15 * s, y + 32 * s, cx - 15 * s, y + 32 * s,
                            fill=DRESS, outline=DRESS_SH, width=max(1, int(1 * s)))
        # 青色小领结
        by = y + 17 * s
        self.create_polygon(cx, by, cx - 6 * s, by - 3 * s, cx - 6 * s, by + 3 * s,
                            fill=ACCENT, outline="")
        self.create_polygon(cx, by, cx + 6 * s, by - 3 * s, cx + 6 * s, by + 3 * s,
                            fill=ACCENT, outline="")
        self.create_oval(cx - 1.7 * s, by - 1.7 * s, cx + 1.7 * s, by + 1.7 * s,
                         fill=HAIR_DK, outline="")
        # 手臂
        arm = math.sin(t * 0.08) * 2 * s
        self.create_oval(cx - 14 * s, y + 17 * s + arm, cx - 9 * s, y + 25 * s + arm,
                         fill=SKIN, outline="")
        self.create_oval(cx + 9 * s, y + 17 * s - arm, cx + 14 * s, y + 25 * s - arm,
                         fill=SKIN, outline="")

        # 脸（跟随歪头）
        self.create_oval(hx - 18 * s, y - 14 * s, hx + 18 * s, y + 17 * s,
                         fill=SKIN, outline="")
        # 前发刘海（发片盖到额头）
        self.create_oval(hx - 18.5 * s, y - 19 * s, hx + 18.5 * s, y - 2 * s,
                         fill=HAIR, outline="")
        # 两侧鬓发
        self.create_oval(hx - 19 * s, y - 10 * s, hx - 12 * s, y + 6 * s,
                         fill=HAIR, outline="")
        self.create_oval(hx + 12 * s, y - 10 * s, hx + 19 * s, y + 6 * s,
                         fill=HAIR, outline="")

        # 眼睛
        blink = (t % 78) < 3 or mode == "sleep"
        # 特效 3：单眼 wink（待命态偶发只闭右眼）
        wink = mode == "idle" and (t % 90) in (79, 80, 81)
        eye_x = 8 * s
        eye_y = y + 1 * s
        if mode == "happy":
            for dx in (-eye_x, eye_x):
                self.create_arc(hx + dx - 6 * s, eye_y - 6 * s, hx + dx + 6 * s, eye_y + 5 * s,
                                start=200, extent=140, style="arc", outline=EYE,
                                width=max(1, int(2.2 * s)))
            # 特效 8：星星眼高光
            self._star(hx - eye_x, eye_y - 1 * s, 1.6 * s, SPARK)
            self._star(hx + eye_x, eye_y - 1 * s, 1.6 * s, SPARK)
        elif blink:
            for dx in (-eye_x, eye_x):
                self.create_line(hx + dx - 5 * s, eye_y, hx + dx + 5 * s, eye_y,
                                 fill=EYE, width=max(1, int(2 * s)))
        else:
            eh = 6.5 * s if mode != "think" else 5 * s
            for dx in (-eye_x, eye_x):
                if wink and dx > 0:
                    # 右眼 wink 闭合
                    self.create_line(hx + dx - 5 * s, eye_y, hx + dx + 5 * s, eye_y,
                                     fill=EYE, width=max(1, int(2 * s)))
                    continue
                self.create_oval(hx + dx - 3.6 * s, eye_y - eh,
                                 hx + dx + 3.6 * s, eye_y + eh, fill=EYE, outline="")
                self.create_oval(hx + dx - 1.8 * s, eye_y - eh + 1.6 * s,
                                 hx + dx - 0.4 * s, eye_y - eh + 4 * s,
                                 fill="#FFFFFF", outline="")

        # 特效 5：腮红脉动（大小随呼吸正弦缩放）
        br = 2.6 * s + math.sin(t * 0.12) * 0.5 * s
        blush_col = BLUSH if math.sin(t * 0.12) > 0 else BLUSH_SOFT
        self.create_oval(hx - 14 * s, eye_y + 6 * s - br * 0.4, hx - 14 * s + 6 * s,
                         eye_y + 6 * s - br * 0.4 + br * 1.6, fill=blush_col, outline="")
        self.create_oval(hx + 8 * s, eye_y + 6 * s - br * 0.4, hx + 14 * s,
                         eye_y + 6 * s - br * 0.4 + br * 1.6, fill=blush_col, outline="")

        # 嘴
        if mode == "happy":
            self.create_arc(hx - 5 * s, eye_y + 6 * s, hx + 5 * s, eye_y + 13 * s,
                            start=200, extent=140, style="arc", outline=MOUTH,
                            width=max(1, int(1.6 * s)))
        elif mode == "think":
            self.create_line(hx - 3 * s, eye_y + 9 * s, hx + 3 * s, eye_y + 9 * s,
                             fill=MOUTH, width=max(1, int(1.4 * s)))
        else:
            self.create_arc(hx - 4 * s, eye_y + 7 * s, hx + 4 * s, eye_y + 12 * s,
                            start=200, extent=140, style="arc", outline=MOUTH,
                            width=max(1, int(1.4 * s)))

        # 特效 1：星光闪烁（头顶两侧，相位错开，明暗切换）
        for i, (ox, oy, ph) in enumerate(((-27, -26, 0.0), (27, -18, 2.2))):
            on = math.sin(t * 0.15 + ph) > 0
            self._star(hx + ox * s, y + oy * s, 1.8 * s, SPARK if on else STAR_SOFT)

        # 状态装饰
        if mode == "think":
            for i in range(3):
                ph = (t * 0.6 + i * 2) % 6
                dy = -max(0, 3 - abs(ph - 3)) * 2
                self.create_oval(hx + (10 + i * 9) * s, y - 34 * s + dy * s,
                                 hx + (16 + i * 9) * s, y - 28 * s + dy * s,
                                 fill=ACCENT, outline="")
        if mode == "sleep":
            for i in range(2):
                zx = hx + (22 + i * 6) * s
                zy = y - (24 + i * 10) * s - (t % 40) * 0.3 * s
                self.create_text(zx, zy, text="z" if i == 0 else "Z",
                                 fill="#A9B4CF", font=("Segoe UI", int((9 + i * 2) * s), "bold"))
        if mode == "happy":
            if random.random() < 0.35:
                self._sparks = [(hx + random.uniform(-40, 40) * s, y - random.uniform(20, 40) * s,
                                 random.uniform(1.5, 3.5) * s) for _ in range(2)]
            for sx, sy, sr in self._sparks[:4]:
                self._star(sx, sy, sr, SPARK)

        # 特效 2：飘浮爱心
        for hx_, hy_, hr in self._hearts:
            self.create_text(hx_, hy_, text="♥", fill=HEART,
                             font=("Segoe UI", int(hr * 4), "bold"))

        # 特效 6：双音符错落（右 ♪ 主音符，左 ♫ 滞后半拍）
        if mode in ("idle", "happy"):
            nx = hx + 28 * s
            ny = y - 28 * s + math.sin(t * 0.1) * 2 * s
            self.create_text(nx, ny, text="♪", fill=ACCENT,
                             font=("Segoe UI", int(12 * s), "bold"))
            nx2 = hx - 28 * s
            ny2 = y - 22 * s + math.sin(t * 0.1 - 2.0) * 2 * s
            self.create_text(nx2, ny2, text="♫", fill="#7FE7D8",
                             font=("Segoe UI", int(10 * s), "bold"))

        # ===== 第二批：5 种科技风 UI 特效 =====
        RING_SOFT = "#C9F2EA"
        RING_FAINT = "#E4F8F4"

        # E1 电子雷达扫描（思考态，左侧身后）
        if mode == "think":
            rxc, ryc, rr = hx - 35 * s, y - 8 * s, 11 * s
            self.create_oval(rxc - rr, ryc - rr, rxc + rr, ryc + rr,
                             outline=RING_SOFT, width=max(1, int(1.2 * s)))
            self.create_line(rxc - rr, ryc, rxc + rr, ryc, fill=RING_FAINT,
                             width=max(1, int(1 * s)))
            self.create_line(rxc, ryc - rr, rxc, ryc + rr, fill=RING_FAINT,
                             width=max(1, int(1 * s)))
            theta = t * 0.15
            ex = rxc + rr * math.cos(theta)
            ey = ryc + rr * math.sin(theta)
            self.create_line(rxc, ryc, ex, ey, fill=ACCENT,
                             width=max(1, int(1.6 * s)))
            self.create_arc(rxc - rr, ryc - rr, rxc + rr, ryc + rr,
                            start=math.degrees(theta) - 38, extent=38,
                            style="arc", outline=ACCENT, width=max(1, int(1.4 * s)))
            for k in (0.4, 2.4):
                pa = theta + k
                self.create_oval(rxc + rr * math.cos(pa) - 1.6 * s,
                                 ryc + rr * math.sin(pa) - 1.6 * s,
                                 rxc + rr * math.cos(pa) + 1.6 * s,
                                 ryc + rr * math.sin(pa) + 1.6 * s,
                                 fill=ACCENT, outline="")

        # E2 声呐同心圆脉冲波纹（待命 / 开心，人物身后扩散）
        if mode in ("idle", "happy"):
            for k in range(3):
                r = ((t * 0.7 + k * 12) % 36) * s
                col = RING_SOFT if r < 12 * s else ("#D6F4EE" if r < 24 * s else RING_FAINT)
                self.create_oval(cx - r, y + 6 * s - r, cx + r, y + 6 * s + r,
                                 outline=col, width=max(1, int(1 * s)))

        # E3 侧边数据流竖条（待命 / 思考，右侧上下流动）
        if mode in ("idle", "think"):
            dx = cx + 31 * s
            for i in range(5):
                yy = y - 16 * s + i * 7 * s
                on = (t + i) % 4 < 2
                self.create_rectangle(dx - 1.4 * s, yy - 1.4 * s, dx + 1.4 * s, yy + 1.4 * s,
                                      fill=ACCENT if on else RING_FAINT, outline="")

        # E4 头顶信号弧波（开心态，wifi 式扩散）
        if mode == "happy":
            for k in range(3):
                r = 8 * s + ((t * 0.5 + k * 5) % 15) * s
                self.create_arc(hx - r, y - 26 * s - r, hx + r, y - 26 * s + r,
                                start=200, extent=140, style="arc",
                                outline=ACCENT if k == 0 else RING_SOFT,
                                width=max(1, int(1.4 * s)))

        # E5 环绕呼吸光点环（常驻，睡眠除外，相位错开亮灭）
        if mode != "sleep":
            for i in range(6):
                ang = math.radians(i * 60 + 15)
                ox = cx + 33 * s * math.cos(ang)
                oy = (y + 4 * s) + 30 * s * math.sin(ang)
                on = math.sin(t * 0.15 + i) > 0
                self.create_oval(ox - 1.6 * s, oy - 1.6 * s, ox + 1.6 * s, oy + 1.6 * s,
                                 fill=ACCENT if on else RING_FAINT, outline="")
