"""界面自愈智能体：第三方平台改版时，不报错，自己找回来。

小莹跑的是别人的界面（1688、抖店/巨量、快手、小红书、淘宝）。这些站会改版：
"以图搜款"入口换个位置、"佣金"改成"佣金比例"、榜单表格多一列、登录掉线先弹
个滑块……写死选择器的脚本在这种时候只会抛异常，一抛就是一整轮白跑。

这个模块不负责"抓得更深"，只负责**认得出自己走错了哪一步，并且自己纠正**：

    1. 先看这一页还是不是原来那一页（页面指纹：URL 特征 + 标志性文案）
    2. 不是就判断是哪一种：改版 / 跳错页 / 登录过期 / 验证码 / 被限流 / 加载慢
    3. 判定是"改版"就在页面节点里重新找要的东西（精确 → 包含 → 同义 → 模糊）
    4. 找到就记下来，下次直接命中；找不到就给出人能读的结论与下一步建议

约定：**所有入口都返回 dict，永不抛异常**。调用方不需要 try/except，
判断 `res["state"]` / `res["ok"]` 即可。这样"界面变了"只会降级成一句人话，
不会变成红色报错。
"""
from __future__ import annotations

import json
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import app_log
from . import swallow

ROOT = Path(__file__).resolve().parent.parent
STORE_PATH = ROOT / "runtime" / "self_heal.json"
LOG_PATH = ROOT / "runtime" / "logs" / "self_heal.jsonl"

# 找东西的意图 → 页面上常见的叫法（第一个是"标准叫法"，其余是同义/改名后的可能）
INTENTS: Dict[str, Dict[str, Any]] = {
    "img_search_entry": {
        "labels": ["以图搜款", "图片搜索", "搜同款", "按图搜索", "上传图片找货"],
        "kind": "click",
    },
    "rank_tab": {
        "labels": ["热销榜", "热卖榜", "爆款榜", "销量榜", "榜单", "排行"],
        "kind": "click",
    },
    "category_tree": {
        "labels": ["类目", "商品分类", "行业类目", "叶子类目"],
        "kind": "click",
    },
    "detail_price": {"labels": ["售价", "价格", "到手价", "券后价"], "kind": "field"},
    "detail_freight": {"labels": ["运费", "快递费", "物流费", "发货地运费"], "kind": "field"},
    "detail_commission": {"labels": ["佣金", "佣金比例", "佣金率", "达人佣金"], "kind": "field"},
    "detail_sales": {"labels": ["销量", "近30天销量", "月销", "30天销量"], "kind": "field"},
    "detail_creator": {"labels": ["带货达人", "关联达人", "达人", "带货人数"], "kind": "field"},
    "detail_traffic": {
        "labels": ["流量来源", "商品卡", "直播", "短视频", "流量结构"],
        "kind": "field",
    },
    "export_btn": {"labels": ["导出", "下载表格", "导出数据", "导出CSV"], "kind": "click"},
    "next_page": {"labels": ["下一页", "加载更多", "查看更多"], "kind": "click"},
    "search_box": {
        "labels": ["搜索", "搜索商品", "搜一搜", "输入关键词", "商品搜索", "关键词搜索"],
        "kind": "field",
    },
    "filter_panel": {
        "labels": ["筛选", "筛选器", "筛选条件", "高级筛选", "条件筛选", "组合筛选"],
        "kind": "click",
    },
    "shop_entry": {"labels": ["店铺", "店铺名称", "进店", "店铺主页", "查看店铺"], "kind": "click"},
    "detail_entry": {"labels": ["详情", "查看详情", "查看", "进入商品", "商品详情"], "kind": "click"},
    "close_btn": {"labels": ["关闭", "关闭弹窗", "返回", "收起"], "kind": "click"},
}

# 页面类型 → 出现即认得出来的标志文案（命中数越多越确定）
PAGE_SIGNS: Dict[str, List[str]] = {
    "rank_list": ["榜单", "排行", "热销", "销量", "商品"],
    "detail": ["佣金", "销量", "售价", "商品详情", "达人"],
    "img_search": ["以图搜款", "图片搜索", "上传图片", "搜同款"],
    "login": ["登录", "扫码", "手机号", "验证码登录", "密码登录"],
    "home": ["首页", "推荐", "我的", "工作台"],
}

# 各状态的一句人话 + 建议动作（给界面/日志直接用，不用再拼字符串）
ADVICE: Dict[str, Dict[str, str]] = {
    "ok": {"say": "页面正常，元素已命中。", "do": "continue"},
    "renamed": {"say": "页面改版，元素换了名字，已按同义名称找回。", "do": "continue"},
    "moved": {"say": "元素换了位置，已按相邻文案定位找回。", "do": "continue"},
    "version_changed": {
        "say": "页面还在，但要找的元素不见了，多半是这一版界面改了结构。",
        "do": "refresh_selectors",
    },
    "wrong_page": {"say": "当前不在预期的页面上，先去正确的页面。", "do": "navigate"},
    "login_required": {"say": "登录态掉了，需要重新扫码或验证码登录。", "do": "relogin"},
    "captcha": {"say": "遇到滑块/安全验证，需要人工点一下。", "do": "human"},
    "blocked": {"say": "被平台限流或风控提示，先等一会儿再跑。", "do": "cool_down"},
    "slow": {"say": "页面还没加载出内容，等它出来再找。", "do": "wait"},
    "empty": {"say": "页面正常，但当前区块暂无数据（不是改版）。", "do": "continue"},
    "quota": {"say": "额度/套餐/次数不足，先人工确认后再继续。", "do": "human"},
    "forbidden": {"say": "当前账号没有查看权限，跳过并记录。", "do": "skip"},
    "unknown": {"say": "页面没认出来（可能是新版本或跳到了别处）。", "do": "human"},
}

# 各状态在页面正文里的命中词（归一化后做包含匹配）
STATE_WORDS: Dict[str, List[str]] = {
    "captcha": ["滑块", "拖动验证", "安全验证", "人机验证", "请完成验证",
                "图形验证", "拼图验证", "点选文字", "短信验证", "验证码"],
    "blocked": ["访问频繁", "请求过于频繁", "操作频繁", "请求过多", "请稍后再试",
                "访问受限", "风控", "网络繁忙", "访问被拒绝"],
    "login_required": ["扫码登录", "验证码登录", "密码登录", "请登录后", "请先登录",
                       "立即登录", "登录后查看", "手机号登录", "账号登录"],
    "quota": ["额度不足", "套餐到期", "次数用完", "今日次数已用完", "会员专享",
              "开通会员", "余额不足", "配额已用完"],
    "forbidden": ["暂无权限", "没有权限", "无权访问", "权限不足", "无查看权限", "禁止访问"],
    "empty": ["暂无数据", "暂无结果", "没有找到相关", "无相关商品", "空空如也",
              "暂无内容", "没有更多数据", "暂无商品"],
}

# 按钮/链接类意图优先匹配的控件类型；字段类意图不挑控件类型
CLICK_TAGS = {"button", "a", "link", "span", "div", "li", "el-button", "el-link"}

_SIM_OK = 0.62  # 模糊相似度阈值：低于它就当没找到，避免"认错东西"
_MAX_NODES = 4000


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _txt(v: Any) -> str:
    return str(v or "").strip()


def _norm(s: Any) -> str:
    """比较用的归一化：去空白、去标点、小写。"""
    out = []
    for ch in _txt(s):
        if ch.isspace():
            continue
        if ch in "：:，,。.、|/\\-_()（）[]【】":
            continue
        out.append(ch.lower())
    return "".join(out)


def _sim(a: Any, b: Any) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.9
    return SequenceMatcher(None, na, nb).ratio()


def _nodes(page: Any) -> List[Dict[str, str]]:
    """把外部页面描述清洗成统一节点列表；脏数据一律丢弃，不抛。"""
    raw = []
    if isinstance(page, dict):
        raw = page.get("nodes") or []
    elif isinstance(page, (list, tuple)):
        raw = list(page)
    out: List[Dict[str, str]] = []
    for item in raw[:_MAX_NODES]:
        if not isinstance(item, dict):
            continue
        text = _txt(item.get("text") or item.get("label") or item.get("name"))
        sel = _txt(item.get("sel") or item.get("selector") or item.get("css"))
        if not text and not sel:
            continue
        out.append(
            {
                "text": text,
                "sel": sel,
                "role": _txt(item.get("role") or item.get("tag") or item.get("type")),
                "tag": _txt(item.get("tag")),
            }
        )
    return out


def _body(page: Any) -> str:
    if isinstance(page, dict):
        return _txt(page.get("text") or page.get("body") or page.get("content"))
    return ""


def _url(page: Any) -> str:
    return _txt(page.get("url") if isinstance(page, dict) else "").lower()


def fingerprint(page: Any) -> Dict[str, Any]:
    """这一页是什么页。返回 kind / score / 命中词；认不出来 kind 为 unknown。"""
    body = _norm(_body(page))
    best, best_hits = "unknown", 0
    for kind, signs in PAGE_SIGNS.items():
        hits = sum(1 for s in signs if _norm(s) and _norm(s) in body)
        if hits > best_hits:
            best, best_hits = kind, hits
    url = _url(page)
    if best_hits == 0:
        # 正文空/太短时退回按域名判断（改版常见：正文还没渲染出来）
        if "1688.com" in url:
            best = "img_search" if "image" in url or "pic" in url else best
        elif any(k in url for k in ("douyin", "jinritemai", "kuaishou", "xiaohongshu")):
            best = "rank_list" if "rank" in url or "board" in url else best
    score = round(best_hits / max(1, len(PAGE_SIGNS.get(best, [1]))), 2) if best != "unknown" else 0.0
    return {"kind": best, "score": score, "hits": best_hits}


def classify_body(body: Any, url: str = "") -> Dict[str, Any]:
    """纯文本归类：登录/验证/限流/额度/权限/加载/空态。脱离页面对象，可被主链路复用。

    永不抛异常；认不出返回空 state。强状态优先匹配，空态词面宽泛放最后，避免误判正常页。
    """
    try:
        body_n = _norm(body)
        url_n = _txt(url).lower()

        def hit(state: str) -> Optional[str]:
            for k in STATE_WORDS.get(state, []):
                if _norm(k) and _norm(k) in body_n:
                    return k
            return None

        # 强状态优先：验证 / 限流 / 登录 / 额度 / 权限
        for state in ("captcha", "blocked", "login_required", "quota", "forbidden"):
            w = hit(state)
            if w:
                return {"state": state, "why": "页面命中「%s」" % w}
        if any(k in url_n for k in ("login", "passport", "signin")):
            return {"state": "login_required", "why": "URL 指向登录页"}
        if len(body_n) < 40 and any(k in body_n for k in ("加载", "loading", "请稍候")):
            return {"state": "slow", "why": "页面仍在加载"}
        # 空态放最后：词面宽泛，避免把正常页误判成空
        w = hit("empty")
        if w:
            return {"state": "empty", "why": "页面出现空态提示「%s」" % w}
        return {"state": "", "why": ""}
    except Exception as e:  # 归类自身出错不阻断主流程
        swallow.note("self_heal:classify_body", e)
        return {"state": "", "why": ""}


def _locale(page: Any) -> Dict[str, Any]:
    """登录/验证码/限流/未加载/空态这些"不是改版"的状态先排掉，别当改版去乱找。"""
    return classify_body(_body(page), _url(page))


def locate(page: Any, intent: str, stored: str = "") -> Dict[str, Any]:
    """在页面节点里找 intent 对应的东西。

    策略顺序：已存选择器 → 精确同名 → 包含 → 同义标签 → 模糊相似。
    返回 ok / node / by / score；找不到 ok=False，score 为最接近的相似度。
    """
    spec = INTENTS.get(intent) or {}
    labels = [str(x) for x in (spec.get("labels") or [])]
    nodes = _nodes(page)
    if not nodes:
        return {"ok": False, "node": None, "by": "none", "score": 0.0, "reason": "页面没有可用节点"}

    if stored:
        for n in nodes:
            if stored and n["sel"] == stored:
                return {"ok": True, "node": n, "by": "stored", "score": 1.0}

    want = _norm(labels[0]) if labels else ""
    for n in nodes:
        if want and _norm(n["text"]) == want:
            return {"ok": True, "node": n, "by": "exact", "score": 1.0}
    for n in nodes:
        if want and want in _norm(n["text"]):
            return {"ok": True, "node": n, "by": "contains", "score": 0.92}

    for label in labels[1:]:
        key = _norm(label)
        for n in nodes:
            if key and (key == _norm(n["text"]) or key in _norm(n["text"])):
                return {"ok": True, "node": n, "by": "alias", "score": 0.86}

    want_kind = str(spec.get("kind") or "")
    best_node, best_score, best_adj = None, 0.0, -1.0
    for n in nodes:
        for label in labels:
            s = _sim(n["text"], label)
            bonus = 0.0
            if want_kind == "click" and n.get("tag") in CLICK_TAGS:
                bonus = 0.05  # 同分优先按钮/链接；不抬达标阈值
            adj = s + bonus
            if adj > best_adj:
                best_node, best_score, best_adj = n, s, adj
    if best_node is not None and best_score >= _SIM_OK:
        return {"ok": True, "node": best_node, "by": "fuzzy", "score": round(best_score, 2)}
    return {
        "ok": False,
        "node": best_node,
        "by": "none",
        "score": round(best_score, 2),
        "reason": "没有足够像的节点",
    }


def diagnose(page: Any, intent: str = "", expect: str = "", stored: str = "") -> Dict[str, Any]:
    """一次判定：这一页是什么、要的东西在不在、不在是哪一种不在。永不抛。"""
    try:
        fp = fingerprint(page)
        env = _locale(page)
        res: Dict[str, Any] = {
            "state": "unknown",
            "kind": fp["kind"],
            "intent": intent,
            "expect": expect,
            "say": "",
            "do": "human",
            "node": None,
            "score": 0.0,
            "why": env["why"],
            "at": _now(),
        }
        if env["state"]:
            res.update({"state": env["state"], **ADVICE[env["state"]]})
            return res
        if expect and fp["kind"] != expect:
            res.update({"state": "wrong_page", **ADVICE["wrong_page"]})
            res["why"] = "期望 %s，实际 %s" % (expect, fp["kind"])
            return res
        if not intent:
            res.update({"state": "ok", **ADVICE["ok"]})
            return res
        hit = locate(page, intent, stored=stored)
        if hit["ok"]:
            by = hit["by"]
            state = "ok" if by in ("stored", "exact") else ("renamed" if by in ("alias", "fuzzy") else "moved")
            res.update({"state": state, **ADVICE[state]})
            res["node"] = hit["node"]
            res["score"] = hit["score"]
            return res
        res.update({"state": "version_changed", **ADVICE["version_changed"]})
        res["score"] = hit["score"]
        res["why"] = hit.get("reason", "")
        return res
    except Exception as e:  # 自愈模块自己也不能把主流程带崩
        swallow.note("self_heal:diagnose", e)
        return {"state": "unknown", **ADVICE["unknown"], "intent": intent, "node": None, "at": _now()}


class Agent:
    """带记忆的小自愈体：记住"这个名字在这台机器上现在是这个选择器"。"""

    def __init__(self, path: Path = STORE_PATH, log_path: Path = LOG_PATH) -> None:
        self.path = path
        self.log_path = log_path
        self._mem: Optional[Dict[str, Dict[str, Any]]] = None

    # ---- 记忆
    def _load(self) -> Dict[str, Dict[str, Any]]:
        if self._mem is not None:
            return self._mem
        data: Dict[str, Dict[str, Any]] = {}
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if isinstance(v, dict) and _txt(v.get("sel")):
                            data[str(k)] = v
        except Exception as e:
            swallow.note("self_heal:_load", e)
        self._mem = data
        return data

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._load(), ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except Exception as e:
            swallow.note("self_heal:_save", e)

    def known(self, key: str) -> str:
        return _txt((self._load().get(key) or {}).get("sel"))

    def learn(self, key: str, node: Dict[str, Any], by: str = "") -> bool:
        """记住一次成功定位；同一个 key 只在选择器变化时写盘，避免反复 IO。"""
        sel = _txt((node or {}).get("sel"))
        if not sel:
            return False
        mem = self._load()
        old = mem.get(key) or {}
        if old.get("sel") == sel:
            old["hits"] = int(old.get("hits") or 0) + 1
            return False
        mem[key] = {
            "sel": sel,
            "text": _txt((node or {}).get("text")),
            "by": by,
            "hits": int(old.get("hits") or 0) + 1,
            "at": _now(),
        }
        self._save()
        app_log.info("self-heal", "记住 %s -> %s（%s）" % (key, sel, by or "?"))
        return True

    # ---- 主流程接口
    def check(self, page: Any, intent: str = "", expect: str = "", key: str = "") -> Dict[str, Any]:
        """判定 + 学会了就自动记事。key 为空时用 intent 当记忆键。"""
        res = diagnose(page, intent=intent, expect=expect, stored=self.known(key or intent))
        node = res.get("node")
        if res.get("state") in ("ok", "renamed", "moved") and isinstance(node, dict):
            self.learn(key or intent, node, by=str(res.get("state")))
        self._journal(res)
        return res

    def heal(self, page: Any, intent: str, expect: str = "", key: str = "") -> Dict[str, Any]:
        """改版后重找一遍：先按同义/模糊定位，成功就写进记忆。"""
        res = diagnose(page, intent=intent, expect=expect, stored="")
        if isinstance(res.get("node"), dict) and res["state"] in ("renamed", "moved"):
            self.learn(key or intent, res["node"], by=res["state"])
        if res["state"] == "version_changed":
            res["say"] = "%s：%s 建议：抓一次页面快照后重记选择器。" % (
                ADVICE["version_changed"]["say"],
                intent,
            )
        self._journal(res)
        return res

    def _journal(self, res: Dict[str, Any]) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(
                {
                    "at": res.get("at") or _now(),
                    "state": res.get("state"),
                    "kind": res.get("kind"),
                    "intent": res.get("intent"),
                    "score": res.get("score"),
                    "why": res.get("why", ""),
                },
                ensure_ascii=False,
            )
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception as e:
            swallow.note("self_heal:_journal", e)

    def stats(self) -> Dict[str, Any]:
        mem = self._load()
        kinds: Dict[str, int] = {}
        for v in mem.values():
            k = _txt(v.get("by")) or "?"
            kinds[k] = kinds.get(k, 0) + 1
        return {"learned": len(mem), "by": kinds, "file": str(self.path)}

    def report(self) -> str:
        """给人看的一行结论（界面提示、日志尾都能直接用）。"""
        st = self.stats()
        return "自愈体：已记住 %d 个元素定位%s" % (
            st["learned"],
            ("（" + "、".join("%s %d" % kv for kv in st["by"].items()) + "）") if st["by"] else "",
        )


_AGENT: Optional[Agent] = None


def get_agent() -> Agent:
    global _AGENT
    if _AGENT is None:
        _AGENT = Agent()
    return _AGENT