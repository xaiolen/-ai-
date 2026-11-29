# -*- coding: utf-8 -*-
"""混合桌面操作引擎：Windows UIA 原生控件优先 → 本地 OCR 视觉兜底。

设计取舍：
- `uiautomation` 只在真正查找控件时才 import，缺失也不影响其它指令；
- `rapidocr_onnxruntime` 离线模型首次使用才加载（约 0.4s），缺失时返回空列表，
  由上层（大模型视觉）继续决策，不会卡死流程；
- 所有点击都限制在屏幕范围内，并保留 pyautogui 的左上角紧急中断。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

import pyautogui

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.2

MAX_OCR_ITEMS = 80


def normalize_ocr_result(result: Any, limit: int = MAX_OCR_ITEMS) -> List[Dict[str, Any]]:
    """把 RapidOCR 的 [[box], text, score] 整理成带中心点的列表（纯函数）。"""
    items: List[Dict[str, Any]] = []
    for row in result or []:
        try:
            box, text, score = row[0], row[1], row[2]
        except Exception:
            continue
        text = str(text or "").strip()
        if not text:
            continue
        try:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            cx = int(sum(xs) / len(xs))
            cy = int(sum(ys) / len(ys))
        except Exception:
            continue
        items.append({"text": text, "x": cx, "y": cy,
                      "score": round(float(score), 3),
                      "box": [[int(p[0]), int(p[1])] for p in box]})
        if len(items) >= limit:
            break
    return items


class HybridDesktopEngine:
    def __init__(self, log: Optional[Callable[[str, str], None]] = None):
        self.log = log or (lambda m, l="info": None)
        self._rapid: Any = None
        self._rapid_tried = False

    # ------------------------------------------------------------ 能力探测
    def capabilities(self) -> Dict[str, bool]:
        caps = {"pyautogui": True, "uia": False, "rapidocr": False}
        try:
            import uiautomation  # noqa: F401
            caps["uia"] = True
        except Exception:
            pass
        try:
            import rapidocr_onnxruntime  # noqa: F401
            caps["rapidocr"] = True
        except Exception:
            pass
        return caps

    def _rapid_engine(self):
        if self._rapid_tried:
            return self._rapid
        self._rapid_tried = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            self._rapid = RapidOCR()
        except Exception as e:
            self.log(f"本地 OCR 不可用：{e}", "warn")
            self._rapid = None
        return self._rapid

    # ------------------------------------------------------------ OCR
    def get_all_screen_texts(self, image=None) -> List[Dict[str, Any]]:
        """识别当前屏幕（或给定 PIL 图）的文字及真实屏幕中心坐标。"""
        if image is None:
            from PIL import ImageGrab
            image = ImageGrab.grab(all_screens=True)
        engine = self._rapid_engine()
        if engine is None:
            return []
        try:
            import numpy as np
            arr = np.array(image)
            result, _ = engine(arr)
            return normalize_ocr_result(result)
        except Exception as e:
            self.log(f"OCR 识别失败：{e}", "warn")
            return []

    # ------------------------------------------------------------ 控件定位
    def find_uia(self, target: str, exact: bool = False) -> Optional[Dict[str, Any]]:
        """UIA 原生控件查找，返回 {'rect':[l,t,w,h], 'name':.., 'method':'Windows_UIA'}。"""
        target = str(target or "").strip()
        if not target:
            return None
        try:
            import uiautomation as auto
        except Exception:
            return self._find_tree(target, exact)
        try:
            fg = None
            try:
                fg = auto.GetForegroundControl()
            except Exception:
                fg = None
            roots = [r for r in (fg, auto.GetRootControl()) if r is not None]
            for root in roots:
                try:
                    kw = {"Name": target} if exact else {"SubName": target}
                    ctrl = root.Control(searchDepth=6, **kw)
                    if not ctrl.Exists(maxSearchSeconds=0.8):
                        continue
                    rect = ctrl.BoundingRectangle
                    w = int(rect.right - rect.left)
                    h = int(rect.bottom - rect.top)
                    if w > 0 and h > 0:
                        return {"rect": [int(rect.left), int(rect.top), w, h],
                                "name": str(getattr(ctrl, "Name", "") or target),
                                "method": "Windows_UIA"}
                except Exception:
                    continue
        except Exception as e:
            self.log(f"UIA 查找异常：{e}", "warn")
        return self._find_tree(target, exact)

    def _find_tree(self, target: str, exact: bool = False) -> Optional[Dict[str, Any]]:
        """UIA 库缺失时退回 Win32 窗口树（项目内置，无需额外依赖）。"""
        try:
            from .screen_tree import capture
            tree = capture()
        except Exception:
            return None
        for e in tree.get("elements") or []:
            name = str(e.get("name") or "")
            ok = (name == target) if exact else (target in name)
            if not ok:
                continue
            rect = e.get("rect") or [0, 0, 0, 0]
            if len(rect) == 4 and rect[2] > 0 and rect[3] > 0:
                return {"rect": [int(x) for x in rect], "name": name, "method": "Win32_Tree"}
        return None

    # ------------------------------------------------------------ 点击
    def smart_click_text(self, target_text: str, exact_match: bool = False,
                         offset_x: int = 0, offset_y: int = 0) -> Dict[str, Any]:
        hit = self.find_uia(target_text, exact=exact_match)
        if hit:
            l, t, w, h = hit["rect"]
            return self._click_at(l + w // 2 + offset_x, t + h // 2 + offset_y,
                                  method=hit["method"], target=target_text)
        for item in self.get_all_screen_texts():
            matched = (item["text"] == target_text) if exact_match else (target_text in item["text"])
            if matched:
                return self._click_at(item["x"] + offset_x, item["y"] + offset_y,
                                      method="OCR_Vision", target=item["text"])
        return {"status": "failed", "reason": f"屏幕上未找到包含「{target_text}」的控件或文字"}

    def click_xy(self, x: float, y: float) -> Dict[str, Any]:
        return self._click_at(int(x), int(y), method="Coordinate", target="")

    def _click_at(self, x: int, y: int, method: str = "", target: str = "") -> Dict[str, Any]:
        try:
            from .screen import virtual_rect
            left, top, sw, sh = virtual_rect()
            if not (left <= x < left + sw and top <= y < top + sh):
                return {"status": "failed", "reason": f"坐标越界：({x},{y}) 不在虚拟桌面 ({left},{top},{sw},{sh}) 内"}
            pyautogui.moveTo(x, y, duration=0.2)
            pyautogui.click()
            return {"status": "success", "method": method, "target": target, "pos": [x, y]}
        except Exception as e:
            return {"status": "failed", "reason": f"点击失败：{e}"}

    # ------------------------------------------------------------ 输入 / 按键
    def input_text(self, text: str, press_enter: bool = False) -> Dict[str, Any]:
        try:
            import pyperclip
            pyperclip.copy(str(text))
            pyautogui.hotkey("ctrl", "v")
            if press_enter:
                time.sleep(0.25)
                pyautogui.press("enter")
            return {"status": "success", "method": "clipboard"}
        except Exception as e:
            try:
                pyautogui.write(str(text))
                return {"status": "success", "method": "keyboard"}
            except Exception:
                return {"status": "failed", "reason": f"输入失败：{e}"}

    def hotkey(self, keys: List[str]) -> Dict[str, Any]:
        try:
            pyautogui.hotkey(*[str(k) for k in keys])
            return {"status": "success"}
        except Exception as e:
            return {"status": "failed", "reason": f"快捷键失败：{e}"}

    def press(self, key: str) -> Dict[str, Any]:
        try:
            pyautogui.press(str(key))
            return {"status": "success"}
        except Exception as e:
            return {"status": "failed", "reason": f"按键失败：{e}"}

    def scroll(self, amount: int = -600) -> Dict[str, Any]:
        try:
            pyautogui.scroll(int(amount))
            return {"status": "success"}
        except Exception as e:
            return {"status": "failed", "reason": f"滚动失败：{e}"}

