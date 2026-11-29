# -*- coding: utf-8 -*-
"""后台网页抓取：Playwright 无头浏览器，不弹窗。

给小莹用：
- 查抖音热榜 / TikTok 商品页 / 任意公开网页时，直接“后台仓库拿货”，
  不再把浏览器窗口弹到用户面前；
- 只读页面文字，不登录、不破解签名；需要登录的页面会明确返回“需登录”，
  不会假装抓到数据；
- Playwright 不可用时退回 requests + 标准库 HTMLParser（静态页仍可抓）。
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


class _TextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title = ""
        self._in_title = False
        self._skip = 0
        self.links: List[Dict[str, str]] = []
        self._href = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "a":
            self._href = dict(attrs).get("href") or ""

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag == "a":
            self._href = ""

    def handle_data(self, data):
        if self._skip:
            return
        t = _clean(data)
        if not t:
            return
        if self._in_title:
            self.title += t
        self.parts.append(t)
        if self._href and len(self.links) < 80:
            self.links.append({"text": t[:80], "href": self._href})

    def text(self) -> str:
        return "\n".join(self.parts)


def _requests_fallback(url: str, timeout: int, max_chars: int) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={
        "User-Agent": DEFAULT_UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(8_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    html = raw.decode(charset, "ignore")
    p = _TextParser()
    p.feed(html)
    text = p.text()[:max_chars]
    return {"ok": True, "url": url, "final_url": url, "title": _clean(p.title),
            "text": text, "links": p.links[:60], "engine": "requests-fallback",
            "warning": "Playwright 未安装/不可用，只抓到静态 HTML；动态页面可能缺数据"}


def _launch(p, headless: bool):
    """优先用系统 Edge（不用下载 Chromium），没有 Edge 再用 Playwright 自带 Chromium。"""
    last = None
    for kwargs in (
        {"headless": headless, "channel": "msedge",
         "args": ["--disable-blink-features=AutomationControlled", "--no-first-run"]},
        {"headless": headless,
         "args": ["--disable-blink-features=AutomationControlled", "--no-first-run"]},
    ):
        try:
            return p.chromium.launch(**kwargs)
        except Exception as e:
            last = e
    raise last or RuntimeError("没有可用的 Chromium/Edge")


def fetch_text(url: str, *, wait_until: str = "domcontentloaded", wait_after: float = 3.0,
               timeout: int = 35, max_chars: int = 30000, headless: bool = True,
               cookie_file: Optional[str] = None, block_media: bool = True) -> Dict[str, Any]:
    """打开网页并提取正文；不会弹出浏览器窗口。

    返回：ok / title / text / links / final_url / engine / warning
    """
    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "URL 为空"}
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        try:
            return _requests_fallback(url, timeout, max_chars)
        except Exception as e:
            return {"ok": False, "error": f"Playwright 未安装，静态抓取也失败：{e}"}

    browser = None
    ctx = None
    try:
        with sync_playwright() as p:
            browser = _launch(p, headless)
            ctx = browser.new_context(
                user_agent=DEFAULT_UA, locale="zh-CN",
                viewport={"width": 1366, "height": 900},
                extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
            )
            if cookie_file and Path(cookie_file).exists():
                try:
                    cookies = json.loads(Path(cookie_file).read_text(encoding="utf-8"))
                    if isinstance(cookies, list):
                        ctx.add_cookies(cookies)
                except Exception:
                    pass
            page = ctx.new_page()
            if block_media:
                def _route(route):
                    if route.request.resource_type in ("image", "media", "font"):
                        return route.abort()
                    return route.continue_()
                page.route("**/*", _route)
            page.goto(url, wait_until=wait_until, timeout=timeout * 1000)
            if wait_after > 0:
                page.wait_for_timeout(int(wait_after * 1000))
            try:
                page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:
                pass
            title = _clean(page.title())
            text = _clean_block(page.inner_text("body"))[:max_chars]
            links = page.eval_on_selector_all(
                "a[href]", "els => els.slice(0, 80).map(e => ({text:(e.innerText||'').trim().slice(0,80), href:e.href}))")
            final_url = page.url
            low = text[:3000]
            login = any(k in low for k in ("扫码登录", "登录后查看", "请登录", "登录后即可", "验证码"))
            return {"ok": True, "url": url, "final_url": final_url, "title": title,
                    "text": text, "links": links, "engine": "playwright-headless",
                    "need_login": login,
                    "warning": "页面提示需要登录，公开数据可能不完整" if login else ""}
    except Exception as e:
        try:
            return _requests_fallback(url, timeout, max_chars)
        except Exception:
            return {"ok": False, "error": f"后台抓取失败：{e}"}
    finally:
        try:
            if ctx is not None:
                ctx.close()
        except Exception:
            pass
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass


def _clean_block(text: str) -> str:
    """保留段落换行，压缩空行，避免整页变成一行。"""
    lines = [re.sub(r"[ \t\u00a0]+", " ", x).strip() for x in str(text or "").splitlines()]
    out: List[str] = []
    blank = False
    for x in lines:
        if not x:
            if not blank:
                out.append("")
            blank = True
            continue
        blank = False
        out.append(x)
    return "\n".join(out).strip()


def fetch_douyin_hot(limit: int = 20) -> Dict[str, Any]:
    """抖音热榜：后台抓公开热榜页，优先用页面里的词条，不弹前台。"""
    r = fetch_text("https://www.douyin.com/hot", wait_after=5.0, timeout=40, max_chars=60000)
    if not r.get("ok"):
        return r
    text = r.get("text") or ""
    rows = []
    lines = [_clean(x) for x in text.splitlines()]
    # 2026 版抖音热榜正式榜单：标题 + “xxx万热度”，前 3 条不带序号，第 4 条起序号单独一行
    start = -1
    for i, s in enumerate(lines):
        if s == "抖音热榜" and i + 2 < len(lines):
            start = i
    if start >= 0:
        seen = set()
        for i in range(start + 1, len(lines)):
            s = lines[i]
            if "热度" not in s:
                continue
            j = i - 1
            while j > start and (not lines[j] or re.match(r"^[0-9]+$", lines[j])):
                j -= 1
            word = lines[j] if j > start else ""
            if not word or word in seen or len(word) > 80:
                continue
            if word in ("抖音热榜", "抖音热榜规则说明"):
                continue
            seen.add(word)
            rows.append({"序号": str(len(rows) + 1), "热榜词条": word, "热度": s})
            if len(rows) >= max(1, min(50, limit)):
                break
    # 兼容“热点：xxx” + “xxx万人在看”形态
    if not rows:
        for i, s in enumerate(lines):
            m = re.match(r"热点[：:]\s*(.+)", s)
            if not m:
                continue
            word = _clean(m.group(1))
            views = lines[i + 1] if i + 1 < len(lines) and "人在看" in lines[i + 1] else ""
            rows.append({"序号": str(len(rows) + 1), "热榜词条": word[:80], "热度": views})
            if len(rows) >= max(1, min(50, limit)):
                break
    # 兼容旧版“一行一个词条”的热榜页
    if not rows:
        noise = ("登录", "下载", "客户端", "关注", "推荐", "搜索", "发布", "消息", "我的",
                 "抖音", "热榜", "首页", "广告", "关于", "隐私", "条款", "精选", "朋友",
                 "直播", "放映厅", "短剧", "小游戏", "读屏")
        for line in lines:
            s = _clean(line)
            if not (2 <= len(s) <= 60):
                continue
            if any(n == s or (n in s and len(s) < 8) for n in noise):
                continue
            if re.match(r"^[0-9]+$", s) or s.startswith("©") or "ICP" in s:
                continue
            rows.append({"序号": str(len(rows) + 1), "热榜词条": s})
            if len(rows) >= max(1, min(50, limit)):
                break
    return {"ok": bool(rows), "rows": rows, "title": r.get("title"),
            "engine": r.get("engine"), "warning": r.get("warning", ""),
            "message": "" if rows else "后台页面没有解析出热榜词条（可能需要登录）"}


def fetch_douyin_search(keyword: str, limit: int = 20) -> Dict[str, Any]:
    """后台抓抖音搜索视频，不弹浏览器；失败再由调用方回退真实浏览器。"""
    keyword = _clean(keyword)
    if not keyword:
        return {"ok": False, "message": "请给出要搜索的关键词"}
    from urllib.parse import quote
    url = "https://www.douyin.com/search/" + quote(keyword) + "?type=video"
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return {"ok": False, "message": "Playwright 未安装"}
    browser = ctx = None
    try:
        with sync_playwright() as p:
            browser = _launch(p, True)
            ctx = browser.new_context(user_agent=DEFAULT_UA, locale="zh-CN",
                                      viewport={"width": 1366, "height": 900})
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=40000)
            page.wait_for_timeout(4500)
            for _ in range(2):
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(900)
            js = """() => {
              const seen = new Set(); const items = [];
              for (const a of document.querySelectorAll('a[href*="/video/"]')) {
                const href = a.href || ''; if (!href || seen.has(href)) continue;
                let box = a; for (let i=0;i<4 && box;i++) box = box.parentElement;
                const text = ((box && box.innerText) || a.innerText || '').replace(/\\s+/g,' ').trim();
                let author = '';
                const au = box && box.querySelector('a[href*="/user/"]');
                if (au) author = (au.innerText || '').replace(/\\s+/g,' ').trim();
                seen.add(href);
                items.push({href, text, author, title:(a.innerText||'').trim()});
                if (items.length >= 80) break;
              }
              return {title: document.title, items};
            }"""
            data = page.evaluate(js)
            body = page.inner_text("body")[:2500]
            title = _clean(data.get("title") or page.title())
            login = any(k in body for k in ("扫码登录", "登录后查看", "请登录", "验证码"))
            out: List[Dict[str, str]] = []
            for it in (data.get("items") or []):
                text = _clean(it.get("text") or "")
                title2 = _clean(it.get("title") or text.split(" ")[0] if text else "")
                if not (title2 or it.get("href")):
                    continue
                out.append({
                    "序号": str(len(out) + 1),
                    "标题": title2[:160],
                    "作者": _clean(it.get("author") or ""),
                    "链接": _clean(it.get("href") or ""),
                    "点赞": "", "评论": "", "收藏": "", "转发": "",
                    "页面文本": text[:260],
                })
                if len(out) >= max(1, min(60, limit)):
                    break
            return {"ok": bool(out), "rows": out, "title": title,
                    "engine": "playwright-headless",
                    "warning": "页面提示需要登录，结果可能不完整" if login else "",
                    "message": "" if out else "后台页面没有解析出视频卡片（可能需要登录）"}
    except Exception as e:
        return {"ok": False, "message": f"后台搜索失败：{e}"}
    finally:
        try:
            if ctx is not None:
                ctx.close()
            if browser is not None:
                browser.close()
        except Exception:
            pass


def save_text(result: Dict[str, Any], path: str) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text((result.get("title") or "") + "\n\n" + (result.get("text") or ""),
                 encoding="utf-8")
    return str(p)
