# -*- coding: utf-8 -*-
"""标准指令库（非 AI 部分）：浏览器 / 桌面 / 鼠标键盘 / 数据 / 流程控制。

这些指令不依赖大模型，装上就能用；AI 六件套在 ops.py 里。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import input as inp
from . import excel_visual as xlv
from .config import ROOT
from .screen import crop
from .ops import Ctx, Result, parse_region


def _region(ctx: Ctx, v: Any):
    shot = ctx.shot()
    r = parse_region(v)
    if not r:
        return shot, None
    return shot, crop(shot, (r[0] - shot.left, r[1] - shot.top, r[0] + r[2] - shot.left, r[1] + r[3] - shot.top))


# ------------------------------------------------------------------ 流程控制
def run_loop_start(ctx: Ctx, p: Dict[str, Any]) -> Result:
    return Result(True, f"循环开始（{p.get('times', 1)} 次）")


def run_loop_end(ctx: Ctx, p: Dict[str, Any]) -> Result:
    return Result(True, "循环结束")


def run_wait(ctx: Ctx, p: Dict[str, Any]) -> Result:
    sec = float(p.get("seconds", 1) or 1)
    step = 0.2
    left = sec
    while left > 0:
        ctx.check()
        time.sleep(min(step, left))
        left -= step
    return Result(True, f"等待 {sec}s")


def run_stop(ctx: Ctx, p: Dict[str, Any]) -> Result:
    ctx.abort.set()
    return Result(False, p.get("message") or "流程已终止")


def run_log(ctx: Ctx, p: Dict[str, Any]) -> Result:
    msg = str(p.get("message") or "")
    ctx.log(msg, "info")
    return Result(True, msg or "已记录日志")


# ------------------------------------------------------------------ 浏览器
def run_open_url(ctx: Ctx, p: Dict[str, Any]) -> Result:
    url = str(p.get("url") or "").strip()
    if not url:
        return Result(False, "URL 为空")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    browser = str(p.get("browser") or "default").lower()
    try:
        if os.name == "nt" and browser in ("edge", "chrome"):
            exe = {
                "edge": "msedge",
                "chrome": "chrome",
            }.get(browser)
            # 不用 shell=True：以列表参数启动，避免 url/exe 被拼进命令行造成注入。
            subprocess.Popen(["cmd", "/c", "start", "", exe, url])
        else:
            import webbrowser

            webbrowser.open(url)
    except Exception as e:
        return Result(False, f"打开失败：{e}")
    time.sleep(float(p.get("wait", 2.0) or 0))
    return Result(True, f"已打开 {url}")


def run_click_text(ctx: Ctx, p: Dict[str, Any]) -> Result:
    text = str(p.get("text") or "")
    if not text:
        return Result(False, "目标文字为空")
    # 眼睛 + 鼠标：定位 → 悬停 → 点击 → 复核是否真的点动了；
    # 位置和上次差太多会记一笔「疑似改版」，点不动会重定位再点一次。
    try:
        from . import eyes_hand
        r = eyes_hand.click(ctx, text, hint="可点击的文字/按钮")
        if r.get("ok"):
            extra = ""
            if r.get("drift"):
                extra = "（位置比上次偏了 %dpx，已重新定位）" % r["drift"]["px"]
            elif r.get("retried"):
                extra = "（第一次没反应，已重试）"
            return Result(True, r.get("msg", "") + extra)
        return Result(False, r.get("msg") or ("没找到「%s」" % text))
    except Exception as e:
        # 新链路自身出错就退回老写法，绝不让跑品卡死
        ctx.log("眼睛/鼠标链路异常，回退旧点击：%s" % e, "warn")
    shot = ctx.shot()
    box = ctx.locate(shot, text, "可点击的文字/按钮")
    if not box:
        return Result(False, f"没找到「{text}」")
    x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    inp.click(x, y, delay=float(ctx.cfg.get("runtime", {}).get("action_delay", 0.4)))
    return Result(True, f"已点击「{text}」({x},{y})")


def run_input_text(ctx: Ctx, p: Dict[str, Any]) -> Result:
    label = str(p.get("label") or "")
    value = str(p.get("value") or "")
    shot = ctx.shot()
    box = ctx.locate(shot, label, "标签右侧的输入框") if label else None
    if box:
        x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        if ctx.ocr.available:
            x = box[2] + 90
        inp.click(x, y, delay=0.3)
    if p.get("clear", "True") in (True, "True", "true", "1"):
        inp.clear_field()
    inp.type_text(value, delay=0.3)
    inp.key("enter", delay=0.25)
    return Result(True, f"已填写「{label}」= {value}")


def run_read_screen_text(ctx: Ctx, p: Dict[str, Any]) -> Result:
    if not ctx.ocr.available:
        return Result(False, "需要 Tesseract OCR 或改用「提取屏幕数据(AI)」")
    shot, img = _region(ctx, p.get("region") or "full")
    text = ctx.ocr.read_text(img if img is not None else shot.image)
    return Result(True, f"读到 {len(text)} 个字符", {"text": text})


# ------------------------------------------------------------------ 桌面
def run_activate_window(ctx: Ctx, p: Dict[str, Any]) -> Result:
    title = str(p.get("title") or "")
    try:
        import pygetwindow as gw

        wins = gw.getWindowsWithTitle(title) if title else gw.getAllWindows()
        if not wins:
            return Result(False, f"没找到窗口「{title}」")
        w = wins[0]
        if getattr(w, "isMinimized", False):
            w.restore()
        w.activate()
        time.sleep(0.4)
        return Result(True, f"已激活窗口 {w.title}")
    except Exception as e:
        return Result(False, f"窗口操作失败（{e}）；Windows 下请 pip install pygetwindow")


def run_run_program(ctx: Ctx, p: Dict[str, Any]) -> Result:
    cmd = str(p.get("command") or "").strip()
    if not cmd:
        return Result(False, "命令为空")
    try:
        if os.name == "nt":
            subprocess.Popen(cmd if p.get("shell") else shlex.split(cmd), shell=bool(p.get("shell")))
        else:
            subprocess.Popen(shlex.split(cmd))
    except Exception as e:
        return Result(False, f"启动失败：{e}")
    time.sleep(float(p.get("wait", 1.0) or 0))
    return Result(True, f"已启动：{cmd}")


def run_close_window(ctx: Ctx, p: Dict[str, Any]) -> Result:
    inp.hotkey("alt", "f4", delay=0.3)
    return Result(True, "已发送 Alt+F4")


# ------------------------------------------------------------------ 鼠标键盘
def run_click_at(ctx: Ctx, p: Dict[str, Any]) -> Result:
    x, y = int(float(p.get("x", 0))), int(float(p.get("y", 0)))
    button = str(p.get("button") or "left")
    if button == "right":
        inp.right_click(x, y)
    elif p.get("double") in (True, "True", "true", "1"):
        inp.double_click(x, y)
    else:
        inp.click(x, y)
    return Result(True, f"已点击 ({x},{y})")


def run_move_mouse(ctx: Ctx, p: Dict[str, Any]) -> Result:
    x, y = int(float(p.get("x", 0))), int(float(p.get("y", 0)))
    inp.pg().moveTo(x, y, duration=float(p.get("duration", 0.3)))
    return Result(True, f"鼠标移动到 ({x},{y})")


def run_mouse_pos(ctx: Ctx, p: Dict[str, Any]) -> Result:
    pos = inp.pg().position()
    return Result(True, f"当前坐标 {pos}", {"x": pos[0], "y": pos[1]})


def run_scroll(ctx: Ctx, p: Dict[str, Any]) -> Result:
    inp.scroll(int(float(p.get("amount", -600))))
    return Result(True, f"滚动 {p.get('amount')}")


def run_type_text(ctx: Ctx, p: Dict[str, Any]) -> Result:
    text = str(p.get("text") or "")
    if not text:
        return Result(False, "输入内容为空")
    inp.type_text(text)
    return Result(True, f"输入 {len(text)} 个字符")


def run_press_key(ctx: Ctx, p: Dict[str, Any]) -> Result:
    inp.key(str(p.get("key") or "enter"), int(p.get("times", 1) or 1))
    return Result(True, f"按键 {p.get('key')}")


def run_hotkey(ctx: Ctx, p: Dict[str, Any]) -> Result:
    keys = str(p.get("keys") or "")
    parts = [k.strip() for k in keys.split("+") if k.strip()]
    if not parts:
        return Result(False, "组合键为空")
    inp.hotkey(*parts)
    return Result(True, f"组合键 {'+'.join(parts)}")


def run_drag(ctx: Ctx, p: Dict[str, Any]) -> Result:
    inp.drag(int(float(p.get("x1", 0))), int(float(p.get("y1", 0))),
             int(float(p.get("x2", 0))), int(float(p.get("y2", 0))))
    return Result(True, "拖拽完成")


# ------------------------------------------------------------------ 数据 / 文件
def run_screenshot(ctx: Ctx, p: Dict[str, Any]) -> Result:
    name = str(p.get("filename") or f"shot_{datetime.now():%Y%m%d_%H%M%S}.png")
    path = Path(name)
    if not path.is_absolute():
        path = ROOT / "runtime" / path
    path.parent.mkdir(parents=True, exist_ok=True)
    shot = ctx.shot()
    shot.image.save(path)
    return Result(True, f"截图已保存 {path}", {"path": str(path)})


def run_read_clipboard(ctx: Ctx, p: Dict[str, Any]) -> Result:
    try:
        import pyperclip

        text = pyperclip.paste()
    except Exception as e:
        return Result(False, f"读取剪贴板失败：{e}")
    ctx.log(f"剪贴板 {len(text)} 字符", "info")
    return Result(True, f"读到 {len(text)} 字符", {"text": text})


def run_write_clipboard(ctx: Ctx, p: Dict[str, Any]) -> Result:
    text = str(p.get("text") or "")
    if not inp._clipboard_copy(text):
        return Result(False, "写入剪贴板失败")
    return Result(True, f"已复制 {len(text)} 字符")


def run_ocr_region(ctx: Ctx, p: Dict[str, Any]) -> Result:
    if not ctx.ocr.available:
        return Result(False, "需要安装 Tesseract OCR")
    shot, img = _region(ctx, p.get("region") or "full")
    text = ctx.ocr.read_text(img if img is not None else shot.image)
    if p.get("save"):
        out = ROOT / "runtime" / f"ocr_{datetime.now():%H%M%S}.txt"
        out.write_text(text, encoding="utf-8")
        return Result(True, f"OCR 完成，存到 {out}", {"text": text, "path": str(out)})
    return Result(True, f"OCR 完成，{len(text)} 字符", {"text": text})


def run_image_click(ctx: Ctx, p: Dict[str, Any]) -> Result:
    path = str(p.get("image") or "")
    if not path:
        return Result(False, "请指定模板图片路径")
    pth = Path(path)
    if not pth.is_absolute():
        pth = ROOT / pth
    if not pth.exists():
        return Result(False, f"图片不存在：{pth}")
    try:
        py = inp.pg()
        try:
            pos = py.locateCenterOnScreen(str(pth), confidence=float(p.get("confidence", 0.85)))
        except TypeError:
            pos = py.locateCenterOnScreen(str(pth))
    except Exception as e:
        return Result(False, f"图像匹配失败（需 opencv-python）：{e}")
    if not pos:
        return Result(False, "屏幕上没匹配到该图像")
    inp.click(pos.x, pos.y)
    return Result(True, f"已点击图像位置 ({pos.x},{pos.y})")


def run_read_excel(ctx: Ctx, p: Dict[str, Any]) -> Result:
    path = Path(str(p.get("path") or ""))
    if not path.is_absolute():
        path = ROOT / path
    if not path.exists():
        return Result(False, f"文件不存在：{path}")
    try:
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb[str(p.get("sheet") or wb.sheetnames[0])]
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i > int(p.get("max_rows", 200)):
                break
            rows.append(["" if c is None else c for c in row])
        wb.close()
    except ImportError:
        return Result(False, "需要安装 openpyxl：pip install openpyxl")
    except Exception as e:
        return Result(False, f"读取失败：{e}")
    return Result(True, f"读取 {len(rows)} 行", {"rows": rows, "path": str(path)})


def run_write_excel(ctx: Ctx, p: Dict[str, Any]) -> Result:
    rows = p.get("data")
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except Exception:
            rows = [[c for c in rows.split(",")]]
    if not isinstance(rows, list):
        return Result(False, "data 需要是二维数组或 JSON")
    try:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        for r in rows:
            ws.append(r if isinstance(r, (list, tuple)) else [r])
        path = Path(str(p.get("path") or "output.xlsx"))
        if not path.is_absolute():
            path = ROOT / "runtime" / path
        path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(path)
    except ImportError:
        return Result(False, "需要安装 openpyxl：pip install openpyxl")
    except Exception as e:
        return Result(False, f"写入失败：{e}")
    return Result(True, f"已写入 {len(rows)} 行到 {path}", {"path": str(path)})


# ------------------------------------------------------------------ 内置浏览器（WebView2）
def _browser():
    from .browser import browser
    return browser()


def run_browser_open(ctx: Ctx, p: Dict[str, Any]) -> Result:
    url = str(p.get("url") or "https://www.fastmoss.com/zh/dashboard").strip()
    wait = float(p.get("wait", 25) or 25)
    r = _browser().open(url, wait=wait)
    ok = bool(r.get("ok"))
    msg = f"已打开 {r.get('title') or url}" if ok else f"打开失败：{r.get('error') or r.get('reason')}"
    ctx.log(msg, "ok" if ok else "warn")
    return Result(ok, msg, r)


def run_browser_click(ctx: Ctx, p: Dict[str, Any]) -> Result:
    text = str(p.get("text") or "")
    selector = str(p.get("selector") or "")
    ref = str(p.get("selector_ref") or "")
    b = _browser()
    if ref:
        try:
            from .selector_store import get_store
            st = get_store()
            entry = st.get(ref)
            if entry and entry.get("source") == "web":
                for cand in st.ordered(ref):
                    if cand.get("kind") != "web":
                        continue
                    r = _web_do_click(b, cand, int(p.get("index", 0) or 0))
                    if r.get("ok"):
                        st.record(ref, True, str(cand.get("id") or ""),
                                  "web hit:" + str(cand.get("css") or cand.get("xpath") or cand.get("text")))
                        msg = f"网页自愈点击命中：{cand.get('css') or cand.get('xpath') or cand.get('text')}"
                        ctx.log(msg, "ok")
                        return Result(True, msg, {"candidate": cand.get("id"), **r})
                st.record(ref, False, "", "all web candidates failed")
                ctx.log("网页候选全部失效，退回原始选择器", "warn")
        except Exception as e:
            ctx.log(f"网页选择器仓库读取失败：{e}", "warn")
    if not text and not selector:
        return Result(False, "目标文字和选择器至少填一个")
    r = b.click(text=text, selector=selector, index=int(p.get("index", 0) or 0))
    ok = bool(r.get("ok"))
    msg = f"已点击「{r.get('text') or text or selector}」" if ok else f"点击失败：{r.get('reason') or r.get('error')}"
    ctx.log(msg, "ok" if ok else "warn")
    return Result(ok, msg, r)


def run_browser_input(ctx: Ctx, p: Dict[str, Any]) -> Result:
    label = str(p.get("label") or "")
    selector = str(p.get("selector") or "")
    value = str(p.get("value") or "")
    ref = str(p.get("selector_ref") or "")
    b = _browser()
    if ref:
        try:
            from .selector_store import get_store
            st = get_store()
            entry = st.get(ref)
            if entry and entry.get("source") == "web":
                for cand in st.ordered(ref):
                    if cand.get("kind") != "web":
                        continue
                    r = _web_do_input(b, cand, label, value, bool(p.get("clear", True)),
                                      bool(p.get("submit", False)))
                    if r.get("ok"):
                        st.record(ref, True, str(cand.get("id") or ""),
                                  "web input hit:" + str(cand.get("css") or cand.get("xpath") or cand.get("text")))
                        msg = f"网页自愈输入命中：{cand.get('css') or cand.get('xpath') or cand.get('text')}"
                        ctx.log(msg, "ok")
                        return Result(True, msg, {"candidate": cand.get("id"), **r})
                st.record(ref, False, "", "all web input candidates failed")
                ctx.log("网页输入候选全部失效，退回原始选择器", "warn")
        except Exception as e:
            ctx.log(f"网页选择器仓库读取失败：{e}", "warn")
    r = b.input(label=label, value=value, selector=selector,
                clear=bool(p.get("clear", True)), submit=bool(p.get("submit", False)))
    ok = bool(r.get("ok"))
    msg = (f"已输入「{value}」到 {r.get('placeholder') or label}" if ok
           else f"输入失败：{r.get('reason') or r.get('error')}")
    ctx.log(msg, "ok" if ok else "warn")
    return Result(ok, msg, r)


def _web_do_click(b, cand: Dict[str, Any], index: int = 0) -> Dict[str, Any]:
    if cand.get("kind") != "web":
        return {"ok": False, "reason": "不是网页候选"}
    if cand.get("css"):
        return b.click(selector=str(cand["css"]), index=index)
    if cand.get("xpath"):
        return b.click_xpath(str(cand["xpath"]), index=index)
    if cand.get("text"):
        return b.click(text=str(cand["text"]), index=index)
    return {"ok": False, "reason": "候选缺少 css/xpath/text"}


def _web_do_input(b, cand: Dict[str, Any], label: str, value: str,
                  clear: bool, submit: bool) -> Dict[str, Any]:
    if cand.get("kind") != "web":
        return {"ok": False, "reason": "不是网页候选"}
    if cand.get("css"):
        return b.input(label=label, value=value, selector=str(cand["css"]),
                       clear=clear, submit=submit)
    if cand.get("xpath"):
        return b.input_xpath(str(cand["xpath"]), value, clear=clear, submit=submit)
    if cand.get("text"):
        return b.input(label=str(cand["text"]), value=value, clear=clear, submit=submit)
    return {"ok": False, "reason": "候选缺少 css/xpath/text"}


def web_locate(p: Dict[str, Any]) -> Dict[str, Any]:
    """只验证网页候选是否存在，不点击；用于元素库「测试/自愈」。"""
    import json as _json
    b = _browser()
    ref = str(p.get("selector_ref") or "")
    cands: List[Dict[str, Any]] = []
    if ref:
        try:
            from .selector_store import get_store
            st = get_store()
            cands = [c for c in st.ordered(ref) if c.get("kind") == "web"]
        except Exception:
            cands = []
    if not cands:
        if p.get("selector"):
            cands = [{"kind": "web", "css": p["selector"], "id": ""}]
        elif p.get("text"):
            cands = [{"kind": "web", "text": p["text"], "id": ""}]
    for cand in cands:
        try:
            if cand.get("css"):
                js = f"!!document.querySelector({_json.dumps(cand['css'])})"
                r = b.eval(js)
                ok = bool(r.get("result"))
                via, detail = "CSS", cand["css"]
            elif cand.get("xpath"):
                js = ("(()=>{try{return !!(document.evaluate(" +
                      _json.dumps(cand["xpath"]) +
                      ",document,null,XPathResult.FIRST_ORDERED_NODE_TYPE,null).singleNodeValue)}catch(e){return false}})()")
                r = b.eval(js)
                ok = bool(r.get("result"))
                via, detail = "XPath", cand["xpath"]
            else:
                text = _json.dumps(str(cand.get("text") or ""))
                js = (f"(()=>{{const t={text};return Array.from(document.querySelectorAll("
                      f"'button,a,[role=button],input,textarea')).some(e=>(e.innerText||e.value||'').includes(t));}})()")
                r = b.eval(js)
                ok = bool(r.get("result"))
                via, detail = "文本", cand.get("text")
            if ok:
                if ref:
                    try:
                        from .selector_store import get_store
                        get_store().record(ref, True, str(cand.get("id") or ""), "locate " + via)
                    except Exception:
                        pass
                return {"ok": True, "via": via, "detail": detail, "candidate": cand.get("id")}
        except Exception as e:
            last = str(e)
    if ref:
        try:
            from .selector_store import get_store
            get_store().record(ref, False, "", "locate all candidates failed")
        except Exception:
            pass
    return {"ok": False, "message": "全部网页候选失效"}




def run_browser_text(ctx: Ctx, p: Dict[str, Any]) -> Result:
    selector = str(p.get("selector") or "body")
    limit = int(p.get("limit", 20000) or 20000)
    r = _browser().text(selector=selector, limit=limit)
    ok = bool(r.get("ok"))
    text = str(r.get("text") or "")
    save_to = str(p.get("save_to") or "browser_text")
    if ok and save_to:
        ctx.vars[save_to] = text
    msg = f"读取 {len(text)} 字，已存入 {save_to}" if ok else f"读取失败：{r.get('error')}"
    return Result(ok, msg, {"text": text[:3000], "length": len(text), "save_to": save_to})


def run_browser_rows(ctx: Ctx, p: Dict[str, Any]) -> Result:
    r = _browser().rows(max_rows=int(p.get("max", 50) or 50))
    ok = bool(r.get("ok"))
    rows = r.get("rows") or []
    save_to = str(p.get("save_to") or "browser_rows")
    if ok:
        ctx.vars[save_to] = rows
    msg = f"提取到 {len(rows)} 行" if ok else f"提取失败：{r.get('error')}"
    return Result(ok, msg, {"rows": rows[:50], "count": len(rows), "save_to": save_to})


def run_browser_eval(ctx: Ctx, p: Dict[str, Any]) -> Result:
    js = str(p.get("js") or "null")
    r = _browser().eval(js)
    ok = bool(r.get("ok"))
    save_to = str(p.get("save_to") or "")
    if ok and save_to:
        ctx.vars[save_to] = r.get("result")
    return Result(ok, f"JS 执行完成" if ok else f"JS 失败：{r.get('error')}", r)


def run_browser_wait(ctx: Ctx, p: Dict[str, Any]) -> Result:
    text = str(p.get("text") or "")
    selector = str(p.get("selector") or "")
    timeout = float(p.get("timeout", 20) or 20)
    if not text and not selector:
        return Result(False, "等待条件和选择器至少填一个")
    r = _browser().wait_for(text=text, selector=selector, timeout=timeout)
    ok = bool(r.get("ok"))
    return Result(ok, f"已等到 {text or selector}" if ok else f"等待超时：{text or selector}", r)


def run_browser_press(ctx: Ctx, p: Dict[str, Any]) -> Result:
    key = str(p.get("key") or "enter")
    r = _browser().press(key)
    ok = bool(r.get("ok"))
    return Result(ok, f"已按键 {key}" if ok else f"按键失败：{r.get('error')}", r)


def run_browser_screenshot(ctx: Ctx, p: Dict[str, Any]) -> Result:
    name = str(p.get("filename") or "")
    if not name:
        name = "browser_shot.png"
    if not os.path.isabs(name):
        name = str(ROOT / "runtime" / name)
    r = _browser().screenshot(name)
    ok = bool(r.get("ok"))
    return Result(ok, f"已截图 {r.get('path')}" if ok else f"截图失败：{r.get('error')}", r)


def run_browser_show(ctx: Ctx, p: Dict[str, Any]) -> Result:
    r = _browser().show()
    return Result(bool(r.get("ok")), "内置浏览器已切到前台" if r.get("ok") else f"失败：{r.get('error')}", r)


def run_browser_close(ctx: Ctx, p: Dict[str, Any]) -> Result:
    r = _browser().close()
    return Result(True, "内置浏览器已关闭", r)


def _num(s: Any) -> float:
    t = str(s or "").replace(",", "").replace("RM", "").replace("rm", "").strip()
    mult = 1.0
    if t.endswith("万"):
        mult, t = 1e4, t[:-1]
    elif t.endswith("亿"):
        mult, t = 1e8, t[:-1]
    try:
        return float(re.sub(r"[^0-9.\-]", "", t) or 0) * mult
    except Exception:
        return 0.0


def _cell_num(s: Any) -> Optional[float]:
    """表格单元格取数：空/占位符返回 None，不返回 0（0 只代表平台真给了 0）。"""
    t = str(s if s is not None else "").replace(",", "").strip()
    if not t or t in ("--", "-", "—", "暂无", "无"):
        return None
    return _num(t)


def _parse_product_row(cells: List[str]) -> Dict[str, Any]:
    import re
    first = str(cells[0] if cells else "")
    price_lo = price_hi = None
    m = re.search(r"售价[：:]\s*RM\s*([0-9.]+)(?:\s*-\s*([0-9.]+))?", first)
    title = first
    tail = first
    if m:
        title = first[:m.start()].strip()
        tail = first[m.end():]
        price_lo = _cell_num(m.group(1))
        price_hi = _cell_num(m.group(2)) if m.group(2) else price_lo
    comm_m = re.search(r"佣金比例[：:]\s*([0-9.]+)\s*%", tail)
    commission = _cell_num(comm_m.group(1)) if comm_m else None
    before_comm = tail[:comm_m.start()] if comm_m else tail
    rating_m = re.search(r"([0-9]\.[0-9])\s*$", before_comm.strip())
    rating = _cell_num(rating_m.group(1)) if rating_m else None
    category = before_comm.strip()
    if rating_m:
        category = category[:rating_m.start()].strip()
    category = re.sub(r"\s+", " ", category)
    store = str(cells[1] if len(cells) > 1 else "")
    store_m = re.search(r"(.+?)\s*店铺销量[：:]\s*(.+)", store)
    store_name = store_m.group(1).strip() if store_m else store.strip()
    store_sales = _cell_num(store_m.group(2)) if store_m else None
    creator_rate = _cell_num(cells[2]) if len(cells) > 2 else None
    sales_7d = _cell_num(cells[3]) if len(cells) > 3 else None
    gmv_7d = _cell_num(cells[4]) if len(cells) > 4 else None
    total_sales = _cell_num(cells[5]) if len(cells) > 5 else None
    total_gmv = _cell_num(cells[6]) if len(cells) > 6 else None
    creators = _cell_num(cells[7]) if len(cells) > 7 else None
    # 派生指标：参与计算的因子缺一个就不算，宁可空着也不给假数
    unit_comm = (round(price_lo * commission / 100.0, 2)
                 if (price_lo is not None and commission is not None) else None)
    gmv_pool = (round(sales_7d * unit_comm, 2)
                if (sales_7d is not None and unit_comm is not None) else None)
    score = (round((sales_7d ** 0.5) * (commission / 100.0) * 100, 2)
             if (sales_7d is not None and commission is not None) else None)
    return {
        "标题": title, "售价下限": price_lo, "售价上限": price_hi, "类目": category,
        "评分": rating, "佣金比例": commission, "单件佣金估算": unit_comm,
        "店铺": store_name, "店铺销量": int(store_sales) if store_sales is not None else None,
        "达人出单率": creator_rate,
        "近7天销量": int(sales_7d) if sales_7d is not None else None,
        "近7天销售额": round(gmv_7d, 2) if gmv_7d is not None else None,
        "总销量": int(total_sales) if total_sales is not None else None,
        "总销售额": round(total_gmv, 2) if total_gmv is not None else None,
        "关联达人数": int(creators) if creators is not None else None,
        "近7天佣金池估算": gmv_pool,
        "选品分": score,
    }


def run_browser_products(ctx: Ctx, p: Dict[str, Any]) -> Result:
    import csv
    import re
    from urllib.parse import quote

    max_rows = int(p.get("max", 30) or 30)
    keyword = str(p.get("keyword") or "").strip()
    save_to = str(p.get("save_to") or "products")
    csv_path = str(p.get("csv") or "").strip()
    b = _browser()
    st = b.state()
    w = st.get("window") or {}
    if w.get("guest"):
        return Result(False, "FastMoss 当前未登录（游客态），请先在内置浏览器里登录一次", {"state": w})
    if keyword and "words=" not in str(w.get("url") or ""):
        return Result(False, f"关键词没有生效：页面 URL 没有 words={keyword}", {"state": w})
    r = b.rows(max_rows + 1)
    rows = r.get("rows") or []
    products = []
    for cells in rows:
        if not cells or str(cells[0]).strip() in ("商品", ""):
            continue
        item = _parse_product_row([str(x) for x in cells])
        if not item["标题"] or not item["售价下限"]:
            continue
        products.append(item)
        if len(products) >= max_rows:
            break
    if not products:
        return Result(False, "没有提取到商品，可能页面未加载完或关键词无结果", {"rows": len(rows)})
    products.sort(key=lambda x: _num(x.get("近7天佣金池估算")), reverse=True)
    ctx.vars[save_to] = products
    out_path = ""
    if csv_path:
        if not os.path.isabs(csv_path):
            csv_path = str(ROOT / "runtime" / csv_path)
        Path(csv_path).parent.mkdir(parents=True, exist_ok=True)
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(products[0].keys()))
            writer.writeheader()
            writer.writerows(products)
        out_path = csv_path
    msg = f"提取到 {len(products)} 个商品，已存入 {save_to}" + (f"，CSV：{out_path}" if out_path else "")
    ctx.log(msg, "ok")
    return Result(True, msg, {"products": products, "count": len(products),
                              "save_to": save_to, "csv": out_path})


# ------------------------------------------------------------------ 商品数据整理
def run_product_clean(ctx: Ctx, p: Dict[str, Any]) -> Result:
    from . import product_data as pd

    source = str(p.get("source") or "products")
    raw: Any = ctx.vars.get(source)
    csv_in = str(p.get("csv") or "").strip()
    if csv_in:
        path = Path(csv_in)
        if not path.is_absolute():
            path = ROOT / path
        if not path.exists():
            return Result(False, f"商品 CSV 不存在：{path}")
        with open(path, "r", newline="", encoding="utf-8-sig") as f:
            raw = list(csv.DictReader(f))
    if isinstance(raw, dict):
        raw = raw.get("products") or raw.get("rows") or raw.get("data") or []
    if not isinstance(raw, list) or not raw:
        return Result(False, f"变量 {source} 里没有商品数据；先跑平台采集或指定 csv")

    platform = str(p.get("platform") or "")
    market = str(p.get("market") or "").upper()
    rows = pd.normalize(raw, platform=platform, market=market)
    rows = pd.dedupe(rows)
    rows = pd.filter_rows(
        rows,
        keyword=str(p.get("keyword") or ""),
        commission_min=float(p.get("commission_min", 0) or 0),
        price_min=float(p.get("price_min", 0) or 0),
        price_max=float(p.get("price_max", 0) or 0),
        sales7_min=float(p.get("sales7_min", 0) or 0),
        gmv7_min=float(p.get("gmv7_min", 0) or 0),
        category=str(p.get("category") or ""),
    )
    sort_key = str(p.get("sort_by") or "近7天GMV")
    if sort_key not in ("近7天GMV", "近7天销量", "佣金估算", "售价下限", "带货达人数"):
        sort_key = "近7天GMV"
    rows.sort(key=lambda x: float(x.get(sort_key) or 0), reverse=True)
    top = int(p.get("top", 0) or 0)
    if top > 0:
        rows = rows[:top]
    s = pd.summary(rows)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = str(p.get("output") or "").strip()
    if not out:
        out = str(ROOT / "runtime" / "products" / f"第三方商品整理_{stamp}.csv")
    if not os.path.isabs(out):
        out = str(ROOT / out)
    csv_path = pd.export_csv(out, rows)
    json_path = pd.export_json(str(Path(out).with_suffix(".json")), rows,
                               {"platform": platform, "market": market,
                                "source": source, "summary": s})
    save_to = str(p.get("save_to") or "products_clean")
    ctx.vars[save_to] = rows
    ctx.vars["products_summary"] = s
    msg = (f"已整理 {s.get('数量', 0)} 个商品（去重/筛选/排序后），"
           f"CSV：{csv_path}")
    ctx.log(msg, "ok")
    return Result(True, msg, {"summary": s, "csv": csv_path, "json": json_path,
                              "save_to": save_to, "top": rows[:20]})


def run_merge_lists(ctx: Ctx, p: Dict[str, Any]) -> Result:
    """把多个变量里的商品列表拼接、按标题+链接去重后写入目标变量（多关键词轮询收尾用）。"""
    sources = [s.strip() for s in re.split(r"[,，;；\s]+", str(p.get("sources") or "")) if s.strip()]
    save_to = str(p.get("save_to") or "products")
    dedupe = str(p.get("dedupe", "true")).lower() not in ("0", "false", "否", "")
    merged: List[Dict[str, Any]] = []
    seen = set()
    used = 0
    for src in sources:
        raw = ctx.vars.get(src)
        if not isinstance(raw, list):
            continue
        used += 1
        for item in raw:
            if not isinstance(item, dict):
                continue
            if dedupe:
                key = (str(item.get("标题") or item.get("title") or "") + "|"
                       + str(item.get("商品链接") or item.get("链接") or ""))
                if key in seen:
                    continue
                seen.add(key)
            merged.append(item)
    ctx.vars[save_to] = merged
    return Result(True, f"合并 {used}/{len(sources)} 个来源共 {len(merged)} 个商品 → {save_to}",
                  {"count": len(merged), "save_to": save_to, "sources": sources, "used": used})


def _fastmoss():
    from . import fastmoss_api
    return fastmoss_api


def run_fastmoss_api_status(ctx: Ctx, p: Dict[str, Any]) -> Result:
    try:
        st = _fastmoss().status()
        msg = ("FastMoss API 已配置：" + str(st.get("masked") or "") if st.get("configured")
               else "FastMoss API 未配置：请在内置浏览器「FastMoss API 控制台」粘贴 client_secret")
        return Result(True, msg, st)
    except Exception as e:
        return Result(False, f"读取 FastMoss API 状态失败：{e}")


def run_fastmoss_api_test(ctx: Ctx, p: Dict[str, Any]) -> Result:
    try:
        r = _fastmoss().test_key(str(p.get("key") or ""))
        return Result(True, "FastMoss API Key 验证通过", r)
    except Exception as e:
        return Result(False, f"FastMoss API Key 验证失败：{e}")


def run_fastmoss_api_search(ctx: Ctx, p: Dict[str, Any]) -> Result:
    keywords = str(p.get("keywords") or "").strip()
    region = str(p.get("region") or "MY").strip().upper()
    pagesize = int(p.get("pagesize", 10) or 10)
    orderby = str(p.get("orderby") or "day7_units_sold").strip()
    page = int(p.get("page", 1) or 1)
    save_to = str(p.get("save_to") or "products")
    csv_path = str(p.get("csv") or "").strip()
    try:
        res = _fastmoss().search_products(keywords, region=region, pagesize=pagesize,
                                         orderby=orderby, page=page)
    except Exception as e:
        return Result(False, f"FastMoss API 搜索失败：{e}")
    products = res.get("products") or []
    ctx.vars[save_to] = products
    out_path = ""
    if csv_path and products:
        if not os.path.isabs(csv_path):
            csv_path = str(ROOT / "runtime" / csv_path)
        out_path = _fastmoss().export_csv(products, csv_path)
    msg = (f"FastMoss API 返回 {len(products)} 个商品（命中 {res.get('total', 0)} 个），"
           f"已存入 {save_to}" + (f"，CSV：{out_path}" if out_path else ""))
    ctx.log(msg, "ok")
    return Result(True, msg, {**res, "save_to": save_to, "csv": out_path})


def run_browser_fastmoss_panel(ctx: Ctx, p: Dict[str, Any]) -> Result:
    r = _browser().panel()
    ok = bool(r.get("ok"))
    msg = "FastMoss API 控制台已打开" if ok else f"打开失败：{r.get('error')}"
    ctx.log(msg, "ok" if ok else "warn")
    return Result(ok, msg, r)


def run_table_from_json(ctx: Ctx, p: Dict[str, Any]) -> Result:
    """读取 JSON 数据文件，把 rows 推到主界面「数据表格」页。"""
    raw = str(p.get("path") or "").strip()
    if not raw:
        return Result(False, "没有指定 JSON 文件路径")
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / raw
    if not path.exists():
        return Result(False, f"文件不存在：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return Result(False, f"JSON 解析失败：{e}")
    rows = data.get("rows") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows:
        return Result(False, "JSON 里没有非空 rows 数组")
    title = str(data.get("title") or "") if isinstance(data, dict) else ""
    ctx.log(f"已载入数据表格：{len(rows)} 行" + (f"（{title}）" if title else ""), "ok")
    return Result(True, f"数据表格已载入 {len(rows)} 行", {"rows": rows, "title": title})


# ------------------------------------------------------------------ 注册表
STD_OPS: List[Dict[str, Any]] = [
    # 流程控制
    {"type": "loop_start", "category": "流程控制", "name": "循环开始", "icon": "⟳",
     "desc": "重复执行区间内的指令，直到循环结束",
     "fields": [{"key": "times", "label": "循环次数", "type": "text", "default": "3"}]},
    {"type": "loop_end", "category": "流程控制", "name": "循环结束", "icon": "⟲",
     "desc": "标记循环区间结尾", "fields": []},
    {"type": "wait", "category": "流程控制", "name": "等待", "icon": "◷",
     "desc": "暂停指定秒数", "fields": [{"key": "seconds", "label": "秒数", "type": "text", "default": "2"}]},
    {"type": "if_text", "category": "流程控制", "name": "IF 文字条件", "icon": "⑂",
     "desc": "按屏幕文字判断，不走大模型",
     "fields": [
         {"key": "expression", "label": "条件", "type": "text", "default": "包含:成功"},
         {"key": "on_false", "label": "不满足时", "type": "select", "default": "continue",
          "options": ["continue", "skip_next", "stop"]}]},
    {"type": "log", "category": "流程控制", "name": "打印日志", "icon": "≡",
     "desc": "向运行日志写一条消息", "fields": [{"key": "message", "label": "内容", "type": "text", "default": "检查点"}]},
    {"type": "stop", "category": "流程控制", "name": "终止流程", "icon": "■",
     "desc": "立即结束当前流程", "fields": [{"key": "message", "label": "原因", "type": "text", "default": "手动终止"}]},
    {"type": "merge_lists", "category": "流程控制", "name": "合并商品列表", "icon": "⧉",
     "desc": "把多个变量里的商品列表拼接、按标题+链接去重后写入目标变量（多关键词轮询收尾用）",
     "fields": [
         {"key": "sources", "label": "来源变量(逗号分隔)", "type": "text", "default": "products_1,products_2"},
         {"key": "save_to", "label": "写入变量", "type": "text", "default": "products"},
         {"key": "dedupe", "label": "按标题+链接去重", "type": "bool", "default": True}]},

    # 浏览器
    {"type": "open_url", "category": "网页自动化", "name": "打开网页", "icon": "🌐",
     "desc": "用默认或指定浏览器打开链接",
     "fields": [
         {"key": "url", "label": "网址", "type": "text", "default": "https://www.fastmoss.com/zh/dashboard"},
         {"key": "browser", "label": "浏览器", "type": "select", "default": "default", "options": ["default", "edge", "chrome"]},
         {"key": "wait", "label": "打开后等待", "type": "text", "default": "2"}]},
    {"type": "click_text", "category": "网页自动化", "name": "点击文字/按钮", "icon": "▣",
     "desc": "OCR/视觉定位屏幕上的文字并单击",
     "fields": [{"key": "text", "label": "目标文字", "type": "text", "default": "工作台"}]},
    {"type": "input_text", "category": "网页自动化", "name": "填写输入框", "icon": "✎",
     "desc": "按字段名找输入框并填入内容",
     "fields": [
         {"key": "label", "label": "字段名", "type": "text", "default": "搜索"},
         {"key": "value", "label": "内容", "type": "text", "default": ""},
         {"key": "clear", "label": "先清空", "type": "bool", "default": True}]},
    {"type": "read_screen_text", "category": "网页自动化", "name": "读取屏幕文字", "icon": "▤",
     "desc": "整屏或指定区域 OCR",
     "fields": [{"key": "region", "label": "区域", "type": "text", "default": "full", "hint": "full 或 l,t,w,h"}]},

    # 内置浏览器（WebView2，不依赖外部 Chrome）
    {"type": "browser_open", "category": "内置浏览器", "name": "打开内置浏览器", "icon": "◍",
     "desc": "打开小莹自带浏览器并加载网址，登录态会保存",
     "fields": [
         {"key": "url", "label": "网址", "type": "text", "default": "https://www.fastmoss.com/zh/e-commerce/search?region=MY"},
         {"key": "wait", "label": "等待加载(秒)", "type": "text", "default": "25"}]},
    {"type": "browser_click", "category": "内置浏览器", "name": "浏览器内点击", "icon": "▣",
     "desc": "按按钮文字或 CSS 选择器点击；网页拾取后自动走多候选自愈",
     "fields": [
         {"key": "selector_ref", "label": "选择器引用", "type": "text", "default": "", "hint": "网页拾取自动填；留空按文字/选择器"},
         {"key": "text", "label": "文字", "type": "text", "default": "登录/注册"},
         {"key": "selector", "label": "CSS选择器", "type": "text", "default": "", "hint": "二选一，选择器优先"},
         {"key": "index", "label": "第几个", "type": "text", "default": "0"}]},
    {"type": "browser_input", "category": "内置浏览器", "name": "浏览器内输入", "icon": "✎",
     "desc": "按输入框占位符/标签填入文字，可直接回车或点搜索",
     "fields": [
         {"key": "selector_ref", "label": "选择器引用", "type": "text", "default": "", "hint": "网页拾取自动填"},
         {"key": "label", "label": "输入框名", "type": "text", "default": "商品搜索"},
         {"key": "value", "label": "内容", "type": "text", "default": "car phone holder"},
         {"key": "selector", "label": "CSS选择器", "type": "text", "default": ""},
         {"key": "clear", "label": "先清空", "type": "bool", "default": True},
         {"key": "submit", "label": "输入后搜索", "type": "bool", "default": True}]},
    {"type": "browser_text", "category": "内置浏览器", "name": "读取页面文字", "icon": "▤",
     "desc": "直接读取网页 DOM 文字，不走 OCR，速度快",
     "fields": [
         {"key": "selector", "label": "区域选择器", "type": "text", "default": "body"},
         {"key": "limit", "label": "最多字符", "type": "text", "default": "20000"},
         {"key": "save_to", "label": "存入变量", "type": "text", "default": "browser_text"}]},
    {"type": "browser_rows", "category": "内置浏览器", "name": "提取网页表格", "icon": "▦",
     "desc": "把网页表格/商品卡提取成二维数据，存入变量",
     "fields": [
         {"key": "max", "label": "最多行", "type": "text", "default": "50"},
         {"key": "save_to", "label": "存入变量", "type": "text", "default": "browser_rows"}]},
    {"type": "browser_eval", "category": "内置浏览器", "name": "执行页面 JS", "icon": "⌘",
     "desc": "高级：直接执行 JavaScript 并取回结果",
     "fields": [
         {"key": "js", "label": "JS 代码", "type": "textarea", "default": "document.title"},
         {"key": "save_to", "label": "存入变量", "type": "text", "default": ""}]},
    {"type": "browser_wait", "category": "内置浏览器", "name": "等待页面文字", "icon": "◷",
     "desc": "等到指定文字或元素出现再继续",
     "fields": [
         {"key": "text", "label": "等待文字", "type": "text", "default": "商品"},
         {"key": "selector", "label": "CSS选择器", "type": "text", "default": ""},
         {"key": "timeout", "label": "超时(秒)", "type": "text", "default": "20"}]},
    {"type": "browser_press", "category": "内置浏览器", "name": "浏览器内按键", "icon": "⏎",
     "desc": "向网页发送 Enter / Esc / Tab 等按键",
     "fields": [{"key": "key", "label": "按键", "type": "select", "default": "esc",
                 "options": ["enter", "esc", "tab", "backspace", "down", "up"]}]},
    {"type": "browser_screenshot", "category": "内置浏览器", "name": "内置浏览器截图", "icon": "🗎",
     "desc": "截取浏览器页面，保存到 runtime",
     "fields": [{"key": "filename", "label": "文件名", "type": "text", "default": "browser_shot.png"}]},
    {"type": "browser_products", "category": "内置浏览器", "name": "选品：提取商品数据", "icon": "▦",
     "desc": "从当前搜索结果整理标题/价格/佣金/销量/GMV，自动算佣金池与选品分，可存 CSV",
     "fields": [
         {"key": "max", "label": "最多商品", "type": "text", "default": "30"},
         {"key": "keyword", "label": "当前关键词", "type": "text", "default": "car phone holder"},
         {"key": "save_to", "label": "存入变量", "type": "text", "default": "products"},
         {"key": "csv", "label": "CSV 输出", "type": "text", "default": "", "hint": "留空不写文件；如 fastmoss_products.csv"}]},
    {"type": "product_clean", "category": "数据处理", "name": "整理第三方商品数据", "icon": "▤",
     "desc": "把 FastMoss/TikTok Shop/平台 CSV 的商品标准化、去重、筛选、排序并导出；不接 1688 搜品",
     "fields": [
         {"key": "source", "label": "商品变量", "type": "text", "default": "products", "hint": "如 products；也可填 csv"},
         {"key": "csv", "label": "输入 CSV", "type": "text", "default": "", "hint": "可选，留空用变量"},
         {"key": "platform", "label": "平台", "type": "text", "default": "FastMoss"},
         {"key": "market", "label": "市场", "type": "text", "default": "MY"},
         {"key": "keyword", "label": "标题关键词", "type": "text", "default": "", "hint": "留空不筛"},
         {"key": "commission_min", "label": "佣金≥(%)", "type": "text", "default": "0"},
         {"key": "price_min", "label": "价格≥", "type": "text", "default": "0"},
         {"key": "price_max", "label": "价格≤", "type": "text", "default": "0"},
         {"key": "sales7_min", "label": "近7天销量≥", "type": "text", "default": "0"},
         {"key": "gmv7_min", "label": "近7天GMV≥", "type": "text", "default": "0"},
         {"key": "sort_by", "label": "排序", "type": "select", "default": "近7天GMV",
          "options": ["近7天GMV", "近7天销量", "佣金估算", "售价下限", "带货达人数"]},
         {"key": "top", "label": "只留前 N 条", "type": "text", "default": "0", "hint": "0=全部"},
         {"key": "output", "label": "输出 CSV", "type": "text", "default": "", "hint": "留空自动写到 runtime/products"},
         {"key": "save_to", "label": "存入变量", "type": "text", "default": "products_clean"}]},
    {"type": "browser_show", "category": "内置浏览器", "name": "显示浏览器窗口", "icon": "▢",
     "desc": "把内置浏览器切到前台", "fields": []},
    {"type": "browser_fastmoss_panel", "category": "FastMoss API", "name": "打开 API 控制台", "icon": "◈",
     "desc": "在内置浏览器打开 FastMoss API 控制台，可在里面保存 Key、搜索、导出 CSV",
     "fields": []},
    {"type": "fastmoss_api_status", "category": "FastMoss API", "name": "检查 API Key", "icon": "◎",
     "desc": "查看本机是否已配置 FastMoss client_secret",
     "fields": []},
    {"type": "fastmoss_api_test", "category": "FastMoss API", "name": "验证 API Key", "icon": "✓",
     "desc": "调用官方最小接口验证 Key 是否有效",
     "fields": [{"key": "key", "label": "临时Key", "type": "text", "default": "", "hint": "留空用本机已保存的"}]},
    {"type": "fastmoss_api_search", "category": "FastMoss API", "name": "API 搜索商品", "icon": "⌕",
     "desc": "直接调用 FastMoss 官方 /product/v1/search，返回结构化商品并自动算佣金池/选品分",
     "fields": [
         {"key": "keywords", "label": "关键词", "type": "text", "default": "car phone holder"},
         {"key": "region", "label": "地区", "type": "select", "default": "MY",
          "options": ["MY", "US", "GB", "ID", "VN", "TH", "PH", "SG", "ES", "MX", "DE", "FR", "IT", "BR", "JP"]},
         {"key": "pagesize", "label": "每页数量", "type": "text", "default": "10"},
         {"key": "page", "label": "页码", "type": "text", "default": "1"},
         {"key": "orderby", "label": "排序", "type": "select", "default": "day7_units_sold",
          "options": ["day7_units_sold", "day7_gmv", "commission_rate", "total_units_sold", "total_gmv", "creator_count"]},
         {"key": "save_to", "label": "存入变量", "type": "text", "default": "products"},
         {"key": "csv", "label": "CSV 输出", "type": "text", "default": "", "hint": "留空不写文件；如 fastmoss_api_products.csv"}]},
    {"type": "browser_close", "category": "内置浏览器", "name": "关闭内置浏览器", "icon": "✕",
     "desc": "关闭浏览器进程，登录态仍保留", "fields": []},

    # 桌面
    {"type": "activate_window", "category": "桌面软件自动化", "name": "激活窗口", "icon": "🪟",
     "desc": "按标题把窗口切到前台", "fields": [{"key": "title", "label": "窗口标题", "type": "text", "default": "记事本"}]},
    {"type": "run_program", "category": "桌面软件自动化", "name": "运行或打开程序", "icon": "▶",
     "desc": "启动本机程序、文件或命令",
     "fields": [
         {"key": "command", "label": "命令/路径", "type": "text", "default": "notepad.exe"},
         {"key": "wait", "label": "等待秒数", "type": "text", "default": "1"}]},
    {"type": "close_window", "category": "桌面软件自动化", "name": "关闭窗口", "icon": "✕",
     "desc": "发送 Alt+F4 关闭当前窗口", "fields": []},
    {"type": "image_click", "category": "桌面软件自动化", "name": "点击图像", "icon": "▩",
     "desc": "按模板图片找位置并点击（需 opencv）",
     "fields": [
         {"key": "image", "label": "模板图路径", "type": "text", "default": "assets/icon.png"},
         {"key": "confidence", "label": "相似度", "type": "text", "default": "0.85"}]},

    # 鼠标键盘
    {"type": "click_at", "category": "鼠标键盘", "name": "鼠标点击", "icon": "🖱",
     "desc": "在指定坐标单击/双击/右键",
     "fields": [
         {"key": "x", "label": "X", "type": "text", "default": "500"},
         {"key": "y", "label": "Y", "type": "text", "default": "300"},
         {"key": "button", "label": "按键", "type": "select", "default": "left", "options": ["left", "right"]},
         {"key": "double", "label": "双击", "type": "bool", "default": False}]},
    {"type": "move_mouse", "category": "鼠标键盘", "name": "移动鼠标", "icon": "➤",
     "desc": "把鼠标移到坐标处", "fields": [
         {"key": "x", "label": "X", "type": "text", "default": "500"},
         {"key": "y", "label": "Y", "type": "text", "default": "300"}]},
    {"type": "mouse_pos", "category": "鼠标键盘", "name": "获取鼠标位置", "icon": "⌖",
     "desc": "读取当前光标坐标", "fields": []},
    {"type": "scroll", "category": "鼠标键盘", "name": "滚动鼠标滚轮", "icon": "↕",
     "desc": "负数向下、正数向上", "fields": [{"key": "amount", "label": "幅度", "type": "text", "default": "-600"}]},
    {"type": "type_text", "category": "鼠标键盘", "name": "键盘输入", "icon": "⌨",
     "desc": "向当前焦点输入文本（支持中文）", "fields": [{"key": "text", "label": "内容", "type": "text", "default": ""}]},
    {"type": "press_key", "category": "鼠标键盘", "name": "按键", "icon": "⏎",
     "desc": "按下单个按键", "fields": [
         {"key": "key", "label": "按键", "type": "select", "default": "enter",
          "options": ["enter", "tab", "esc", "backspace", "down", "up", "f5"]},
         {"key": "times", "label": "次数", "type": "text", "default": "1"}]},
    {"type": "hotkey", "category": "鼠标键盘", "name": "组合键", "icon": "⌘",
     "desc": "例如 ctrl+shift+p", "fields": [{"key": "keys", "label": "组合键", "type": "text", "default": "ctrl+s"}]},
    {"type": "drag", "category": "鼠标键盘", "name": "拖拽", "icon": "⇲",
     "desc": "从起点拖到终点", "fields": [
         {"key": "x1", "label": "起点X", "type": "text", "default": "400"},
         {"key": "y1", "label": "起点Y", "type": "text", "default": "300"},
         {"key": "x2", "label": "终点X", "type": "text", "default": "800"},
         {"key": "y2", "label": "终点Y", "type": "text", "default": "300"}]},

    # 数据
    {"type": "screenshot", "category": "数据提取", "name": "截屏保存", "icon": "🗎",
     "desc": "保存当前屏幕为 PNG", "fields": [{"key": "filename", "label": "文件名", "type": "text", "default": ""}]},
    {"type": "ocr_region", "category": "数据提取", "name": "OCR 识别区域", "icon": "ᴬ",
     "desc": "只识别指定区域文字", "fields": [
         {"key": "region", "label": "区域", "type": "text", "default": "full"},
         {"key": "save", "label": "存为TXT", "type": "bool", "default": False}]},
    {"type": "read_clipboard", "category": "数据提取", "name": "读取剪贴板", "icon": "⎘",
     "desc": "拿到剪贴板文本", "fields": []},
    {"type": "write_clipboard", "category": "数据提取", "name": "写入剪贴板", "icon": "⎗",
     "desc": "复制文本到剪贴板", "fields": [{"key": "text", "label": "内容", "type": "text", "default": ""}]},
    {"type": "read_excel", "category": "数据提取", "name": "读取 Excel", "icon": "▦",
     "desc": "读取工作表为二维表", "fields": [
         {"key": "path", "label": "文件", "type": "text", "default": "runtime/示例数据.xlsx"},
         {"key": "sheet", "label": "工作表", "type": "text", "default": ""},
         {"key": "max_rows", "label": "最多行", "type": "text", "default": "200"}]},
    {"type": "write_excel", "category": "数据提取", "name": "写入 Excel", "icon": "▧",
     "desc": "把二维数据写成 xlsx", "fields": [
         {"key": "path", "label": "输出文件", "type": "text", "default": "runtime/输出.xlsx"},
         {"key": "data", "label": "数据(JSON)", "type": "text", "default": "[['列1','列2']]"}]},
    {"type": "table_from_json", "category": "数据提取", "name": "载入数据表格(JSON)", "icon": "▤",
     "desc": "读取 JSON 的 rows 并显示到底部数据表格页", "fields": [
         {"key": "path", "label": "JSON 文件", "type": "text", "default": "runtime/fastmoss_top1.json"}]},
    {"type": "yingdao_run", "category": "影刀指令", "name": "影刀标准指令", "icon": "影",
     "desc": "执行影刀标准指令库中的任意一条（346 条全接入）", "fields": [
         {"key": "block", "label": "指令ID", "type": "text", "default": ""}]},

    # Excel 图表 / 切片器 / WPS
    {"type": "excel_chart", "category": "Excel / WPS 表格", "name": "创建 Excel 图表", "icon": "📊",
     "desc": "在 xlsx 中插入柱状/折线/饼图等，标准 OOXML，Excel 与 WPS 均可打开",
     "fields": [
         {"key": "file", "label": "工作簿", "type": "text", "default": "runtime/工作簿.xlsx"},
         {"key": "sheet", "label": "工作表(空=当前)", "type": "text", "default": ""},
         {"key": "data_range", "label": "数据区域", "type": "text", "default": "A1:B10", "hint": "含表头，如 A1:B10"},
         {"key": "chart_type", "label": "图表类型", "type": "select", "default": "column",
          "options": ["column", "bar", "line", "pie", "doughnut", "area", "scatter", "radar"]},
         {"key": "title", "label": "标题", "type": "text", "default": ""},
         {"key": "x_title", "label": "X 轴标题", "type": "text", "default": ""},
         {"key": "y_title", "label": "Y 轴标题", "type": "text", "default": ""},
         {"key": "position", "label": "放置单元格", "type": "text", "default": "H2"},
         {"key": "style", "label": "样式 1-48", "type": "text", "default": "10"},
         {"key": "width", "label": "宽(cm)", "type": "text", "default": "16"},
         {"key": "height", "label": "高(cm)", "type": "text", "default": "8"},
         {"key": "save_as", "label": "另存为(空=原文件)", "type": "text", "default": ""}]},
    {"type": "excel_slicer", "category": "Excel / WPS 表格", "name": "创建切片器", "icon": "▦",
     "desc": "在透视表上建切片器；优先 Excel，再试 WPS KET；不支持时明确降级自动筛选",
     "fields": [
         {"key": "file", "label": "工作簿", "type": "text", "default": "runtime/工作簿.xlsx"},
         {"key": "sheet", "label": "工作表", "type": "text", "default": ""},
         {"key": "pivot_name", "label": "透视表名(空=第一个)", "type": "text", "default": ""},
         {"key": "source_range", "label": "源数据区域(无透视表时)", "type": "text", "default": "",
          "hint": "如 A1:C20，程序会现场建透视表"},
         {"key": "pivot_destination", "label": "透视表放置", "type": "text", "default": "I5"},
         {"key": "field", "label": "切片字段", "type": "text", "default": "品类"},
         {"key": "value_field", "label": "值字段", "type": "text", "default": "金额"},
         {"key": "slicer_name", "label": "切片器名", "type": "text", "default": "切片_品类"},
         {"key": "caption", "label": "显示标题", "type": "text", "default": "品类"},
         {"key": "top", "label": "上边距", "type": "text", "default": "40"},
         {"key": "left", "label": "左边距", "type": "text", "default": "40"},
         {"key": "width", "label": "宽", "type": "text", "default": "180"},
         {"key": "height", "label": "高", "type": "text", "default": "120"},
         {"key": "select_values", "label": "默认选中(逗号分隔)", "type": "text", "default": ""},
         {"key": "engine", "label": "引擎", "type": "select", "default": "auto",
          "options": ["auto", "excel", "wps"]},
         {"key": "save_as", "label": "另存为(空=原文件)", "type": "text", "default": ""}]},
    {"type": "office_status", "category": "Excel / WPS 表格", "name": "检测 Excel / WPS 环境", "icon": "🔎",
     "desc": "检查本机 Excel 与 WPS 的 COM 注册，不启动 Office",
     "fields": []},
]

def run_yingdao(ctx: Ctx, p: Dict[str, Any]) -> Result:
    """执行影刀标准指令库中的任意一条（346 条统一入口）。"""
    from .yingdao_exec import execute
    block = str(p.get("block") or "").strip()
    if not block:
        return Result(False, "未选择影刀指令（block 为空）")
    args = {k: v for k, v in p.items() if k not in ("block", "stop_on_fail")}
    return execute(block, args, ctx)


def run_excel_chart(ctx: Ctx, p: Dict[str, Any]) -> Result:
    r = xlv.create_chart(p)
    if not r.get("ok"):
        return Result(False, r.get("error") or "创建图表失败", r)
    return Result(True, f"已插入 {r.get('chart')} 图表 → {r.get('file')}", r)


def run_excel_slicer(ctx: Ctx, p: Dict[str, Any]) -> Result:
    r = xlv.create_slicer(p)
    if not r.get("ok"):
        return Result(False, r.get("error") or "创建切片器失败", r)
    msg = f"已创建切片器：{r.get('name')}（{r.get('engine')}）" if r.get("slicer") \
        else f"切片器不可用，已降级：{r.get('warning')}"
    return Result(True, msg, r)


def run_office_status(ctx: Ctx, p: Dict[str, Any]) -> Result:
    st = xlv.engines_status()
    return Result(True, f"Excel={'是' if st.get('excel') else '否'} · WPS={'是' if st.get('wps') else '否'}", st)


STD_RUNNERS = {
    "loop_start": run_loop_start,
    "loop_end": run_loop_end,
    "wait": run_wait,
    "stop": run_stop,
    "log": run_log,
    "open_url": run_open_url,
    "browser_open": run_browser_open,
    "browser_click": run_browser_click,
    "browser_input": run_browser_input,
    "browser_text": run_browser_text,
    "browser_rows": run_browser_rows,
    "browser_products": run_browser_products,
    "product_clean": run_product_clean,
    "merge_lists": run_merge_lists,
    "browser_eval": run_browser_eval,
    "browser_wait": run_browser_wait,
    "browser_press": run_browser_press,
    "browser_screenshot": run_browser_screenshot,
    "browser_show": run_browser_show,
    "browser_fastmoss_panel": run_browser_fastmoss_panel,
    "fastmoss_api_status": run_fastmoss_api_status,
    "fastmoss_api_test": run_fastmoss_api_test,
    "fastmoss_api_search": run_fastmoss_api_search,
    "browser_close": run_browser_close,
    "click_text": run_click_text,
    "input_text": run_input_text,
    "read_screen_text": run_read_screen_text,
    "activate_window": run_activate_window,
    "run_program": run_run_program,
    "close_window": run_close_window,
    "image_click": run_image_click,
    "click_at": run_click_at,
    "excel_chart": run_excel_chart,
    "excel_slicer": run_excel_slicer,
    "office_status": run_office_status,
    "move_mouse": run_move_mouse,
    "mouse_pos": run_mouse_pos,
    "scroll": run_scroll,
    "type_text": run_type_text,
    "press_key": run_press_key,
    "hotkey": run_hotkey,
    "drag": run_drag,
    "screenshot": run_screenshot,
    "ocr_region": run_ocr_region,
    "read_clipboard": run_read_clipboard,
    "write_clipboard": run_write_clipboard,
    "read_excel": run_read_excel,
    "write_excel": run_write_excel,
    "table_from_json": run_table_from_json,
    "yingdao_run": run_yingdao,
    "if_text": None,  # 走 condition 的分支逻辑，执行器里单独处理
}
