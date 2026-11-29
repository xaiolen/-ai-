# -*- coding: utf-8 -*-
"""启动动画调度：按屏幕刷新率挑选 60/120/140fps，交给独立 WebView2 宿主播放。"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPLASH_DIR = ROOT / "assets" / "splash"
HOST = ROOT / "xiaoying_splash_host.py"
STOP_FILE = ROOT / "runtime" / "splash_stop"
LAST_FILE = ROOT / "runtime" / "splash_last_date.txt"
LOG_FILE = ROOT / "runtime" / "splash_launch.log"
DURATION = 10.95


def _log(msg: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


def screen_refresh_hz() -> int:
    """主屏当前刷新率；Windows 取不到时回退 60。"""
    if sys.platform != "win32":
        return 60
    try:
        hdc = ctypes.windll.user32.GetDC(0)
        hz = int(ctypes.windll.gdi32.GetDeviceCaps(hdc, 116))  # VREFRESH
        ctypes.windll.user32.ReleaseDC(0, hdc)
        if 20 <= hz <= 240:
            return hz
    except Exception:
        pass
    return 60


def target_fps(hz: int) -> int:
    """最高 140：60Hz 用 60，90/120Hz 用 120，144/180Hz 用 140。"""
    hz = max(60, min(140, int(hz or 60)))
    if hz < 90:
        return 60
    if hz < 130:
        return 120
    return 140


def video_name(fps: int) -> str:
    if fps >= 130:
        return "splash_140.mp4"
    if fps >= 90:
        return "splash_120.mp4"
    return "splash_60.mp4"


def choose_video(fps: int) -> Path:
    p = SPLASH_DIR / video_name(fps)
    if p.exists():
        return p
    return SPLASH_DIR / "splash_60.mp4"


class SplashPlayer:
    """启动动画进程的生命周期控制；不阻塞 Tk 主线程。"""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.hz = 60
        self.fps = 60
        self.video: Path | None = None
        self.started_at = 0.0
        self._close_timer: threading.Timer | None = None
        self._terminate_timer: threading.Timer | None = None
        self._closed = False

    def is_first_run_today(self) -> bool:
        """每天只在第一次打开软件时播放完整启动动画。"""
        if os.environ.get("XIAOYING_SPLASH_ALWAYS") == "1":
            return True
        try:
            return LAST_FILE.read_text(encoding="utf-8").strip() != time.strftime("%Y-%m-%d")
        except Exception:
            return True

    def mark_shown_today(self) -> None:
        try:
            LAST_FILE.parent.mkdir(parents=True, exist_ok=True)
            LAST_FILE.write_text(time.strftime("%Y-%m-%d"), encoding="utf-8")
        except Exception:
            pass

    def start(self) -> bool:
        if os.environ.get("XIAOYING_NO_SPLASH") == "1":
            _log("已设置 XIAOYING_NO_SPLASH，跳过启动动画")
            return False
        if not HOST.exists():
            _log("启动动画宿主不存在：" + str(HOST))
            return False
        self.hz = screen_refresh_hz()
        forced = os.environ.get("XIAOYING_SPLASH_FPS", "").strip()
        if forced.isdigit():
            self.fps = target_fps(int(forced))
        else:
            self.fps = target_fps(self.hz)
        self.video = choose_video(self.fps)
        if not self.video.exists():
            _log("启动动画视频不存在：" + str(self.video))
            return False

        exe = ROOT / "py" / "pythonw.exe"
        if not exe.exists():
            exe = Path(sys.executable)
        try:
            STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
            STOP_FILE.unlink(missing_ok=True)
        except Exception:
            pass

        cmd = [
            str(exe), str(HOST),
            "--video", str(self.video),
            "--fps", str(self.fps),
            "--duration", str(DURATION),
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if sys.platform == "win32" else 0,
            )
            self.started_at = time.monotonic()
            self.mark_shown_today()
            _log(f"启动动画 {self.fps}fps（屏幕 {self.hz}Hz）pid={self.proc.pid} {self.video.name}")
            return True
        except Exception as exc:
            _log("启动动画进程失败：" + repr(exc))
            self.proc = None
            return False

    def request_close(self) -> None:
        """主界面准备好后调用：让动画自然播完，不中途切断。"""
        if not self.proc:
            return
        if self._closed:
            return
        remain = max(0.0, DURATION + 8.0 - (time.monotonic() - self.started_at))
        if remain <= 0.05:
            self.stop()
            return
        if self._close_timer is None:
            self._close_timer = threading.Timer(remain, self.stop)
            self._close_timer.daemon = True
            self._close_timer.start()

    def stop(self, force: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._close_timer:
                self._close_timer.cancel()
        except Exception:
            pass
        try:
            STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
            STOP_FILE.write_text("1", encoding="utf-8")
        except Exception:
            pass
        proc = self.proc
        if not proc:
            return
        if proc.poll() is not None:
            _log("启动动画进程已退出")
            return
        if force:
            try:
                proc.terminate()
            except Exception:
                pass
            return

        def _late_terminate():
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass

        self._terminate_timer = threading.Timer(0.9, _late_terminate)
        self._terminate_timer.daemon = True
        self._terminate_timer.start()
