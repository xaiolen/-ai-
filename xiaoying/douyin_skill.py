# -*- coding: utf-8 -*-
"""抖音适配器：用真实浏览器读公开页面，不逆向接口、不破解签名。

原则：
- 只做低频、只读的公开页面查询；
- 页面结构化字段优先，字段缺失留空，不猜 0；
- 截图只用于校验，不保存到磁盘；
- 结果统一整理成表格，交给 OfficeSkill 导出。
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from . import office_skill
from .browser import browser

VIDEO_SELECTOR = 'a[href*="/video/"]'


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _metric(text: str, names: str) -> str:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?\s*[万亿wW]?)\s*(?:" + names + r")", text)
    return _clean(m.group(1)) if m else ""


def parse_video_cards(payload: Any) -> List[Dict[str, str]]:
    """把页面返回的卡片原始字段整理成稳定列；缺失不补 0。"""
    if isinstance(payload, dict):
        raw = payload.get("items") or []
    elif isinstance(payload, list):
        raw = payload
    else:
        raw = []
    out: List[Dict[str, str]] = []
    for i, item in enumerate(raw[:80], 1):
        if not isinstance(item, dict):
            continue
        text = _clean(item.get("text") or item.get("card_text") or "")
        title = _clean(item.get("title") or text.split(" ")[0] if text else "")
        author = _clean(item.get("author") or "")
        link = _clean(item.get("href") or item.get("link") or "")
        if not (title or link):
            continue
        out.append({
            "序号": str(i),
            "标题": title[:160],
            "作者": author,
            "链接": link,
            "点赞": _clean(item.get("likes") or _metric(text, "点赞|赞")),
            "评论": _clean(item.get("comments") or _metric(text, "评论")),
            "收藏": _clean(item.get("collects") or _metric(text, "收藏")),
            "转发": _clean(item.get("shares") or _metric(text, "分享|转发")),
            "页面文本": text[:260],
        })
    return out


def _check_login(b, page_text: str) -> Optional[str]:
    low = (page_text or "")[:2500]
    if any(k in low for k in ("扫码登录", "请登录", "登录后查看更多", "登录后即可搜索",
                              "登录后免费", "验证码登录", "验证码")):
        return "抖音当前需要登录或验证；请先在内置浏览器登录后再试"
    return None


def search_videos(keyword: str, limit: int = 20, scrolls: int = 2) -> Dict[str, Any]:
    """关键词搜视频：优先 Playwright 后台抓取，不弹浏览器；失败再回退真实页面。"""
    keyword = _clean(keyword)
    if not keyword:
        return {"ok": False, "message": "请给出要搜索的关键词"}
    try:
        from .playwright_fetch import fetch_douyin_search
        hr = fetch_douyin_search(keyword, limit=limit)
        if hr.get("ok") and hr.get("rows"):
            return {"ok": True, "keyword": keyword, "rows": hr["rows"],
                    "count": len(hr["rows"]), "warning": hr.get("warning", "")}
        headless_msg = hr.get("message") or ""
    except Exception as e:
        headless_msg = str(e)
    b = browser()
    st = b.ensure()
    if not st.get("ok"):
        return {"ok": False, "message": f"内置浏览器启动失败：{st.get('error') or st}"}
    url = "https://www.douyin.com/search/" + quote(keyword) + "?type=video"
    r = b.open(url, wait=20)
    if not r.get("ok", True):
        return {"ok": False, "message": f"抖音页面打开失败：{r.get('error') or r}"}
    b.wait_for(selector=VIDEO_SELECTOR, timeout=12)
    for _ in range(max(0, min(5, int(scrolls or 0)))):
        b.eval("window.scrollBy(0, Math.max(600, window.innerHeight*0.8)); true")
        time.sleep(1.0)
    js = (
        "(() => {"
        "const seen = new Set(); const items = [];"
        "for (const a of document.querySelectorAll('a[href*=\"/video/\"]')) {"
        "  const href = a.href || ''; if (!href || seen.has(href)) continue;"
        "  let box = a; for (let i=0; i<4 && box; i++) box = box.parentElement;"
        "  const text = ((box && box.innerText) || a.innerText || '').replace(/\\s+/g,' ').trim();"
        "  let author = '';"
        "  const au = box && box.querySelector('a[href*=\"/user/\"]');"
        "  if (au) author = (au.innerText || '').replace(/\\s+/g,' ').trim();"
        "  seen.add(href);"
        "  items.push({href, text, author, title: (a.innerText || '').trim()});"
        "  if (items.length >= 80) break;"
        "}"
        "return {ok: true, title: document.title, items};"
        "})()"
    )
    ev = b.eval(js)
    if not ev.get("ok"):
        return {"ok": False, "message": f"读取抖音页面失败：{ev.get('error') or ev}"}
    payload = ev.get("result") or {}
    rows = parse_video_cards(payload)[:max(1, min(60, int(limit or 20)))]
    # 用页面正文判断登录墙；只取前 500 字，不落盘
    txt = b.text(limit=600)
    login_msg = _check_login(b, str(txt.get("result") or txt.get("text") or ""))
    if login_msg and not rows:
        return {"ok": False, "message": login_msg}
    if not rows:
        return {"ok": False, "message": "没有读到视频卡片；可能是页面改版、登录墙或加载超时。"
                                        + (f"（后台抓取：{headless_msg}）" if headless_msg else "")
                                        + f" 当前页面标题：{(payload or {}).get('title', '')}"}
    return {"ok": True, "keyword": keyword, "rows": rows, "count": len(rows),
            "warning": login_msg or ""}


def hot_topics(limit: int = 20) -> Dict[str, Any]:
    """抖音热榜：优先 Playwright 后台抓取，不弹浏览器；失败再回退真实页面。"""
    try:
        from .playwright_fetch import fetch_douyin_hot
        hr = fetch_douyin_hot(limit=limit)
        if hr.get("ok") and hr.get("rows"):
            return {"ok": True, "rows": hr["rows"], "count": len(hr["rows"]),
                    "source": "playwright-headless", "warning": hr.get("warning", "")}
        headless_msg = hr.get("message") or ""
    except Exception as e:
        headless_msg = str(e)
    b = browser()
    st = b.ensure()
    if not st.get("ok"):
        return {"ok": False, "message": f"内置浏览器启动失败：{st.get('error') or st}"}
    last = ""
    for url in ("https://www.douyin.com/hot", "https://www.douyin.com/hotsearch"):
        r = b.open(url, wait=18)
        if not r.get("ok", True):
            last = str(r.get("error") or r)
            continue
        time.sleep(1.2)
        js = (
            "(() => {const out=[]; const seen=new Set();"
            "document.querySelectorAll('a[href*=\"/hot/\"]').forEach(a => {"
            " const t=(a.innerText||'').replace(/\\s+/g,' ').trim();"
            " const h=a.href||'';"
            " if (!t || seen.has(t)) return; seen.add(t);"
            " let box=a.closest('li') || a.parentElement;"
            " const raw=((box && box.innerText)||'').replace(/\\s+/g,' ').trim();"
            " out.push({title:t, href:h, text:raw.slice(0,120)});"
            "}); return {ok:true, title:document.title, items: out.slice(0,120)};})()"
        )
        ev = b.eval(js)
        payload = ev.get("result") or {} if ev.get("ok") else {}
        items = payload.get("items") or []
        rows = []
        for item in items:
            title = _clean(item.get("title") if isinstance(item, dict) else item)
            if not title:
                continue
            raw = _clean(item.get("text") if isinstance(item, dict) else "")
            heat = ""
            m = re.search(r"([0-9]+(?:\.[0-9]+)?\s*[万亿]?)\s*热度", raw)
            if m:
                heat = _clean(m.group(1))
            rows.append({"序号": str(len(rows) + 1), "热榜词条": title[:120],
                         "热度": heat, "链接": _clean(item.get("href") if isinstance(item, dict) else "")})
            if len(rows) >= max(1, min(50, int(limit or 20))):
                break
        if rows:
            return {"ok": True, "rows": rows, "count": len(rows), "source": url}
        last = f"页面可打开但未读到热榜词条：{payload.get('title', '')}"
    return {"ok": False, "message": last or "抖音热榜读取失败；可能需要登录或页面改版"}


def export_videos(result: Dict[str, Any]) -> Dict[str, Any]:
    rows = result.get("rows") or []
    if not rows:
        return {"ok": False, "message": "没有可导出的视频数据"}
    cols = ["序号", "标题", "作者", "链接", "点赞", "评论", "收藏", "转发", "页面文本"]
    return office_skill.make_xlsx(f"抖音视频_{result.get('keyword', '查询')}", cols, rows,
                                  note="公开页面只读抓取；缺失字段留空，不代表为 0。")


def export_hot(result: Dict[str, Any]) -> Dict[str, Any]:
    rows = result.get("rows") or []
    if not rows:
        return {"ok": False, "message": "没有可导出的热榜数据"}
    return office_skill.make_xlsx("抖音热榜", ["序号", "热榜词条", "热度", "链接"], rows,
                                  note="热榜为查询时页面快照，热度会变化。")
