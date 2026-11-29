# -*- coding: utf-8 -*-
"""自动登录：检测到没登录时，自动打开登录页、自动点开登录面板，
把二维码 / 手机号验证码直接摆到用户面前，用户扫完码或收验证码，程序自己接着干。

不做的事：不替用户输账号密码、不碰验证码、不模拟扫码。
能自动的是"把门打开"，跨过门必须真人确认——这也是各平台规则要求的。

蜂群配合：打开登录页用一只指针，等待登录态用第二只，面板迟迟不出现时用第三只
回头补点一次登录入口。三只指针同时在跑，日志里按指针编号记录。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, Dict, Optional

from . import mouse_swarm

LOGIN_URL = {
    "fastmoss": "https://www.fastmoss.com/",
    "zhenghe": "https://zhenghedata.com/",
    "feigua": "https://www.feigua.cn/",
}

# 点开登录面板：优先找小尺寸、可见、文字就是"登录"的元素；再按 class 名兜底
_JS_HAS_ENTRY = r"""
(() => {
  const norm = s => (s || '').replace(/\s+/g, '');
  const words = ['登录', '立即登录', '登录/注册', '注册/登录', '去登录', 'Login', 'Signin', 'Log in'];
  const nodes = [...document.querySelectorAll('a,button,span,div,p,li,em')];
  for (const e of nodes) {
    const t = norm(e.innerText);
    if (t && t.length <= 10 && words.some(w => norm(w) === t)) {
      const r = e.getBoundingClientRect();
      if (r.width > 6 && r.height > 6) return 'text';
    }
    const c = (e.className || '').toString().toLowerCase();
    if (c.includes('login') || c.includes('signin')) {
      const r = e.getBoundingClientRect();
      if (r.width > 2 && r.height > 2) return 'class';
    }
  }
  return '';
})()
"""

_JS_CLICK_LOGIN = r"""
(() => {
  const norm = s => (s || '').replace(/\s+/g, '');
  const words = ['登录', '立即登录', '登录/注册', '注册/登录', '登录账号', '去登录',
                 'Log in', 'Login', 'Sign in', 'SIGN IN', 'Signin'];
  const nodes = [...document.querySelectorAll('a,button,span,div,p,li,em')];
  for (const e of nodes) {
    const t = norm(e.innerText);
    if (!t || t.length > 10) continue;
    if (!words.some(w => norm(w) === t)) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) continue;
    if (r.top < -50 || r.left < -50) continue;
    try { e.click(); } catch (err) { continue; }
    // 有些站点只在子 a/button 上绑事件，补一刀
    try {
      const inner = e.querySelector('a,button');
      if (inner) inner.click();
    } catch (err) {}
    return 'clicked:' + t;
  }
  // 文字找不到时按 class 兜底（很多站点登录入口就是个 login / signin 容器）
  for (const e of nodes) {
    const c = (e.className || '').toString().toLowerCase();
    if (!(c.includes('login') || c.includes('signin'))) continue;
    if (c.includes('logout') || c.includes('log-out')) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 8 || r.height < 8 || r.top < 0) continue;
    try { e.click(); return 'clicked-class'; } catch (err) {}
  }
  const link = document.querySelector('a[href*="login"],a[href*="signin"],a[href*="Login"]');
  if (link) { try { link.click(); return 'clicked-link'; } catch (err) {} }
  return 'not-found';
})()
"""


# 判断登录面板长什么样
_JS_PANEL = r"""
(() => {
  const txt = (document.body && document.body.innerText) || '';
  const qr = !!document.querySelector(
    'canvas[class*="qr"],[class*="qrcode"],[class*="qr-code"],img[src*="qr"],svg[class*="qr"]')
    || (/扫码登录|Scan to/.test(txt) && !!document.querySelector('canvas,svg,img'));
  const phone = !!document.querySelector(
    'input[type="tel"],input[placeholder*="手机"],input[placeholder*="手机号"],input[name*="phone"]');
  const code = /验证码|短信|\d{6}/.test(txt);
  return JSON.stringify({qr: qr, phone: phone, code: code,
                         loginWord: /扫码登录|手机号登录|验证码登录|登录|Sign in/i.test(txt)});
})()
"""

# 登录成功特征：出现"退出/个人中心/会员中心/我的"这类只有登录后才有的入口
_JS_LOGGED = r"""
(() => {
  const txt = (document.body && document.body.innerText) || '';
  const out = /退出登录|注销|个人中心|会员中心|我的账号|工作台|控制台|Dashboard|My account|Log out/i.test(txt);
  return JSON.stringify({logged: out});
})()
"""

_RETRY_LOCK = threading.Lock()


def _b():
    from .browser import browser
    return browser()


def _log(fn: Optional[Callable[[str], None]], msg: str) -> None:
    if fn:
        try:
            fn(msg)
        except Exception:
            pass


def login_url(platform: str) -> str:
    return LOGIN_URL.get(platform or "fastmoss", LOGIN_URL["fastmoss"])


def _click_entry(tag: str = "点击登录入口") -> str:
    """点一次登录入口，返回 'clicked:登录' / 'not-found'。"""
    try:
        res = _b().eval(_JS_CLICK_LOGIN)
        return str(res.get("result") or "")
    except Exception as exc:
        return "error:%s" % exc


def _read_panel() -> Dict[str, Any]:
    try:
        return json.loads(str(_b().eval(_JS_PANEL).get("result") or "{}"))
    except Exception:
        return {}


def present_login(platform: str, log: Optional[Callable[[str], None]] = None,
                  timeout: float = 25.0) -> Dict[str, Any]:
    """打开平台登录页 → 自动点开登录面板 → 把窗口摆到最前。

    返回 {ok, stage, message}
    stage: panel / clicked / manual / open-failed
    """
    b = _b()
    url = login_url(platform)
    sw = mouse_swarm.swarm()
    _log(log, "检测到未登录，正在自动打开 %s 登录页…" % (platform or "平台"))
    try:
        with sw.pointer("打开登录页", timeout=15) as p:
            p.record("打开内置浏览器")
            b.ensure(url)
            p.record("浏览器置前")
            b.show()
            p.record("打开 %s" % url)
            r = b.open(url, wait=min(12.0, timeout))
            if not r.get("ok"):
                _log(log, "打开登录页失败：%s" % r.get("error"))
                return {"ok": False, "stage": "open-failed", "message": str(r.get("error") or "")}
            b.wait_for(selector="body", timeout=6)
            # 导航栏要几秒才渲染出来，先等登录入口出现，别急着盲点
            for _ in range(22):
                try:
                    if str(b.eval(_JS_HAS_ENTRY).get("result") or ""):
                        break
                except Exception:
                    pass
                time.sleep(1.0)

            clicked = ""
            for _ in range(4):
                clicked = _click_entry()
                p.record("点击登录入口（%s）" % (clicked or "?"))
                if clicked.startswith("clicked"):
                    break
                time.sleep(2.5)     # 弹窗可能懒加载
            _log(log, "登录入口：%s" % (clicked or "未找到"))

            panel: Dict[str, Any] = {}
            for i in range(10):
                time.sleep(1.1)
                panel = _read_panel()
                if panel.get("qr") or panel.get("phone"):
                    break
                if i == 4 and not clicked.startswith("clicked"):
                    clicked = _click_entry()      # 面板没出，再点一次
                    p.record("二次点击登录入口（%s）" % (clicked or "?"))
    except Exception as exc:
        return {"ok": False, "stage": "open-failed", "message": str(exc)}

    if panel.get("qr") or panel.get("phone"):
        kind = "二维码" if panel.get("qr") else "手机号"
        _log(log, "登录面板已就位（%s），请直接扫码或输手机号。" % kind)
        stage = "panel"
    elif clicked.startswith("clicked"):
        stage = "clicked"
        _log(log, "已点开登录入口，请在浏览器窗口里完成登录。")
    else:
        stage = "manual"
        _log(log, "没自动找到登录按钮，登录页已打开，请手动点一下“登录”。")
    return {"ok": True, "stage": stage, "message": clicked or "", "panel": panel}


def looks_logged_in() -> bool:
    """用页面特征粗判一次（比平台探活略宽，只做轮询辅助）。"""
    try:
        return bool(json.loads(str(_b().eval(_JS_LOGGED).get("result") or "{}")).get("logged"))
    except Exception:
        return False


def wait_login(check: Callable[[], bool], log: Optional[Callable[[str], None]] = None,
               timeout: float = 240.0, poll: float = 3.0,
               on_wait: Optional[Callable[[float], None]] = None,
               retry_every: float = 35.0) -> bool:
    """轮询登录态，成功返回 True。

    期间如果一直没登录、页面特征也显示面板可能被关掉/没弹出，就派一只指针
    回头补点一次登录入口（每 retry_every 秒一次）。
    """
    started = time.time()
    last_retry = started
    with mouse_swarm.swarm().pointer("等待登录", timeout=15) as mon:
        mon.record("开始轮询登录态")
        while time.time() - started < float(timeout):
            try:
                if check():
                    mon.record("检测到已登录")
                    _log(log, "登录成功，继续执行任务。")
                    return True
            except Exception:
                pass
            if time.time() - last_retry >= float(retry_every):
                last_retry = time.time()
                if not _RETRY_LOCK.acquire(blocking=False):
                    pass
                else:
                    try:
                        with mouse_swarm.swarm().pointer("补点登录", timeout=6) as p2:
                            res = _click_entry()
                            p2.record("补点登录入口（%s）" % (res or "?"))
                            if res.startswith("clicked"):
                                _log(log, "登录面板似乎没弹出来，已让第二只指针再点一次登录。")
                    except Exception:
                        pass
                    finally:
                        _RETRY_LOCK.release()
            if on_wait:
                try:
                    on_wait(time.time() - started)
                except Exception:
                    pass
            time.sleep(max(1.0, poll))
    _log(log, "等待登录超时，任务已暂停；登录完成后可点“开始”继续。")
    return False


def ensure_login(platform: str, check: Callable[[], bool],
                 log: Optional[Callable[[str], None]] = None,
                 timeout: float = 240.0,
                 on_present: Optional[Callable[[Dict[str, Any]], None]] = None,
                 on_wait: Optional[Callable[[float], None]] = None) -> Dict[str, Any]:
    """一条龙：已登录就跳过；否则唤起登录面板并等用户完成。"""
    try:
        if check():
            return {"ok": True, "logged": True, "stage": "already"}
    except Exception:
        pass
    info = present_login(platform, log=log)
    if on_present:
        try:
            on_present(info)
        except Exception:
            pass
    if not info.get("ok"):
        return {"ok": False, "logged": False, **info}
    if check():
        return {"ok": True, "logged": True, "stage": info.get("stage"),
                "panel": info.get("panel") or {}}
    ok = wait_login(check, log=log, timeout=timeout, on_wait=on_wait)
    return {"ok": ok, "logged": ok, "stage": info.get("stage"), "panel": info.get("panel") or {}}
