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
import re
import time
from typing import Any, Dict, List, Optional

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
  const out = {url: location.href, title: document.title, tables: [], lines: []};
  // 1) 正文行：概览卡片是「标签一行、值一行」，按行读最稳
  const raw = String(document.body.innerText || '').split('\n').map(clean).filter(Boolean);
  out.lines = raw.slice(0, 1200);
  // 2) 所有表格：表头 + 行（最多 80 行，评论/达人列表只要前 20）
  document.querySelectorAll('table').forEach((t) => {
    const trs = [...t.querySelectorAll('tr')];
    if (!trs.length) return;
    const head = [...trs[0].querySelectorAll('th,td')].map(d => clean(d.innerText));
    if (!head.length) return;
    const rows = trs.slice(1, 81).map(tr =>
      [...tr.querySelectorAll('td')].map(d => clean(d.innerText)));
    out.tables.push({head: head, rows: rows.filter(r => r.some(c => c))});
  });
  // 3) 降级信号：付费墙/未登录时整块被换成「预览」
  out.preview = (String(document.body.innerText || '').match(/预览/g) || []).length;
  out.login = /注册\/登录/.test(String(document.body.innerText || ''));
  return out;
})()
"""

JS_CLICK = r"""
((label) => {
  const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  const all = [...document.querySelectorAll('span,div,button,a,li')];
  // 精确等优先，其次「以它开头」（页签里带图标时会多几个字）
  let hit = all.find(el => clean(el.innerText) === label);
  if (!hit) hit = all.find(el => clean(el.innerText).indexOf(label) === 0 && clean(el.innerText).length <= label.length + 6);
  if (!hit) return {ok: false, why: 'not-found'};
  try { hit.scrollIntoView({block: 'center'}); } catch (e) {}
  hit.click();
  return {ok: true, tag: hit.tagName, cls: String(hit.className).slice(0, 60)};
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


def _click(b: Any, label: str) -> Dict[str, Any]:
    r = b.eval(JS_CLICK + "(" + json.dumps(label, ensure_ascii=False) + ")")
    val = r.get("result") if isinstance(r, dict) else None
    return val if isinstance(val, dict) else {"ok": False}


def _iter_rows(tables: List[Dict[str, Any]]):
    """把所有表的行摊平。明细表有的带表头、有的不带，只能按行内容认。"""
    for t in tables or []:
        for r in t.get("rows") or []:
            if r:
                yield r


def capture(b: Any, pid: str, base_url: str, wait: float = 12.0,
            want_reviews: int = 20, log: Optional[Any] = None) -> Dict[str, Any]:
    """打开一个商品的郑和详情，把能读的都读回来。

    顺序很关键：**先把商品头部和概览卡片读下来**，再去点页签。
    点完页签后页面会把上半部分换成「预览」遮挡，那时候再读头部就只剩空壳，
    同一份 dumped 文本里还混着投流表的「汇总销售额」，很容易串值。
    """
    say = log or (lambda *a, **k: None)
    url = "%s/product/search/detail?id=%s" % (base_url, pid)
    st = b.open(url, wait=wait)
    if not (st or {}).get("ok"):
        # 打开超时不一定是失败：页面常报 timeout 但内容已渲染，先看正文
        say("详情页打开返回：%s" % ((st or {}).get("error") or "无错误"))
    time.sleep(2.5)

    cap = {"ok": False, "pid": pid, "url": url, "marks": {}, "tables": [],
           "lines": [], "head_lines": [], "preview": 0, "login": False, "why": ""}
    snap = _snap(b)
    if not snap:
        cap["why"] = "页面没读到内容（未登录或被拦）"
        return cap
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
    tables = list(snap.get("tables") or [])

    text = head_text
    if "商品类目" not in text and "商品概览" not in text:
        cap["why"] = "详情页没有商品内容（可能未登录）"
        return cap

    b.eval(JS_SCROLL + "")
    time.sleep(1.6)

    # 趋势：点「查看表格」，把 canvas 换成表
    hit = _click(b, "查看表格")
    cap["marks"]["查看表格"] = bool(hit.get("ok"))
    if hit.get("ok"):
        time.sleep(1.6)
        tables += ((_snap(b) or {}).get("tables") or [])

    # 各页签：点开才会把对应表格挂进 DOM
    for tab in ("投流分析", "商品评论"):
        r = _click(b, tab)
        cap["marks"]["页签:" + tab] = bool((r or {}).get("ok"))
        if (r or {}).get("ok"):
            time.sleep(2.2)
    b.eval(JS_SCROLL + "")
    time.sleep(1.8)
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
        got = len(parse_reviews(tables, limit=want_reviews))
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
                got = len(parse_reviews(tables, limit=want_reviews))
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

    # 按「表头 + 首行」去重：带货方式和销售渠道两张表表头一模一样，
    # 只按表头去重会把第二张（销售渠道）吃掉。表头全空的明细表要保留，
    # 投流和评论的数据行就在这种表里。
    seen = set()
    merged: List[Dict[str, Any]] = []
    for t in tables:
        head = tuple(str(h) for h in (t.get("head") or []))
        rows = t.get("rows") or []
        if not rows:
            continue
        first = tuple(str(c) for c in rows[0])
        sig = "|".join(head) + "#" + "|".join(first)
        if sig in seen:
            continue
        seen.add(sig)
        merged.append({"head": list(head), "rows": rows})
    cap["tables"] = merged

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
    """
    out: List[Dict[str, Any]] = []
    for r in _iter_rows(tables):
        if len(r) < 8 or not str(r[0]).startswith("Ads"):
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


def parse_reviews(tables: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    """商品评论。按行内容认：第三格是「好评/中评/差评」才是评论行。

    郑和自己标了情绪，直接用它标的；星级它没渲染成文本，就留空，不猜。
    """
    out: List[Dict[str, Any]] = []
    mood_of = {"好评": "good", "中评": "mid", "差评": "bad"}
    for r in _iter_rows(tables):
        if len(r) < 5 or r[3] not in mood_of:
            continue
        body = str(r[1])
        if not body:
            continue
        star = cn_num(r[2])
        out.append({
            "review_id": "%s|%s" % (r[0], r[4]),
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
    if title:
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
    return s