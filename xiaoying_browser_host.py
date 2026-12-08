# -*- coding: utf-8 -*-
"""小莹内置浏览器宿主 v3.19.0（Windows WebView2 + 原生多标签）。

独立进程运行，避免 WebView2 / WinForms 与主程序 Tkinter 抢线程。
通信方式：runtime/browser_cmd.json -> runtime/browser_resp.json
Cookie 与登录态持久化在 runtime/browser_data，多标签共享同一 WebView2 环境。

新特性：
- 顶部原生标签页：新建 / 关闭 / 切换 / 标题跟随；
- 小莹主页：搜索、搜索引擎切换、快捷网站增删；
- 多标签共用登录态；最多 8 个标签，关闭非活动标签释放内存；
- GPU 光栅化参数 + 隐藏后台标签，优先保证前台滚动/动画流畅。
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import hmac
import json
import os
import random
import re
import sys
import threading
import time
import traceback
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

APP_DIR = Path(__file__).resolve().parent
RUNTIME = APP_DIR / "runtime"
DOCS_DIR = APP_DIR / "docs"
CMD_PATH = RUNTIME / "browser_cmd.json"
RESP_PATH = RUNTIME / "browser_resp.json"
CANCEL_PATH = RUNTIME / "browser_cancel.json"
INFO_PATH = RUNTIME / "browser_host.json"
SITES_PATH = RUNTIME / "browser_home_sites.json"
CMD_TOKEN = ""
WEBVIEW2_RUNTIME = ""
EXTERNAL_ALLOWED = {
    "fastmoss_status", "fastmoss_test", "fastmoss_search",
    "open_panel", "browser_tabs", "browser_switch_tab",
}
HOME_FILE = DOCS_DIR / "browser_home.html"
PANEL_FILE = DOCS_DIR / "fastmoss_api_panel.html"
CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)
MAX_TABS = 8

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
from System.Drawing import Color, Font, FontStyle, Icon, Point, Size  # noqa: E402
from System.Windows.Forms import (  # noqa: E402
    Application, BorderStyle, Button, ContextMenuStrip, Cursors, DialogResult,
    DockStyle, FlatStyle, FlowLayoutPanel, Form, FormBorderStyle, FormStartPosition,
    Label, MessageBox, MessageBoxButtons, MessageBoxIcon, Padding, Panel,
    TableLayoutPanel, TextBox, Timer, ToolStripMenuItem,
)
from Microsoft.Web.WebView2.Core import (  # noqa: E402
    CoreWebView2BrowsingDataKinds, CoreWebView2CapturePreviewImageFormat,
    CoreWebView2Environment, CoreWebView2EnvironmentOptions,
)
from Microsoft.Web.WebView2.WinForms import WebView2  # noqa: E402

# ---------------------------------------------------------------- 全局
STATE = {
    "ready": False, "closing": False, "url": "", "title": "",
    "error": "", "pid": os.getpid(), "http_port": 0,
    "storage": "",
}
FORM = None
ENV = None
CONTENT = None
TABFLOW = None
TAB_STRIP = None
TAB_PLUS = None
ADDRESS = None
RELOAD_BTN = None
TIMER = None
UI_TID = 0
LAST_ID = -1
TABS = []
ACTIVE_ID = None
TAB_SEQ = 0
HOME_URL = ""
PANEL_URL = ""
CUSTOM_UA = ""
PENDING_UPLOADS = []   # 待 FileChooserOpened 注入的本地文件路径
DOWNLOAD_LOG = []      # 最近下载记录：{path, url, name, time}


def _ver_query() -> str:
    """页面版本号由宿主拼进查询串：页面不写死版本，升级后不会再残留旧号。"""
    try:
        from xiaoying import __version__ as ver
    except Exception:
        return ""
    return f"?v={ver}" if ver else ""


def _layout_tabs(*_args):
    """把“+”放在最后一个标签的右边，而不是永远贴在窗口最右侧。"""
    global TAB_STRIP, TAB_PLUS, TABFLOW
    if not TAB_STRIP or not TAB_PLUS:
        return
    try:
        w = TAB_STRIP.ClientSize.Width
        right = 44
        for t in TABS:
            item = t.get("item")
            if item:
                right += max(int(item.Width), _tab_width(t)) + 3
        left = min(max(44, right + 2), max(44, w - 40))
        TAB_PLUS.Left = left
        if TABFLOW:
            TABFLOW.Width = max(80, left - 46)
    except Exception:
        pass

DEFAULT_SITES = [
    {"id": "fastmoss", "name": "FastMoss", "url": "https://www.fastmoss.com/zh/e-commerce/search?region=MY", "color": "#17b87a", "icon": "F"},
    {"id": "tiktokshop", "name": "TikTok Shop", "url": "https://seller.tiktokshop.com/", "color": "#161823", "icon": "T"},
    {"id": "shopee", "name": "Shopee 马来西亚", "url": "https://shopee.com.my/", "color": "#ee4d2d", "icon": "S"},
    {"id": "shopeeseller", "name": "Shopee 卖家", "url": "https://seller.shopee.com.my/", "color": "#f53d2d", "icon": "卖"},
    {"id": "temu", "name": "Temu 马来西亚", "url": "https://www.temu.com/my", "color": "#fb7701", "icon": "T"},
    {"id": "1688", "name": "1688 货源", "url": "https://www.1688.com/", "color": "#ff6a00", "icon": "16"},
    {"id": "creative", "name": "TikTok 创意中心", "url": "https://ads.tiktok.com/business/creativecenter/inspiration/popular/hashtag/pc/en", "color": "#00c3b3", "icon": "C"},
    {"id": "panel", "name": "API 控制台", "url": "xy://panel", "color": "#2ee59d", "icon": "萤"},
]


def _log(msg: str) -> None:
    try:
        RUNTIME.mkdir(parents=True, exist_ok=True)
        with (RUNTIME / "browser_host.log").open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except Exception:
        pass


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------- HTTP 本地页面
class _DocsHandler(BaseHTTPRequestHandler):
    server_version = "XiaoyingLocal/3.6"

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/browser_home.html", "/home"):
            file = HOME_FILE
        elif path in ("/fastmoss_api_panel.html", "/panel"):
            file = PANEL_FILE
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        else:
            self.send_error(404)
            return
        try:
            data = file.read_bytes()
        except Exception:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def log_message(self, *_args):
        return


def _start_http() -> int:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _DocsHandler)
    port = int(httpd.server_address[1])
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _log(f"本地页面服务 http://127.0.0.1:{port}")
    return port


# ---------------------------------------------------------------- UI 线程工具
def _ui(fn, timeout: float = 30.0):
    if FORM is None:
        raise RuntimeError("浏览器窗口未就绪")
    if threading.get_ident() == UI_TID:
        return fn()
    box = {}
    done = threading.Event()

    def wrapped():
        try:
            box["value"] = fn()
        except Exception as e:
            box["error"] = repr(e)
        finally:
            done.set()

    FORM.Invoke(Action(wrapped))
    if not done.wait(timeout):
        raise RuntimeError("UI 执行超时")
    if "error" in box:
        raise RuntimeError(box["error"])
    return box.get("value")


def _await_task(task, timeout: float = 30.0):
    """只能在 UI 线程调用；期间泵消息，避免 EnsureCoreWebView2Async 饿死界面。"""
    deadline = time.time() + timeout
    while not task.IsCompleted and time.time() < deadline:
        Application.DoEvents()
        time.sleep(0.004)
    if not task.IsCompleted:
        raise RuntimeError("WebView2 异步任务超时")
    if task.IsFaulted:
        raise RuntimeError(str(task.Exception))
    return task.Result


# ---------------------------------------------------------------- JS 工具
def _active_tab():
    for t in TABS:
        if t["id"] == ACTIVE_ID:
            return t
    return TABS[0] if TABS else None


def _core_of(tab):
    if not tab or not tab.get("wv"):
        return None
    try:
        return tab["wv"].CoreWebView2
    except Exception as e:
        _log(f"取 CoreWebView2 失败 {e!r}")
        return None


def _js_eval(script: str):
    def run():
        tab = _active_tab()
        core = _core_of(tab)
        if core is None:
            raise RuntimeError("浏览器页面未就绪")
        task = core.ExecuteScriptAsync(script)
        _await_task(task, 40.0)
        raw = task.Result
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return raw

    return _ui(run, 45.0)


def _run_js(body: str):
    return _js_eval("(()=>{" + body + "})()")


def _js_json(expr: str):
    expr = expr.strip()
    body = expr if expr.startswith("return") else f"return ({expr});"
    raw = _js_eval(f"JSON.stringify((()=>{{try{{{body}}}catch(e){{return {{__error:String(e)}};}}}})())")
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return raw


FIND_JS = r"""
const __xy_norm = s => String(s || '').replace(/\s+/g, ' ').trim();
const __xy_visible = e => {
  try {
    const r = e.getBoundingClientRect();
    const st = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden'
      && parseFloat(st.opacity || '1') > 0.01 && r.bottom > 0 && r.right > 0
      && r.top < Math.max(innerHeight * 3, 3000) && r.left < Math.max(innerWidth * 3, 3000);
  } catch (e) { return false; }
};
"""

PICK_JS = FIND_JS + r"""
const esc = s => (window.CSS && CSS.escape) ? CSS.escape(String(s)) : String(s).replace(/["\\]/g, '\\$&');
const xpathOf = el => {
  const seg = [];
  while (el && el.nodeType === 1 && el.tagName.toLowerCase() !== 'html') {
    let i = 1, sib = el;
    while ((sib = sib.previousElementSibling)) if (sib.tagName === el.tagName) i++;
    seg.unshift(el.tagName.toLowerCase() + '[' + i + ']');
    el = el.parentElement;
  }
  return '/' + seg.join('/');
};
const stableCss = el => {
  const tag = el.tagName.toLowerCase();
  if (el.id) return '#' + esc(el.id);
  for (const a of ['data-testid','data-test','data-qa','name','aria-label','placeholder']) {
    const v = el.getAttribute(a);
    if (v && v.length < 80) {
      const s = tag + '[' + a + '="' + esc(v) + '"]';
      try { if (document.querySelectorAll(s).length === 1) return s; } catch (e) {}
    }
  }
  const cls = Array.from(el.classList || []).filter(c => c && c.length < 40
      && !/^(css|sc|jsx|_)|[0-9a-f]{6,}/i.test(c)).slice(0, 2);
  if (cls.length) {
    const s = tag + '.' + cls.map(esc).join('.');
    try { if (document.querySelectorAll(s).length === 1) return s; } catch (e) {}
  }
  return '';
};
if (window.__xy_pick_cleanup) { try { window.__xy_pick_cleanup(); } catch (e) {} }
window.__xy_picked = null;
window.__xy_pick_error = null;
const layer = document.createElement('div');
layer.id = '__xy_pick_layer';
layer.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:rgba(0,0,0,0.06);cursor:crosshair;pointer-events:none';
const tip = document.createElement('div');
tip.textContent = '点击要拾取的元素 · Esc 取消';
tip.style.cssText = 'position:fixed;left:50%;top:16px;transform:translateX(-50%);background:#111;color:#fff;'
  + 'font:13px/1.6 Microsoft YaHei,sans-serif;padding:7px 14px;border-radius:6px;z-index:2147483647;pointer-events:none';
const box = document.createElement('div');
box.style.cssText = 'position:fixed;border:2px solid #ff4d4f;background:rgba(255,77,79,0.08);'
  + 'z-index:2147483647;pointer-events:none;display:none';
document.documentElement.appendChild(layer);
document.documentElement.appendChild(tip);
document.documentElement.appendChild(box);
const done = ok => {
  try { layer.remove(); tip.remove(); box.remove(); } catch (e) {}
  document.removeEventListener('mousemove', onMove, true);
  document.removeEventListener('click', onClick, true);
  document.removeEventListener('keydown', onKey, true);
  window.__xy_pick_cleanup = null;
  if (!ok) window.__xy_pick_error = 'cancelled';
};
const onMove = e => {
  const el = document.elementFromPoint(e.clientX, e.clientY);
  if (!el || el === document.documentElement || el === document.body) { box.style.display = 'none'; return; }
  const r = el.getBoundingClientRect();
  box.style.display = 'block';
  box.style.left = r.left + 'px'; box.style.top = r.top + 'px';
  box.style.width = r.width + 'px'; box.style.height = r.height + 'px';
};
const onClick = e => {
  e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
  const el = document.elementFromPoint(e.clientX, e.clientY);
  if (!el || el === document.documentElement || el === document.body) {
    window.__xy_pick_error = '未拾取到有效元素，请点具体按钮/输入框';
    return done(false);
  }
  const r = el.getBoundingClientRect();
  const attrs = {};
  for (const a of Array.from(el.attributes || []).slice(0, 12)) {
    if (a.value && a.value.length < 120) attrs[a.name] = a.value;
  }
  window.__xy_picked = {
    ok: true, tag: el.tagName.toLowerCase(), id: el.id || '',
    class_name: String(el.className || '').slice(0, 200),
    text: __xy_norm(el.innerText || el.value || el.getAttribute('aria-label')
                    || el.getAttribute('title') || '').slice(0, 160),
    role: el.getAttribute('role') || '', name: el.getAttribute('name') || '',
    type: el.getAttribute('type') || '', placeholder: el.getAttribute('placeholder') || '',
    aria_label: el.getAttribute('aria-label') || '', href: el.getAttribute('href') || '',
    css: stableCss(el), css_path: '', xpath: xpathOf(el),
    rect: [r.left, r.top, r.width, r.height],
    url: location.href, title: document.title, attrs
  };
  let path = '', node = el;
  while (node && node.nodeType === 1 && node.tagName.toLowerCase() !== 'html') {
    let i = 1, sib = node;
    while ((sib = sib.previousElementSibling)) if (sib.tagName === node.tagName) i++;
    path = node.tagName.toLowerCase() + ':nth-of-type(' + i + ')' + (path ? '>' + path : '');
    node = node.parentElement;
  }
  window.__xy_picked.css_path = path;
  done(true);
};
const onKey = e => {
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(false); }
};
document.addEventListener('mousemove', onMove, true);
document.addEventListener('click', onClick, true);
document.addEventListener('keydown', onKey, true);
return {ok:true};
"""

XPATH_CLICK_JS = r"""
const xpath = __xy_xpath;
const idx = __xy_index || 0;
let el = null;
try {
  const snap = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
  el = snap.snapshotItem(Math.min(idx, Math.max(0, snap.snapshotLength - 1)));
} catch (e) { return {ok:false, reason:'XPath 无效', xpath}; }
if (!el) return {ok:false, reason:'XPath 未命中', xpath};
el.scrollIntoView({block:'center', inline:'center'});
const r = el.getBoundingClientRect();
const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
for (const type of ['pointerover','pointerenter','pointerdown','mousedown','pointerup','mouseup','click']) {
  try { el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, clientX:cx, clientY:cy, button:0})); } catch (e) {}
}
try { el.click(); } catch (e) {}
return {ok:true, via:'xpath', tag:el.tagName, text:(el.innerText || el.value || '').slice(0,80)};
"""

XPATH_INPUT_JS = r"""
const xpath = __xy_xpath;
const value = __xy_value;
const clear = __xy_clear;
const submit = __xy_submit;
let el = null;
try {
  const snap = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
  el = snap.snapshotItem(0);
} catch (e) { return {ok:false, reason:'XPath 无效', xpath}; }
if (!el) return {ok:false, reason:'XPath 未命中', xpath};
el.scrollIntoView({block:'center', inline:'center'});
try { el.focus(); } catch (e) {}
try {
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
  setter.call(el, clear ? value : String(el.value || '') + value);
} catch (e) { el.value = clear ? value : String(el.value || '') + value; }
for (const type of ['input','change']) {
  try { el.dispatchEvent(new Event(type, {bubbles:true})); } catch (e) {}
}
if (submit) {
  for (const type of ['keydown','keypress','keyup']) {
    try { el.dispatchEvent(new KeyboardEvent(type, {key:'Enter', code:'Enter', keyCode:13, which:13, bubbles:true})); } catch (e) {}
  }
  const form = el.form;
  if (form && form.requestSubmit) { try { form.requestSubmit(); } catch (e) {} }
}
return {ok:true, via:'xpath', tag:el.tagName, value:String(el.value || '').slice(0,120)};
"""

CLICK_JS = FIND_JS + r"""
const target = __xy_target;
const sel = __xy_selector;
const idx = __xy_index || 0;
let pool = [];
if (sel) {
  pool = Array.from(document.querySelectorAll(sel)).filter(__xy_visible);
} else {
  const all = Array.from(document.querySelectorAll('button,a,[role=button],input[type=button],input[type=submit],span,div,li,label,td'));
  for (const e of all) {
    if (!__xy_visible(e)) continue;
    const t = __xy_norm(e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '');
    if (!t) continue;
    let sc = -1e9;
    if (t === target) sc = 100;
    else if (t.startsWith(target)) sc = 70;
    else if (t.includes(target)) sc = 45;
    else continue;
    const tag = e.tagName;
    if (tag === 'BUTTON' || tag === 'A' || e.getAttribute('role') === 'button') sc += 30;
    if (e.querySelector('button,a')) sc -= 25;
    const r = e.getBoundingClientRect();
    const area = r.width * r.height;
    if (area > 600000) sc -= 50; else if (area < 80000) sc += 10;
    if (r.top < 0 || r.top > innerHeight) sc -= 15;
    sc += Math.min(t.length, 40) / 100;
    pool.push({e, sc});
  }
  pool.sort((a, b) => b.sc - a.sc);
  pool = pool.map(x => x.e);
}
if (!pool.length) return {ok:false, reason:'未找到可点击目标', target, selector:sel};
const el = pool[Math.min(idx, pool.length - 1)];
el.scrollIntoView({block:'center', inline:'center'});
const r = el.getBoundingClientRect();
const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
for (const type of ['pointerover','pointerenter','pointerdown','mousedown','pointerup','mouseup','click']) {
  try { el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, clientX:cx, clientY:cy, button:0})); } catch (e) {}
}
try { el.click(); } catch (e) {}
return {ok:true, text:__xy_norm(el.innerText || el.value || '').slice(0,120), x:Math.round(cx), y:Math.round(cy), count:pool.length};
"""

INPUT_JS = FIND_JS + r"""
const target = __xy_target;
const sel = __xy_selector;
const val = __xy_value;
const wantClear = __xy_clear;
const wantSubmit = __xy_submit;
let el = null;
if (sel) {
  el = Array.from(document.querySelectorAll(sel)).filter(__xy_visible)[0] || null;
} else {
  const all = Array.from(document.querySelectorAll('input,textarea')).filter(__xy_visible);
  let best = -1e9;
  for (const e of all) {
    if (e.type && ['hidden','radio','checkbox','file','button','submit'].includes(e.type)) continue;
    const hay = [
      e.placeholder || '', e.getAttribute('aria-label') || '', e.name || '', e.id || '',
      e.getAttribute('title') || '', (e.labels && e.labels.length ? e.labels[0].innerText : '')
    ].join(' ');
    let sc = -1e9;
    if (target && hay.includes(target)) sc = 100;
    else if (target && String(e.value || '') === target) sc = 80;
    else if (!target) sc = 0;
    else continue;
    const r = e.getBoundingClientRect();
    sc += Math.max(0, 40 - Math.abs(r.top - innerHeight * 0.25) / 20);
    sc += Math.min(20, r.width / 30);
    if (sc > best) { best = sc; el = e; }
  }
}
if (!el) return {ok:false, reason:'未找到输入框', target, selector:sel};
el.scrollIntoView({block:'center', inline:'center'});
el.focus();
const desc = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value');
if (wantClear) {
  if (desc && desc.set) desc.set.call(el, ''); else el.value = '';
  el.dispatchEvent(new Event('input', {bubbles:true}));
}
if (desc && desc.set) desc.set.call(el, val); else el.value = val;
try {
  el.dispatchEvent(new InputEvent('input', {bubbles:true, cancelable:true, inputType:'insertText', data:val}));
} catch (e) { el.dispatchEvent(new Event('input', {bubbles:true})); }
el.dispatchEvent(new Event('change', {bubbles:true}));
if (wantSubmit) {
  let btn = Array.from(document.querySelectorAll('button.ant-input-search-button,button[class*="search-button"]')).filter(__xy_visible)[0] || null;
  if (!btn) {
    const r = el.getBoundingClientRect();
    const near = Array.from(document.querySelectorAll('button,[role=button]'))
      .filter(__xy_visible)
      .map(e => ({e, rr:e.getBoundingClientRect()}))
      .filter(x => Math.abs((x.rr.top + x.rr.height/2) - (r.top + r.height/2)) < 55
        && x.rr.left >= r.right - 5 && x.rr.left < r.right + 420)
      .sort((a,b) => a.rr.left - b.rr.left);
    for (const x of near) {
      const t = __xy_norm(x.e.innerText || x.e.getAttribute('aria-label') || '');
      if (/翻译|图搜/.test(t)) continue;
      if (x.e.querySelector && x.e.querySelector('svg')) { btn = x.e; break; }
    }
  }
  if (btn) {
    btn.click();
    return {ok:true, submitted:'button', buttonText:__xy_norm(btn.innerText||''), buttonClass:String(btn.className||'').slice(0,80), text:__xy_norm(el.value), placeholder:el.placeholder};
  }
  for (const type of ['keydown','keypress','keyup']) {
    try { el.dispatchEvent(new KeyboardEvent(type, {bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, which:13})); } catch (e) {}
  }
  if (el.form && el.form.requestSubmit) { try { el.form.requestSubmit(); } catch (e) {} }
  return {ok:true, submitted:'enter', text:__xy_norm(el.value), placeholder:el.placeholder};
}
return {ok:true, text:__xy_norm(el.value), placeholder:el.placeholder, value:el.value};
"""

PRESS_JS = FIND_JS + r"""
const key = __xy_key;
const el = document.activeElement || document.body;
const code = ({enter:'Enter', esc:'Escape', escape:'Escape', tab:'Tab', backspace:'Backspace',
  delete:'Delete', up:'ArrowUp', down:'ArrowDown', left:'ArrowLeft', right:'ArrowRight',
  space:'Space', pageup:'PageUp', pagedown:'PageDown'})[String(key).toLowerCase()] || key;
for (const type of ['keydown','keypress','keyup']) {
  try { el.dispatchEvent(new KeyboardEvent(type, {bubbles:true, cancelable:true, key:code, code:code, keyCode: 13, which: 13})); } catch (e) {}
}
if (String(code) === 'Escape') { try { document.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, key:'Escape', code:'Escape', keyCode:27})); } catch(e) {} }
return {ok:true, key:code};
"""

TEXT_JS = FIND_JS + r"""
const sel = __xy_selector || 'body';
const limit = __xy_limit || 20000;
const el = document.querySelector(sel) || document.body;
return {ok:true, text: (el.innerText || el.textContent || '').replace(/\n{3,}/g,'\n\n').slice(0, limit), length: (el.innerText||'').length};
"""

ROWS_JS = FIND_JS + r"""
const max = __xy_max || 50;
const out = [];
for (const tr of Array.from(document.querySelectorAll('table tbody tr, table tr'))) {
  if (!__xy_visible(tr)) continue;
  const cells = Array.from(tr.querySelectorAll('td,th')).map(c => __xy_norm(c.innerText)).filter(Boolean);
  if (cells.length >= 3) out.push(cells);
  if (out.length >= max) break;
}
if (!out.length) {
  const cands = Array.from(document.querySelectorAll('[class*="product"],[class*="item"],[class*="card"],[class*="row"]'));
  for (const e of cands) {
    if (!__xy_visible(e)) continue;
    const t = __xy_norm(e.innerText);
    if (t.length < 25 || t.length > 900) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 250 || r.height < 40) continue;
    if (out.filter(x => x[0] === t).length) continue;
    out.push([t]);
    if (out.length >= Math.min(max, 30)) break;
  }
}
return {ok:true, rows:out, count:out.length};
"""

STATE_JS = r"""
return {
  ok:true,
  url: location.href,
  title: document.title,
  ready: document.readyState,
  textLength: document.body ? (document.body.innerText || '').length : 0,
  guest: /游客权限不足|请登录\/注册|Sign in/i.test(document.body ? document.body.innerText : ''),
  inputs: Array.from(document.querySelectorAll('input,textarea')).filter(e=>e.offsetWidth>0).length
};
"""

# ---------------------------------------------------------------- 店铺数据旁听（内置采集）
# 内置浏览器是 WebView2，微软不支持加载 Chrome 扩展，所以把采集能力直接做进浏览器：
# 每个文档创建时注入 PROBE_JS，只旁听店铺后台自己发出的 JSON 响应，不点页面、不改返回。
# 平台由域名判定（抖店 jinritemai.com / douyinec.com，TikTok tiktokglobalshop.com / tiktok.com），
# 不看页面标题，避免两个平台的数据混到一个桶里。
SELLER_HOSTS = (
    ("jinritemai.com", "douyin"),
    ("douyinec.com", "douyin"),
    ("tiktokglobalshop.com", "tiktok"),
    ("tiktok.com", "tiktok"),
)
PROBE_STATUS = RUNTIME / "shop_probe_status.json"
PROBE_STATE = {"posted": 0, "got": 0, "skipped": 0, "last": "", "last_at": "", "error": ""}
PROBE_SEEN = set()
PROBE_LOCK = threading.Lock()

PROBE_JS = r"""
(function () {
  try {
    if (window.__xyShopProbe) return;
    var host = location.hostname || '';
    var seller = /(^|\.)(jinritemai\.com|douyinec\.com|tiktokglobalshop\.com|tiktok\.com)$/.test(host);
    if (!seller) return;
    window.__xyShopProbe = 1;
    if (!window.chrome || !window.chrome.webview) return;

    var SEEN = new Set();
    var FIELDS = [
      ['gmv', /^(gmv|gmv_amount|pay_amount|pay_amt|gmv_amt)$/i],
      ['orders', /^(order_cnt|order_count|pay_order_cnt|sub_order_cnt|pay_order_num)$/i],
      ['exposure', /^(exposure|expo|product_exposure|show_cnt|impression)$/i],
      ['visitors', /^(visitor|visitors|uv|visit_uv|visitor_cnt)$/i],
      ['units', /^(sale_cnt|unit_cnt|units|sold_cnt|sale_num)$/i],
      ['cvr', /^(cvr|pay_cvr|conversion_rate|pay_rate)$/i],
      ['aov', /^(aov|avg_price|avg_order_value)$/i],
      ['click_rate', /^(ctr|click_rate)$/i],
      ['stay', /^(avg_stay|stay_time|avg_stay_time)$/i],
      ['fans', /^(new_fans|fans_cnt)$/i]
    ];

    function pick(obj, depth) {
      var out = {};
      if (!obj || typeof obj !== 'object' || depth > 4) return out;
      for (var k in obj) {
        if (!Object.prototype.hasOwnProperty.call(obj, k)) continue;
        var v = obj[k];
        if (v && typeof v === 'object') {
          var sub = pick(v, depth + 1);
          for (var sk in sub) if (!(sk in out)) out[sk] = sub[sk];
          continue;
        }
        if (typeof v !== 'number' && typeof v !== 'string') continue;
        for (var i = 0; i < FIELDS.length; i++) {
          if (FIELDS[i][1].test(String(k).trim())) {
            if (!(FIELDS[i][0] in out)) out[FIELDS[i][0]] = v;
            break;
          }
        }
      }
      return out;
    }

    function report(url, body) {
      var metrics = pick(body, 0);
      if (!Object.keys(metrics).length) return;
      var key = url + '|' + JSON.stringify(metrics).slice(0, 200);
      if (SEEN.has(key) || SEEN.size >= 300) return;
      SEEN.add(key);
      try {
        window.chrome.webview.postMessage({
          __xy_shop: {
            api_url: String(url || ''),
            metrics: metrics,
            title: document.title || '',
            page_url: location.href,
            captured_at: new Date().toISOString()
          }
        });
      } catch (e) {}
    }

    function tryJSON(text, url) {
      if (typeof text !== 'string' || text.length < 2) return;
      var t = text.trim();
      if (t[0] !== '{' && t[0] !== '[') return;
      try { report(url, JSON.parse(t)); } catch (e) {}
    }

    var rawFetch = window.fetch;
    if (rawFetch) {
      window.fetch = function () {
        var p = rawFetch.apply(this, arguments);
        var url = '';
        try { url = (arguments[0] && arguments[0].url) || String(arguments[0] || ''); } catch (e) {}
        return p.then(function (res) {
          try {
            var ct = (res.headers && res.headers.get('content-type')) || '';
            if (ct.indexOf('json') >= 0) {
              res.clone().text().then(function (t) { tryJSON(t, url); }).catch(function () {});
            }
          } catch (e) {}
          return res;
        });
      };
    }

    var rawOpen = XMLHttpRequest.prototype.open;
    var rawSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      this.__xyUrl = url;
      return rawOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      var xhr = this;
      xhr.addEventListener('load', function () {
        try {
          var ct = xhr.getResponseHeader('content-type') || '';
          if (ct.indexOf('json') >= 0) tryJSON(xhr.responseText, xhr.__xyUrl || '');
        } catch (e) {}
      });
      return rawSend.apply(this, arguments);
    };
  } catch (e) {}
})();
"""


def _seller_platform(host: str):
    """按域名判定平台；不是店铺后台返回 None（不靠页面标题猜）。"""
    h = (host or "").lower().strip()
    for suffix, pf in SELLER_HOSTS:
        if h == suffix or h.endswith("." + suffix):
            return pf
    return None


def _probe_status_write() -> None:
    try:
        data = dict(PROBE_STATE)
        data["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write_json(PROBE_STATUS, data)
    except Exception:
        pass


def _on_shop_probe(payload: dict, source: str) -> None:
    """页面旁听到的一条回传：判平台 → 落库。解析不了就跳过，绝不补 0。"""
    try:
        host = urlparse(source or payload.get("page_url") or "").hostname or ""
        platform = _seller_platform(host)
        if not platform:
            return
        metrics = payload.get("metrics") or {}
        if not isinstance(metrics, dict) or not metrics:
            return
        with PROBE_LOCK:
            key = (platform, json.dumps(metrics, ensure_ascii=False, sort_keys=True)[:400])
            if key in PROBE_SEEN:
                return
            PROBE_SEEN.add(key)
            if len(PROBE_SEEN) > 5000:
                PROBE_SEEN.clear()
        PROBE_STATE["posted"] += 1

        def work():
            try:
                from xiaoying import shop_ingest
                res = shop_ingest.record_page({
                    "platform": platform,
                    "metrics": metrics,
                    "page_url": str(payload.get("page_url") or source or ""),
                    "title": str(payload.get("title") or ""),
                    "captured_at": str(payload.get("captured_at") or ""),
                })
                if res.get("ok"):
                    PROBE_STATE["got"] += int(res.get("got") or 0)
                    PROBE_STATE["skipped"] += int(res.get("skipped") or 0)
                    PROBE_STATE["last"] = "%s 旁听入 %s 条" % (platform, res.get("got"))
                    PROBE_STATE["last_at"] = time.strftime("%H:%M:%S")
                else:
                    PROBE_STATE["error"] = str(res.get("why") or "")
            except Exception as e:
                PROBE_STATE["error"] = repr(e)[:200]
                _log(f"店铺数据落库失败 {e!r}")
            finally:
                _probe_status_write()

        threading.Thread(target=work, daemon=True).start()
    except Exception:
        _log("处理店铺回传失败 " + traceback.format_exc()[-300:])


# ---------------------------------------------------------------- 一键抓取店铺数据
# 用户点一次按钮：把当前所有店铺标签页里的可见数字读一遍 + 旁听到的接口值一起落库。
# 只读页面上真实显示的数字，读不到就留空，不用默认值补。
PULL_PAGES = RUNTIME / "shop_pull_pages.json"
PULL_LOG = RUNTIME / "shop_pull_log.json"
PULL_LOCK = threading.Lock()
PULL_BTN = None

EXTRACT_JS = r"""
const LABELS = [
  ['gmv', ['成交金额', '支付金额', '销售额', 'GMV']],
  ['orders', ['成交订单数', '支付订单数', '成交单量', '订单数']],
  ['exposure', ['商品曝光', '曝光量', '曝光次数', '曝光']],
  ['visitors', ['商品访客', '访客数', '访客', 'UV']],
  ['units', ['成交件数', '支付件数', '销量']],
  ['cvr', ['成交转化率', '支付转化率', '转化率']],
  ['aov', ['客单价', '笔单价']],
  ['click_rate', ['商品点击率', '点击率']],
  ['stay', ['平均停留时长', '人均停留时长', '停留时长']],
  ['fans', ['新增粉丝数', '新增粉丝']]
];
const NUM = /^([¥$]?\s?\d[\d,]*(?:\.\d+)?\s*(?:%|万|亿)?)\s*(?:元|次|人|单|笔)?$/;
const LABEL_MAX = 40;
const BAD_WORDS = ['倍', '提升', '增长', '优惠', '券', '活动'];
const body = document.body ? document.body.innerText : '';
const lines = String(body || '').split('\n').map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
const out = {};
for (let i = 0; i < LABELS.length; i++) {
  const key = LABELS[i][0], names = LABELS[i][1];
  for (let j = 0; j < lines.length; j++) {
    let hit = '';
    for (let n = 0; n < names.length; n++) {
      if (lines[j].indexOf(names[n]) >= 0) { hit = names[n]; break; }
    }
    if (!hit) continue;
    // 只认「短标签行」：整行超过 12 字的多半是文案（例如「品均GMV提升40倍」），直接跳过
    if (lines[j].length > LABEL_MAX) continue;
    let seg = lines[j].slice(lines[j].indexOf(hit) + hit.length).trim();
    let m = seg.match(NUM), src = lines[j];
    if (!m) {
      const nxt = (lines[j + 1] || '').trim();
      if (nxt && nxt.length <= 16) { m = nxt.match(NUM); src = lines[j] + ' | ' + nxt; }
    }
    if (!m) continue;
    if (BAD_WORDS.some(w => src.indexOf(w) >= 0)) continue;
    out[key] = m[1].trim();
    out['__src_' + key] = src.slice(0, 90);
    break;
  }
}
return {ok: true, url: location.href, title: document.title, metrics: out};
"""


META_JS = r"""
const q = new URLSearchParams(location.search);
const pickTxt = (sels) => {
  for (let i = 0; i < sels.length; i++) {
    let e = null;
    try { e = document.querySelector(sels[i]); } catch (err) { continue; }
    if (!e) continue;
    const t = (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
    if (t && t.length <= 40) return t;
  }
  return '';
};
const scopeTxt = () => {
  const names = ['近30日', '近 30 日', '近30天', '近7日', '近 7 日', '近七天', '近7天', '昨日', '昨天', '今日', '今天'];
  const cand = Array.from(document.querySelectorAll('[class*=active],[class*=selected],[aria-selected=true],[class*=current]'));
  for (let i = 0; i < cand.length; i++) {
    const e = cand[i];
    const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 12) continue;
    for (let j = 0; j < names.length; j++) {
      if (t.indexOf(names[j]) >= 0) return t;
    }
  }
  return '';
};
return {
  ok: true,
  url: location.href,
  title: document.title,
  shop: pickTxt(['[class*=shopName]', '[class*=shop-name]', '[class*=shop_name]',
                 '[data-shop-name]', '[class*=shopTitle]', '.shop-name', 'header .name']),
  country: pickTxt(['[class*=countryName]', '[class*=country-name]', '[class*=region-name]',
                    '[class*=siteName]']) || (q.get('country') || q.get('region') || q.get('site') || ''),
  scope: scopeTxt(),
  updated_at: pickTxt(['[class*=update-time]', '[class*=updateTime]', '[class*=refresh-time]',
                       '[class*=dataTime]', '[class*=data-time]']),
  login: !!(document.querySelector('input[type=password]')) || /login|passport|signin/i.test(location.href),
  has_body: !!(document.body && (document.body.innerText || '').length > 50)
};
"""

# 商品级取值：只在页面上真有「商品」表头 + 至少一列数字时才认，读不到就是 0 行。
PRODUCTS_JS = r"""
const txt = (el) => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
const num = (s) => {
  const t = String(s || '').replace(/,/g, '');
  const m = t.match(/-?\d+(?:\.\d+)?/);
  return m ? m[0] : '';
};
const out = [];
const tables = document.querySelectorAll('table');
for (let i = 0; i < tables.length && out.length < 60; i++) {
  const rows = tables[i].rows;
  if (!rows || rows.length < 2) continue;
  let head = null, hi = -1;
  for (let r = 0; r < Math.min(3, rows.length); r++) {
    const cells = Array.prototype.map.call(rows[r].cells, txt);
    if (cells.join('|').indexOf('商品') >= 0) { head = cells; hi = r; break; }
  }
  if (!head) continue;
  const idx = {name: -1, exposure: -1, clicks: -1, orders: -1, gmv: -1, cvr: -1};
  head.forEach((h, k) => {
    if (idx.name < 0 && (h.indexOf('商品名') >= 0 || /商品(信息|标题)?$/.test(h))) idx.name = k;
    else if (idx.exposure < 0 && h.indexOf('曝光') >= 0) idx.exposure = k;
    else if (idx.clicks < 0 && /点击(率|量|次数)?/.test(h)) idx.clicks = k;
    else if (idx.orders < 0 && /(成交|支付)件数|销量/.test(h)) idx.orders = k;
    else if (idx.gmv < 0 && /(成交|支付)金额|GMV|销售额/i.test(h)) idx.gmv = k;
    else if (idx.cvr < 0 && h.indexOf('转化率') >= 0) idx.cvr = k;
  });
  if (idx.name < 0) continue;
  if (idx.exposure < 0 && idx.orders < 0 && idx.gmv < 0) continue;
  for (let r2 = hi + 1; r2 < rows.length && out.length < 60; r2++) {
    const cs = Array.prototype.map.call(rows[r2].cells, txt);
    const name = (cs[idx.name] || '').trim();
    if (!name || name.length > 120 || name === '商品' || name === '商品名称') continue;
    const a = rows[r2].querySelector('a');
    out.push({
      name: name,
      url: a ? a.href : '',
      exposure: idx.exposure >= 0 ? num(cs[idx.exposure]) : '',
      clicks: idx.clicks >= 0 ? num(cs[idx.clicks]) : '',
      orders: idx.orders >= 0 ? num(cs[idx.orders]) : '',
      gmv: idx.gmv >= 0 ? num(cs[idx.gmv]) : '',
      cvr: idx.cvr >= 0 ? num(cs[idx.cvr]) : ''
    });
  }
}
return {ok: true, products: out, count: out.length};
"""


def _tab_js_json(tab, body: str):
    """在指定标签页执行语句块，返回解析后的 JS 对象（不依赖当前激活标签）。

    注意：CoreWebView2 只能在 UI 线程取，所以取 core、ExecuteScript 都放进 _ui 里跑，
    否则后台抓取线程会拿到 InvalidOperationException 并静默返回空。
    """
    script = ("JSON.stringify((()=>{try{" + body +
              "}catch(e){return {__error:String(e)};}})())")

    def run():
        core = _core_of(tab)
        if core is None:
            return None
        task = core.ExecuteScriptAsync(script)
        _await_task(task, 30.0)
        return task.Result

    try:
        val = _ui(run, 40.0)
    except Exception as e:
        _log(f"标签页取值失败 {e!r}")
        return None
    if isinstance(val, str):
        # ExecuteScriptAsync 返回的是「JSON 字符串再被 JSON 编码一次」，要连剥两层
        for _ in range(3):
            if not isinstance(val, str):
                break
            try:
                val = json.loads(val)
            except Exception:
                return None
    if not isinstance(val, dict):
        _log(f"标签页取值返回异常类型 {type(val).__name__}")
        return None
    return val


def _seller_tabs():
    """当前开着且属于店铺后台的标签页（域名判定，不看标题）。"""
    out = []
    for t in list(TABS):
        try:
            host = urlparse(t.get("url") or "").hostname or ""
        except Exception:
            host = ""
        if _seller_platform(host):
            out.append(t)
    return out


def _pull_set_btn(text: str) -> None:
    def run():
        try:
            if PULL_BTN is not None:
                PULL_BTN.Text = text
        except Exception:
            pass
    try:
        _ui(run, 5.0)
    except Exception:
        pass


def _pull_click():
    """工具栏按钮：抓取当前所有店铺标签页的真实数据。"""
    if getattr(_pull_click, "_busy", False):
        return

    def worker():
        _pull_click._busy = True
        _pull_set_btn("抓取中…")
        try:
            _pull_worker()
        except Exception:
            _log("抓取店铺数据失败 " + traceback.format_exc()[-600:])
            _pull_set_btn("抓取失败")
        finally:
            _pull_click._busy = False

    threading.Thread(target=worker, daemon=True).start()


def _is_overview(url: str) -> bool:
    """概览页判定：只有概览页的数字才当作「当天口径」写进日表。

    其它页面（交易分析、商品分析）多是近 7/30 天口径，写进日表会把当天数覆盖成
    别的统计周期，所以那些页面只进 shop_page_metric 原值档，不碰日表。
    """
    try:
        path = (urlparse(url).path or "/").strip("/").lower()
    except Exception:
        return False
    if path in ("", "index", "home"):
        return True
    return any(w in path for w in ("overview", "dashboard"))


def _pull_worker():
    from xiaoying import shop_ingest

    tabs = _seller_tabs()
    report = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "pages": [],
              "got": 0, "skipped": 0, "products": 0, "note": ""}

    # 队首：当前开着的店铺标签页
    queue = []
    for t in tabs:
        host = urlparse(t.get("url") or "").hostname or ""
        queue.append({"tab": t, "platform": _seller_platform(host), "close": False})

    # 队尾：可选巡回清单 runtime/shop_pull_pages.json
    # 格式 {"douyin": ["https://compass.jinritemai.com/shop"], "tiktok": ["https://..."]}
    # 只在对应平台已经登录（有该平台标签页）时才跑，避免未登录还去乱开页面
    try:
        cfg = _read_json(PULL_PAGES) or {}
    except Exception:
        cfg = {}
    have = {q["platform"] for q in queue if q.get("platform")}
    if isinstance(cfg, dict):
        for pf in ("douyin", "tiktok"):
            urls = cfg.get(pf)
            if not isinstance(urls, list) or pf not in have:
                continue
            for u in urls[:8]:
                u = str(u).strip()
                if not u.startswith("http"):
                    continue
                if any((q["tab"].get("url") or "") == u for q in queue):
                    continue
                r = _create_tab(u, activate=False)
                tid = (r or {}).get("tab_id") if isinstance(r, dict) else None
                tab2 = next((t for t in TABS if t["id"] == tid), None) if tid else None
                if tab2 is None:
                    continue
                for _ in range(30):
                    st = _tab_js_json(tab2, "return {ok:true, ready: document.readyState};") or {}
                    if str(st.get("ready")) == "complete":
                        break
                    time.sleep(0.5)
                queue.append({"tab": tab2, "platform": pf, "close": True})

    if not queue:
        report["note"] = "当前没有店铺后台标签页"
        _log("抓取跳过：" + report["note"])
        _pull_set_btn("抓取店铺")
        try:
            _write_json(PULL_LOG, report)
        except Exception:
            pass
        return

    try:
        _pull_harvest_queue(queue, report)
    finally:
        pass

    try:
        _write_json(PULL_LOG, report)
    except Exception:
        pass
    _pull_set_btn("已抓 %d 条" % report["got"])
    _log(f"抓取完成 got={report['got']} skipped={report['skipped']} {report.get('note') or ''}")


def _pull_harvest_queue(queue, report):
    """逐页取值：先认页面身份（店铺/国家/口径），再取数；读不到就记空，不补数。"""
    from xiaoying import shop_ingest

    try:
        batch = shop_ingest._new_batch()
    except Exception:
        batch = ""
    report["batch_id"] = batch

    for item in queue:
        tab = item.get("tab")
        if tab is None:
            continue
        try:
            platform = item.get("platform")
            # 新开的临时页给一点渲染时间；页与页之间也错开，别把后台打得太急
            time.sleep(1.0 if item.get("close") else random.uniform(0.5, 1.1))
            meta = _tab_js_json(tab, META_JS) or {}
            page_url = str(meta.get("url") or tab.get("url") or "")
            if meta.get("login"):
                report["note"] = report["note"] or "页面是登录页，请先登录店铺后台再抓"
                report["pages"].append({"platform": platform, "url": page_url,
                                        "skipped": "login", "shop": "", "scope": ""})
                continue
            data = _tab_js_json(tab, EXTRACT_JS) or {}
            raw_metrics = data.get("metrics") or {}
            metrics = {k: v for k, v in raw_metrics.items() if not str(k).startswith("__")}
            srcs = {str(k)[6:]: v for k, v in raw_metrics.items() if str(k).startswith("__src_")}
            shop = str(meta.get("shop") or "").strip()
            country = str(meta.get("country") or "").strip()
            scope_raw = str(meta.get("scope") or "").strip()
            report["pages"].append({"platform": platform, "url": page_url,
                                    "title": str(data.get("title") or meta.get("title") or ""),
                                    "shop": shop, "country": country, "scope": scope_raw,
                                    "updated_at": str(meta.get("updated_at") or ""),
                                    "metrics": metrics, "src": srcs})
            # 商品页：页面上真有商品表才收，收不到就是 0 行，不凭空造
            try:
                prod = _tab_js_json(tab, PRODUCTS_JS) or {}
                prows = prod.get("products") or []
                if prows:
                    pr = shop_ingest.record_products({
                        "platform": platform, "shop": shop, "country": country,
                        "scope": scope_raw, "page_url": page_url,
                        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "batch_id": batch, "products": prows})
                    if pr.get("ok"):
                        report["products"] += int(pr.get("got") or 0)
                        report["pages"][-1]["products"] = int(pr.get("got") or 0)
                    else:
                        report["note"] = report["note"] or str(pr.get("why") or "")
            except Exception as e:
                _log(f"商品级落库失败 {e!r}")
            if not metrics:
                report["note"] = report["note"] or "页面没有读到可见数字（可能未登录或未到概览页）"
                continue

            common = {
                "platform": platform,
                "shop": shop,
                "country": country,
                "scope": scope_raw,
                "page_url": page_url,
                "title": str(data.get("title") or meta.get("title") or ""),
                "batch_id": batch,
                "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }

            # 1) 每页原值进原值档（只追加；同页同指标同分钟去重）
            try:
                rec = shop_ingest.record_page(dict(common, metrics=metrics))
                if rec.get("ok"):
                    report["skipped"] += int(rec.get("skipped") or 0)
                else:
                    report["note"] = report["note"] or str(rec.get("why") or "")
            except Exception as e:
                _log(f"页面原值落档失败 {e!r}")

            # 2) 概览页 + 口径能认（今日/昨日/近7日/近30日）才写日表，按口径分开存
            if not _is_overview(page_url):
                report["note"] = report["note"] or "非概览页，只入原值档不写日表"
                continue
            scope_norm = shop_ingest.normalize_scope(scope_raw)
            if scope_norm not in ("today", "yesterday", "7d", "30d"):
                report["note"] = report["note"] or "页面口径认不出来，只入原值档"
                continue
            try:
                res = shop_ingest.ingest(dict(common, metrics=metrics, source="dom",
                                               api_url="dom:" + page_url))
                if res.get("ok"):
                    report["got"] += int(res.get("got") or 0)
                    report["skipped"] += int(res.get("skipped") or 0)
                    report["shop"] = res.get("shop") or shop
                    report["country"] = res.get("country") or country
                    report["scope"] = res.get("scope") or scope_norm
                else:
                    report["note"] = str(res.get("why") or "")
            except Exception as e:
                _log(f"抓取落库失败 {e!r}")
        finally:
            if item.get("close"):
                try:
                    _close_tab_by_id(tab["id"])
                except Exception:
                    pass


# ---------------------------------------------------------------- 本地站点配置
def _sanitize_sites(items):
    out = []
    if not isinstance(items, list):
        return out
    for i, s in enumerate(items[:16]):
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").strip()[:16]
        url = str(s.get("url") or "").strip()
        if not name or not url:
            continue
        if not (url.startswith(("http://", "https://")) or url == "xy://panel"):
            continue
        color = str(s.get("color") or "#3b82f6")
        if not color.startswith("#") or len(color) not in (4, 7):
            color = "#3b82f6"
        icon = str(s.get("icon") or name[:2])[:2]
        out.append({"id": str(s.get("id") or f"s{i+1}")[:24], "name": name,
                    "url": url, "color": color, "icon": icon})
    return out


def _load_sites():
    data = _read_json(SITES_PATH)
    if isinstance(data, list):
        return _sanitize_sites(data)
    _write_json(SITES_PATH, DEFAULT_SITES)
    return [dict(x) for x in DEFAULT_SITES]


# ---------------------------------------------------------------- 主页 / 面板地址
def _normalize_url(s: str) -> str:
    s = str(s or "").strip()
    if not s or s in ("xy://home", "about:home", "xiaoying://home"):
        return HOME_URL
    if s == "xy://panel":
        return PANEL_URL
    if s.startswith("file:///"):
        # 远程页面/命令不能打开任意本地文件；只允许程序内置 docs 页面。
        try:
            p = Path(unquote(urlparse(s).path.lstrip("/")))
            return _doc_url(p)
        except Exception:
            return HOME_URL
    try:
        p = Path(s)
        if p.exists() and p.is_file():
            return _doc_url(p)
    except Exception:
        pass
    if not s.startswith(("http://", "https://", "about:", "edge:", "chrome:")):
        s = "https://" + s
    return s


def _doc_url(p: Path) -> str:
    try:
        p = p.resolve()
        if p.parent.resolve() == DOCS_DIR.resolve() and p.name in ("browser_home.html", "fastmoss_api_panel.html", "browser_home.htm"):
            if p.name.startswith("fastmoss"):
                return PANEL_URL
            return HOME_URL
    except Exception:
        pass
    # 非白名单本地文件统一回主页，禁止 file:// 任意读取。
    return HOME_URL


# ---------------------------------------------------------------- 标签页
def _tab_info(t):
    return {"id": t["id"], "title": t.get("title") or "新标签页",
            "url": t.get("url") or "", "active": t["id"] == ACTIVE_ID}


def _tabs_info():
    return {"ok": True, "tabs": [_tab_info(t) for t in TABS], "active": ACTIVE_ID,
            "count": len(TABS), "max": MAX_TABS}


def _make_tab_item(tab):
    panel = Panel()
    panel.Height = 30
    panel.Width = 128
    panel.Margin = Padding(0, 1, 3, 0)
    panel.BackColor = Color.FromArgb(247, 248, 250)
    panel.Cursor = Cursors.Hand

    label = Label()
    label.Text = "新标签页"
    label.AutoEllipsis = True
    label.TextAlign = _content_alignment_middle_left()
    label.ForeColor = Color.FromArgb(90, 102, 114)
    label.Font = Font("Microsoft YaHei UI", 10.0)
    label.BackColor = Color.Transparent
    label.Bounds = _rect(10, 0, 96, 29)
    label.Cursor = Cursors.Hand
    label.Tag = tab["id"]

    close = Label()
    close.Text = "✕"
    close.TextAlign = _content_alignment_middle_center()
    close.ForeColor = Color.FromArgb(122, 133, 144)
    close.Font = Font("Segoe UI", 9.0)
    close.BackColor = Color.Transparent
    close.Bounds = _rect(106, 6, 18, 18)
    close.Cursor = Cursors.Hand
    close.Tag = tab["id"]

    accent = Panel()
    accent.Height = 2
    accent.Dock = DockStyle.Bottom
    accent.BackColor = Color.FromArgb(44, 52, 60)
    accent.Visible = False

    panel.Controls.Add(label)
    panel.Controls.Add(close)
    panel.Controls.Add(accent)
    panel.Tag = tab["id"]
    tab["item"] = panel
    tab["label"] = label
    tab["close_label"] = close
    tab["accent"] = accent
    tab["last_active"] = 0.0

    def click(_s=None, _e=None):
        _activate_by_id(tab["id"])

    def close_click(_s=None, _e=None):
        _close_tab_by_id(tab["id"])

    panel.Click += click
    label.Click += click
    close.Click += close_click
    return panel


def _content_alignment_middle_left():
    from System.Drawing import ContentAlignment
    return ContentAlignment.MiddleLeft


def _content_alignment_middle_center():
    from System.Drawing import ContentAlignment
    return ContentAlignment.MiddleCenter


def _rect(x, y, w, h):
    from System.Drawing import Rectangle
    return Rectangle(x, y, w, h)


def _tab_width(tab):
    title = tab.get("title") or "新标签页"
    return max(108, min(190, 58 + len(str(title)) * 7))


def _update_tab_chrome(tab):
    item = tab.get("item")
    label = tab.get("label")
    close = tab.get("close_label")
    if not item or not label:
        return
    title = str(tab.get("title") or "新标签页")
    if len(title) > 20:
        title = title[:19] + "…"
    label.Text = title
    w = _tab_width(tab)
    item.Width = w
    label.Width = max(50, w - 30)
    close.Left = w - 22
    active = tab["id"] == ACTIVE_ID
    item.BackColor = Color.FromArgb(221, 227, 234) if active else Color.FromArgb(247, 248, 250)
    label.ForeColor = Color.FromArgb(18, 23, 28) if active else Color.FromArgb(90, 102, 114)
    label.Font = Font("Microsoft YaHei UI", 10.0, FontStyle.Bold if active else FontStyle.Regular)
    if tab.get("accent"):
        tab["accent"].Visible = active
    _layout_tabs()


def _set_active(tab):
    global ACTIVE_ID
    ACTIVE_ID = tab["id"]
    tab["last_active"] = time.time()
    for t in TABS:
        try:
            t["wv"].Visible = (t["id"] == tab["id"])
        except Exception:
            pass
        _update_tab_chrome(t)
    core = _core_of(tab)
    try:
        if ADDRESS and core:
            ADDRESS.Text = _display_url(core.Source or tab.get("url") or "")
    except Exception:
        pass
    try:
        if tab.get("wv"):
            tab["wv"].Focus()
    except Exception:
        pass
    try:
        FORM.Text = _form_title(tab.get('title') or '新标签页')[:120]
    except Exception:
        pass
    STATE["url"] = tab.get("url") or ""
    STATE["title"] = tab.get("title") or ""
    try:
        TABFLOW.PerformLayout()
    except Exception:
        pass


def _activate_by_id(tab_id):
    t = next((x for x in TABS if str(x["id"]) == str(tab_id)), None)
    if t:
        _set_active(t)
        return {"ok": True, **_tabs_info()}
    return {"ok": False, "error": "标签页不存在"}


def _activate_index(index: int):
    if not TABS:
        return {"ok": False, "error": "没有标签页"}
    idx = max(0, min(len(TABS) - 1, int(index)))
    _set_active(TABS[idx])
    return {"ok": True, **_tabs_info()}


def _close_tab_by_id(tab_id):
    t = next((x for x in TABS if str(x["id"]) == str(tab_id)), None)
    if not t:
        return {"ok": False, "error": "标签页不存在"}
    was_active = t["id"] == ACTIVE_ID
    try:
        old_idx = TABS.index(t)
    except ValueError:
        old_idx = 0
    try:
        TABS.remove(t)
    except ValueError:
        pass
    try:
        if TABFLOW and t.get("item"):
            TABFLOW.Controls.Remove(t["item"])
            t["item"].Dispose()
    except Exception:
        pass
    try:
        if CONTENT and t.get("wv"):
            CONTENT.Controls.Remove(t["wv"])
            t["wv"].Dispose()
    except Exception:
        pass
    if was_active:
        if TABS:
            _set_active(TABS[max(0, min(len(TABS) - 1, old_idx))])
        else:
            _create_tab(HOME_URL, activate=True)
    _layout_tabs()
    _log(f"关闭标签页 {tab_id}，剩余 {len(TABS)}")
    return {"ok": True, **_tabs_info()}


def _create_tab(url: str = HOME_URL, activate: bool = True):
    global TAB_SEQ, ENV
    if len(TABS) >= MAX_TABS:
        # 优先关闭最久未用的非活动标签，保证前台稳定
        cands = [t for t in TABS if t["id"] != ACTIVE_ID]
        if not cands:
            return {"ok": False, "error": f"最多同时打开 {MAX_TABS} 个标签页"}
        cands.sort(key=lambda t: t.get("last_active") or 0.0)
        _close_tab_by_id(cands[0]["id"])

    TAB_SEQ += 1
    tab = {"id": TAB_SEQ, "title": "新标签页", "url": _normalize_url(url) or HOME_URL,
           "wv": None, "item": None, "last_active": time.time()}
    item = _make_tab_item(tab)
    try:
        TABFLOW.Controls.Add(item)
        TABFLOW.Controls.SetChildIndex(item, max(0, TABFLOW.Controls.Count - 1))
        _layout_tabs()
    except Exception:
        pass

    wv = WebView2()
    wv.Dock = DockStyle.Fill
    wv.Margin = Padding(0)
    # 要激活的新标签先显示出来，WebView2 有可见宿主表面后初始化明显更快；
    # 初始化完成后再由 _set_active 隐藏其它标签。
    wv.Visible = bool(activate or ACTIVE_ID is None)
    try:
        wv.DefaultBackgroundColor = Color.FromArgb(230, 233, 237)
    except Exception:
        pass
    CONTENT.Controls.Add(wv)
    tab["wv"] = wv
    t0 = time.time()
    try:
        _await_task(wv.EnsureCoreWebView2Async(ENV), 45.0)
    except Exception as e:
        _log(f"创建标签 WebView2 失败 {e!r}")
        try:
            CONTENT.Controls.Remove(wv)
            TABFLOW.Controls.Remove(item)
        except Exception:
            pass
        return {"ok": False, "error": f"创建标签失败：{e}"}
    _log(f"标签 WebView2 初始化 {time.time() - t0:.2f}s")

    TABS.append(tab)
    _configure_core(tab)
    _log(f"new_tab configure 完成 {tab['id']}")
    if activate or ACTIVE_ID is None:
        _set_active(tab)
        _log(f"new_tab 激活完成 {tab['id']}")
    try:
        wv.CoreWebView2.Navigate(tab["url"])
    except Exception as e:
        _log(f"标签导航失败 {e!r}")
    _log(f"new_tab 导航返回 {tab['id']}")
    _update_tab_chrome(tab)
    return {"ok": True, **_tabs_info(), "tab_id": tab["id"]}


def _configure_core(tab):
    core = _core_of(tab)
    if core is None:
        return
    try:
        core.Settings.IsStatusBarEnabled = False
        core.Settings.AreDevToolsEnabled = False
        core.Settings.AreDefaultContextMenusEnabled = False
        core.Settings.IsZoomControlEnabled = True
        core.Settings.IsPinchZoomEnabled = False
        core.Settings.IsGeneralAutofillEnabled = False
        core.Settings.IsPasswordAutosaveEnabled = False
        core.Settings.AreBrowserAcceleratorKeysEnabled = False
        core.Settings.IsSwipeNavigationEnabled = False
        if CUSTOM_UA:
            try:
                core.Settings.UserAgent = CUSTOM_UA
            except Exception:
                _log("UA 注入失败 " + traceback.format_exc()[-300:])
    except Exception:
        pass

    # 逐条挂载：某事件在当前随包 SDK 缺失/签名不符时单独记录并跳过，
    # 不能让一个缺失事件把其余事件连带丢掉。
    # 注意：pythonnet 必须用 `core.Event += 委托` 语法，由解释器自动把
    # Python 可调用适配成强类型 EventHandler；直接调 add_Event 传裸函数匹配不到重载。
    # 同时把 Python 侧可调用存进 tab["handlers"] 强引用，避免 pythonnet 包装的事件
    # 委托被 GC 回收（早期导航事件在回收前触发看似正常，后期弹窗/下载事件触发时
    # 委托已失效、回调静默丢失）。
    handlers = tab.setdefault("handlers", [])

    def _h_title(s, e):
        _on_title(tab)
    handlers.append(_h_title)
    try:
        core.DocumentTitleChanged += _h_title
    except Exception:
        _log("事件 DocumentTitleChanged 挂载失败 " + traceback.format_exc()[-300:])

    def _h_source(s, e):
        _on_source(tab)
    handlers.append(_h_source)
    try:
        core.SourceChanged += _h_source
    except Exception:
        _log("事件 SourceChanged 挂载失败 " + traceback.format_exc()[-300:])

    def _h_completed(s, e):
        _on_completed(tab, e)
    handlers.append(_h_completed)
    try:
        core.NavigationCompleted += _h_completed
    except Exception:
        _log("事件 NavigationCompleted 挂载失败 " + traceback.format_exc()[-300:])

    def _h_new_window(s, e):
        _on_new_window(tab, e)
    handlers.append(_h_new_window)
    try:
        core.NewWindowRequested += _h_new_window
    except Exception:
        _log("事件 NewWindowRequested 挂载失败 " + traceback.format_exc()[-300:])

    def _h_web_message(s, e):
        _on_web_message(core, e)
    handlers.append(_h_web_message)
    try:
        core.WebMessageReceived += _h_web_message
    except Exception:
        _log("事件 WebMessageReceived 挂载失败 " + traceback.format_exc()[-300:])

    def _h_dialog(s, e):
        _on_script_dialog(e)
    handlers.append(_h_dialog)
    try:
        core.ScriptDialogOpening += _h_dialog
    except Exception:
        _log("事件 ScriptDialogOpening 挂载失败 " + traceback.format_exc()[-300:])

    def _h_download(s, e):
        _on_download_starting(e)
    handlers.append(_h_download)
    try:
        core.DownloadStarting += _h_download
    except Exception:
        _log("事件 DownloadStarting 挂载失败 " + traceback.format_exc()[-300:])

    def _h_file_chooser(s, e):
        _on_file_chooser(tab, e)
    if hasattr(core, "FileChooserOpened"):
        handlers.append(_h_file_chooser)
        try:
            core.FileChooserOpened += _h_file_chooser
        except Exception:
            _log("事件 FileChooserOpened 挂载失败 " + traceback.format_exc()[-300:])
    else:
        _log("事件 FileChooserOpened 当前 SDK 不支持，跳过")

    try:
        _await_task(core.AddScriptToExecuteOnDocumentCreatedAsync(_bridge_shim()), 15.0)
    except Exception:
        _log("桥接脚本注入失败 " + traceback.format_exc()[-400:])

    # 店铺数据旁听脚本：非店铺域名会在脚本内部直接 return，不产生任何副作用
    try:
        _await_task(core.AddScriptToExecuteOnDocumentCreatedAsync(PROBE_JS), 15.0)
        _log(f"店铺旁听已挂载 tab={tab.get('id')}")
    except Exception:
        _log("店铺旁听脚本注入失败 " + traceback.format_exc()[-400:])


def _on_script_dialog(e):
    """自动处理 alert/confirm 弹窗：记录消息并 Accept，不阻塞 RPA 流程。"""
    try:
        _log(f"弹窗事件触发，参数类型={type(e).__name__}")
        msg = str(getattr(e, "Message", "") or "")
        try:
            kind = str(getattr(e, "Kind", ""))
        except Exception:
            kind = ""
        STATE.setdefault("dialogs", []).append(
            {"kind": kind, "message": msg, "time": time.time()})
        _log(f"页面弹窗({kind})：{msg[:80]}")
        try:
            e.Accept()
            _log("弹窗已 Accept")
        except Exception:
            _log("弹窗 Accept 失败 " + traceback.format_exc()[-300:])
    except Exception:
        _log("弹窗处理异常 " + traceback.format_exc()[-300:])


def _on_download_starting(e):
    """下载开始：落到 runtime/downloads，记录文件名与路径，不弹系统另存为。"""
    try:
        dl_dir = RUNTIME / "downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        name = ""
        try:
            name = str(e.DownloadOperation.SuggestedFileName or "")
        except Exception:
            pass
        if not name:
            name = f"download_{int(time.time())}"
        target = dl_dir / name
        seq = 1
        while target.exists():
            target = dl_dir / f"{target.stem}_{seq}{target.suffix}"
            seq += 1
        try:
            e.ResultFilePath = str(target)
            e.Handled = True
        except Exception:
            _log("下载路径设置失败 " + traceback.format_exc()[-300:])
        url = ""
        try:
            url = str(e.DownloadOperation.Uri or "")
        except Exception:
            url = str(getattr(e, "Uri", "") or "")
        rec = {"path": str(target), "url": url,
               "name": target.name, "time": time.time()}
        DOWNLOAD_LOG.append(rec)
        if len(DOWNLOAD_LOG) > 50:
            DOWNLOAD_LOG.pop(0)
        _log(f"下载开始：{target.name}")
    except Exception:
        _log("下载事件异常 " + traceback.format_exc()[-300:])


def _on_file_chooser(tab, e):
    """文件选择框：有待注入文件则 SetFiles，否则放行系统默认对话框。"""
    try:
        files = [str(f) for f in PENDING_UPLOADS if f]
        if files:
            try:
                e.SetFiles(files)
            except Exception:
                try:
                    e.SelectFilesAsync(files)
                except Exception:
                    _log("上传注入失败 " + traceback.format_exc()[-300:])
            PENDING_UPLOADS.clear()
    except Exception:
        _log("文件选择事件异常 " + traceback.format_exc()[-300:])


def _form_title(title: str) -> str:
    t = str(title or "新标签页").strip()
    return t if "小莹内置浏览器" in t else f"{t} · 小莹内置浏览器"


def _on_title(tab):
    core = _core_of(tab)
    try:
        title = (core.DocumentTitle or "").strip() if core else ""
    except Exception:
        title = ""
    tab["title"] = title or "新标签页"
    _update_tab_chrome(tab)
    if tab["id"] == ACTIVE_ID:
        try:
            FORM.Text = _form_title(title)[:120]
        except Exception:
            pass
        STATE["title"] = title


def _display_url(url: str) -> str:
    s = str(url or "").strip()
    if "browser_home.html" in s:
        return "xy://home"
    if "fastmoss_api_panel.html" in s:
        return "xy://panel"
    return s


def _on_source(tab):
    core = _core_of(tab)
    if not core:
        return
    try:
        url = core.Source or ""
    except Exception:
        url = ""
    if url:
        tab["url"] = url
        if tab["id"] == ACTIVE_ID:
            try:
                if ADDRESS:
                    ADDRESS.Text = _display_url(url)
                STATE["url"] = url
            except Exception:
                pass


def _on_completed(tab, args):
    try:
        ok = bool(args.IsSuccess)
    except Exception:
        ok = True
    if ok:
        _on_title(tab)
        _on_source(tab)
        # FastMoss 页面注入 API 入口；失败不影响页面
        try:
            core = _core_of(tab)
            if core and "fastmoss.com" in (core.Source or ""):
                core.ExecuteScriptAsync(DOCK_JS)
        except Exception:
            pass
    try:
        if tab["id"] == ACTIVE_ID and RELOAD_BTN is not None:
            RELOAD_BTN.Text = "↻"
    except Exception:
        pass


def _on_new_window(tab, args):
    try:
        args.Handled = True
        uri = str(args.Uri or "")
    except Exception:
        uri = ""
    if uri:
        def later():
            _create_tab(uri, activate=True)
        try:
            FORM.BeginInvoke(Action(later))
        except Exception:
            pass


def _on_accel(tab, args):
    try:
        vk = int(args.VirtualKey)
    except Exception:
        return
    ctrl = bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
    shift = bool(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)
    try:
        if ctrl and vk == 84:  # Ctrl+T
            args.Handled = True
            FORM.BeginInvoke(Action(lambda: _create_tab(HOME_URL, True)))
        elif ctrl and vk == 87:  # Ctrl+W
            args.Handled = True
            FORM.BeginInvoke(Action(lambda: _close_tab_by_id(tab["id"])))
        elif ctrl and vk == 76:  # Ctrl+L
            args.Handled = True
            _focus_address()
        elif ctrl and vk == 82:  # Ctrl+R
            args.Handled = True
            core = _core_of(tab)
            if core:
                core.Reload()
        elif vk == 116:  # F5
            args.Handled = True
            core = _core_of(tab)
            if core:
                core.Reload()
        elif ctrl and vk == 9:  # Ctrl+Tab
            args.Handled = True
            _cycle_tab(-1 if shift else 1)
    except Exception:
        pass


def _cycle_tab(delta):
    if not TABS:
        return
    idx = next((i for i, t in enumerate(TABS) if t["id"] == ACTIVE_ID), 0)
    _set_active(TABS[(idx + delta) % len(TABS)])


def _focus_address():
    try:
        ADDRESS.Focus()
        ADDRESS.SelectAll()
    except Exception:
        pass


def _on_web_message(core, args):
    try:
        source = str(args.Source or "")
        raw = args.WebMessageAsJson
        data = json.loads(raw)
    except Exception:
        return
    # 店铺旁听回传走独立分支：来源必须是店铺后台域名，且不需要桥接令牌
    shop = data.get("__xy_shop") if isinstance(data, dict) else None
    if isinstance(shop, dict):
        host = urlparse(source).hostname or ""
        if _seller_platform(host):
            _on_shop_probe(shop, source)
        return
    if not _trusted_source(source):
        return
    scope = _source_scope(source)
    cid = str(data.get("__xy_id") or "")
    name = str(data.get("__xy_call") or "")
    a = data.get("__xy_args") or []
    if isinstance(a, dict):
        a = [a]
    if not cid or name not in BRIDGE_ALLOWED:
        return
    # 远程 FastMoss 页面只能做只读/搜索/开面板；改主页、覆盖 Key、打开本地文件、
    # 导出写文件等能力只允许本地受信面板调用。
    if scope == "fastmoss" and name not in EXTERNAL_ALLOWED:
        _post_bridge(core, cid, False, None, "该能力只允许本地受信面板调用")
        return

    def work():
        try:
            fn = getattr(BRIDGE, name, None)
            if not callable(fn):
                raise RuntimeError("未知桥接方法")
            value = fn(*a)
            _post_bridge(core, cid, True, value)
        except Exception as e:
            _post_bridge(core, cid, False, None, str(e))

    threading.Thread(target=work, daemon=True).start()


def _post_bridge(core, cid, ok, value=None, error=None):
    payload = {"__xy_result": True, "id": cid, "ok": bool(ok)}
    if ok:
        payload["value"] = value
    else:
        payload["error"] = error or "桥接调用失败"
    text = json.dumps(payload, ensure_ascii=False, default=str)

    def send():
        try:
            core.PostWebMessageAsJson(text)
        except Exception:
            pass

    try:
        _ui(send, 5.0)
    except Exception:
        pass


def _source_scope(source: str) -> str:
    try:
        p = urlparse(source)
        host = (p.hostname or "").lower()
        scheme = (p.scheme or "").lower()
        if host in ("127.0.0.1", "localhost") and scheme in ("http", "https") \
                and int(p.port or 80) == int(STATE["http_port"]):
            return "local"
        if scheme == "https" and host in ("fastmoss.com", "www.fastmoss.com"):
            return "fastmoss"
    except Exception:
        return ""
    return ""


def _trusted_source(source: str) -> bool:
    return bool(_source_scope(source))


def _navigate_active(url: str, new_tab: bool = False):
    target = _normalize_url(url)
    if new_tab:
        return _create_tab(target, activate=True)
    tab = _active_tab()
    if tab is None:
        return _create_tab(target, activate=True)
    try:
        tab["url"] = target
        tab["wv"].CoreWebView2.Navigate(target)
        if ADDRESS:
            ADDRESS.Text = _display_url(target)
        return {"ok": True, "url": target, **_tabs_info()}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _open_panel_tab():
    return _create_tab(PANEL_URL, activate=True)


# ---------------------------------------------------------------- 桥接
class FastMossBridge:
    @staticmethod
    def _api():
        from xiaoying import fastmoss_api
        return fastmoss_api

    def fastmoss_status(self):
        try:
            return self._api().status()
        except Exception as e:
            return {"ok": False, "configured": False, "error": str(e)}

    def fastmoss_save_key(self, key):
        try:
            return self._api().save_key(key)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def fastmoss_clear_key(self):
        try:
            return self._api().clear_key()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def fastmoss_test(self):
        try:
            return self._api().test_key()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def fastmoss_search(self, keywords, region="MY", pagesize=10,
                        orderby="day7_units_sold", page=1):
        try:
            return self._api().search_products(
                str(keywords or ""), str(region or "MY"), int(pagesize or 10),
                str(orderby or "day7_units_sold"), int(page or 1),
            )
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def fastmoss_export(self, products):
        try:
            path = self._api().export_csv(products if isinstance(products, list) else [])
            return {"ok": True, "path": path}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_url(self, url):
        try:
            return _ui(lambda: _navigate_active(str(url or "")))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_panel(self):
        try:
            return _ui(_open_panel_tab)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def home_sites(self):
        try:
            return {"ok": True, "sites": _load_sites()}
        except Exception as e:
            return {"ok": False, "sites": DEFAULT_SITES, "error": str(e)}

    def home_sites_save(self, sites):
        try:
            clean = _sanitize_sites(sites)
            _write_json(SITES_PATH, clean)
            return {"ok": True, "sites": clean, "count": len(clean)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def browser_tabs(self):
        try:
            return _ui(_tabs_info)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def browser_new_tab(self, url=""):
        try:
            return _ui(lambda: _create_tab(_normalize_url(url) if url else HOME_URL, True))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def browser_close_tab(self, tab_id):
        try:
            return _ui(lambda: _close_tab_by_id(tab_id))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def browser_switch_tab(self, tab_id):
        try:
            return _ui(lambda: _activate_by_id(tab_id))
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def browser_home(self):
        try:
            return _ui(lambda: _navigate_active(HOME_URL))
        except Exception as e:
            return {"ok": False, "error": str(e)}


BRIDGE = FastMossBridge()
BRIDGE_ALLOWED = {
    "fastmoss_status", "fastmoss_save_key", "fastmoss_clear_key", "fastmoss_test",
    "fastmoss_search", "fastmoss_export", "open_url", "open_panel",
    "home_sites", "home_sites_save", "browser_tabs", "browser_new_tab",
    "browser_close_tab", "browser_switch_tab", "browser_home",
}


def _bridge_shim() -> str:
    port = int(STATE["http_port"])
    return r"""
(() => {
  try {
    if (window.pywebview && window.pywebview.api) return;
    const port = '__PORT__';
    const host = (location.hostname || '').toLowerCase();
    const trusted = (host === '127.0.0.1' && String(location.port) === String(port))
      || (location.protocol === 'https:' && (host === 'fastmoss.com' || host === 'www.fastmoss.com'));
    if (!trusted || !window.chrome || !window.chrome.webview) return;

    const pending = new Map();
    let seq = 0;
    window.chrome.webview.addEventListener('message', ev => {
      const m = ev.data;
      if (!m || m.__xy_result !== true) return;
      const p = pending.get(String(m.id));
      if (!p) return;
      pending.delete(String(m.id));
      if (m.ok) p.resolve(m.value);
      else p.reject(new Error(m.error || 'bridge error'));
    });
    function call(name, args) {
      return new Promise((resolve, reject) => {
        const id = String(++seq) + '_' + Date.now();
        pending.set(id, {resolve, reject});
        try {
          window.chrome.webview.postMessage({__xy_call: name, __xy_args: args || [], __xy_id: id});
        } catch (e) {
          pending.delete(id); reject(e); return;
        }
        setTimeout(() => {
          if (pending.has(id)) { pending.delete(id); reject(new Error('bridge timeout: ' + name)); }
        }, 90000);
      });
    }
    const api = new Proxy({}, { get: (_, name) => (...args) => call(String(name), args) });
    window.pywebview = {api};
  } catch (e) { console.error('xiaoying bridge init failed', e); }
})()
""".replace("__PORT__", str(port))


DOCK_JS = r"""
(() => {
  try {
    if (!/\.fastmoss\.com$/.test(location.hostname)) return {ok:false, host:location.hostname};
    if (document.getElementById('xy-fm-dock')) return {ok:true, exists:true};
    const dock = document.createElement('div');
    dock.id = 'xy-fm-dock';
    dock.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147483647;display:flex;gap:8px;align-items:center;font-family:Microsoft YaHei UI,Segoe UI,sans-serif;';
    const btn = document.createElement('button');
    btn.textContent = 'FastMoss API';
    btn.style.cssText = 'height:38px;padding:0 16px;border-radius:10px;border:1px solid rgba(44,52,60,.55);background:rgba(255,255,255,.92);color:#2C343C;font-size:12px;font-weight:700;cursor:pointer;box-shadow:0 6px 18px rgba(90,102,114,.22);backdrop-filter:blur(6px);';
    btn.onclick = () => {
      if (window.pywebview && window.pywebview.api) window.pywebview.api.open_panel();
      else alert('浏览器桥还没就绪，请稍等 1 秒再点');
    };
    const web = document.createElement('button');
    web.textContent = 'API 选品';
    web.style.cssText = 'height:38px;padding:0 14px;border-radius:10px;border:1px solid rgba(201,208,216,.9);background:rgba(247,248,250,.9);color:#5A6672;font-size:12px;cursor:pointer;';
    web.onclick = () => { location.href = '/zh/e-commerce/search?region=MY'; };
    dock.appendChild(web);
    dock.appendChild(btn);
    document.documentElement.appendChild(dock);
    return {ok:true, url:location.href};
  } catch (e) { return {ok:false, error:String(e)}; }
})()
"""


# ---------------------------------------------------------------- 截图
def _capture(path: Path):
    from System.IO import MemoryStream

    def cap():
        tab = _active_tab()
        core = _core_of(tab)
        if core is None:
            raise RuntimeError("浏览器页面未就绪")
        ms = MemoryStream()
        task = core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, ms)
        _await_task(task, 35.0)
        return bytes(ms.ToArray())

    data = _ui(cap, 40.0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"ok": True, "path": str(path), "bytes": len(data)}


# ---------------------------------------------------------------- 缓存清理
_CACHE_DIR_NAMES = {"cache", "code cache", "gpucache", "dawncache"}


def _cache_bytes(storage: str) -> int:
    """统计 WebView2 的磁盘缓存/脚本缓存，不碰 Cookie 和登录数据库。"""
    total = 0
    try:
        root = Path(storage)
        if not root.exists():
            return 0
        for d in root.rglob("*"):
            if not d.is_dir() or d.name.lower() not in _CACHE_DIR_NAMES:
                continue
            for f in d.rglob("*"):
                try:
                    if f.is_file():
                        total += f.stat().st_size
                except Exception:
                    pass
    except Exception:
        pass
    return total


def _clear_browser_cache() -> dict:
    """只清 DiskCache / CacheStorage，保留 Cookie、LocalStorage 和登录态。"""
    tab = _active_tab()
    core = _core_of(tab)
    if core is None:
        return {"ok": False, "error": "浏览器页面未就绪"}
    storage = str(STATE.get("storage") or (ENV.UserDataFolder if ENV is not None else ""))
    before = _cache_bytes(storage)
    kinds = CoreWebView2BrowsingDataKinds(int(CoreWebView2BrowsingDataKinds.DiskCache)
                                          | int(CoreWebView2BrowsingDataKinds.CacheStorage))
    task = core.Profile.ClearBrowsingDataAsync(kinds)
    _await_task(task, 45.0)
    after = _cache_bytes(storage)
    return {"ok": True, "before_mb": round(before / 1048576.0, 1),
            "after_mb": round(after / 1048576.0, 1),
            "freed_mb": round(max(0, before - after) / 1048576.0, 1),
            "preserved": "Cookie / 登录状态"}


# ---------------------------------------------------------------- 指令分发
def _dispatch(cmd: str, args: dict) -> dict:
    if cmd == "state":
        tab = _active_tab()
        w = {}
        try:
            w = _js_json(STATE_JS) or {}
        except Exception as e:
            _log("读取页面状态失败 " + traceback.format_exc()[-500:])
            w = {"ok": False, "url": tab.get("url", "") if tab else "",
                 "title": tab.get("title", "") if tab else "", "ready": "error",
                 "error": repr(e)}
        return {"ok": True, "window": w, **_tabs_info()}
    if cmd == "open":
        return _ui(lambda: _navigate_active(str(args.get("url") or "")))
    if cmd == "home":
        return _ui(lambda: _navigate_active(HOME_URL))
    if cmd == "panel":
        return _ui(_open_panel_tab)
    if cmd == "clear_cache":
        return _ui(_clear_browser_cache, 60.0)
    if cmd == "new_tab":
        return _ui(lambda: _create_tab(_normalize_url(str(args.get("url") or "")) if args.get("url") else HOME_URL,
                                       bool(args.get("activate", True))))
    if cmd == "close_tab":
        return _ui(lambda: _close_tab_by_id(args.get("id") or ACTIVE_ID))
    if cmd == "switch_tab":
        if "index" in args:
            return _ui(lambda: _activate_index(int(args.get("index") or 0)))
        return _ui(lambda: _activate_by_id(args.get("id") or ACTIVE_ID))
    if cmd == "tabs":
        return _ui(_tabs_info)
    if cmd == "inject":
        return {"ok": True, "result": _js_eval(DOCK_JS)}
    if cmd == "eval":
        return {"ok": True, "result": _js_eval(str(args.get("js") or "null"))}
    if cmd == "pull_shop":
        _pull_click()
        return {"ok": True, "started": True}
    if cmd == "pull_log":
        return {"ok": True, "log": _read_json(PULL_LOG) or {}}
    if cmd == "pick_start":
        return _run_js(PICK_JS) or {"ok": False, "reason": "无返回"}
    if cmd == "pick_state":
        return {"ok": True, "picked": _js_json("window.__xy_picked"),
                "error": _js_eval("window.__xy_pick_error || null")}
    if cmd == "click_xpath":
        js = (f"const __xy_xpath={json.dumps(str(args.get('xpath') or ''))}; "
              f"const __xy_index={int(args.get('index', 0) or 0)}; " + XPATH_CLICK_JS)
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "input_xpath":
        js = (f"const __xy_xpath={json.dumps(str(args.get('xpath') or ''))}; "
              f"const __xy_value={json.dumps(str(args.get('value') or ''))}; "
              f"const __xy_clear={str(bool(args.get('clear', True))).lower()}; "
              f"const __xy_submit={str(bool(args.get('submit', False))).lower()}; " + XPATH_INPUT_JS)
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "click":
        text = str(args.get("text") or "")
        selector = str(args.get("selector") or "")
        js = (f"const __xy_target={json.dumps(text)}; const __xy_selector={json.dumps(selector)}; "
              f"const __xy_index={int(args.get('index', 0) or 0)}; " + CLICK_JS)
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "input":
        text = str(args.get("label") or "")
        selector = str(args.get("selector") or "")
        value = str(args.get("value") or "")
        js = (f"const __xy_target={json.dumps(text)}; const __xy_selector={json.dumps(selector)}; "
              f"const __xy_value={json.dumps(value)}; const __xy_clear={str(bool(args.get('clear', True))).lower()}; "
              f"const __xy_submit={str(bool(args.get('submit', False))).lower()}; " + INPUT_JS)
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "press":
        js = f"const __xy_key={json.dumps(str(args.get('key') or 'enter'))}; " + PRESS_JS
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "text":
        js = (f"const __xy_selector={json.dumps(str(args.get('selector') or 'body'))}; "
              f"const __xy_limit={int(args.get('limit', 20000) or 20000)}; " + TEXT_JS)
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "rows":
        js = f"const __xy_max={int(args.get('max', 50) or 50)}; " + ROWS_JS
        return _run_js(js) or {"ok": False, "reason": "无返回"}
    if cmd == "screenshot":
        path = Path(str(args.get("path") or (RUNTIME / "browser_shot.png")))
        return _capture(path)
    if cmd == "cookies":
        def get_cookies():
            core = _core_of(_active_tab())
            if core is None:
                return {"ok": False, "error": "页面未就绪"}
            url = str(args.get("url") or core.Source or "")
            task = core.CookieManager.GetCookiesAsync(url)
            _await_task(task, 15.0)
            lst = task.Result
            out = []
            for i in range(lst.Count):
                c = lst[i]
                out.append({"name": str(c.Name), "value": str(c.Value),
                            "domain": str(c.Domain), "path": str(c.Path)})
            return {"ok": True, "url": url, "cookies": out}
        return _ui(get_cookies, 20.0)
    if cmd == "upload_files":
        global PENDING_UPLOADS
        files = args.get("files") or []
        if isinstance(files, str):
            files = [files]
        PENDING_UPLOADS = [str(f) for f in files if str(f or "").strip()]
        return {"ok": True, "pending": len(PENDING_UPLOADS), "files": PENDING_UPLOADS}
    if cmd == "downloads":
        return {"ok": True, "downloads": list(DOWNLOAD_LOG)}
    if cmd == "show":
        def show():
            FORM.Show()
            FORM.WindowState = __import__("System.Windows.Forms", fromlist=["FormWindowState"]).FormWindowState.Normal
            hwnd = int(FORM.Handle.ToInt64())
            ctypes.windll.user32.ShowWindow(hwnd, 9)
            ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0043)
            ctypes.windll.user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0043)
            ctypes.windll.user32.BringWindowToTop(hwnd)
            ctypes.windll.user32.SetForegroundWindow(hwnd)
            return {"ok": True, **_tabs_info()}
        return _ui(show, 10.0)
    if cmd == "back":
        def go_back():
            core = _core_of(_active_tab())
            if core is None:
                return {"ok": False, "error": "页面未就绪"}
            if core.CanGoBack:
                core.GoBack()
                return {"ok": True}
            return {"ok": False, "error": "没有可后退的页面"}
        return _ui(go_back)
    if cmd == "forward":
        def go_forward():
            core = _core_of(_active_tab())
            if core is None:
                return {"ok": False, "error": "页面未就绪"}
            if core.CanGoForward:
                core.GoForward()
                return {"ok": True}
            return {"ok": False, "error": "没有可前进的页面"}
        return _ui(go_forward)
    if cmd == "reload":
        def do_reload():
            core = _core_of(_active_tab())
            if core:
                core.Reload()
            return {"ok": True}
        return _ui(do_reload)
    if cmd == "close":
        STATE["closing"] = True

        def bye():
            try:
                FORM.Close()
            except Exception:
                pass

        try:
            FORM.BeginInvoke(Action(bye))
        except Exception:
            pass
        threading.Timer(0.8, lambda: os._exit(0)).start()
        return {"ok": True, "closing": True}
    return {"ok": False, "error": f"未知指令 {cmd}"}


def _command_loop():
    global LAST_ID
    while not STATE["closing"]:
        try:
            data = _read_json(CMD_PATH)
            if data:
                cid = int(data.get("id", -1))
                if cid != LAST_ID:
                    cmd = str(data.get("cmd") or "")
                    args = data.get("args") or {}
                    msg = f"{cid}|{cmd}|" + json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    expect = hmac.new(CMD_TOKEN.encode("utf-8"), msg.encode("utf-8"),
                                      hashlib.sha256).hexdigest() if CMD_TOKEN else ""
                    sig = str(data.get("sig") or "")
                    if CMD_TOKEN and not hmac.compare_digest(sig, expect):
                        _write_json(RESP_PATH, {"id": cid, "time": time.time(),
                                                "ok": False, "error": "浏览器命令鉴权失败"})
                        LAST_ID = cid
                        time.sleep(0.04)
                        continue
                    try:
                        cancel = _read_json(CANCEL_PATH) or {}
                        if int(cancel.get("id", -1)) == cid:
                            _write_json(RESP_PATH, {"id": cid, "time": time.time(),
                                                    "ok": False, "error": "命令已取消（超时）"})
                            LAST_ID = cid
                            time.sleep(0.04)
                            continue
                    except Exception:
                        pass
                    LAST_ID = cid
                    try:
                        res = _dispatch(str(data.get("cmd") or ""), data.get("args") or {})
                    except Exception as e:
                        _log("指令失败 " + traceback.format_exc())
                        res = {"ok": False, "error": str(e), "trace": traceback.format_exc()[-600:]}
                    _write_json(RESP_PATH, {"id": cid, "time": time.time(), **res})
        except Exception:
            _log("指令循环异常 " + traceback.format_exc())
        time.sleep(0.04)


# ---------------------------------------------------------------- UI 构建
def _proxy_server_arg(proxy: str) -> str:
    """校验 host:port，返回 --proxy-server 参数；空/非法返回空串（直连）。"""
    proxy = str(proxy or "").strip()
    if not proxy:
        return ""
    m = re.match(r"^(?:https?://)?([^:/\s]+):(\d{1,5})$", proxy)
    if not m:
        return ""
    host, port = m.group(1), int(m.group(2))
    if not host or not (1 <= port <= 65535):
        return ""
    return f"--proxy-server={host}:{port}"


def _init_app_visuals() -> None:
    """开窗前的 WinForms 视觉样式初始化（全局只能调一次）。"""
    Application.EnableVisualStyles()
    try:
        Application.SetCompatibleTextRenderingDefault(False)
    except Exception:
        pass


def _create_webview_env(proxy: str, storage: str):
    """建 WebView2 环境：GPU 光栅参数 + 固定运行时结构校验 + 失败回落系统运行时。"""
    global ENV
    opts = CoreWebView2EnvironmentOptions()
    # 稳定优先：跟随显示器垂直同步；不做无上限解锁，避免撕裂和高负载
    extra = _proxy_server_arg(proxy)
    # 逐条列表再 join，并统一 90 帧上限（面板高刷时浏览器会跟着跑满）
    _args = [
        "--enable-gpu-rasterization",
        "--enable-zero-copy",
        "--ignore-gpu-blocklist",
        "--enable-accelerated-video-decode",
        "--limit-fps=%d" % int(os.environ.get("XIAOYING_WEB_FPS") or 90),
    ]
    if extra:
        _args.append(extra)
    opts.AdditionalBrowserArguments = " ".join(_args)
    # --webview2-runtime 传进来的目录必须是 <folder>/<版本>/msedgewebview2.exe；
    # 打包里出现过平铺的情况，环境照样建得起来，但每个标签建控制器都抛 0x8000FFFF。
    _rt = str(WEBVIEW2_RUNTIME or "")
    if _rt:
        _ok = False
        try:
            for _ver in Path(_rt).glob("*"):
                if re.match(r"^\d+(\.\d+){3}$", _ver.name) and (_ver / "msedgewebview2.exe").exists():
                    _ok = True
                    break
        except Exception:
            _ok = False
        if not _ok:
            _log(f"忽略不可用的固定运行时（目录结构不对）：{_rt}，改用系统 WebView2")
            _rt = ""

    def _make_env(rt):
        return CoreWebView2Environment.CreateAsync(rt or None, storage, opts)

    env_task = _make_env(_rt)
    try:
        _await_task(env_task, 45.0)
    except Exception as e:
        if not _rt:
            raise
        # 固定版本运行时拉不起浏览器进程时，回落系统 Evergreen 再试一次
        _log(f"固定运行时建环境失败（{e}），改用系统 WebView2 重试")
        _rt = ""
        env_task = _make_env("")
        _await_task(env_task, 45.0)
    ENV = env_task.Result
    STATE["webview2_runtime"] = _rt or "system"
    return ENV


def _create_main_form():
    """主窗口：尺寸/居中/底色，外加深色标题栏与图标。"""
    global FORM
    form = Form()
    FORM = form
    form.Text = "小莹 · 内置浏览器"
    form.Width = 1500
    form.Height = 950
    form.MinimumSize = Size(1100, 700)
    form.StartPosition = FormStartPosition.CenterScreen
    form.BackColor = Color.FromArgb(230, 233, 237)
    form.KeyPreview = True
    # Win10/11 深色标题栏，避免外层系统白条和宇宙内容断层
    try:
        hwnd = int(form.Handle.ToInt64())
        for attr in (20, 19):
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), 4)
    except Exception:
        pass
    try:
        icon_path = APP_DIR / "assets" / "icon.ico"
        if icon_path.exists():
            form.Icon = Icon(str(icon_path))
    except Exception:
        pass
    return form


def _build_shell():
    """三行栅格容器：38 标签栏 / 52 工具栏 / 剩余内容区。"""
    root = TableLayoutPanel()
    root.Dock = DockStyle.Fill
    root.ColumnCount = 1
    root.RowCount = 3
    root.Margin = Padding(0)
    root.Padding = Padding(0)
    from System.Windows.Forms import RowStyle, SizeType
    root.RowStyles.Add(RowStyle(SizeType.Absolute, 38))
    root.RowStyles.Add(RowStyle(SizeType.Absolute, 52))
    root.RowStyles.Add(RowStyle(SizeType.Percent, 100))
    return root


def _build_tab_strip():
    """标签栏：萤 logo、新建按钮、可滚动标签流，宽度变化时重排。"""
    global TAB_STRIP, TAB_PLUS, TABFLOW
    strip = Panel()
    strip.Dock = DockStyle.Fill
    strip.Margin = Padding(0)
    strip.BackColor = Color.FromArgb(247, 248, 250)
    TAB_STRIP = strip

    logo = Label()
    logo.Text = "萤"
    logo.AutoSize = False
    logo.TextAlign = _content_alignment_middle_center()
    logo.Font = Font("Microsoft YaHei UI", 9, FontStyle.Bold)
    logo.ForeColor = Color.White
    logo.BackColor = Color.FromArgb(44, 52, 60)
    logo.Bounds = _rect(7, 4, 30, 29)
    logo.Cursor = Cursors.Hand
    logo.Click += lambda s, e: _navigate_active(HOME_URL)
    strip.Controls.Add(logo)

    plus = Button()
    plus.Text = "+"
    plus.Font = Font("Segoe UI", 14, FontStyle.Bold)
    plus.FlatStyle = FlatStyle.Flat
    plus.FlatAppearance.BorderSize = 0
    plus.BackColor = Color.FromArgb(236, 239, 243)
    plus.ForeColor = Color.FromArgb(44, 52, 60)
    plus.Cursor = Cursors.Hand
    plus.TabStop = False
    try:
        plus.FlatAppearance.MouseOverBackColor = Color.FromArgb(226, 231, 237)
    except Exception:
        pass
    plus.Bounds = _rect(44, 4, 32, 30)
    plus.Click += lambda s, e: _create_tab(HOME_URL, True)
    strip.Controls.Add(plus)
    TAB_PLUS = plus

    flow = FlowLayoutPanel()
    flow.WrapContents = False
    flow.AutoScroll = False
    flow.BackColor = Color.FromArgb(247, 248, 250)
    flow.Padding = Padding(0, 3, 0, 0)
    flow.Margin = Padding(0)
    flow.Bounds = _rect(44, 0, 900, 36)
    strip.Controls.Add(flow)
    TABFLOW = flow

    def layout_strip(_s=None, _e=None):
        w = strip.ClientSize.Width
        flow.Height = strip.ClientSize.Height - 2
        flow.Width = max(100, w - 88)
        _layout_tabs()
    strip.Resize += layout_strip
    layout_strip()
    return strip


def _build_toolbar():
    """工具栏：导航键、地址栏、FastMoss 面板、抓数据、清缓存、设置菜单，按宽度分级收起。"""
    global ADDRESS, RELOAD_BTN, PULL_BTN
    bar = Panel()
    bar.Dock = DockStyle.Fill
    bar.Margin = Padding(0)
    bar.BackColor = Color.FromArgb(255, 255, 255)

    def navbtn(text, tip=None):
        b = Button()
        b.Text = text
        b.Font = Font("Segoe UI Symbol", 13)
        b.FlatStyle = FlatStyle.Flat
        b.FlatAppearance.BorderSize = 0
        b.BackColor = Color.FromArgb(255, 255, 255)
        b.ForeColor = Color.FromArgb(44, 52, 60)
        b.Cursor = Cursors.Hand
        b.TabStop = False
        b.FlatAppearance.MouseOverBackColor = Color.FromArgb(226, 231, 237)
        return b

    back = navbtn("←")
    back.Click += lambda s, e: _dispatch("back", {})
    fwd = navbtn("→")
    fwd.Click += lambda s, e: _dispatch("forward", {})
    reload_b = navbtn("↻")
    reload_b.Click += lambda s, e: (_dispatch("reload", {}), setattr(reload_b, "Text", "×"))
    home_b = navbtn("⌂")
    home_b.Click += lambda s, e: _navigate_active(HOME_URL)
    go = navbtn("→")
    go.Font = Font("Microsoft YaHei UI", 12, FontStyle.Bold)
    go.Click += lambda s, e: _navigate_active(ADDRESS.Text.strip())

    api_b = Button()
    api_b.Text = "FastMoss API"
    api_b.Font = Font("Microsoft YaHei UI", 9)
    api_b.FlatStyle = FlatStyle.Flat
    api_b.FlatAppearance.BorderSize = 1
    api_b.FlatAppearance.BorderColor = Color.FromArgb(44, 52, 60)
    api_b.BackColor = Color.FromArgb(236, 239, 243)
    api_b.ForeColor = Color.FromArgb(44, 52, 60)
    api_b.Cursor = Cursors.Hand
    api_b.TabStop = False
    api_b.Click += lambda s, e: _open_panel_tab()

    pull_b = Button()
    pull_b.Text = "抓取店铺数据"
    pull_b.Font = Font("Microsoft YaHei UI", 9, FontStyle.Bold)
    pull_b.FlatStyle = FlatStyle.Flat
    pull_b.FlatAppearance.BorderSize = 1
    pull_b.FlatAppearance.BorderColor = Color.FromArgb(44, 52, 60)
    pull_b.BackColor = Color.FromArgb(220, 235, 226)
    pull_b.ForeColor = Color.FromArgb(24, 64, 42)
    pull_b.Cursor = Cursors.Hand
    pull_b.TabStop = False
    pull_b.Click += lambda s, e: _pull_click()

    cache_b = Button()
    cache_b.Text = "清理缓存"
    cache_b.Font = Font("Microsoft YaHei UI", 9)
    cache_b.FlatStyle = FlatStyle.Flat
    cache_b.FlatAppearance.BorderSize = 1
    cache_b.FlatAppearance.BorderColor = Color.FromArgb(201, 208, 216)
    cache_b.BackColor = Color.FromArgb(247, 248, 250)
    cache_b.ForeColor = Color.FromArgb(90, 102, 114)
    cache_b.Cursor = Cursors.Hand
    cache_b.TabStop = False
    try:
        cache_b.FlatAppearance.MouseOverBackColor = Color.FromArgb(226, 231, 237)
    except Exception:
        pass

    def ask_clear_cache():
        ok = MessageBox.Show(
            "只清理网页缓存、图片和脚本缓存。\n"
            "不会删除 Cookie，不会退出登录，也不会清空历史记录。\n\n"
            "清理期间浏览器可以继续开着，是否继续？",
            "清理浏览器缓存", MessageBoxButtons.YesNo, MessageBoxIcon.Question)
        if ok != DialogResult.Yes:
            return
        r = _dispatch("clear_cache", {})
        if r.get("ok"):
            freed = r.get("freed_mb", 0)
            MessageBox.Show(f"缓存已清理。\n释放约 {freed} MB。\n\nCookie 和登录状态已保留。",
                            "清理完成", MessageBoxButtons.OK, MessageBoxIcon.Information)
        else:
            MessageBox.Show("清理失败：\n" + str(r.get("error") or r),
                            "清理浏览器缓存", MessageBoxButtons.OK, MessageBoxIcon.Warning)

    cache_b.Click += lambda s, e: ask_clear_cache()

    # 右上角设置菜单：主页 / 清理缓存 / 关于
    settings_b = navbtn("⚙")
    settings_b.Width = 40
    settings_b.TextAlign = _content_alignment_middle_center()
    settings_menu = ContextMenuStrip()
    mi_home = ToolStripMenuItem("回到主页")
    mi_home.Click += lambda s, e: _navigate_active(HOME_URL)
    mi_cache = ToolStripMenuItem("清理缓存…")
    mi_cache.Click += lambda s, e: ask_clear_cache()

    def _about_browser(_s=None, _e=None):
        MessageBox.Show(
            "小莹内置浏览器\n基于 Windows WebView2，不依赖外部 Chrome。\n"
            "登录 Cookie 会持久化保存在本机，登录一次后后续复用。",
            "关于浏览器", MessageBoxButtons.OK, MessageBoxIcon.Information)

    mi_about = ToolStripMenuItem("关于浏览器")
    mi_about.Click += _about_browser
    for mi in (mi_home, mi_cache, mi_about):
        settings_menu.Items.Add(mi)

    def _show_settings_menu(_s=None, _e=None):
        settings_menu.Show(settings_b, Point(0, settings_b.Height))

    settings_b.Click += _show_settings_menu

    addr_box = Panel()
    addr_box.BackColor = Color.FromArgb(236, 239, 243)
    addr_box.BorderStyle = BorderStyle.FixedSingle
    addr_box.Padding = Padding(8, 4, 8, 2)
    address = TextBox()
    address.BorderStyle = getattr(BorderStyle, "None")
    address.Font = Font("Microsoft YaHei UI", 10.5)
    address.BackColor = Color.FromArgb(236, 239, 243)
    address.ForeColor = Color.FromArgb(18, 23, 28)
    address.Dock = DockStyle.Fill
    address.GotFocus += lambda s, e: address.SelectAll()

    def addr_key(s, e):
        if e.KeyCode == __import__("System.Windows.Forms", fromlist=["Keys"]).Keys.Enter:
            _navigate_active(address.Text.strip())
            e.SuppressKeyPress = True
    address.KeyDown += addr_key
    addr_box.Controls.Add(address)
    ADDRESS = address

    for c in (back, fwd, reload_b, home_b, addr_box, go, pull_b, settings_b, cache_b, api_b):
        bar.Controls.Add(c)

    def layout_bar(_s=None, _e=None):
        w = bar.ClientSize.Width
        h = bar.ClientSize.Height
        y = max(6, (h - 34) // 2)
        x = 10
        for b in (back, fwd, reload_b, home_b):
            b.Bounds = _rect(x, y, 34, 34)
            x += 36
        settings_w = 40
        go_w = 34
        addr_x = x + 2
        # 窄窗口时按优先级依次收起次要按钮（清理缓存 → FastMoss），
        # 保证地址框和「抓取店铺数据」永远有位置，不出现压字。
        api_w = 104 if w >= 980 else 0
        cache_w = 90 if w >= 880 else 0
        pull_w = 112 if w >= 760 else 84
        addr_w = max(120, w - addr_x - go_w - 8 - pull_w - 8 - cache_w - 8 - api_w - 8 - settings_w - 20)
        addr_box.Bounds = _rect(addr_x, y, addr_w, 34)
        go.Bounds = _rect(addr_x + addr_w + 8, y, go_w, 34)
        settings_b.Bounds = _rect(w - settings_w - 10, y, settings_w, 34)
        try:
            api_b.Visible = bool(api_w)
            cache_b.Visible = bool(cache_w)
        except Exception:
            pass
        right = w - settings_w - 10
        if api_w:
            right -= api_w + 8
            api_b.Bounds = _rect(right, y, api_w, 34)
        if cache_w:
            right -= cache_w + 8
            cache_b.Bounds = _rect(right, y, cache_w, 34)
        right -= pull_w + 8
        pull_b.Bounds = _rect(right, y, pull_w, 34)
        if not getattr(_pull_click, "_busy", False):
            pull_b.Text = "抓取店铺数据" if pull_w >= 100 else "抓数据"
    bar.Resize += layout_bar
    layout_bar()
    RELOAD_BTN = reload_b
    PULL_BTN = pull_b
    return bar


def _build_content():
    """内容区：标签的 WebView2 容器面板。"""
    global CONTENT
    content = Panel()
    content.Dock = DockStyle.Fill
    content.Margin = Padding(0)
    content.Padding = Padding(0)
    content.BackColor = Color.FromArgb(230, 233, 237)
    CONTENT = content
    return content


def _build_ui(start_url: str, storage: str, proxy: str = "", ua: str = ""):
    """界面装配总编排：环境 → 窗口 → 标签栏 → 工具栏 → 内容区 → 首标签 → 消息循环。"""
    global FORM, ENV, CONTENT, TABFLOW, ADDRESS, RELOAD_BTN, CUSTOM_UA, PULL_BTN
    STATE["storage"] = storage
    CUSTOM_UA = str(ua or "")

    _init_app_visuals()
    ENV = _create_webview_env(proxy, storage)
    form = _create_main_form()
    root = _build_shell()
    strip = _build_tab_strip()
    bar = _build_toolbar()
    content = _build_content()

    root.Controls.Add(strip, 0, 0)
    root.Controls.Add(bar, 0, 1)
    root.Controls.Add(content, 0, 2)
    form.Controls.Add(root)

    form.FormClosed += lambda s, e: STATE.update(closing=True)

    # 首个标签
    _create_tab(start_url or HOME_URL, activate=True)
    _write_json(INFO_PATH, {"pid": os.getpid(), "ready": True, "started": time.time(),
                            "storage": storage, "http_port": STATE["http_port"],
                            "tabs": len(TABS), "version": "3.19.0",
                            "webview2_runtime": WEBVIEW2_RUNTIME or "system"})
    STATE["ready"] = True
    _log("浏览器就绪（原生多标签）")
    threading.Thread(target=_command_loop, daemon=True).start()
    Application.Run(form)




def _ui_main(start_url: str, storage: str, proxy: str = "", ua: str = ""):
    global UI_TID
    UI_TID = threading.get_ident()
    hr = ctypes.windll.ole32.CoInitializeEx(None, 2)
    _log(f"UI 线程 CoInitializeEx={hr}")
    try:
        _build_ui(start_url, storage, proxy, ua)
    except Exception:
        STATE["error"] = str(sys.exc_info()[1])
        _write_json(INFO_PATH, {"pid": os.getpid(), "ready": False, "error": STATE["error"]})
        _log("UI 启动失败 " + traceback.format_exc())
    finally:
        STATE["closing"] = True
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


def main():
    global HOME_URL, PANEL_URL, CMD_TOKEN, WEBVIEW2_RUNTIME
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="xy://home")
    ap.add_argument("--storage", default=str(RUNTIME / "browser_data"))
    ap.add_argument("--token", default="")
    ap.add_argument("--proxy", default="")
    ap.add_argument("--user-agent", default="")
    ap.add_argument("--webview2-runtime", default="")
    args = ap.parse_args()
    CMD_TOKEN = str(args.token or "")
    WEBVIEW2_RUNTIME = str(args.webview2_runtime or "")

    global HOME_URL, PANEL_URL
    RUNTIME.mkdir(parents=True, exist_ok=True)
    Path(args.storage).mkdir(parents=True, exist_ok=True)
    port = _start_http()
    STATE["http_port"] = port
    HOME_URL = f"http://127.0.0.1:{port}/browser_home.html{_ver_query()}"
    PANEL_URL = f"http://127.0.0.1:{port}/fastmoss_api_panel.html{_ver_query()}"
    start_url = _normalize_url(args.url)

    for p in (CMD_PATH, RESP_PATH):
        try:
            p.unlink()
        except Exception:
            pass
    _write_json(INFO_PATH, {"pid": os.getpid(), "ready": False, "started": time.time(),
                            "http_port": port})

    th = threading.Thread(target=_ui_main, args=(start_url, args.storage, args.proxy, args.user_agent), daemon=False)
    th.start()
    th.join()


if __name__ == "__main__":
    main()

