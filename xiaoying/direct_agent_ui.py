# -*- coding: utf-8 -*-
"""小莹执行台：一句话 -> 能力路由 -> 直接操作 / 生成文件。

这是“通用桌面 Agent”的产品入口，不再让用户先学 RPA 编辑器：
- 能直接生成文件的任务（Excel / Word / 作文）直接生成；
- 能读网页的任务（抖音视频 / 热榜）走真实浏览器；
- 微信等没有接口的桌面软件走 CUA：截图看屏幕 -> 定位 -> 键鼠/粘贴 -> 再校验。
"""
from __future__ import annotations

import queue
import re
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from . import office_skill
from . import douyin_skill
from .agent import Xiaoying
from .ops import Ctx

FAM = "Microsoft YaHei UI"
BG = "#F4F6FA"
CARD = "#FFFFFF"
TEXT = "#101828"
SUB = "#667085"
MUTED = "#98A2B3"
DARK = "#0B1220"


def _has(text: str, *words: str) -> bool:
    return any(w in text for w in words)


# 整段长代码 / 网页 / 动画文件生成特征词；本地 3B 写不出完整可用长代码，不送 CUA。
_CODE_CREATION_WORDS = (
    "html", "svg", "css", "javascript", "代码", "网页文件", "网站", "动画",
    "前端", "脚本", "程序", "xml", "动画效果", "代码块", "小程序",
)
# 真实屏幕操作 / 查询词：命中这些时说明是要操作界面或查资料，仍交给后续路由 / CUA。
_SCREEN_ACTION_WORDS = (
    "打开", "点击", "双击", "右键", "输入", "发送", "发给", "搜索", "搜一下", "查一下",
    "帮我查", "查查", "查询", "下载", "安装", "卸载", "截图", "登录", "进入", "滚动",
    "拖动", "复制", "粘贴", "删除", "关闭窗口", "切换窗口", "打开文件", "资料", "新闻",
    "最新", "热榜", "榜单", "热搜",
)


def _quoted(text: str) -> str:
    for pat in (r"《(.+?)》", r"“(.+?)”", r"\"(.+?)\"", r"「(.+?)」", r"'(.+?)'"):
        m = re.search(pat, text)
        if m:
            return m.group(1).strip()
    return ""


class DirectRouter:
    """把自然语言分到四个能力层，避免所有任务都去点屏幕。"""

    def __init__(self, app, emit: Callable[[str, str], None],
                 confirm: Callable[[str, str], bool], abort: threading.Event):
        self.app = app
        self.cfg = getattr(app, "cfg", {}) or {}
        self.llm = getattr(app, "llm", None)
        self.ocr = getattr(app, "ocr", None)
        self.emit = emit
        self.confirm = confirm
        self.abort = abort

    def _log(self, msg: str, level: str = "info"):
        try:
            self.emit(msg, level)
        except Exception:
            pass

    # ------------------------------------------------------------ 对外入口
    def run(self, text: str) -> Dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "message": "先说一句要做什么"}
        low = text.lower()

        if _has(text, "抖音") and _has(text, "热点", "热榜", "热搜"):
            return self._douyin_hot(text)
        if _has(text, "抖音") and _has(text, "视频", "搜", "查", "数据"):
            return self._douyin_search(text)

        if _has(text, "微信", "wechat"):
            return self._wechat(text)

        if _has(low, "表格", "excel", "xlsx", "数据表", "工作表"):
            return self._spreadsheet(text)

        if _has(text, "作文", "文章", "文档", "word", "字数", "写一篇", "写个"):
            return self._document(text)

        # 生成 HTML / SVG / 代码 / 动画 / 网页文件：不送 CUA 逼视觉模型在动作 JSON 里塞长代码，
        # 本地 3B 写整段长代码必崩（截断/重复/空返回），在这里前置给能力边界说明。
        if self._is_code_creation(text):
            return self._code_creation(text)

        # 查资料 / 搜公开网页：后台无头抓取，不把浏览器弹到用户面前
        if _has(text, "查一下", "帮我查", "搜索", "搜一下", "查查", "网页", "资料", "最新", "新闻"):
            return self._web_lookup(text)

        return self._cua(text)

    def _is_cloud(self) -> bool:
        llm = self.cfg.get("llm") or {}
        if llm.get("require_api_key"):
            return True
        base = str(llm.get("base_url") or "").lower()
        return not any(x in base for x in ("127.0.0.1", "localhost", "::1"))

    def _is_code_creation(self, text: str) -> bool:
        low = text.lower()
        if not any(w in low for w in _CODE_CREATION_WORDS):
            return False
        # 同时是真实屏幕操作（打开网页 / 点击 / 发送…）时，仍交给后续路由 / CUA。
        return not any(w in text for w in _SCREEN_ACTION_WORDS)

    def _code_creation(self, text: str) -> Dict[str, Any]:
        self._log("识别为长代码 / 网页 / 动画生成，不走屏幕操作流程", "step")
        if self._is_cloud():
            msg = ("已识别为生成 HTML/SVG/代码/动画文件。当前执行台只内置了表格、文档、作文的"
                   "确定性生成；长代码文件请把需求描述清楚后交给云端强模型生成，需要的话我可以先帮你拆解步骤。")
        else:
            msg = ("这类整段 HTML/SVG/代码/动画文件需要长代码生成能力，本机搭载的 3B 本地模型"
                   "写不出完整可用的长代码（容易中途截断或重复），所以没有把它送进屏幕操作流程。\n"
                   "你可以：1) 在设置页切换到云端强模型档位并填好 API Key；"
                   "2) 把需求拆成简短的操作或问答，我先帮你规划步骤；"
                   "3) 长代码文件建议在外部强模型里生成后，再把成品发到本机使用。")
        return {"ok": False, "message": msg}

    def _web_lookup(self, text: str) -> Dict[str, Any]:
        from . import playwright_fetch
        m = re.search(r"https?://[^\s，。]+", text)
        q = ""
        if m:
            url = m.group(0).rstrip("，。")
        else:
            now = datetime.now()
            is_news = bool(_has(text, "新闻", "最新", "今天", "今日", "热点"))
            q = re.sub(r"帮我|请|查一下|查查|搜索|搜一下|网页|资料|最新|新闻|一下|看看|告诉我|是什么|怎么样",
                       " ", text)
            # “今天/最新”必须落到具体日期，否则搜索引擎会返回陈年旧闻。
            q = q.replace("今天", now.strftime("%Y年%m月%d日")).replace(
                "今日", now.strftime("%Y年%m月%d日")).replace("最新", now.strftime("%Y年%m月"))
            q = re.sub(r"\s+", " ", q).strip(" ，,。:：")
            if not q:
                return {"ok": False, "message": "要查什么？给我关键词或网址。"}
            if is_news and not re.search(r"20\d{2}", q):
                q += " " + now.strftime("%Y年%m月%d日") + " 新闻"
            # 中文用百度：它的“总结全网”正文块可直接摘给用户；必应国内版正文常被前端渲染挡住。
            url = ("https://www.baidu.com/s?wd=" + quote(q)
                   if re.search(r"[\u4e00-\u9fff]", q)
                   else "https://www.bing.com/search?q=" + quote(q))
            self._log(f"后台搜索：{q}", "step")
        r = playwright_fetch.fetch_text(url, wait_after=2.0, timeout=28, max_chars=20000)
        if not r.get("ok") and not m:
            # 必应偶发超时，自动退回百度，别直接把“失败”丢给用户。
            self._log(f"搜索抓取失败，改用备用引擎：{r.get('error')}", "warn")
            url = "https://www.baidu.com/s?wd=" + quote(q)
            r = playwright_fetch.fetch_text(url, wait_after=2.0, timeout=28, max_chars=20000)
        if not r.get("ok"):
            return {"ok": False, "message": str(r.get("error") or "网页抓取失败")}
        text_body = r.get("text") or ""
        # 先把“查到了什么”直接还给用户，不让 3B 小模型在 6000 字正文上慢慢总结；
        # 需要深度分析时用户可以说“总结一下/分析下”，再走对话模型。
        links: List[Dict[str, Any]] = []
        is_baidu = "baidu.com" in url
        for x in (r.get("links") or []):
            href = str((x or {}).get("href") or "")
            title = str((x or {}).get("text") or "").strip()
            # 百度侧栏热搜不是搜索结果，别混进“相关链接”
            if is_baidu and "baidu.com/link?url=" not in href:
                continue
            if href.startswith("http") and title and len(title) >= 6:
                if href not in {y.get("href") for y in links}:
                    links.append({"text": title[:100], "href": href})
        lines = [x.strip() for x in text_body.splitlines() if x.strip()]
        skip = ("Bing", "微软", "登录", "搜索", "网页", "图片", "视频", "地图", "广告",
                "隐私", "条款", "Copilot", "必应", "反馈", "更多", "下一页", "上一页")
        # 只保留和查询词相关的行：百度“总结全网”里常混进热搜八卦，
        # 不按关键词过滤会把“谷爱凌/中考”这种无关内容当成搜索结果。
        base_terms = [w for w in re.split(r"[^\u4e00-\u9fffA-Za-z0-9]+", q)
                      if len(w) >= 2 and not re.fullmatch(r"20\d{2}年?|新闻|最新|今天|今日", w)]
        # 中文查询常连成一串（如“马来西亚汽车用品”），拆成 2~4 字片段，
        # 避免整串匹配不到、又不会把“美国/中国”这类无关热搜放进来。
        terms: List[str] = []
        for t in base_terms:
            terms.append(t)
            if re.fullmatch(r"[\u4e00-\u9fff]+", t) and len(t) >= 4:
                for n in (4, 3, 2):
                    terms.extend(t[i:i + n] for i in range(0, len(t) - n + 1))

        def relevant(line: str) -> bool:
            if not terms:
                return True
            return any(t in line for t in terms)

        # 百度会在结果顶部给一段“总结全网 N 篇结果”的正文；直接摘这段，
        # 比丢给 3B 模型慢慢总结快得多，也保留来源数字。
        excerpt = ""
        for i, line in enumerate(lines):
            if line.startswith("总结全网"):
                block = []
                for x in lines[i + 1:]:
                    if any(k in x for k in ("展开剩余", "内容由AI生成", "大家还在搜",
                                             "长按识别", "以上内容均由AI生成")):
                        break
                    if len(x) >= 2 and relevant(x):
                        block.append(x)
                    if sum(len(y) for y in block) >= 2200:
                        break
                excerpt = "\n".join(block).strip()
                break
        if not excerpt:
            excerpt = "\n".join([x for x in lines
                                 if 12 <= len(x) <= 220 and not any(k in x for k in skip)
                                 and relevant(x)][:12])
        out = [f"我查到的公开结果（关键词：{q or '直接网页'}；来源：网页搜索）："]
        if excerpt:
            out += [excerpt]
        elif links:
            out += [f"{i + 1}. {x['text']}" for i, x in enumerate(links[:8])]
        if links:
            out += ["", "相关链接："]
            out += [f"- {x['text']}" for x in links[:6] if x['text']]
        if not excerpt and not links:
            out += ["没有摘到可用正文，可能被网站风控或页面需要登录；可以给我具体网址再试。"]
        summary = "\n".join(out).strip()

        p = playwright_fetch.save_text(r, str(
            (Path("runtime") / "web" / (time.strftime("%Y%m%d-%H%M%S") + ".txt"))))
        self._log(f"已后台抓取：{r.get('title')}（{r.get('engine')}）", "ok")
        return {"ok": True, "message": summary or "页面没有可读文字。",
                "files": [p], "title": r.get("title"), "url": r.get("final_url"),
                "engine": r.get("engine")}

    # ------------------------------------------------------------ 抖音
    def _douyin_search(self, text: str) -> Dict[str, Any]:
        kw = _quoted(text)
        if not kw:
            m = re.search(r"(?:搜索?|查询?|查一下|搜一下|找)\s*[：:]?\s*(.+)$", text)
            if m:
                kw = m.group(1).strip()
        if not kw:
            kw = re.sub(r"抖音|搜索?|查询?|视频|数据|一下|帮我|给我|看看|查|找", " ", text).strip()
        kw = re.sub(r"\s+", " ", kw).strip(" ，,。:：")
        n = 20
        m = re.search(r"(\d+)\s*(?:条|个|支)", text)
        if m:
            n = max(1, min(60, int(m.group(1))))
        self._log(f"抖音搜索：{kw or '（空）'}，目标 {n} 条", "step")
        r = douyin_skill.search_videos(kw, limit=n)
        if not r.get("ok"):
            return r
        rows = r.get("rows") or []
        for row in rows[:8]:
            self._log(f"{row.get('序号')}. {row.get('标题')}  {row.get('作者')}", "info")
        f = douyin_skill.export_videos(r)
        msg = f"抖音搜索完成：{len(rows)} 条，已导出表格。"
        if r.get("warning"):
            msg += "\n" + str(r["warning"])
        if not f.get("ok"):
            msg += f"\n导出失败：{f.get('message')}"
        return {"ok": True, "message": msg, "files": [f.get("path")] if f.get("path") else [],
                "rows": rows}

    def _douyin_hot(self, text: str) -> Dict[str, Any]:
        n = 20
        m = re.search(r"(\d+)\s*(?:条|个)", text)
        if m:
            n = max(1, min(50, int(m.group(1))))
        self._log(f"读取抖音热榜，目标 {n} 条", "step")
        r = douyin_skill.hot_topics(limit=n)
        if not r.get("ok"):
            return r
        rows = r.get("rows") or []
        for row in rows[:10]:
            self._log(f"{row.get('序号')}. {row.get('热榜词条')}", "info")
        f = douyin_skill.export_hot(r)
        top = "\n".join(
            f"{row.get('序号')}. {row.get('热榜词条')}" + (f"（{row.get('热度')}）" if row.get("热度") else "")
            for row in rows[:10]
        )
        msg = f"抖音热榜读取完成：{len(rows)} 条（后台无头抓取，没弹浏览器）。"
        if top:
            msg += "\n" + top
        if len(rows) > 10:
            msg += f"\n……完整 {len(rows)} 条已导出表格。"
        return {"ok": True, "message": msg,
                "files": [f.get("path")] if f.get("path") else [], "rows": rows}

    # ------------------------------------------------------------ 表格
    def _spreadsheet(self, text: str) -> Dict[str, Any]:
        title = _quoted(text) or "新建数据表"
        cols = []
        m = re.search(r"(?:字段|表头|列)[：:]\s*(.+)$", text)
        if m:
            cols = [c.strip() for c in re.split(r"[,，、;；|]", m.group(1)) if c.strip()]
        if not cols:
            # 从“做一张表，包含商品、价格、销量”里取字段
            m2 = re.search(r"(?:包含|有|列是|字段是)(.+)$", text)
            if m2:
                cols = [c.strip() for c in re.split(r"[,，、;；|和]", m2.group(1)) if c.strip()]
        cols = cols[:12] or ["项目", "内容", "备注"]
        rows: list = []
        # 千行级表格不在聊天框里逐条造，留空模板由用户后续填充/导入
        f = office_skill.make_xlsx(title, cols, rows,
                                   note="这是可直接使用的空表模板；需要填入数据可把数据发给我，或直接粘贴到表里。")
        self._log(f"已生成表格：{f.get('path')}", "ok")
        return {"ok": True, "message": f"表格已生成，字段 {len(cols)} 列。", "files": [f.get("path")]}

    # ------------------------------------------------------------ 文档 / 作文
    def _document(self, text: str) -> Dict[str, Any]:
        title = _quoted(text) or "小莹文档"
        m = re.search(r"题目\s*[：:]\s*(.+)$", text)
        if m:
            title = m.group(1).strip()
        else:
            m = re.search(r"题目\s*(.+)$", text)
            if m:
                title = m.group(1).strip(" ，,。:：")
        chars = 1000
        m = re.search(r"(\d+)\s*字", text)
        if m:
            chars = max(300, min(5000, int(m.group(1))))
        is_essay = _has(text, "作文", "文章", "字数", "写一篇")
        if is_essay:
            self._log(f"开始写作：{title}，目标 {chars} 字", "step")
            try:
                f = office_skill.essay(self.llm, title, chars, requirements=text)
            except Exception as e:
                return {"ok": False, "message": f"写作失败：{e}"}
            self._log(f"完成：{f.get('actual_chars')} 字 -> {f.get('path')}", "ok")
            return {"ok": True, "message": f"作文已生成：{f.get('actual_chars')} 字。",
                    "files": [f.get("path")]}
        # 普通文档：有模型就写正文，没有模型就给结构化空文档
        body = ""
        if self.llm is not None and getattr(self.llm, "ready", False):
            try:
                try:
                    from . import memory_store
                    # 本地 UI 入口：偏好 + 相关经验段一起注入。
                    _mem = memory_store.get_memory().segment(query=text, limit=4)
                except Exception:
                    _mem = ""
                _sys = "你是中文办公写作助手，直接输出可放进 Word 的正文，不要解释。"
                if _mem:
                    _sys += "\n" + _mem
                body = self.llm.chat([
                    {"role": "system", "content": _sys},
                    {"role": "user", "content": text},
                ], max_tokens=1500)
            except Exception as e:
                self._log(f"模型写作失败，改为空文档：{e}", "warn")
        f = office_skill.make_docx(title, body or "（在这里填写正文）")
        return {"ok": True, "message": "文档已生成。", "files": [f.get("path")]}

    # ------------------------------------------------------------ 微信
    def _wechat(self, text: str) -> Dict[str, Any]:
        contact = ""
        m = re.search(r"(?:给|向|发给)\s*[「“\"']?(.+?)[」”\"']?\s*(?:发|发送|说|留言)", text)
        if m:
            contact = m.group(1).strip()
        if not contact:
            contact = "文件传输助手"
        msg = ""
        # 先取联系人后面的冒号内容，避免把“发送”本身当成内容
        m = re.search(r"[：:]\s*(.+)$", text, re.S)
        if m:
            msg = m.group(1).strip()
        else:
            m = re.search(r"(?:发送|发|说|留言)\s*(?:一条|个)?(?:消息)?\s+(.+)$", text, re.S)
            if m:
                msg = m.group(1).strip()
        msg = msg or text
        if not self.confirm("微信发送确认",
                            f"将操作微信，向「{contact}」发送：\n\n{msg[:200]}\n\n"
                            "发送前小莹会核对聊天标题；确认继续？"):
            return {"ok": False, "message": "已取消微信发送。"}
        instruction = (
            f"打开微信，搜索并进入联系人「{contact}」的聊天窗口。"
            f"在输入框里输入以下内容并发送：{msg}。"
            "发送前必须确认聊天标题与联系人一致；如果找不到联系人或标题不一致，停下来告诉我，不要发给错误的人。"
        )
        self._log("微信任务转 CUA：看屏幕、定位聊天、粘贴、核对、发送", "step")
        return self._cua(instruction, max_steps=14)

    # ------------------------------------------------------------ 通用 CUA
    def _cua(self, instruction: str, max_steps: int = 12) -> Dict[str, Any]:
        if self.llm is None or not getattr(self.llm, "ready", False):
            return {"ok": False, "message": "这个任务需要看屏幕并操作界面，请先在设置里配置可用的大模型。"}
        self._log("进入直控模式：截图 -> 决策 -> 操作 -> 再校验（截图只在内存）", "step")
        ctx = Ctx(self.cfg, self.llm, self.ocr,
                  log=lambda m, level="info": self.emit(m, level),
                  confirm=lambda title, prompt: self.confirm(title, prompt),
                  abort=self.abort)
        agent = Xiaoying(ctx, on_event=lambda m, level="info": self.emit(m, level))
        r = agent.run(instruction, max_steps=max_steps)
        if r.get("need_confirm"):
            r["message"] = str(r.get("message") or "需要确认后继续")
        return r


class DirectAgentWindow(tk.Toplevel):
    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.title("小莹 · 执行台")
        self.geometry("980x760")
        self.minsize(760, 560)
        self.configure(bg=BG)
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.worker: Optional[threading.Thread] = None
        self.abort = threading.Event()
        self._last_files: list[str] = []
        self._build()
        self.after(80, self._poll)

    # ------------------------------------------------------------ UI
    def _build(self):
        top = tk.Frame(self, bg=CARD, height=92)
        top.pack(fill="x")
        top.pack_propagate(False)
        tk.Label(top, text="小莹执行台", bg=CARD, fg=TEXT,
                 font=(FAM, 18, "bold")).pack(side="left", padx=(24, 8), pady=(18, 0), anchor="n")
        tk.Label(top, text="一句话，直接看屏幕 / 操作界面 / 生成文件", bg=CARD, fg=SUB,
                 font=(FAM, 10)).pack(side="left", pady=(25, 0), anchor="n")
        tk.Label(top, text="截图只在内存，不落盘", bg=CARD, fg="#067647",
                 font=(FAM, 9, "bold")).pack(side="right", padx=24, pady=(20, 0), anchor="n")

        chips = tk.Frame(self, bg=BG)
        chips.pack(fill="x", padx=20, pady=(10, 4))
        examples = [
            ("抖音热榜", "查抖音热榜前 20 条"),
            ("抖音搜视频", "在抖音搜索“马来西亚 汽车用品”，抓 20 条视频"),
            ("写 1000 字", "写一篇 1000 字作文，题目：我的跨境电商一年"),
            ("做表格", "做一张数据表，字段：商品、平台、国家、售价、销量、备注"),
            ("微信发送", "给文件传输助手发送：小莹执行台测试消息"),
        ]
        for label, cmd in examples:
            b = tk.Button(chips, text=label, command=lambda c=cmd: self._fill(c),
                          bg="#FFFFFF", fg="#344054", relief="flat", bd=0,
                          font=(FAM, 9), padx=10, pady=5, cursor="hand2",
                          activebackground="#EEF2F6")
            b.pack(side="left", padx=(0, 8))

        body = tk.Frame(self, bg=BG)
        # 先建控件、最后 pack：保证输入区固定在底部，不被日志区挤掉
        self.log = tk.Text(body, bg="#FFFFFF", fg="#344054", relief="flat", bd=0,
                           font=(FAM, 10), wrap="word", padx=16, pady=12,
                           state="disabled", spacing1=3, spacing3=3)
        self.log.pack(fill="both", expand=True)
        self.log.tag_configure("step", foreground="#175CD3", font=(FAM, 10, "bold"))
        self.log.tag_configure("ok", foreground="#067647", font=(FAM, 10, "bold"))
        self.log.tag_configure("warn", foreground="#B54708")
        self.log.tag_configure("error", foreground="#B42318")
        self.log.tag_configure("ai", foreground="#6941C6")
        self.log.tag_configure("info", foreground="#475467")

        self.result = tk.Frame(body, bg="#FFFFFF")
        self.result.pack(fill="x", pady=(6, 0))

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=20, pady=(0, 16))
        self.entry = tk.Text(bottom, height=3, bg="#FFFFFF", fg=TEXT, relief="flat", bd=0,
                             font=(FAM, 10), wrap="word", padx=12, pady=10,
                             insertbackground=DARK)
        self.entry.pack(side="left", fill="both", expand=True)
        self.entry.bind("<Control-Return>", lambda e: (self._start(), "break")[1])
        self.entry.insert("1.0", "查抖音热榜前 20 条")
        side = tk.Frame(bottom, bg=BG)
        side.pack(side="left", padx=(10, 0))
        self.btn_run = tk.Button(side, text="执行  Ctrl+Enter", command=self._start,
                                 bg=DARK, fg="#FFFFFF", relief="flat", bd=0,
                                 font=(FAM, 10, "bold"), padx=18, pady=12, cursor="hand2")
        self.btn_run.pack(fill="x")
        self.btn_stop = tk.Button(side, text="停止", command=self._stop,
                                  bg="#FFFFFF", fg="#344054", relief="flat", bd=0,
                                  font=(FAM, 9), padx=18, pady=6, cursor="hand2",
                                  highlightthickness=1, highlightbackground="#D0D5DD")
        self.btn_stop.pack(fill="x", pady=(6, 0))
        self.status = tk.Label(self, text="就绪", bg=BG, fg=MUTED, font=(FAM, 9), anchor="w")
        self.status.pack(side="bottom", fill="x", padx=24, pady=(0, 8))
        body.pack(fill="both", expand=True, padx=20, pady=(4, 10))

    def _fill(self, cmd: str):
        self.entry.delete("1.0", "end")
        self.entry.insert("1.0", cmd)
        self.entry.focus_set()

    # ------------------------------------------------------------ 执行
    def _start(self):
        if self.worker and self.worker.is_alive():
            return
        text = self.entry.get("1.0", "end").strip()
        if not text:
            return
        self.abort.clear()
        self._clear_result()
        self._log("你：" + text, "step")
        self.status.configure(text="执行中…", fg="#175CD3")
        self.btn_run.configure(state="disabled", bg="#98A2B3")
        router = DirectRouter(self.app, self._emit_thread, self._confirm_from_thread, self.abort)
        self.worker = threading.Thread(target=self._run_worker, args=(router, text), daemon=True)
        self.worker.start()

    def _run_worker(self, router: DirectRouter, text: str):
        try:
            r = router.run(text)
            self.q.put(("done", r))
        except Exception as e:
            self.q.put(("done", {"ok": False, "message": f"执行失败：{e}"}))

    def _stop(self):
        self.abort.set()
        self.status.configure(text="已请求停止", fg="#B54708")
        self._log("已请求停止；当前动作执行完后退出。", "warn")

    # ------------------------------------------------------------ 线程通信
    def _emit_thread(self, msg: str, level: str = "info"):
        self.q.put(("log", msg, level))

    def _log(self, msg: str, level: str = "info"):
        self.log.configure(state="normal")
        self.log.insert("end", str(msg) + "\n", level if level in ("step", "ok", "warn", "error", "ai", "info") else "info")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _confirm_from_thread(self, title: str, prompt: str) -> bool:
        ans: Dict[str, bool] = {}
        ev = threading.Event()
        self.q.put(("confirm", title, prompt, ans, ev))
        ev.wait(180)
        return bool(ans.get("ok"))

    def _poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._log(item[1], item[2])
                elif kind == "done":
                    self._finish(item[1])
                elif kind == "confirm":
                    _, title, prompt, ans, ev = item
                    try:
                        ans["ok"] = messagebox.askyesno(title, prompt, parent=self)
                    except Exception:
                        ans["ok"] = False
                    ev.set()
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _finish(self, r: Dict[str, Any]):
        self.btn_run.configure(state="normal", bg=DARK)
        ok = bool(r.get("ok"))
        self.status.configure(text="完成" if ok else "未完成", fg="#067647" if ok else "#B42318")
        self._log(("完成：" if ok else "未完成：") + str(r.get("message") or ""), "ok" if ok else "error")
        files = [p for p in (r.get("files") or []) if p]
        if files:
            self._show_files(files)
        elif isinstance(r.get("steps"), list) and r["steps"]:
            self._log(f"共执行 {len(r['steps'])} 个动作。", "info")

    def _clear_result(self):
        for w in self.result.winfo_children():
            w.destroy()
        self._last_files = []

    def _show_files(self, files: list[str]):
        self._last_files = files
        head = tk.Frame(self.result, bg="#FFFFFF")
        head.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(head, text="生成文件", bg="#FFFFFF", fg=TEXT,
                 font=(FAM, 10, "bold")).pack(side="left")
        tk.Button(head, text="打开输出目录", command=lambda: office_skill.open_path(str(office_skill.OUT_DIR)),
                  bg="#F2F4F7", fg="#344054", relief="flat", bd=0, font=(FAM, 9),
                  padx=10, pady=3, cursor="hand2").pack(side="right")
        for p in files:
            row = tk.Frame(self.result, bg="#FFFFFF")
            row.pack(fill="x", padx=12, pady=2)
            tk.Label(row, text=p, bg="#FFFFFF", fg="#475467", font=(FAM, 9),
                     anchor="w").pack(side="left", fill="x", expand=True)
            tk.Button(row, text="打开", command=lambda x=p: office_skill.open_path(x),
                      bg="#FFFFFF", fg="#175CD3", relief="flat", bd=0, font=(FAM, 9, "bold"),
                      padx=8, cursor="hand2").pack(side="right")


def open_direct_agent(app, parent=None):
    win = getattr(app, "_direct_window", None)
    try:
        if win is not None and win.winfo_exists():
            win.deiconify()
            win.lift()
            win.focus_force()
            return win
    except Exception:
        pass
    win = DirectAgentWindow(app, parent=parent)
    try:
        app._direct_window = win
    except Exception:
        pass
    return win
