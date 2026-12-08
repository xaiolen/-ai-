# -*- coding: utf-8 -*-
"""郑和商品详情页的「眼睛」：只用 DOM 读数，不靠猜、不靠导出文件。

为什么单独一个模块
------------------
详情页是老版 Vue + Ant Design，数字全在可见文本和 <table> 里；
销售趋势虽然是 ECharts canvas（``window.echarts`` 根本没挂到全局，
拿不到实例），但图上有个「查看表格」开关，点开就是一张 9 列日表 ——
那才是所见即所得，比从 canvas 里抠像素靠谱。

所以这里的三件事：
1. 打开详情页，把「商品概览 / 销售分析 / 投流分析 / 商品评论」逐块点开；
2. 每一块用**表头签名**认表（日期+曝光量=趋势表，来源+占比+销量=带货构成…），
   认不出就记一笔「没认出来」，绝不按列序硬套；
3. 每一块读没读到、是不是被降级成「预览」，全部记进 ``marks``，
   上层据此判断这条数据可信到什么程度。

只做读数。写库由调用方决定。
"""
import json
import os
import re
import time
from typing import Any, Dict, List, Optional


def say_swallow(tag: str, exc: BaseException) -> None:
    """静默失败也要留痕：统一走 swallow 记账，查问题时能看到是哪一步。"""
    try:
        from . import swallow as _sw
    except ImportError:
        return
    try:
        _sw.note(tag, exc)
    except (AttributeError, TypeError):
        return

# 概览卡片上的 8 个指标（顺序无关，按标签认）
CARD_LABELS = ("销量", "销售额", "最低售价", "曝光量", "转化率",
               "关联达人", "关联视频", "关联直播")

# 页签名 → 点开后才有的内容
TABS = ("销售分析", "投流分析", "关联达人", "关联视频", "关联直播", "商品评论")

_RE_NUM = re.compile(r"-?[0-9][0-9,]*(?:\.[0-9]+)?")
_RE_CN = re.compile(r"(-?[0-9][0-9,]*(?:\.[0-9]+)?)\s*([万亿])?")
_RE_DATE = re.compile(r"(20[0-9]{2}-[0-9]{2}-[0-9]{2})")
_RE_WINDOW = re.compile(r"(20[0-9]{2}-[0-9]{2}-[0-9]{2})\s*[~～-]\s*(20[0-9]{2}-[0-9]{2}-[0-9]{2})")
_RE_PAIR = re.compile(r"([0-9][0-9,.]*[万亿]?)\s*/\s*([0-9][0-9,.]*[万亿]?)")

# 表头签名 → 语义。顺序有意义：先认最特殊的。
TABLE_SIGS = (
    ("trend", ("日期", "曝光量")),
    ("ads", ("广告信息",)),
    ("reviews", ("评论内容",)),
    ("creators", ("达人信息",)),
    ("videos", ("视频信息",)),
    ("lives", ("直播信息",)),
    ("split", ("来源", "占比", "销量")),
)

JS_SNAPSHOT = r"""
(() => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const out = {url: location.href, title: document.title, tables: [], lines: [], tabs: [],
               skeleton: false, iframes: 0, shadow: 0};
  // 0) 页签清单：必须在点任何页签之前读，点完之后页签条会变窄，读到的就不全了
  out.tabs = [...document.querySelectorAll('.ant-tabs-tab')]
    .map(t => clean(t.innerText)).filter(Boolean);
  // 1) 正文行：概览卡片是「标签一行、值一行」，按行读最稳
  const raw = String(document.body.innerText || '').split('\n').map(clean).filter(Boolean);
  out.lines = raw.slice(0, 1200);
  // 2) 表格：主文档 + 开放 shadow root + 同源 iframe，三种都要扫到
  const roots = [document];
  const walkShadow = (node) => {
    const all = node.querySelectorAll ? node.querySelectorAll('*') : [];
    all.forEach((el) => {
      if (el.shadowRoot) { out.shadow += 1; roots.push(el.shadowRoot); walkShadow(el.shadowRoot); }
    });
  };
  try { walkShadow(document); } catch (e) {}
  [...document.querySelectorAll('iframe')].forEach((f) => {
    try {
      const d = f.contentDocument;
      if (d && d.body) { out.iframes += 1; roots.push(d); }
    } catch (e) {}   // 跨域 iframe 读不到是正常的，不算失败
  });
  const seen = new Set();
  roots.forEach((root) => {
    (root.querySelectorAll ? root.querySelectorAll('table') : []).forEach((t) => {
      if (seen.has(t)) return;
      seen.add(t);
      const trs = [...t.querySelectorAll('tr')];
      if (!trs.length) return;
      const head = [...trs[0].querySelectorAll('th,td')].map(d => clean(d.innerText));
      if (!head.length) return;
      // 虚拟列表最多渲染几十行，这里放宽到 200，滚动分段再补
      const rows = trs.slice(1, 201).map(tr =>
        [...tr.querySelectorAll('td')].map(d => clean(d.innerText)));
      out.tables.push({head: head, rows: rows.filter(r => r.some(c => c))});
    });
  });
  // 3) 降级信号：付费墙/未登录时整块被换成「预览」
  const text = String(document.body.innerText || '');
  out.preview = (text.match(/预览/g) || []).length;
  out.login = /注册\/登录/.test(text);
  // 4) 骨架屏：还在转圈时读到的是空表，别把它当成「真没有数据」
  out.skeleton = !!document.querySelector('.ant-spin-spinning, .ant-skeleton, .ant-skeleton-content');
  return out;
})()
"""

# 等页面上某个条件成立（元素出现 / 文本出现 / 表格行数变化），替代固定 sleep
JS_WAIT = r"""
((what, arg) => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const text = () => String(document.body.innerText || '');
  if (what === 'text') return {ok: text().indexOf(arg) >= 0};
  if (what === 'selector') return {ok: !!document.querySelector(arg)};
  if (what === 'rows') {
    let n = 0;
    document.querySelectorAll('table tr').forEach((tr) => { if (tr.querySelector('td')) n += 1; });
    return {ok: n > Number(arg || 0), rows: n};
  }
  if (what === 'idle') {
    const t = text();
    window.__xyIdlePrev = window.__xyIdlePrev || '';
    const same = t === window.__xyIdlePrev;
    window.__xyIdlePrev = t;
    return {ok: same, len: t.length};
  }
  return {ok: false, why: 'unknown-what'};
})
"""

JS_ROWS = r"""
(() => {
  let n = 0;
  document.querySelectorAll('table tr').forEach((tr) => { if (tr.querySelector('td')) n += 1; });
  return {rows: n, tables: document.querySelectorAll('table').length,
          text: String(document.body.innerText || '').length};
})()
"""

# 关掉引导层/弹窗：只点「我知道了 / 关闭 / 取消」这类无害按钮
JS_DISMISS = r"""
(() => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const WORDS = ['我知道了', '知道了', '关闭', '取消', '稍后再说'];
  const els = [...document.querySelectorAll('button,span,a,div')];
  for (const w of WORDS) {
    const hit = els.find(el => clean(el.innerText) === w && el.offsetParent !== null
                               && el.getBoundingClientRect().width > 0);
    if (hit) { hit.click(); return {ok: true, word: w}; }
  }
  return {ok: false, why: 'no-overlay'};
})()
"""

# 「查看表格」会开一个弹层，弹层不关掉会挡住评论分页器。Escape 是最通用的关法。
JS_ESCAPE = r"""
(() => {
  const ev = {key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true};
  document.dispatchEvent(new KeyboardEvent('keydown', ev));
  document.dispatchEvent(new KeyboardEvent('keyup', ev));
  const mask = document.querySelector('.ant-modal-wrap, .ant-drawer-open, .ant-image-preview-wrap');
  // 没有弹层时不能直接算样式，否则 getComputedStyle(null) 会把整个 eval 打回空对象
  let open = false;
  if (mask) {
    const st = getComputedStyle(mask);
    const r = mask.getBoundingClientRect();
    open = st.display !== 'none' && st.visibility !== 'hidden'
           && r.width > 40 && r.height > 40;
  }
  return {ok: true, modalOpen: open};
})()
"""

# 看当前有没有弹层、弹层里有几张表
# 注意：站点页头常驻一个隐藏的搜索弹层（ant-modal-wrap），只看「元素存在」会误判成打开，
# 所以必须量真实尺寸 + 算样式，宽高为 0 的算没开。
JS_MODAL = r"""
(() => {
  const wraps = [...document.querySelectorAll('.ant-modal-wrap, .ant-drawer-open, .ant-image-preview-wrap')];
  for (const mask of wraps) {
    const st = getComputedStyle(mask);
    const r = mask.getBoundingClientRect();
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    if (r.width < 40 || r.height < 40) continue;
    const inner = mask.querySelector('.ant-modal, .ant-drawer-content, .ant-image-preview-img-wrapper') || mask;
    const ri = inner.getBoundingClientRect();
    if (ri.width < 40 || ri.height < 40) continue;
    return {open: true, tables: mask.querySelectorAll('table').length,
            cls: String(mask.className || '').slice(0, 40)};
  }
  return {open: false, tables: 0};
})()
"""

JS_CLICK = r"""
((label) => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  // 误点禁区：采集脚本只该点「页签/查看表格」这类只读控件。
  // 凡是会改状态的字样，一律不点 —— 宁可这一轮少读一块，也不能把别人的店点了。
  const DANGER = ['删除', '清空', '移除', '注销', '退出登录', '退出', '重置', '解绑',
                  '退订', '取消订阅', '购买', '支付', '扣费', '升级套餐', '关闭店铺', '解绑店铺'];
  const L = clean(label);
  const bad = DANGER.find(w => L.indexOf(w) >= 0);
  if (bad) return {ok: false, why: 'blocked-danger', word: bad};

  // 收集候选：主文档 + 开放 shadow root
  const all = [];
  const push = (root) => {
    (root.querySelectorAll ? root.querySelectorAll('span,div,button,a,li') : [])
      .forEach(el => all.push(el));
  };
  push(document);
  document.querySelectorAll('*').forEach((el) => {
    if (el.shadowRoot) push(el.shadowRoot);     // 组件库常用 shadow DOM
  });

  const vis = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const st = getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity) > 0.05;
  };
  const score = (el) => {
    // 越小越优先：可见 > 在页签/表格/分页容器里 > 面积小（避免点到整块大 div）
    let s = 0;
    if (el.offsetParent === null) s += 100;
    if (el.closest && el.closest('.ant-tabs, table, .ant-pagination, .ant-modal')) s -= 30;
    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : {width: 0, height: 0};
    s += Math.min(40, (r.width * r.height) / 4000);
    // aria / role 明确是页签或按钮的，更可信
    const role = (el.getAttribute && (el.getAttribute('role') || '')) || '';
    if (/tab|button|link/.test(role)) s -= 12;
    return s;
  };

  let cands = all.filter(el => clean(el.innerText) === L);
  if (!cands.length) {
    cands = all.filter(el => clean(el.innerText).indexOf(L) === 0
                             && clean(el.innerText).length <= L.length + 6);
  }
  if (!cands.length) return {ok: false, why: 'not-found', scanned: all.length};
  cands = cands.filter(vis);
  if (!cands.length) return {ok: false, why: 'not-visible'};
  cands.sort((a, b) => score(a) - score(b));
  const hit = cands[0];

  // 幂等：这个页签已经是选中态，再点一次只会触发重新请求、把已读的数据冲掉
  if (hit.classList.contains('ant-tabs-tab-active')
      || (hit.closest && hit.closest('.ant-tabs-tab-active'))) {
    return {ok: true, skipped: 'already-active', cls: String(hit.className).slice(0, 60)};
  }
  try { hit.scrollIntoView({block: 'center'}); } catch (e) {}
  hit.click();
  return {ok: true, tag: hit.tagName, cls: String(hit.className).slice(0, 60),
          n: cands.length, area: Math.round(score(hit))};
})
"""

# click 没生效时的键盘兜底：有些组件只认 Enter/Space
JS_FOCUS_ENTER = r"""
((label) => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const el = [...document.querySelectorAll('span,div,button,a,li')]
    .find(x => clean(x.innerText) === clean(label));
  if (!el) return {ok: false, why: 'not-found'};
  try { el.focus(); } catch (e) {}
  const opt = {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true};
  el.dispatchEvent(new KeyboardEvent('keydown', opt));
  el.dispatchEvent(new KeyboardEvent('keyup', opt));
  return {ok: true, how: 'enter'};
})
"""

JS_SCROLL = "window.scrollTo(0, document.body.scrollHeight); document.body.scrollHeight"

# 评论区一页 5 条，要凑够 20 条得翻页。页码 li 有好几组（达人/视频/直播/评论各一组），
# 所以先按「含某段文字的表格」定位到评论那块，再在它的容器里找分页。
JS_PAGER = r"""
((anchor, page) => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  // 先从**数据表**定位：行里有一格正好是「好评/中评/差评」的那张，才是评论表。
  // 以前按「表头含评论内容」找，拿到的是只有表头的那张，往上走会撞到直播的分页器
  // （它 234 页、评论 44 页），点下去翻的是别人的页。
  const mood = ['好评', '中评', '差评'];
  let tbl = null;
  for (const tb of document.querySelectorAll('table')) {
    const trs = [...tb.querySelectorAll('tr')];
    if (!trs.length) continue;
    // 数据表第一行往往是空表头，所以看前 3 行里有没有「好评/中评/差评」
    const hitMood = trs.slice(0, 3).some(tr =>
      [...tr.querySelectorAll('td')].some(d => mood.indexOf(clean(d.innerText)) >= 0));
    if (hitMood) { tbl = tb; break; }
  }
  if (!tbl) return {ok: false, why: 'no-review-table'};
  let box = tbl;
  for (let k = 0; k < 10 && box.parentElement; k++) {
    box = box.parentElement;
    const pg = box.querySelector('.ant-pagination');
    if (!pg) continue;
    const li = [...pg.querySelectorAll('li')].find(x =>
      clean(x.getAttribute('title') || x.innerText) === String(page));
    if (!li) return {ok: false, why: 'no-page'};
    li.scrollIntoView({block: 'center'});
    li.click();
    return {ok: true, page: page};
  }
  return {ok: false, why: 'no-pagination'};
})
"""


# --------------------------------------------------------------------- 数值
def cn_num(value: Any) -> float:
    """把「1.75万 / Rp4.02亿 / 2,413 / 0.19%」变成数字；解析不了返回 0。

    只取第一个数，后面的括号是美元折算，不能拿来当主值。
    """
    s = str(value or "").strip()
    if not s:
        return 0.0
    m = _RE_CN.search(s)
    if not m:
        return 0.0
    try:
        v = float(m.group(1).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0
    unit = m.group(2) or ""
    if unit == "万":
        v *= 1e4
    elif unit == "亿":
        v *= 1e8
    # 1.75*1e4 会算出 17500.000000000002，界面上显示成一串小数很难看，
    # 统一收到两位：万/亿这种量级本来也不需要更细。
    if unit:
        v = round(v, 2)
    return v


def _pct(value: Any) -> float:
    """百分比：只认带 % 的，别把销量当佣金。"""
    s = str(value or "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*%", s)
    if not m:
        return 0.0
    try:
        return float(m.group(1))
    except ValueError:
        return 0.0


def _pair(value: Any) -> tuple:
    """「2,413/6,140」→ (2413, 6140)；只有一个数时当总数。"""
    s = str(value or "")
    m = _RE_PAIR.search(s)
    if m:
        return int(cn_num(m.group(1))), int(cn_num(m.group(2)))
    v = int(cn_num(s))
    return v, v


def _date(value: Any) -> str:
    m = _RE_DATE.search(str(value or ""))
    return m.group(1) if m else ""


# --------------------------------------------------------------------- 读页面
def _snap(b: Any) -> Dict[str, Any]:
    r = b.eval(JS_SNAPSHOT)
    val = r.get("result") if isinstance(r, dict) else None
    return val if isinstance(val, dict) else {}


_LAST_CLICK: Dict[str, float] = {}
_CLICK_COUNT: Dict[str, int] = {}
CLICK_LOG: List[Dict[str, Any]] = []
_CLICK_CAP = 6          # 同一轮里对同一个控件最多点 6 次，防死循环刷接口


def click_log(dump: bool = False) -> List[Dict[str, Any]]:
    """这一轮点了什么、点了几个候选、结果如何 —— 出问题能复盘，不用猜。"""
    return list(CLICK_LOG)


def _audit(b: Any, label: str, out: Dict[str, Any]) -> None:
    """每次点击记一条：时间、目标、结果、当时地址。"""
    url = ""
    try:
        url = str(((b.state() or {}).get("window") or {}).get("url") or "")
    except (AttributeError, TypeError, KeyError):
        url = ""
    CLICK_LOG.append({
        "t": round(time.time(), 2),
        "label": label,
        "ok": bool(out.get("ok")),
        "why": out.get("why") or out.get("skipped") or "",
        "url": url[-60:],
    })
    if len(CLICK_LOG) > 200:
        del CLICK_LOG[:100]


def _click(b: Any, label: str, gap: float = 1.5, expect_rows: bool = False,
           timeout: float = 6.0, expect_modal: bool = False) -> Dict[str, Any]:
    """点一个只读控件。

    四道关：1.5 秒内重复点直接跳过；同一控件整轮最多 6 次；
    点之前确认还在同一个站（不点站外链接）；点页签这类操作要求「行数真的变了」才算成功，
    没变就用键盘兜底再试一次，两次都不变就如实报失败。
    """
    key = "%s|%s" % (id(b), label)
    now = time.time()
    prev = _LAST_CLICK.get(key)
    if prev and now - prev < gap:
        return {"ok": True, "skipped": "repeat", "gap": round(now - prev, 2)}
    if _CLICK_COUNT.get(key, 0) >= _CLICK_CAP:
        return {"ok": False, "why": "too-many-clicks", "n": _CLICK_COUNT[key]}

    # 站内校验：地址跑出郑和域名就不点，防止跳到广告页/支付页
    try:
        cur = str(((b.state() or {}).get("window") or {}).get("url") or "")
    except (AttributeError, TypeError, KeyError):
        cur = ""
    if cur and not re.search(r"zhenghedata\.com|fastmoss\.com", cur):
        return {"ok": False, "why": "off-site", "url": cur[-60:]}

    before = 0
    if expect_rows:
        before = int(((b.eval(JS_ROWS) or {}).get("result") or {}).get("rows") or 0)

    r = b.eval(JS_CLICK + "(" + json.dumps(label, ensure_ascii=False) + ")")
    val = r.get("result") if isinstance(r, dict) else None
    out = val if isinstance(val, dict) else {"ok": False, "why": "no-result"}

    if expect_rows and out.get("ok") and not out.get("skipped"):
        # 等行数真的变化，最多 timeout 秒；不变就键盘兜底一次
        deadline = time.time() + timeout
        grown = False
        while time.time() < deadline:
            time.sleep(0.5)
            now_rows = int(((b.eval(JS_ROWS) or {}).get("result") or {}).get("rows") or 0)
            if now_rows != before:
                grown = True
                out["rows"] = now_rows
                break
        if not grown:
            kb = b.eval(JS_FOCUS_ENTER + "(" + json.dumps(label, ensure_ascii=False) + ")")
            out["fallback"] = "enter"
            time.sleep(2.0)
            now_rows = int(((b.eval(JS_ROWS) or {}).get("result") or {}).get("rows") or 0)
            out["ok"] = now_rows != before
            if out["ok"]:
                out["rows"] = now_rows
            else:
                out["why"] = "no-effect"
                out["ok"] = False

    if out.get("ok") and expect_modal:
        # 「查看表格」这类按钮的效果是「弹层打开」，行数根本不会变，
        # 用行数当标准会把成功判成失败，所以单独等弹层出现。
        deadline = time.time() + timeout
        seen = {"open": False, "tables": 0}
        while time.time() < deadline:
            time.sleep(0.4)
            m = (b.eval(JS_MODAL) or {}).get("result") or {}
            if isinstance(m, dict) and m.get("open"):
                seen = m
                break
        out["modal"] = seen
        out["ok"] = bool(seen.get("open"))
        if not out["ok"]:
            out["why"] = "no-modal"

    if out.get("ok"):
        _LAST_CLICK[key] = now
        _CLICK_COUNT[key] = _CLICK_COUNT.get(key, 0) + 1
    _audit(b, label, out)
    return out


def _iter_rows(tables: List[Dict[str, Any]]):
    """把所有表的行摊平。明细表有的带表头、有的不带，只能按行内容认。"""
    for t in tables or []:
        for r in t.get("rows") or []:
            if r:
                yield r


def _wait(b: Any, what: str, arg: Any = "", timeout: float = 10.0,
          interval: float = 0.8) -> bool:
    """等页面上某个条件成立，成立返回 True。比固定 sleep 稳，也更快。"""
    end = time.time() + max(0.5, timeout)
    js = JS_WAIT + "(" + json.dumps(what) + "," + json.dumps(str(arg)) + ")"
    while time.time() < end:
        r = b.eval(js)
        if isinstance(r, dict) and (r.get("result") or {}).get("ok"):
            return True
        time.sleep(interval)
    return False


def _rows_now(b: Any) -> int:
    r = b.eval(JS_ROWS)
    return int(((r or {}).get("result") or {}).get("rows") or 0)


def _dedupe_tables(tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按「表头 + 首行」去重。

    带货方式和销售渠道两张表表头一模一样，只按表头去重会把第二张吃掉；
    表头全空的明细表要保留，投流和评论的数据行就在这种表里。
    另外同一个页面被快照多次时，同一张表会重复出现，评论条数就会被数成 4 倍，
    翻页判断直接失效 —— 所以每轮都要先去重再数。
    """
    seen = set()
    out: List[Dict[str, Any]] = []
    for t in tables or []:
        head = tuple(str(h) for h in (t.get("head") or []))
        rows = t.get("rows") or []
        if not rows:
            continue
        first = tuple(str(c) for c in rows[0])
        sig = "|".join(head) + "#" + "|".join(first)
        if sig in seen:
            continue
        seen.add(sig)
        out.append({"head": list(head), "rows": rows})
    return out


def capture(b: Any, pid: str, base_url: str, wait: float = 12.0,
            want_reviews: int = 20, log: Optional[Any] = None) -> Dict[str, Any]:
    """打开一个商品的郑和详情，把能读的都读回来。

    顺序很关键：**先把商品头部和概览卡片读下来**，再去点页签。
    点完页签后页面会把上半部分换成「预览」遮挡，那时候再读头部就只剩空壳，
    同一份 dumped 文本里还混着投流表的「汇总销售额」，很容易串值。
    """
    say = log or (lambda *a, **k: None)
    deadline = time.time() + 90.0          # 单条商品最多 90 秒，到点收工，已读的照样入账
    t0 = time.time()
    url = "%s/product/search/detail?id=%s" % (base_url, pid)
    cap: Dict[str, Any] = {
        "ok": False, "pid": pid, "url": url, "marks": {}, "tables": [],
        "lines": [], "head_lines": [], "preview": 0, "login": False, "why": "",
        "timing": {}, "retry_home": 0, "sections": {}, "缺块": [],
        "skeleton": False, "timed_out": False, "read_errors": [],
    }

    snap: Dict[str, Any] = {}
    for attempt in (1, 2):
        st = b.open(url, wait=wait if attempt == 1 else max(6.0, wait / 2))
        if not (st or {}).get("ok"):
            # 打开超时不一定是失败：页面常报 timeout 但内容已渲染，先看正文
            say("详情页打开返回：%s" % ((st or {}).get("error") or "无错误"))
        # 等「商品类目」出现，而不是死等 2.5 秒
        ready = _wait(b, "text", "商品类目", timeout=12.0, interval=0.8)
        snap = _snap(b)
        cur = str(snap.get("url") or "")
        if "/home" in cur and "detail" not in cur and attempt == 1:
            cap["retry_home"] = 1
            say("打开后被弹回首页（不是登录问题），重试一次")
            continue
        if ready:
            break
        if attempt == 2:
            break

    if not snap:
        cap["why"] = "页面没读到内容（未登录或被拦）"
        return cap

    # 骨架屏还在转的时候读到的是空表，别把「还没渲染」当成「没有数据」
    wait_skel = time.time() + 8.0
    while snap.get("skeleton") and time.time() < wait_skel:
        # 只有「正文很短」或「一张表都没有」才真的算还在加载：
        # 页面里常年挂着隐藏的 skeleton 模板，不能一见它就当没加载完。
        if len(snap.get("lines") or []) > 300 and (snap.get("tables") or []):
            break
        cap["skeleton"] = True
        time.sleep(1.0)
        snap = _snap(b) or snap
    cap["skeleton"] = bool(cap["skeleton"] and not (snap.get("tables") or []))

    # 头部/概览：在滚动和点页签之前抓好，抓不到再等一轮
    cap["head_lines"] = snap.get("lines") or []
    head_text = "\n".join(cap["head_lines"])
    if "商品类目" not in head_text:
        time.sleep(2.0)
        snap = _snap(b) or snap
        cap["head_lines"] = snap.get("lines") or cap["head_lines"]
        head_text = "\n".join(cap["head_lines"])
    cap["lines"] = cap["head_lines"]
    cap["preview"] = int(snap.get("preview") or 0)
    cap["login"] = bool(snap.get("login"))
    cap["timing"]["打开"] = round(time.time() - t0, 1)
    # 页签清单只在「还没点过页签」的这一枪里是全的，存下来给指纹用
    cap["tabs_all"] = [str(x) for x in (snap.get("tabs") or []) if str(x).strip()]
    tables = list(snap.get("tables") or [])

    text = head_text
    if "商品类目" not in text and "商品概览" not in text:
        cap["why"] = "详情页没有商品内容（可能未登录）"
        cap["timing"]["打开"] = round(time.time() - t0, 1)
        return cap

    # 懒加载：滚到底触发渲染，最多 3 轮，直到表格数不再增加
    t_scroll = time.time()
    for _ in range(3):
        if time.time() > deadline:
            cap["timed_out"] = True
            break
        n_before = len(tables)
        b.eval(JS_SCROLL + "")
        time.sleep(1.4)
        tables += ((_snap(b) or {}).get("tables") or [])
        if len(tables) <= n_before:
            break
    cap["timing"]["滚动"] = round(time.time() - t_scroll, 1)

    # 引导层/弹窗挡住页签时先关掉（只点「我知道了/关闭/取消」这类无害按钮）
    dis = b.eval(JS_DISMISS)
    if ((dis or {}).get("result") or {}).get("ok"):
        cap["marks"]["关弹窗"] = True

    # 趋势：点「查看表格」，把 canvas 换成表
    t_tab = time.time()
    hit = _click(b, "查看表格", expect_rows=True, timeout=6.0)
    cap["marks"]["查看表格"] = bool(hit.get("ok"))
    if not hit.get("ok") and hit.get("why"):
        cap["marks"]["查看表格_原因"] = hit.get("why")
    if hit.get("ok"):
        time.sleep(1.4)
        tables += ((_snap(b) or {}).get("tables") or [])
        # 实测这版是把 canvas 原地换成表（画布 3→2、表 7→8、行 19→29）；
        # 但站点若改成弹层，这里也能认出来并关掉，不至于挡死后面的评论分页。
        modal = (b.eval(JS_MODAL) or {}).get("result") or {}
        cap["marks"]["表格弹层"] = "无" if not modal.get("open") else "%s表" % int(modal.get("tables") or 0)
        if modal.get("open"):
            esc = (b.eval(JS_ESCAPE) or {}).get("result") or {}
            time.sleep(0.8)
            left = (b.eval(JS_MODAL) or {}).get("result") or {}
            cap["marks"]["关表格弹层"] = bool(esc.get("ok") and not left.get("open"))
    time.sleep(0.6)

    # 各页签：点开才会把对应表格挂进 DOM；每个页签单独存一份快照，方便回溯
    for tab in ("投流分析", "商品评论"):
        if time.time() > deadline:
            cap["timed_out"] = True
            cap["marks"]["超时跳过页签"] = tab
            break
        r = _click(b, tab, expect_rows=True, timeout=8.0)
        cap["marks"]["页签:" + tab] = bool((r or {}).get("ok"))
        if r.get("why") and not r.get("ok"):
            cap["marks"]["页签:" + tab + "_原因"] = r.get("why")
        if (r or {}).get("ok"):
            snap_tab = _snap(b) or {}
            cap["sections"][tab] = {
                "tables": snap_tab.get("tables") or [],
                "lines": (snap_tab.get("lines") or [])[:200],
            }
            tables += (snap_tab.get("tables") or [])
    cap["timing"]["页签"] = round(time.time() - t_tab, 1)

    b.eval(JS_SCROLL + "")
    time.sleep(1.4)
    last = _snap(b) or {}
    tables += (last.get("tables") or [])

    # 评论一页 5 条：翻到够 want_reviews 为止，翻不动就停（不硬凑）
    pages: List[int] = []
    try:
        # 评论区可能还没渲染出来：先等它出表，再谈翻页
        for _ in range(3):
            if parse_reviews(tables, limit=want_reviews):
                break
            time.sleep(1.5)
            tables += ((_snap(b) or {}).get("tables") or [])
        got = len(parse_reviews(_dedupe_tables(tables), limit=want_reviews))
        page = 2
        while got < want_reviews and page <= 8:
            ok = False
            for _ in range(3):
                r = b.eval(JS_PAGER + "(" + json.dumps("评论内容", ensure_ascii=False)
                           + "," + str(page) + ")")
                ok = bool(isinstance(r, dict) and (r.get("result") or {}).get("ok"))
                if ok:
                    break
                time.sleep(1.2)
            if not ok:
                break
            # 翻页后表格重渲染有延迟：等到条数真的变了再往下走，
            # 只等一次固定秒数会读到上一页的缓存，最后拿回一堆重复行。
            before = got
            for _ in range(3):
                time.sleep(1.4)
                tables += ((_snap(b) or {}).get("tables") or [])
                got = len(parse_reviews(_dedupe_tables(tables), limit=want_reviews))
                if got > before:
                    break
            pages.append(page)
            if got <= before:
                break
            page += 1
    except Exception as e:  # noqa: BLE001
        say("评论翻页失败：%s" % e)
    if pages:
        cap["marks"]["评论翻页"] = pages
    if last.get("lines") and not cap["head_lines"]:
        cap["head_lines"] = last["lines"]
    if last.get("preview"):
        cap["preview"] = max(int(last.get("preview") or 0), cap["preview"])

    # 同一张表可能被多次快照读到：先去重，再统计条数
    merged = _dedupe_tables(tables)
    cap["tables"] = merged
    # 表都读到了就别再挂着「骨架屏」的帽子
    if merged:
        cap["skeleton"] = False

    kinds = {}
    for t in merged:
        k = table_kind(t["head"])
        if k:
            kinds.setdefault(k, []).append(t)
    cap["kinds"] = {k: len(v) for k, v in kinds.items()}
    cap["_by_kind"] = kinds
    cap["ok"] = True
    cap["marks"]["表数"] = len(merged)
    # 明细表（投流/评论/达人/直播）没有表头，只能按行内容数一遍，
    # 这也顺带成了「眼睛」的证据：这次到底读到几条真实记录。
    cap["counts"] = {
        "投流": len(parse_ads(merged, limit=200)),
        "评论": len(parse_reviews(merged, limit=200)),
        "达人": len(parse_creators(merged, limit=200)),
        "直播": len(parse_lives(merged, limit=200)),
    }

    # 区块齐全度：缺哪块要明说。缺块静默会让界面看着像「0」，其实是没读到。
    want_sections = {
        "概览": "商品类目" in text,
        "趋势": bool(cap["kinds"].get("trend")),
        "投流": cap["counts"]["投流"] > 0,
        "评论": cap["counts"]["评论"] > 0,
        "达人": cap["counts"]["达人"] > 0,
        "直播": cap["counts"]["直播"] > 0,
    }
    cap["sections_ok"] = want_sections
    cap["缺块"] = [k for k, v in want_sections.items() if not v]

    # 字段来源：以后有争议能说清这个数是哪张表、第几行来的
    cap["来源"] = {
        "头部/概览": "点页签前的正文",
        "趋势": "「查看表格」展开的表",
        "投流明细": "投流分析页签的空表头明细表",
        "评论": "商品评论页签的空表头明细表",
        "带货方式/销售渠道": "带「来源|占比|销量」表头的两张表",
    }
    cap["timing"]["合计"] = round(time.time() - t0, 1)
    if time.time() > deadline:
        cap["timed_out"] = True

    # 结构指纹：页面改版不是「报个错」就完事，得能说清哪块变了。
    fp = fingerprint(cap)
    cap["fp"] = fp
    shift = check_shift(fp)
    cap["shift"] = shift
    cap["告警"] = escalate_shift(shift)
    if shift:
        say("页面结构有变化：%s（已按新结构继续读，字段取不到的会留空）" % "；".join(shift))
    return cap


def table_kind(head: List[str]) -> str:
    """按表头认表。认不出返回空串 —— 宁可不用，也不按列序瞎对应。"""
    hs = [str(h) for h in (head or [])]
    for kind, sig in TABLE_SIGS:
        if all(any(s == h or s in h for h in hs) for s in sig):
            # split 表有两张（带货方式 / 销售渠道），看行内容再分
            return kind
    return ""


# --------------------------------------------------------------------- 解析
def _head_scope(lines: List[str]) -> str:
    """只取「商品概览」之前的那一段。

    点完页签后正文里还混着投流表的「汇总销售额：Rp79.99亿」，
    整篇搜「总销售额」会把达人的汇总数当成本商品的总销售额（真实踩过）。
    """
    out = []
    for x in lines or []:
        s = str(x).strip()
        if s == "商品概览":
            break
        out.append(s)
    return "\n".join(out)


def parse_header(lines: List[str]) -> Dict[str, Any]:
    """商品头部的 KV：售价 / 库存 / 佣金 / 总销量 / 预估上架时间 / 评价数 / 评分。"""
    text = _head_scope(lines)
    out: Dict[str, Any] = {}

    m = re.search(r"佣金\s*[:：]\s*([0-9]+(?:\.[0-9]+)?)\s*%", text)
    if m:
        out["佣金比例"] = float(m.group(1))

    m = re.search(r"预估上架时间\s*[:：]\s*(20[0-9]{2}-[0-9]{2}-[0-9]{2})", text)
    if m:
        out["上架时间"] = m.group(1)

    m = re.search(r"总销量\s*[:：]\s*([0-9][0-9,.]*\s*[万亿]?)", text)
    if m:
        out["总销量"] = int(cn_num(m.group(1)))

    m = re.search(r"总销售额\s*[:：]\s*([A-Za-z]{0,3}\s*[0-9][0-9,.]*\s*[万亿]?)", text)
    if m:
        out["总销售额"] = int(cn_num(m.group(1)))

    m = re.search(r"评价数量\s*[:：]\s*([0-9][0-9,.]*\s*[万亿]?)", text)
    if m:
        out["评价数量"] = int(cn_num(m.group(1)))

    m = re.search(r"商品评分\s*[:：]\s*([0-9]\.[0-9])", text)
    if m:
        out["评分"] = float(m.group(1))

    m = re.search(r"商品类目\s*[:：]\s*([^\n]+)", text)
    if m:
        out["类目"] = m.group(1).strip()

    m = re.search(r"库存\s*[:：]\s*([0-9][0-9,.\s]*)(?:SKU)?", text)
    if m:
        out["库存SKU"] = int(cn_num(m.group(1)))

    # 售价：区间取上下限，后面那个是划掉的原价，不算
    m = re.search(r"售价\s*[:：]\s*([A-Za-z]{0,3}[0-9][0-9,.]*\s*[万亿]?)"
                  r"(?:\s*-\s*([A-Za-z]{0,3}[0-9][0-9,.]*\s*[万亿]?))?", text)
    if m:
        lo = cn_num(m.group(1))
        hi = cn_num(m.group(2)) if m.group(2) else lo
        if lo:
            out["售价下限"] = lo
            out["售价上限"] = hi or lo
    return out


def parse_cards(lines: List[str]) -> Dict[str, Any]:
    """概览卡片 8 个指标 + 统计窗口。

    只认「销售趋势」之前的最后一段，避免抓到销售分析表格里的同名数字。
    """
    ls = [str(x) for x in (lines or [])]
    end = len(ls)
    for i, x in enumerate(ls):
        if x.strip() == "销售趋势":
            end = i
            break
    seg = ls[:end]
    val: Dict[str, str] = {}
    for label in CARD_LABELS:
        idx = -1
        for i in range(len(seg) - 1, -1, -1):
            if seg[i].strip() == label:
                idx = i
                break
        if idx < 0 or idx + 1 >= len(seg):
            continue
        nxt = seg[idx + 1]
        # 销售额这种会带一行「($45.03万)」，本身不是值，跳过
        if nxt.startswith("("):
            continue
        val[label] = nxt

    out: Dict[str, Any] = {}
    if "销量" in val:
        out["近30天销量"] = int(cn_num(val["销量"]))
    if "销售额" in val:
        out["近30天销售额"] = int(cn_num(val["销售额"]))
    if "最低售价" in val:
        out["最低售价"] = cn_num(val["最低售价"])
    if "曝光量" in val:
        out["曝光量"] = int(cn_num(val["曝光量"]))
    if "转化率" in val:
        out["转化率"] = _pct(val["转化率"])
    if "关联达人" in val:
        new, total = _pair(val["关联达人"])
        out["达人新增"], out["关联达人"] = new, total
    if "关联视频" in val:
        new, total = _pair(val["关联视频"])
        out["视频新增"], out["视频数"] = new, total
    if "关联直播" in val:
        new, total = _pair(val["关联直播"])
        out["直播新增"], out["直播总数"] = new, total

    for x in seg[-40:]:
        m = _RE_WINDOW.search(x)
        if m:
            out["统计窗口"] = "%s~%s" % (m.group(1), m.group(2))
            break
    return out


def parse_trend(table: Dict[str, Any]) -> List[List[Any]]:
    """趋势日表 → [[日期, 值], ...]，按「销量」列。

    表头形如 日期 / 销量 / 销售额 / 售价 / 曝光量 / 转化率 / 关联达人 / 关联视频 / 关联直播。
    """
    head = [str(h) for h in (table.get("head") or [])]
    if "日期" not in head:
        return []
    i_date = head.index("日期")
    i_sale = head.index("销量") if "销量" in head else -1
    if i_sale < 0:
        return []
    out: List[List[Any]] = []
    for r in table.get("rows") or []:
        if len(r) <= max(i_date, i_sale):
            continue
        d = _date(r[i_date])
        if not d:
            continue
        out.append([d, cn_num(r[i_sale])])
    out.sort(key=lambda x: x[0])
    return out


def parse_trend_full(table: Dict[str, Any]) -> List[Dict[str, Any]]:
    """趋势日表 → 每天一条完整记录（9 个指标），供详情页画多指标。"""
    head = [str(h) for h in (table.get("head") or [])]
    if "日期" not in head:
        return []
    idx = {h: i for i, h in enumerate(head)}
    out: List[Dict[str, Any]] = []
    for r in table.get("rows") or []:
        if len(r) < len(head):
            continue
        d = _date(r[idx["日期"]])
        if not d:
            continue
        rec = {"date": d}
        for k, key in (("销量", "sales"), ("销售额", "gmv"), ("售价", "price"),
                       ("曝光量", "impressions"), ("转化率", "cvr"),
                       ("关联达人", "creators"), ("关联视频", "videos"), ("关联直播", "lives")):
            if k in idx:
                rec[key] = _pct(r[idx[k]]) if k == "转化率" else cn_num(r[idx[k]])
        out.append(rec)
    out.sort(key=lambda x: x["date"])
    return out


def parse_splits(tables: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """销售分析的两张构成表：带货方式 / 销售渠道。"""
    out: Dict[str, List[Dict[str, Any]]] = {"带货方式": [], "销售渠道": []}
    for t in tables:
        head = [str(h) for h in (t.get("head") or [])]
        if not ("来源" in head and "占比" in head):
            continue
        rows = []
        for r in t.get("rows") or []:
            if len(r) < 3 or not r[0]:
                continue
            rows.append({"来源": r[0], "占比": _pct(r[1]), "销量": int(cn_num(r[2]))})
        if not rows:
            continue
        names = {x["来源"] for x in rows}
        if names & {"视频", "直播", "其他"}:
            out["带货方式"] = rows
        elif names & {"自营账号", "带货达人", "商品卡"}:
            out["销售渠道"] = rows
    return out


def parse_ads(tables: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    """投流明细。按行内容认：首格以 Ads 开头的就是一条素材。

    列序在这里是页面自己固定的 8 列（素材/消耗/销量/销售额/ROAS/天数/播放量/时间），
    但要求长度也对得上，长度不对就跳过 —— 不硬塞。
    合计行（「合计/汇总」开头）不算素材，否则会把总数当成第 N+1 条。
    """
    out: List[Dict[str, Any]] = []
    for r in _iter_rows(tables):
        if len(r) < 8 or not str(r[0]).startswith("Ads"):
            continue
        if any(str(c).startswith(("合计", "汇总", "总计")) for c in r[:2]):
            continue
        out.append({
            "素材": r[0],
            "消耗": cn_num(r[1]),
            "销量": int(cn_num(r[2])),
            "销售额": cn_num(r[3]),
            "ROAS": cn_num(r[4]),
            "投放天数": int(cn_num(r[5])),
            "播放量": int(cn_num(r[6])),
            "发布时间": str(r[7]),
        })
        if len(out) >= limit:
            break
    return out


def check_ads_total(ads: List[Dict[str, Any]], total_text: str = "") -> Dict[str, Any]:
    """投流明细求和 vs 页面上的合计卡，差超 2% 就报一声。

    只看消耗，因为消耗的口径最单一；销售额在页面里有美元折算，容易误判。
    """
    if not ads:
        return {"ok": None, "why": "没有明细"}
    summed = sum(float(x.get("消耗") or 0) for x in ads)
    page = cn_num(total_text)
    if page <= 0:
        return {"ok": None, "sum": round(summed, 2), "why": "页面没给合计"}
    diff = abs(summed - page) / page
    return {"ok": diff <= 0.02, "sum": round(summed, 2), "page": round(page, 2),
            "diff": round(diff, 4)}


def parse_reviews(tables: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    """商品评论。按行内容认：第三格是「好评/中评/差评」才是评论行。

    郑和自己标了情绪，直接用它标的；星级它没渲染成文本，就留空，不猜。
    """
    out: List[Dict[str, Any]] = []
    mood_of = {"好评": "good", "中评": "mid", "差评": "bad"}
    seen = set()
    for r in _iter_rows(tables):
        if len(r) < 5 or r[3] not in mood_of:
            continue
        body = str(r[1])
        if not body:
            continue
        rid = "%s|%s" % (r[0], r[4])
        # 翻页时同一批评论会被快照读到多次，按（用户+时间）去重，条数才是真的
        if rid in seen:
            continue
        seen.add(rid)
        star = cn_num(r[2])
        out.append({
            "review_id": rid,
            "user": str(r[0]),
            "body": body,
            "star": int(star) if star else None,
            "mood": str(r[3]),
            "sentiment": mood_of[str(r[3])],
            "created_at": str(r[4]),
        })
        if len(out) >= limit:
            break
    return out


def parse_lives(tables: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    """关联直播：行里带「开播:」的那种。"""
    out: List[Dict[str, Any]] = []
    for r in _iter_rows(tables):
        if len(r) < 6 or "开播:" not in str(r[5]):
            continue
        out.append({"直播间": str(r[0]).replace("预览", "").strip(),
                    "销量": int(cn_num(r[1])), "销售额": cn_num(r[2]),
                    "观看人次": int(cn_num(r[4])), "直播时间": str(r[5])})
        if len(out) >= limit:
            break
    return out


def parse_creators(tables: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    """关联达人：首格带「ID:」的那种。"""
    out: List[Dict[str, Any]] = []
    for r in _iter_rows(tables):
        if len(r) < 6 or "ID:" not in str(r[0]):
            continue
        head = str(r[0]).replace("预览", "").strip()
        name = head.split("ID:")[0].strip()
        out.append({"达人": name, "销量": int(cn_num(r[1])), "销售额": cn_num(r[2]),
                    "粉丝数": int(cn_num(r[3])), "视频数": int(cn_num(r[4])),
                    "直播数": int(cn_num(r[5]))})
        if len(out) >= limit:
            break
    return out


def to_row(cap: Dict[str, Any], title: str = "") -> Dict[str, Any]:
    """cap → 商品库字段。取不到的键直接不出现，上层会显示「—」。"""
    row: Dict[str, Any] = {}
    src = cap.get("head_lines") or cap.get("lines") or []
    header = parse_header(src)
    cards = parse_cards(src)
    row.update(header)
    row.update(cards)
    if title and not row.get("标题"):
        # 页面自己读到的标题才是准的；调用方传进来的常常是列表里截断的短标题，
        # 直接覆盖会把「[Harga Spesial] MLAN Bulu Mata …」写成「MLAN」。
        row["标题"] = title
    # 总销量比 30 天销量小是不可能的：宁可丢掉，也不留自相矛盾的两个数
    ts, s30 = row.get("总销量"), row.get("近30天销量")
    if ts and s30 and ts < s30:
        cap.setdefault("marks", {})["总销量异常"] = "%s < 30天%s" % (ts, s30)
        row.pop("总销量", None)
    issues = check_consistency(row)
    if issues:
        cap.setdefault("marks", {})["交叉校验"] = issues
    return row


def check_consistency(row: Dict[str, Any]) -> List[str]:
    """字段之间互相验一遍，明显打架的清空并在返回里说明。

    单字段合法不等于这一行可信：
    - 30 天销量比曝光量还大 → 曝光肯定读错了（一个商品不可能被买得比展示得多）；
    - 总销量比 30 天销量还小 → 总销量抓到了别的数；
    - 转化率按销量/曝光算出来和页面对不上一个量级 → 两个数里至少有一个错。
    宁可空着让界面显示「—」，也不留一个自相矛盾的行。
    """
    issues: List[str] = []
    s30 = cn_num(row.get("近30天销量"))
    imp = cn_num(row.get("曝光量"))
    total = cn_num(row.get("总销量"))
    cvr = row.get("转化率")

    if s30 and imp and s30 > imp:
        issues.append("30天销量 %.0f > 曝光 %.0f，曝光不可信" % (s30, imp))
        row.pop("曝光量", None)
        row.pop("转化率", None)
        imp = 0

    if total and s30 and total < s30:
        issues.append("总销量 %.0f < 30天销量 %.0f" % (total, s30))
        row.pop("总销量", None)

    if cvr not in (None, "") and s30 and imp:
        real = s30 / imp * 100.0
        shown = float(cvr)
        bad = False
        if shown <= 0 and real >= 0.05:
            # 页面写 0.00%，可拿销量除曝光却有实打实的转化 → 这两个数至少错一个
            bad = True
        elif shown > 0 and real > 0 and (max(shown, real) / max(min(shown, real), 1e-9) > 10):
            bad = True
        if bad:
            issues.append("转化率显示 %.2f%% 与 销量/曝光 算出的 %.2f%% 对不上" % (shown, real))
            row.pop("转化率", None)
        elif shown <= 0:
            # 0.00% 且销量/曝光也算不出转化，就是真 0，留着
            row["转化率"] = 0.0
    return issues


def fingerprint(cap: Dict[str, Any]) -> Dict[str, Any]:
    """把这次读到的页面骨架记成一份可比的指纹。

    只记结构，不记数值：页签列表、每张表的表头拼起来、有没有「查看表格」开关、
    预览遮挡的档位。数值天天变，结构变了才是改版。
    """
    tabs = [str(x) for x in (cap.get("tabs_all") or []) if str(x).strip()]
    if not tabs:
        # 老路径兜底：没有全量清单时，至少用「点过哪几个页签」当骨架
        tabs = [str(k).split(":", 1)[1] for k in (cap.get("marks") or {})
                if str(k).startswith("页签:")]
    tabs = sorted(set(tabs))
    heads = []
    for t in cap.get("tables") or []:
        h = [str(x) for x in (t.get("head") or [])]
        if any(h):
            heads.append("|".join(h))
    heads = sorted(set(heads))
    prev = int(cap.get("preview") or 0)
    return {
        "tabs": tabs,
        "heads": heads,
        "kinds": sorted((cap.get("kinds") or {}).keys()),
        "hasTableSwitch": bool((cap.get("marks") or {}).get("查看表格")),
        "previewBucket": "none" if prev == 0 else ("few" if prev < 15 else "many"),
    }


def _fp_path(source: str = "zhenghe") -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(root, "runtime")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        # 建不出目录只是没地方存指纹，不影响这次读取，但要记账
        say_swallow("_fp_path:mkdir", e)
    # 按来源分档：郑和和 FastMoss 的骨架不一样，混一份会天天误报
    return os.path.join(d, "zh_fp_%s.json" % (source or "zhenghe"))


def _fp_history_path(source: str = "zhenghe") -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "runtime", "zh_fp_%s.jsonl" % (source or "zhenghe"))


def fp_history(source: str = "zhenghe", limit: int = 30) -> List[Dict[str, Any]]:
    """指纹变更历史，最多留 30 条 —— 能看出「哪天开始不一样」。"""
    p = _fp_history_path(source)
    rows: List[Dict[str, Any]] = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError as e:
        say_swallow("fp_history:read", e)
    return rows[-limit:]


def _push_history(fp: Dict[str, Any], diff: List[str], source: str) -> None:
    p = _fp_history_path(source)
    rec = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "diff": diff, "fp": fp}
    try:
        lines = []
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                lines = [x for x in f.read().splitlines() if x.strip()]
        lines.append(json.dumps(rec, ensure_ascii=False))
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines[-30:]) + "\n")
    except OSError as e:
        say_swallow("fp_history:write", e)


def escalate_shift(diff: List[str], source: str = "zhenghe") -> Dict[str, Any]:
    """连续 3 条都报同一处变更才升级为告警，防单条抖动吓人。"""
    if not diff:
        return {"level": "none", "hit": 0}
    p = _fp_history_path(source)
    key = "；".join(sorted(diff))
    streak = 1
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in reversed([x for x in f.read().splitlines() if x.strip()]):
                try:
                    rec = json.loads(line)
                except ValueError:
                    break
                if "；".join(sorted(rec.get("diff") or [])) == key:
                    streak += 1
                else:
                    break
    except OSError as e:
        say_swallow("escalate:read", e)
    return {"level": "alert" if streak >= 3 else "watch", "hit": streak,
            "detail": key[:120]}


def check_shift(fp: Dict[str, Any], path: str = "", source: str = "zhenghe") -> List[str]:
    """和上次的指纹比一比，变了就把「哪块变了」说清楚；没变返回空列表。"""
    p = path or _fp_path(source)
    diff: List[str] = []
    old: Dict[str, Any] = {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            old = json.load(f) or {}
    except (OSError, ValueError) as e:
        say_swallow("check_shift:read", e)
    if old:
        for name, label in (("tabs", "页签"), ("heads", "表头"), ("kinds", "可认出的表")):
            a, b = old.get(name) or [], fp.get(name) or []
            gone = [x for x in a if x not in b]
            add = [x for x in b if x not in a]
            if gone:
                diff.append("%s少了 %d 项（%s）" % (label, len(gone), str(gone[:2])[:80]))
            if add:
                diff.append("%s多了 %d 项（%s）" % (label, len(add), str(add[:2])[:80]))
        if old.get("hasTableSwitch") and not fp.get("hasTableSwitch"):
            diff.append("「查看表格」开关不见了，趋势只能留空")
        if old.get("previewBucket") != fp.get("previewBucket"):
            diff.append("预览遮挡档位 %s → %s" % (old.get("previewBucket"), fp.get("previewBucket")))
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(fp, f, ensure_ascii=False, indent=2)
    except OSError as e:
        # 指纹存不下不影响这次读页面，但得留痕，不能当没事
        say_swallow("check_shift:save", e)
    if diff:
        _push_history(fp, diff, source)
    return diff


def probes(b: Any) -> Dict[str, Any]:
    """采前探针：关键选择器还在不在。每天首采前跑一遍，能提前发现改版。"""
    checks = {
        "页签": ".ant-tabs-tab",
        "表格": "table",
        "分页": ".ant-pagination",
        "预览遮挡": ".ant-image-mask",
    }
    out = {}
    for name, sel in checks.items():
        r = b.eval(JS_WAIT + "(" + json.dumps("selector") + "," + json.dumps(sel) + ")")
        out[name] = bool(((r or {}).get("result") or {}).get("ok"))
    return out


def summarize(cap: Dict[str, Any]) -> str:
    """一句话说清这次读到了什么，写进日志给老板看。"""
    marks = cap.get("marks") or {}
    counts = cap.get("counts") or {}
    bits = ["%s %d 条" % (k, v) for k, v in counts.items() if v]
    if "表数" in marks:
        bits.insert(0, "表 %d 张" % marks["表数"])
    s = "、".join(bits) or "什么都没读到"
    lack = [k for k, v in marks.items() if v is False]
    if lack:
        s += "；没点到：%s" % "、".join(lack)
    if cap.get("preview"):
        s += "；页面有 %d 处「预览」遮挡" % cap["preview"]
    if cap.get("shift"):
        s += "；页面结构变了：%s" % "；".join(cap["shift"])
    if cap.get("缺块"):
        s += "；这次没读到：%s" % "、".join(cap["缺块"])
    if cap.get("retry_home"):
        s += "；打开时被弹回首页，重试了一次"
    if cap.get("skeleton"):
        s += "；页面骨架屏一直没消（读到的可能是空表）"
    if cap.get("timed_out"):
        s += "；这条超过 90 秒，已按读到的部分收工"
    tm = cap.get("timing") or {}
    if tm:
        s += "；耗时 %s 秒（打开 %s / 页签 %s）" % (
            tm.get("合计", "?"), tm.get("打开", "?"), tm.get("页签", "?"))
    return s