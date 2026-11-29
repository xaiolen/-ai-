# -*- coding: utf-8 -*-
"""桌面目标与虚拟电脑：宿主全屏、指定窗口、Windows Sandbox、Hyper-V。

自主模式只在一个明确的目标里操作：
- host    整个虚拟桌面；
- window  指定标题的窗口（截该窗口区域，坐标自动加窗口偏移）；
- sandbox 启动 Windows Sandbox，再用 window 目标控制它；
- hyperv  启动 vmconnect，再用 window 目标控制虚拟机画面。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .screen import Shot, capture


# ------------------------------------------------------------------ Win32
if sys.platform == "win32":
    _user32 = ctypes.windll.user32
else:  # 测试/文档环境
    _user32 = None

SW_RESTORE = 9


def _get_window_text(hwnd: int) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _enum_windows() -> List[Dict[str, Any]]:
    if not _user32:
        return []
    out: List[Dict[str, Any]] = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @EnumProc
    def cb(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_window_text(hwnd)
        if not title.strip():
            return True
        rect = wintypes.RECT()
        try:
            _user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w <= 0 or h <= 0:
                return True
            pid = ctypes.c_ulong()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append({"hwnd": int(hwnd), "title": title,
                        "rect": [int(rect.left), int(rect.top), int(w), int(h)],
                        "pid": int(pid.value)})
        except Exception:
            pass
        return True

    _user32.EnumWindows(cb, 0)
    return out


def list_windows() -> List[Dict[str, Any]]:
    return _enum_windows()


def find_window(title_substr: str, exact: bool = False, timeout: float = 0.0) -> Optional[Dict[str, Any]]:
    """按标题查找可见窗口；timeout>0 时轮询。"""
    needle = str(title_substr or "").strip().lower()
    if not needle:
        return None
    end = time.time() + max(0.0, timeout)
    while True:
        for w in _enum_windows():
            t = str(w["title"]).lower()
            if (t == needle if exact else needle in t):
                return w
        if time.time() >= end:
            return None
        time.sleep(0.25)


def activate_window(hwnd: int) -> bool:
    if not _user32:
        return False
    try:
        _user32.ShowWindow(hwnd, SW_RESTORE)
        _user32.BringWindowToTop(hwnd)
        fg = _user32.GetForegroundWindow()
        tid_fg = ctypes.c_ulong()
        tid_me = ctypes.c_ulong()
        _user32.GetWindowThreadProcessId(fg, ctypes.byref(tid_fg))
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(tid_me))
        if tid_fg.value != tid_me.value:
            _user32.AttachThreadInput(tid_me, tid_fg, True)
            _user32.SetForegroundWindow(hwnd)
            _user32.AttachThreadInput(tid_me, tid_fg, False)
        else:
            _user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False

# ------------------------------------------------------------------ 目标
@dataclass
class HostTarget:
    mode: str = "host"
    title: str = ""
    hwnd: int = 0

    def info(self) -> Dict[str, Any]:
        return {"mode": "host", "title": "整个屏幕", "hwnd": 0}

    def activate(self) -> bool:
        return True

    def capture(self) -> Shot:
        return capture()


@dataclass
class WindowTarget:
    title: str
    mode: str = "window"
    hwnd: int = 0
    _last: Optional[Dict[str, Any]] = field(default=None, repr=False)

    def find(self, timeout: float = 0.0) -> Optional[Dict[str, Any]]:
        self._last = find_window(self.title, timeout=timeout)
        if self._last:
            self.hwnd = int(self._last["hwnd"])
        return self._last

    def info(self) -> Dict[str, Any]:
        w = self._last or (find_window(self.title) if self.title else None)
        return {"mode": self.mode, "title": (w or {}).get("title", self.title),
                "hwnd": int((w or {}).get("hwnd") or self.hwnd), "rect": (w or {}).get("rect")}

    def activate(self) -> bool:
        if not self.hwnd:
            self.find()
        return activate_window(self.hwnd) if self.hwnd else False

    def focus_display_area(self) -> bool:
        """计算器等应用：点一下结果显示区，键盘输入才会进去。"""
        self.activate()
        time.sleep(0.2)
        w = self._last or self.find()
        if not w:
            return False
        left, top, width, height = [int(v) for v in w["rect"]]
        try:
            import pyautogui
            pyautogui.click(left + int(width * 0.72), top + int(height * 0.28))
            time.sleep(0.2)
            return True
        except Exception:
            return False

    def focus_text_area(self) -> bool:
        """把焦点放进窗口里的文本区，供“只输入文字”这类动作使用。

        7B 视觉模型经常只输出 type、不给坐标；如果直接粘贴，焦点可能还在
        标题栏/边框上，文字就丢了。这里用 UIA 找最大的 Edit/Document/TextBox
        子控件并点它；找不到就点窗口下半部中央，避开标题栏系统按钮。
        """
        self.activate()
        time.sleep(0.2)
        if not self.hwnd:
            self.find()
        try:
            import uiautomation as auto
            win = auto.ControlFromHandle(self.hwnd)
            if win.Exists(0):
                cands = []

                def walk(c, depth=0):
                    if depth > 4:
                        return
                    try:
                        children = c.GetChildren()
                    except Exception:
                        return
                    for ch in children:
                        try:
                            r = ch.BoundingRectangle
                            cls = str(ch.ClassName or "")
                            ct = str(ch.ControlTypeName or "")
                            area = max(0, r.right - r.left) * max(0, r.bottom - r.top)
                            if area > 20000 and (
                                ct in ("EditControl", "DocumentControl")
                                or "TextBox" in cls or "RichEdit" in cls
                            ):
                                cands.append((area, r))
                        except Exception:
                            pass
                        walk(ch, depth + 1)

                walk(win)
                if cands:
                    _, r = max(cands, key=lambda it: it[0])
                    x = int((r.left + r.right) / 2)
                    y = int((r.top + r.bottom) / 2)
                    import pyautogui
                    pyautogui.click(x, y)
                    time.sleep(0.2)
                    return True
        except Exception:
            pass
        w = self._last or self.find()
        if w:
            left, top, width, height = [int(v) for v in w["rect"]]
            try:
                import pyautogui
                pyautogui.click(left + width // 2, top + int(height * 0.65))
                time.sleep(0.2)
                return True
            except Exception:
                return False
        return False

    def capture(self) -> Shot:
        w = self.find(timeout=0.0)
        if not w:
            raise RuntimeError(f"找不到窗口「{self.title}」")
        rect = tuple(int(v) for v in w["rect"])
        if rect[2] < 20 or rect[3] < 20:
            raise RuntimeError(f"窗口尺寸异常：{rect}")
        # 先激活目标窗口，避免截图截到遮挡在上面的其它程序
        try:
            self.activate()
            time.sleep(0.35)
        except Exception:
            pass
        # 夹到整个虚拟桌面（含副屏坐标可能为负），避免 mss 越界
        from .screen import virtual_rect
        vl, vt, vw, vh = virtual_rect()
        left, top, width, height = rect
        right, bottom = left + width, top + height
        left, top = max(vl, left), max(vt, top)
        right, bottom = min(vl + vw, right), min(vt + vh, bottom)
        if right - left < 20 or bottom - top < 20:
            raise RuntimeError(f"窗口不在可见桌面内：{rect}")
        shot = capture((left, top, right - left, bottom - top))
        return shot


def make_target(cfg: Dict[str, Any]) -> Any:
    a = (cfg or {}).get("autopilot") or {}
    mode = str(a.get("target") or "host").lower()
    title = str(a.get("window_title") or "")
    if mode in ("window", "sandbox", "hyperv") and title:
        return WindowTarget(title=title, mode=mode)
    return HostTarget()


# ------------------------------------------------------------------ 虚拟电脑
SANDBOX_EXE = r"C:\Windows\System32\WindowsSandbox.exe"
VMCONNECT_EXE = r"C:\Windows\System32\vmconnect.exe"
MSTSC_EXE = r"C:\Windows\System32\mstsc.exe"


def probe() -> Dict[str, Any]:
    return {
        "windows": sys.platform == "win32",
        "sandbox": os.path.exists(SANDBOX_EXE),
        "hyperv_console": os.path.exists(VMCONNECT_EXE),
        "rdp_client": os.path.exists(MSTSC_EXE),
        "note": "sandbox/hyperv 需要系统功能已启用；本函数只检查文件，不修改系统。",
    }


def sandbox_config(shared_folder: str, memory_mb: int = 4096,
                   networking: bool = False, clipboard: bool = True) -> str:
    shared = Path(shared_folder)
    shared.mkdir(parents=True, exist_ok=True)
    net = "Enable" if networking else "Disable"
    clip = "Enable" if clipboard else "Disable"
    return f"""<Configuration>
  <Networking>{net}</Networking>
  <ClipboardRedirection>{clip}</ClipboardRedirection>
  <MemoryInMB>{int(memory_mb)}</MemoryInMB>
  <MappedFolders>
    <MappedFolder>
      <HostFolder>{str(shared)}</HostFolder>
      <SandboxFolder>C:\\XiaoyingShared</SandboxFolder>
      <ReadOnly>false</ReadOnly>
    </MappedFolder>
  </MappedFolders>
  <LogonCommand>
    <Command>cmd.exe /c start "" explorer.exe C:\\XiaoyingShared</Command>
  </LogonCommand>
</Configuration>
"""


def write_sandbox_config(path: str | os.PathLike, shared_folder: str,
                         memory_mb: int = 4096, networking: bool = False) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(sandbox_config(shared_folder, memory_mb=memory_mb, networking=networking),
                 encoding="utf-8")
    return str(p)


def launch_sandbox(config_path: str, wait_title: str = "Windows Sandbox",
                   timeout: float = 60.0) -> Dict[str, Any]:
    if not os.path.exists(SANDBOX_EXE):
        return {"ok": False, "error": "Windows Sandbox 未启用（WindowsSandbox.exe 不存在）"}
    try:
        proc = subprocess.Popen([SANDBOX_EXE, str(config_path)])
        w = find_window(wait_title, timeout=timeout)
        return {"ok": bool(w), "pid": proc.pid, "window": w,
                "error": "" if w else "沙盒已启动但未找到窗口"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def launch_hyperv(vm_name: str, wait_title: str = "", timeout: float = 60.0) -> Dict[str, Any]:
    if not os.path.exists(VMCONNECT_EXE):
        return {"ok": False, "error": "vmconnect.exe 不存在，Hyper-V 可能未启用"}
    try:
        proc = subprocess.Popen([VMCONNECT_EXE, "localhost", str(vm_name)])
        title = wait_title or str(vm_name)
        w = find_window(title, timeout=timeout)
        return {"ok": bool(w), "pid": proc.pid, "window": w}
    except Exception as e:
        return {"ok": False, "error": str(e)}

