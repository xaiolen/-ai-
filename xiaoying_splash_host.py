# -*- coding: utf-8 -*-
"""小莹启动动画宿主（WebView2，独立进程）。

不依赖 Tkinter 的帧调度：视频由 WebView2/Chromium 直接合成，跟随显示器垂直同步。
屏幕 60Hz 播 60fps，90/120Hz 播 120fps，144/180Hz 播 140fps（封顶 140）。
点击任意位置可跳过；主程序启动完成后通过 stop 文件关闭。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
import traceback
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
RUNTIME = APP_DIR / "runtime"
SPLASH_DIR = APP_DIR / "assets" / "splash"
WEBVIEW2_RUNTIME = RUNTIME / "webview2_fixed"
STOP_FILE = RUNTIME / "splash_stop"
LOG_FILE = RUNTIME / "splash_host.log"

# ---------------------------------------------------------------- .NET / WebView2
_LIB = APP_DIR / "py" / "Lib" / "site-packages" / "webview" / "lib"
_NATIVE = _LIB / "runtimes" / "win-x64" / "native"
if _NATIVE.exists():
    os.environ["PATH"] = str(_NATIVE) + os.pathsep + os.environ.get("PATH", "")
    if str(_NATIVE) not in sys.path:
        sys.path.append(str(_NATIVE))

import clr  # noqa: E402

clr.AddReference(str(_LIB / "Microsoft.Web.WebView2.Core.dll"))
clr.AddReference(str(_LIB / "Microsoft.Web.WebView2.WinForms.dll"))

from System import Action  # noqa: E402
from System.Drawing import Color, Font, FontStyle, Icon, Point, Region, Size  # noqa: E402
from System.Drawing.Drawing2D import GraphicsPath  # noqa: E402
from System.Windows.Forms import (  # noqa: E402
    Application, Form, FormBorderStyle, FormStartPosition, Label,
    Screen, Timer, MessageBox, MessageBoxButtons, MessageBoxIcon,
)
from Microsoft.Web.WebView2.Core import (  # noqa: E402
    CoreWebView2Environment, CoreWebView2EnvironmentOptions,
    CoreWebView2HostResourceAccessKind,
)
from Microsoft.Web.WebView2.WinForms import WebView2  # noqa: E402

FORM = None
WEBVIEW = None
ENV = None
TIMER = None
START_TS = 0.0
READY_TS = 0.0
DURATION = 10.95
VIDEO_FPS = 60
CLOSING = False
READY = False


def log(msg: str) -> None:
    try:
        RUNTIME.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


def await_task(task, timeout: float = 30.0):
    """在 UI 线程泵消息等待 .NET Task，避免 WebView2 初始化把窗口卡死。"""
    deadline = time.time() + timeout
    while not task.IsCompleted and time.time() < deadline:
        Application.DoEvents()
        time.sleep(0.004)
    if not task.IsCompleted:
        raise RuntimeError("WebView2 初始化超时")
    if task.IsFaulted:
        raise RuntimeError(str(task.Exception))
    return task.Result


def screen_refresh_hz() -> int:
    """返回主屏当前刷新率；拿不到时保守回退 60。"""
    try:
        hdc = ctypes.windll.user32.GetDC(0)
        hz = int(ctypes.windll.gdi32.GetDeviceCaps(hdc, 116))  # VREFRESH
        ctypes.windll.user32.ReleaseDC(0, hdc)
        if 20 <= hz <= 240:
            return hz
    except Exception:
        pass
    try:
        class DEVMODE(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", ctypes.c_ushort),
                ("dmDriverVersion", ctypes.c_ushort),
                ("dmSize", ctypes.c_ushort),
                ("dmDriverExtra", ctypes.c_ushort),
                ("dmFields", ctypes.c_ulong),
                ("dmPositionX", ctypes.c_long),
                ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", ctypes.c_ulong),
                ("dmDisplayFixedOutput", ctypes.c_ulong),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_ushort),
                ("dmBitsPerPel", ctypes.c_ulong),
                ("dmPelsWidth", ctypes.c_ulong),
                ("dmPelsHeight", ctypes.c_ulong),
                ("dmDisplayFlags", ctypes.c_ulong),
                ("dmDisplayFrequency", ctypes.c_ulong),
                ("dmICMMethod", ctypes.c_ulong),
                ("dmICMIntent", ctypes.c_ulong),
                ("dmMediaType", ctypes.c_ulong),
                ("dmDitherType", ctypes.c_ulong),
                ("dmReserved1", ctypes.c_ulong),
                ("dmReserved2", ctypes.c_ulong),
                ("dmPanningWidth", ctypes.c_ulong),
                ("dmPanningHeight", ctypes.c_ulong),
            ]
        dm = DEVMODE()
        dm.dmSize = ctypes.sizeof(DEVMODE)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            hz = int(dm.dmDisplayFrequency)
            if 20 <= hz <= 240:
                return hz
    except Exception:
        pass
    return 60


def target_fps(hz: int) -> int:
    """按屏幕刷新率选档，最高 140；60 以下按 60。"""
    hz = max(60, min(140, int(hz or 60)))
    if hz < 90:
        return 60
    if hz < 130:
        return 120
    return 140


def video_for_fps(fps: int) -> Path:
    if fps >= 130:
        name = "splash_140.mp4"
    elif fps >= 90:
        name = "splash_120.mp4"
    else:
        name = "splash_60.mp4"
    p = SPLASH_DIR / name
    if not p.exists():
        return SPLASH_DIR / "splash_60.mp4"
    return p


def set_rounded_region(form, radius: int = 18) -> None:
    try:
        w, h = form.Width, form.Height
        path = GraphicsPath()
        d = radius * 2
        path.AddArc(0, 0, d, d, 180, 90)
        path.AddArc(w - d, 0, d, d, 270, 90)
        path.AddArc(w - d, h - d, d, d, 0, 90)
        path.AddArc(0, h - d, d, d, 90, 90)
        path.CloseFigure()
        form.Region = Region(path)
    except Exception:
        pass


def close_splash() -> None:
    global CLOSING
    if CLOSING:
        return
    CLOSING = True
    try:
        if FORM:
            FORM.Hide()
    except Exception:
        pass
    try:
        if TIMER:
            TIMER.Stop()
    except Exception:
        pass
    try:
        if FORM:
            FORM.Close()
    except Exception:
        pass
    log("启动动画关闭")


def on_message(sender, args) -> None:
    global READY_TS
    try:
        text = str(args.TryGetWebMessageAsString() or "")
    except Exception:
        text = ""
    log("页面消息 " + text)
    if text == "ready":
        READY_TS = time.time()
        return
    if text in ("done", "skip", "video_error"):
        close_splash()


def on_navigation(sender, args) -> None:
    global READY
    try:
        if args.IsSuccess:
            READY = True
            log("启动动画页面已加载")
        else:
            log("启动动画页面加载失败 " + str(args.WebErrorStatus))
    except Exception:
        pass


def on_tick(sender, args) -> None:
    try:
        if STOP_FILE.exists():
            log("收到停止标记")
            close_splash()
            return
        anchor = READY_TS or START_TS
        if time.time() - anchor >= DURATION + 0.35:
            close_splash()
    except Exception:
        pass


def build_ui(video: Path, fps: int, duration: float) -> None:
    global FORM, WEBVIEW, ENV, TIMER, START_TS, DURATION, VIDEO_FPS

    DURATION = duration
    VIDEO_FPS = fps
    START_TS = time.time()

    Application.EnableVisualStyles()
    try:
        Application.SetCompatibleTextRenderingDefault(False)
    except Exception:
        pass

    form = Form()
    FORM = form
    form.Text = "小莹AI"
    form.FormBorderStyle = getattr(FormBorderStyle, "None")
    form.StartPosition = FormStartPosition.Manual
    form.ShowInTaskbar = False
    form.TopMost = True
    form.KeyPreview = True
    form.BackColor = Color.Black

    # 适配屏幕：1080p 约 1370×838，小屏自动缩小，4K 屏幕不超过 1440×880。
    try:
        work = Screen.PrimaryScreen.WorkingArea
        scale = min(1.25, (work.Width * 0.88) / 1152.0, (work.Height * 0.82) / 704.0)
        scale = max(0.55, scale)
        w, h = int(1152 * scale), int(704 * scale)
        form.Width = w
        form.Height = h
        form.Left = work.Left + max(0, (work.Width - w) // 2)
        form.Top = work.Top + max(0, (work.Height - h) // 2)
    except Exception:
        form.Width, form.Height = 1152, 704
        form.StartPosition = FormStartPosition.CenterScreen
    set_rounded_region(form, 18)

    label = Label()
    label.Text = "小莹AI"
    label.Dock = __import__("System.Windows.Forms", fromlist=["DockStyle"]).DockStyle.Fill
    label.TextAlign = __import__("System.Drawing", fromlist=["ContentAlignment"]).ContentAlignment.MiddleCenter
    label.BackColor = Color.Black
    label.ForeColor = Color.White
    label.Font = Font("Microsoft YaHei UI", 22, FontStyle.Bold)
    form.Controls.Add(label)

    form.KeyDown += lambda s, e: close_splash() if e.KeyCode == __import__("System.Windows.Forms", fromlist=["Keys"]).Keys.Escape else None

    # 先显示黑底品牌字，WebView2 初始化时用户不会看到空白桌面。
    form.Show()
    Application.DoEvents()

    if not WEBVIEW2_RUNTIME.exists():
        log("固定 WebView2 运行时不存在，回退系统运行时")

    opts = CoreWebView2EnvironmentOptions()
    opts.AdditionalBrowserArguments = (
        "--enable-gpu-rasterization --enable-zero-copy --ignore-gpu-blocklist "
        "--enable-accelerated-video-decode --enable-features=VaapiVideoDecoder"
    )
    storage = RUNTIME / "splash_webview"
    storage.mkdir(parents=True, exist_ok=True)
    env_task = CoreWebView2Environment.CreateAsync(
        str(WEBVIEW2_RUNTIME) if WEBVIEW2_RUNTIME.exists() else None,
        str(storage), opts,
    )
    await_task(env_task, 35.0)
    ENV = env_task.Result
    log(f"WebView2 环境就绪，屏幕刷新率档位 {fps}fps，视频 {video.name}")

    wv = WebView2()
    WEBVIEW = wv
    wv.Dock = __import__("System.Windows.Forms", fromlist=["DockStyle"]).DockStyle.Fill
    wv.BackColor = Color.Black
    form.Controls.Add(wv)
    wv.BringToFront()
    try:
        await_task(wv.EnsureCoreWebView2Async(ENV), 45.0)
    except Exception:
        log("WebView2 控件初始化失败 " + traceback.format_exc()[-500:])
        close_splash()
        return

    core = wv.CoreWebView2
    try:
        core.Settings.AreDefaultContextMenusEnabled = False
        core.Settings.IsStatusBarEnabled = False
        core.Settings.AreDevToolsEnabled = False
        core.Settings.IsZoomControlEnabled = False
        core.Settings.IsPinchZoomEnabled = False
        core.Settings.AreBrowserAcceleratorKeysEnabled = False
    except Exception:
        pass

    try:
        core.SetVirtualHostNameToFolderMapping(
            "xiaoying.splash", str(SPLASH_DIR), CoreWebView2HostResourceAccessKind.Allow)
    except Exception:
        log("资源映射失败 " + traceback.format_exc()[-500:])

    core.WebMessageReceived += on_message
    core.NavigationCompleted += on_navigation
    core.Navigate(f"https://xiaoying.splash/splash.html?v={video.name}&fps={fps}")

    TIMER = Timer()
    TIMER.Interval = 100
    TIMER.Tick += on_tick
    TIMER.Start()

    Application.Run(form)


def _ui_thread_entry(video: Path, fps: int, duration: float) -> None:
    """WebView2 必须跑在 STA 线程；主线程交给 pythonnet 时通常已是 MTA。"""
    hr = ctypes.windll.ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    log(f"UI 线程 CoInitializeEx={hr}")
    try:
        build_ui(video, fps, duration)
    except Exception:
        log("启动动画异常 " + traceback.format_exc())
        try:
            MessageBox.Show("启动动画加载失败，主程序将继续启动。\n\n" + traceback.format_exc()[-800:],
                            "小莹AI", MessageBoxButtons.OK, MessageBoxIcon.Warning)
        except Exception:
            pass
    finally:
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default="")
    ap.add_argument("--fps", type=int, default=0)
    ap.add_argument("--duration", type=float, default=10.95)
    args = ap.parse_args()

    hz = screen_refresh_hz()
    fps = args.fps or target_fps(hz)
    fps = 60 if fps < 90 else (120 if fps < 130 else 140)
    video = Path(args.video) if args.video else video_for_fps(fps)
    if not video.exists():
        video = video_for_fps(fps)

    RUNTIME.mkdir(parents=True, exist_ok=True)
    try:
        STOP_FILE.unlink()
    except Exception:
        pass
    log(f"启动：屏幕 {hz}Hz -> {fps}fps, {video}")
    import threading
    th = threading.Thread(target=_ui_thread_entry,
                          args=(video, fps, max(8.0, min(13.0, args.duration))),
                          daemon=False)
    th.start()
    th.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
