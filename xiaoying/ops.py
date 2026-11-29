# -*- coding: utf-8 -*-
"""6 个「AI 操作屏幕」动作的实现 + 组件注册表。

每个动作都是纯函数式签名：run(ctx, params) -> Result
ctx 里携带 截图/大模型/OCR/日志/中止信号/人工兜底回调。
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageOps

from . import input as inp
from .screen import Shot, capture, crop
from .vision import OCR, OcrWord, LLM, LLMError


# ------------------------------------------------------------------ 基础设施
class Aborted(RuntimeError):
    pass


@dataclass
class Result:
    ok: bool
    message: str = ""
    data: Any = None
    extra: Dict[str, Any] = field(default_factory=dict)


class Ctx:
    def __init__(
        self,
        cfg: Dict[str, Any],
        llm: Optional[LLM] = None,
        ocr: Optional[OCR] = None,
        log=None,
        ask_text=None,
        abort: Optional[threading.Event] = None,
        confirm=None,
    ):
        self.cfg = cfg
        self.llm = llm or LLM(cfg)
        self.llm.cfg["_shot_max_width"] = cfg.get("runtime", {}).get("screenshot_max_width", 1280)
        self.ocr = ocr or OCR(cfg)
        self._log = log or (lambda msg, level="info": None)
        self._ask_text = ask_text
        self._confirm = confirm
        self.abort = abort or threading.Event()
        # 流程变量：步骤可把结果写进来，后续步骤用 {{变量名}} 引用
        self.vars: Dict[str, Any] = {}
        # 当前执行步骤上下文（供调度审批队列定位“哪一步要确认”）
        self.current_step: Dict[str, Any] = {}
        # 六集成点统一网关（同一份 config 复用）
        try:
            from .assistant import get_assistant
            self.assistant = get_assistant(cfg)
            self.condition = None
        except Exception:
            self.assistant = None

    def log(self, msg: str, level: str = "info") -> None:
        self._log(msg, level)

    def check(self) -> None:
        if self.abort.is_set():
            raise Aborted("用户已停止")

    def shot(self, region: Optional[Tuple[int, int, int, int]] = None) -> Shot:
        self.check()
        return capture(region)

    def ask_text(self, image: Image.Image, title: str, prompt: str) -> str:
        if not self._ask_text:
            return ""
        self.log(prompt, "warn")
        return self._ask_text(image, title, prompt) or ""

    def confirm(self, title: str, prompt: str) -> bool:
        """高风险动作二次确认；没有 UI 回调时默认拒绝。"""
        if not self._confirm:
            self.log(f"高风险动作被安全闸拦下（无人工确认）：{title}", "warn")
            return False
        try:
            return bool(self._confirm(title, prompt))
        except Exception as e:
            self.log(f"确认失败，按拒绝处理：{e}", "warn")
            return False

    # ---------- 定位：OCR 优先，视觉兜底 ----------
    def find_word(self, shot: Shot, needle: str, exact: bool = False) -> Optional[OcrWord]:
        return self.ocr.find(shot.image, needle, exact=exact) if self.ocr.available else None

    def ground(self, shot: Shot, target: str, hint: str = "") -> Optional[Tuple[int, int, int, int]]:
        """返回截图内像素框 (x1,y1,x2,y2)。"""
        if not self.llm.ready:
            return None
        try:
            g = self.llm.ground(shot.image, target, hint)
        except LLMError as e:
            self.log(f"视觉定位失败：{e}", "warn")
            return None
        if not g.get("found"):
            return None
        return _norm_box(shot, g)

    def locate(self, shot: Shot, target: str, hint: str = "") -> Optional[Tuple[int, int, int, int]]:
        w = self.find_word(shot, target)
        if w:
            return (w.left, w.top, w.right, w.bottom)
        return self.ground(shot, target, hint)


def _norm_box(shot: Shot, g: Dict[str, Any]) -> Tuple[int, int, int, int]:
    x = float(g.get("x", 0)); y = float(g.get("y", 0))
    w = float(g.get("w", 0)); h = float(g.get("h", 0))
    x1 = int(shot.left + x / 1000.0 * shot.width)
    y1 = int(shot.top + y / 1000.0 * shot.height)
    x2 = int(x1 + w / 1000.0 * shot.width)
    y2 = int(y1 + h / 1000.0 * shot.height)
    return x1, y1, max(x2, x1 + 4), max(y2, y1 + 4)


def _center(box: Tuple[int, int, int, int]) -> Tuple[int, int]:
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


def _adapter(shot: Shot, box: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    """把「相对屏幕」的框换成「相对截图」的框。"""
    return box[0] - shot.left, box[1] - shot.top, box[2] - shot.left, box[3] - shot.top


def parse_region(v: Any) -> Optional[Tuple[int, int, int, int]]:
    """支持 'full' / 'l,t,w,h' / [l,t,w,h] / {x,y,w,h}。"""
    if not v or v in ("full", "全屏", "all"):
        return None
    try:
        if isinstance(v, str):
            nums = [int(float(x)) for x in re.split(r"[,\s]+", v.strip()) if x]
            if len(nums) == 4:
                return nums[0], nums[1], nums[2], nums[3]
            return None
        if isinstance(v, (list, tuple)) and len(v) == 4:
            return tuple(int(float(x)) for x in v)  # type: ignore
        if isinstance(v, dict):
            return int(v["x"]), int(v["y"]), int(v["w"]), int(v["h"])
    except Exception:
        return None
    return None


def resolve_date(text: str) -> str:
    """把 today / tomorrow / +3 / 2026-11-24 / 11-24 统一成 YYYY-MM-DD。"""
    t = (text or "").strip().lower()
    today = date.today()
    if not t or t in ("today", "今天"):
        return today.strftime("%Y-%m-%d")
    if t in ("tomorrow", "明天"):
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")
    if t in ("昨天", "yesterday"):
        return (today - timedelta(days=1)).strftime("%Y-%m-%d")
    m = re.fullmatch(r"\+\s*(\d+)", t)
    if m:
        return (today + timedelta(days=int(m.group(1)))).strftime("%Y-%m-%d")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        return t
    m = re.fullmatch(r"(\d{1,2})[-/月](\d{1,2})日?", t)
    if m:
        return f"{today.year}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return text.strip()


# ------------------------------------------------------------------ 1. 选择日期(AI)
def run_pick_date(ctx: Ctx, p: Dict[str, Any]) -> Result:
    target = resolve_date(str(p.get("date") or "+1"))
    anchor = str(p.get("anchor") or "日期")
    fmt = str(p.get("format") or "%Y-%m-%d")
    try:
        target = date.fromisoformat(target).strftime(fmt)
    except Exception:
        pass
    use_calendar = bool(p.get("use_calendar", False))

    shot = ctx.shot()
    box = ctx.locate(shot, anchor, "日期 / 时间选择输入框")
    if not box:
        return Result(False, f"屏幕上没找到「{anchor}」，可调整锚点文字或框选区域")

    cx, cy = _center(box)
    # 若命中是标签文字，输入框通常在其右侧
    if p.get("label_mode", True) and ctx.ocr.available:
        cx = box[2] + int(min(180, shot.width * 0.08))
    inp.click(cx, cy, delay=0.35)
    ctx.check()
    inp.clear_field()
    inp.type_text(target, delay=0.25)
    inp.key("enter", delay=0.35)

    if use_calendar:
        time.sleep(0.5)
        shot2 = ctx.shot()
        day = str(int(target.split("-")[-1])) if "-" in target else str(int(re.sub(r"\D", "", target) or 1))
        w = ctx.ocr.find(shot2.image, day, exact=True) if ctx.ocr.available else None
        if w:
            inp.click(*shot2.to_abs(w.cx, w.cy), delay=0.4)
            inp.key("enter", delay=0.3)
            ctx.log(f"日历弹层选中 {day} 日", "info")
        else:
            ctx.log("日历弹层没识别到目标日，已保留直接输入的结果", "warn")

    # 回读校验
    time.sleep(0.4)
    verify = "未校验"
    try:
        shot3 = ctx.shot()
        text = ctx.ocr.read_text(shot3.image) if ctx.ocr.available else ""
        digits = re.sub(r"\D", "", target)
        if text:
            verify = "回读命中" if (target in text or (digits and digits[-4:] in re.sub(r"\D", "", text))) else "回读未见目标日期"
    except Exception:
        pass
    return Result(True, f"已填入 {target}（{verify}）", {"date": target, "box": box})


# ------------------------------------------------------------------ 2. 提取屏幕数据(AI)
def run_extract_data(ctx: Ctx, p: Dict[str, Any]) -> Result:
    instruction = str(p.get("instruction") or "提取屏幕上所有结构化数据")
    keys = str(p.get("keys") or "").strip()
    shot = ctx.shot()
    region = parse_region(p.get("region"))
    img = crop(shot, _adapter(shot, (region[0], region[1], region[0] + region[2], region[1] + region[3]))) if region else shot.image

    if ctx.llm.ready:
        schema = f"字段：{keys}。" if keys else ""
        prompt = (
            f"{instruction}\n{schema}"
            "把画面中的数据整理成 JSON：{\"rows\":[{字段:值}],\"note\":\"\"}。"
            "保留原文字段名，数字不要加千分位，空值用空字符串。最多 200 行。"
        )
        try:
            data = ctx.llm.vision_json(img, prompt, max_tokens=2000)
            rows = data.get("rows") if isinstance(data, dict) else data
            if not isinstance(rows, list):
                rows = []
            ctx.log(f"视觉抽取到 {len(rows)} 行", "ok")
            note = str((data or {}).get("note", "") if isinstance(data, dict) else "")
            fields = [k.strip() for k in re.split(r"[,，、]", keys) if k.strip()]
            extra: Dict[str, Any] = {}
            # 集成点三：规则抽取已完成后，助手只做「解释」，且数字必须与表格逐一比对
            if getattr(ctx, "assistant", None) is not None and getattr(ctx.assistant, "available", False):
                try:
                    from .ai_extract import Extractor, needs_assistant
                    if needs_assistant(rows, fields, want_notes=bool(p.get("explain"))):
                        ex = Extractor(ctx.assistant).explain(instruction, rows, fields,
                                                              capture_id=str(id(shot)))
                        if ex.get("status") == "ok" and ex.get("called"):
                            note = (ex.get("summary") or note)
                            extra = {"summary": ex.get("summary"), "anomalies": ex.get("anomalies"),
                                     "suggested_variables": ex.get("suggested_variables"),
                                     "ai_note": "由助手基于本次采集生成"}
                        elif ex.get("status") == "error":
                            ctx.log("数据说明不可用，原始数据不受影响", "warn")
                            extra = {"note_error": ex.get("message")}
                except Exception as e:
                    ctx.log(f"数据说明生成失败（原始数据不受影响）：{e}", "warn")
            return Result(True, f"提取到 {len(rows)} 行数据",
                          {"rows": rows, "note": note, **extra})
        except LLMError as e:
            ctx.log(f"视觉抽取失败，转 OCR：{e}", "warn")

    if not ctx.ocr.available:
        return Result(False, "未配置大模型，且本机没有可用的 Tesseract OCR")

    lines = [ln for ln in ctx.ocr.read_text(img).splitlines() if ln.strip()]
    rows = [{"行号": i + 1, "文本": ln} for i, ln in enumerate(lines)]
    return Result(True, f"OCR 兜底提取 {len(rows)} 行", {"rows": rows, "note": "无大模型，按文本行输出"})


# ------------------------------------------------------------------ 3. 填写表单(AI)
def _parse_fields(raw: Any) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    if isinstance(raw, dict):
        return [(str(k), str(v)) for k, v in raw.items()]
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict):
                out.append((str(item.get("label", "")), str(item.get("value", ""))))
            elif isinstance(item, str):
                out.extend(_parse_fields(item))
        return [(k, v) for k, v in out if k]
    text = str(raw or "")
    for seg in re.split(r"[;\n]+", text):
        seg = seg.strip()
        if not seg:
            continue
        for sep in ("=", "：", ":"):
            if sep in seg:
                k, v = seg.split(sep, 1)
                out.append((k.strip(), v.strip()))
                break
        else:
            out.append((seg, ""))
    return [(k, v) for k, v in out if k]


def run_fill_form(ctx: Ctx, p: Dict[str, Any]) -> Result:
    fields = _parse_fields(p.get("fields"))
    if not fields:
        return Result(False, "没有可填写的字段，格式：姓名=张三;电话=13800000000")
    shot = ctx.shot()
    done, miss = [], []
    for label, value in fields:
        ctx.check()
        box = ctx.locate(shot, label, "该字段右侧的输入框")
        if not box:
            miss.append(label)
            ctx.log(f"未定位到字段「{label}」", "warn")
            continue
        cx, cy = _center(box)
        if ctx.ocr.available and p.get("label_mode", True):
            # OCR 命中的是标签，输入框在其右侧
            cx = box[2] + int(min(220, shot.width * 0.1))
        inp.click(cx, cy, delay=0.3)
        inp.clear_field()
        if value:
            inp.type_text(value, delay=0.25)
        inp.key("tab", delay=0.2)
        done.append(f"{label}={value}")
        ctx.log(f"填写 {label} → {value}", "info")

    ok = len(done) == len(fields)
    msg = f"已填写 {len(done)}/{len(fields)} 个字段"
    if miss:
        msg += "；未找到：" + "、".join(miss)
    return Result(ok, msg, {"filled": done, "missing": miss})


# ------------------------------------------------------------------ 4. 处理验证码(AI)
def _prep(img: Image.Image) -> Image.Image:
    g = ImageOps.grayscale(img)
    g = ImageOps.autocontrast(g)
    g = g.resize((g.width * 3, g.height * 3), Image.LANCZOS)
    return g.point(lambda v: 255 if v > 150 else 0)


def _filter_code(text: str, length: int = 0) -> str:
    code = re.sub(r"[^A-Za-z0-9]", "", text or "")
    if length and len(code) > length:
        code = code[:length]
    return code


def _slider_gap_x(img: Image.Image) -> Optional[int]:
    """滑块拼图缺口检测：找竖直方向边缘能量最低的列。"""
    g = ImageOps.grayscale(img)
    w, h = g.size
    if w < 20 or h < 10:
        return None
    px = g.load()
    best_x, best_score = None, 1e9
    for x in range(int(w * 0.2), int(w * 0.9)):
        score = 0
        for y in range(0, h, 3):
            score += abs(px[x, y] - px[x - 1, y]) + abs(px[x, y] - px[x - 2, y])
        if score < best_score:
            best_score, best_x = score, x
    return best_x


def run_captcha(ctx: Ctx, p: Dict[str, Any]) -> Result:
    mode = str(p.get("mode") or "auto")
    shot = ctx.shot()
    anchor = str(p.get("anchor") or "验证码")
    word = ctx.find_word(shot, anchor)
    box = (word.left, word.top, word.right, word.bottom) if word else ctx.locate(shot, anchor, "验证码图片或滑块条")
    if not box:
        return Result(False, "没找到验证码区域，可用「锚点」改成验证码旁的文字，或配置大模型")

    if word:
        # 命中的是「验证码」文字标签：把标签右侧的图片一起框进来
        pad_y = max(20, word.height)
        region = (
            max(0, word.left - 6),
            max(0, word.top - pad_y),
            min(shot.width, word.right + int(shot.width * 0.28)),
            min(shot.height, word.bottom + pad_y),
        )
    else:
        pad = 8
        region = (max(0, box[0] - shot.left - pad), max(0, box[1] - shot.top - pad),
                  min(shot.width, box[2] - shot.left + pad), min(shot.height, box[3] - shot.top + pad))

    if "slider" in mode or "滑块" in mode:
        img = crop(shot, region)
        gap = _slider_gap_x(img)
        if gap is None:
            return Result(False, "滑块缺口识别失败，可改用人工模式")
        start_x = shot.left + region[0] + int(img.width * 0.06)
        cy = shot.top + region[1] + img.height // 2
        inp.drag(start_x, cy, shot.left + region[0] + gap, cy, duration=1.0)
        ctx.log(f"滑块拖动 {gap}px", "ok")
        return Result(True, "已完成滑块拖动", {"gap": gap})

    img = crop(shot, region)
    code = ""
    if ctx.ocr.available:
        code = _filter_code(ctx.ocr.read_text(_prep(img)), int(p.get("length") or 0))
    if not code and ctx.llm.ready:
        try:
            txt = ctx.llm.vision(
                _prep(img),
                "这是验证码图片，只输出其中的字符（字母+数字），不要任何其他文字。",
                max_tokens=30,
            )
            code = _filter_code(txt, int(p.get("length") or 0))
        except LLMError as e:
            ctx.log(f"视觉识别验证码失败：{e}", "warn")
    if not code and p.get("allow_manual", True):
        code = _filter_code(ctx.ask_text(img, "人工识别验证码", "自动识别失败，请手动输入图中的验证码"), int(p.get("length") or 0))
    if not code:
        return Result(False, "验证码识别失败，可开启人工兜底或补充字符长度")

    # 填写到输入框：默认取验证码框左侧/下方的输入框
    input_box = ctx.locate(shot, str(p.get("input_hint") or "验证码"), "验证码输入框") or box
    cx, cy = _center(input_box)
    if input_box == box:
        cx = max(shot.left + 30, box[0] - int(shot.width * 0.12))
    inp.click(cx, cy, delay=0.3)
    inp.clear_field()
    inp.type_text(code, delay=0.3)
    if p.get("submit", False):
        inp.key("enter", delay=0.4)
    return Result(True, f"验证码「{code}」已填入", {"code": code})


# ------------------------------------------------------------------ 5. IF 屏幕满足条件(AI)
def _eval_text_expr(text: str, expr: str) -> Optional[bool]:
    low = expr.lower()
    if "不包含" in expr or "not contains" in low:
        v = re.split(r"不包含|not contains", expr, maxsplit=1)[-1].strip(" :：")
        return v not in text
    m = re.search(r"(包含|contains|存在|appears?|出现)\s*[:：]?\s*(.+)", expr, re.I)
    if m:
        v = m.group(2).strip()
        return v in text
    m = re.search(r"(正则|regex)\s*[:：]\s*(.+)", expr, re.I)
    if m:
        try:
            return re.search(m.group(2), text) is not None
        except re.error:
            return None
    if "为空" in expr or "empty" in low:
        return not text.strip()
    return None


def _condition_screen(ctx: Ctx, shot) -> Dict[str, Any]:
    """把当前屏幕整理成条件判定要用的轻量 ScreenContext（不含原图）。

    元素优先取 Win32 窗口树（真实控件文字 + 类名），OCR 词框只做补充；
    窗口树不可用时自动退回纯 OCR，不会因为采集失败就判不了条件。
    """
    tree: Dict[str, Any] = {}
    make_elements = None
    try:
        from .screen_tree import capture, make_elements
        tree = capture()
    except Exception:
        tree = {}
        make_elements = None
    words = []
    try:
        words = ctx.ocr.read(shot.image) if ctx.ocr.available else []
    except Exception:
        words = []

    rows = []
    for w in (tree.get("windows") or []):
        rows.append({"text": w.get("title"), "cls": "window", "rect": w.get("rect"),
                     "idx": len(rows), "enabled": True, "source": "uia-win"})
    for e in (tree.get("elements") or []):
        rows.append({"text": e.get("name"), "cls": e.get("kind"), "rect": e.get("rect"),
                     "idx": len(rows), "enabled": e.get("enabled", True),
                     "source": "uia", "value": e.get("value")})
    for w in words[:40]:
        rows.append({"text": w.text, "cls": "ocr", "rect": [w.left, w.top, w.width, w.height],
                     "idx": len(rows), "enabled": True, "source": "ocr"})

    try:
        elements = make_elements(rows, 70) if rows else []
    except Exception:
        elements = []
    colors = {}
    for w in words[:40]:
        try:
            px = shot.image.getpixel((min(w.cx, shot.image.width - 1),
                                      min(w.cy, shot.image.height - 1)))
            if isinstance(px, tuple) and len(px) >= 3:
                colors[w.text] = "#%02x%02x%02x" % px[:3]
        except Exception:
            pass
    return {"elements": elements,
            "ocr_blocks": [{"text": w.text, "rect": [w.left, w.top, w.width, w.height]} for w in words[:60]],
            "colors": colors, "values": {},
            "window": {"title": tree.get("foreground") or "",
                       "windows": [x.get("title") for x in (tree.get("windows") or [])[:5]],
                       "source": "uia+ocr" if tree.get("ok") else "ocr"},
            "tree_ok": bool(tree.get("ok")),
            "tree_reason": tree.get("reason") or ""}



def run_condition(ctx: Ctx, p: Dict[str, Any]) -> Result:
    expr = str(p.get("expression") or "").strip()
    assertion = p.get("assertion") if isinstance(p.get("assertion"), dict) else None
    if not expr and not assertion:
        return Result(False, "条件表达式为空，例如：包含:已保存 或 页面上有「提交成功」")
    shot = ctx.shot()

    # ---- 路径 A：已是结构化断言，纯规则判定，不调模型 ----
    if assertion:
        from .ai_condition import evaluate
        ev = evaluate(assertion, _condition_screen(ctx, shot))
        matched = ev["verdict"] == "pass" if ev["verdict"] != "unknown" else None
        ctx.log(f"结构化断言判定：{ev['verdict']}（{ev['reason']}）",
                "ok" if ev["verdict"] == "pass" else ("warn" if matched is None else "info"))
        return Result(ev["verdict"] != "unknown",
                      "条件满足" if matched else ("条件无法判定：%s" % ev["reason"] if matched is None else "条件不满足"),
                      {"matched": matched, "verdict": ev["verdict"], "reason": ev["reason"],
                       "assertion": assertion})

    # ---- 路径 B：自然语言 → 助手规范化 → 规则判定 ----
    svc = getattr(ctx, "condition", None)
    if svc is None and getattr(ctx, "assistant", None) is not None:
        from .ai_condition import ConditionService
        svc = ctx.condition = ConditionService(ctx.assistant)
    if svc is not None:
        out = svc.check(expr, _condition_screen(ctx, shot))
        if out["verdict"] != "unknown":
            ctx.log(f"AI 条件判定：{out['verdict']}（{out['reason']}）"
                    + ("（命中缓存）" if out.get("from_cache") else ""),
                    "ok" if out["verdict"] == "pass" else "info")
            return Result(True, "条件满足" if out["verdict"] == "pass" else "条件不满足",
                          {"matched": out["verdict"] == "pass", "verdict": out["verdict"],
                           "reason": out["reason"], "assertion": out.get("assertion")})
        # 助手说不知道 → 只允许 OCR 规则兜底，绝不替它猜
        reason = out.get("reason") or "条件不可验证"
        if ctx.ocr.available:
            text = ctx.ocr.read_text(shot.image)
            matched = _eval_text_expr(text, expr)
            if matched is not None:
                ctx.log(f"OCR 兜底判定：{'满足' if matched else '不满足'}", "ok")
                return Result(True, "条件满足" if matched else "条件不满足",
                              {"matched": matched, "verdict": "pass" if matched else "fail",
                               "reason": "OCR 规则兜底", "assistant_reason": reason})
        ctx.log(f"条件无法验证：{reason}", "warn")
        return Result(False, f"条件无法判定：{reason}", {"matched": None, "verdict": "unknown", "reason": reason})

    # ---- 路径 C：没有助手（旧行为：OCR + 视觉是/否） ----
    matched: Optional[bool] = None
    mode = str(p.get("mode") or "auto")
    if mode in ("auto", "ocr") and ctx.ocr.available:
        text = ctx.ocr.read_text(shot.image)
        matched = _eval_text_expr(text, expr)
        if matched is not None:
            ctx.log(f"OCR 判定：{'满足' if matched else '不满足'}", "ok")
    if matched is None and ctx.llm.ready:
        matched = ctx.llm.ask_yes_no(shot.image, f"屏幕当前状态是否满足：{expr}")
        ctx.log(f"视觉判定：{'满足' if matched else '不满足'}", "ok")
    if matched is None:
        return Result(False, "该条件无法用 OCR 规则判断，请描述成「包含:某段文字」或配置大模型")
    return Result(True, "条件满足" if matched else "条件不满足", {"matched": bool(matched), "verdict": "pass" if matched else "fail"})


# ------------------------------------------------------------------ 6. 自定义AI操作屏幕
def run_custom(ctx: Ctx, p: Dict[str, Any]) -> Result:
    instruction = str(p.get("instruction") or "").strip()
    if not instruction:
        return Result(False, "请填写要小莹执行的指令")
    max_steps = int(p.get("max_steps") or ctx.cfg.get("runtime", {}).get("max_agent_steps", 15))

    if not ctx.llm.ready:
        # 无大模型时的极简动作解析：点击/输入/按键
        m = re.match(r"(点击|click)\s+(.+)", instruction, re.I)
        if m:
            target = m.group(2).strip()
            shot = ctx.shot()
            box = ctx.locate(shot, target, "可点击的目标")
            if not box:
                return Result(False, f"没找到「{target}」")
            inp.click(*_center(box), delay=0.4)
            return Result(True, f"已点击「{target}」", {"steps": 1})
        return Result(False, "自定义操作需要配置大模型（config.json -> llm.api_key）")

    from .agent import Xiaoying  # 避免循环引用

    agent = Xiaoying(ctx)
    out = agent.run(instruction, max_steps=max_steps)
    return Result(bool(out.get("ok")), out.get("message", ""), out)


def run_xiaoying_ai(ctx: Ctx, p: Dict[str, Any]) -> Result:
    """新增指令：小莹 - 自定义 AI 操作屏幕（UIA/OCR 混合 + 思考流 + 变量回写）。"""
    instruction = str(p.get("instruction") or "").strip()
    if not instruction:
        return Result(False, "请填写要小莹执行的指令（例如：关闭弹窗 / 提取订单号）")
    try:
        max_steps = max(1, min(50, int(float(p.get("max_steps") or 10))))
    except Exception:
        max_steps = 10
    save_to = str(p.get("save_to") or "extracted_data").strip() or "extracted_data"
    if not re.fullmatch(r"[A-Za-z_\u4e00-\u9fa5][\w\u4e00-\u9fa5]*", save_to):
        return Result(False, f"变量名不合法：{save_to}（只能用中英文、数字、下划线，且不能以数字开头）")

    if not ctx.llm.ready:
        # 无大模型兜底：只支持「点击 XXX」这种单步操作，走 UIA/OCR 混合引擎
        from .rpa_engine import HybridDesktopEngine
        eng = HybridDesktopEngine(log=ctx.log)
        m = re.match(r"(?:请)?(?:点击|click)\s*[「\"']?(.+?)[」\"']?$", instruction, re.I)
        if m:
            target = m.group(1).strip()
            r = eng.smart_click_text(target)
            if r.get("status") == "success":
                ctx.vars[save_to] = f"已点击 {target}"
                ctx.log(f"变量 {save_to} = 已点击 {target}", "ok")
                return Result(True, f"已点击「{target}」（{r.get('method')}）",
                              {"extracted_data": f"已点击 {target}", "method": r.get("method"),
                               "save_to": save_to})
            return Result(False, f"没找到「{target}」：{r.get('reason')}")
        return Result(False, "自定义 AI 操作需要配置大模型（config.json -> llm.api_key）；"
                         "未配置时只支持「点击 XXX」单步指令")

    from .ai_agent_xiaoying import XiaoYingScreenAgent
    agent = XiaoYingScreenAgent(ctx, on_thought=lambda m, l="info": ctx.log(m, l))
    out = agent.run_custom_ai_task(instruction, max_steps=max_steps)
    data = out.get("extracted_data") or ""
    if data:
        ctx.vars[save_to] = data
        ctx.log(f"变量 {save_to} = {str(data)[:100]}", "ok")
    return Result(bool(out.get("success")), str(out.get("message") or ""),
                  {"extracted_data": data, "logs": out.get("logs") or [],
                   "steps": len(out.get("logs") or []), "save_to": save_to,
                   "status": out.get("status"), "need_confirm": bool(out.get("need_confirm"))})


# ------------------------------------------------------------------ 注册表（UI 与导出共用）
OPS: List[Dict[str, Any]] = [
    {
        "type": "pick_date",
        "category": "AI操作屏幕 CUA",
        "name": "选择日期(AI)",
        "icon": "📅",
        "desc": "识别日期控件并填入目标日期，可自动点日历",
        "fields": [
            {"key": "date", "label": "目标日期", "type": "text", "default": "+1", "hint": "2026-11-24 / tomorrow / +3"},
            {"key": "anchor", "label": "锚点文字", "type": "text", "default": "日期", "hint": "控件附近的文字"},
            {"key": "format", "label": "输出格式", "type": "text", "default": "%Y-%m-%d"},
            {"key": "use_calendar", "label": "点日历弹层", "type": "bool", "default": False},
        ],
    },
    {
        "type": "extract_data",
        "category": "AI操作屏幕 CUA",
        "name": "提取屏幕数据(AI)",
        "icon": "▤",
        "desc": "按你的描述把画面整理成表格数据",
        "fields": [
            {"key": "instruction", "label": "提取要求", "type": "text", "default": "提取列表中的商品标题、价格、销量", "hint": "用一句话说清要什么"},
            {"key": "keys", "label": "目标字段", "type": "text", "default": "标题,价格,销量"},
            {"key": "region", "label": "区域", "type": "text", "default": "full", "hint": "full 或 l,t,w,h"},
        ],
    },
    {
        "type": "fill_form",
        "category": "AI操作屏幕 CUA",
        "name": "填写表单(AI)",
        "icon": "✎",
        "desc": "按字段名自动找输入框并填写",
        "fields": [
            {"key": "fields", "label": "字段=值", "type": "text", "default": "姓名=张三;电话=13800000000", "hint": "多个用 ; 分隔"},
        ],
    },
    {
        "type": "captcha",
        "category": "AI操作屏幕 CUA",
        "name": "处理验证码(AI)",
        "icon": "⚿",
        "desc": "识别字符验证码或拖滑块，失败可人工兜底",
        "fields": [
            {"key": "mode", "label": "类型", "type": "select", "default": "auto", "options": ["auto", "slider"]},
            {"key": "anchor", "label": "验证码锚点", "type": "text", "default": "验证码"},
            {"key": "length", "label": "字符位数", "type": "text", "default": "4"},
            {"key": "allow_manual", "label": "失败转人工", "type": "bool", "default": True},
        ],
    },
    {
        "type": "condition",
        "category": "AI操作屏幕 CUA",
        "name": "IF 屏幕满足条件(AI)",
        "icon": "⑂",
        "desc": "判断画面状态，决定后续流程走向",
        "fields": [
            {"key": "expression", "label": "条件", "type": "text", "default": "包含:成功", "hint": "包含:xx / 不包含:xx / 正则:xxx"},
            {"key": "mode", "label": "判定方式", "type": "select", "default": "auto", "options": ["auto", "ocr", "vision"]},
            {"key": "on_false", "label": "不满足时", "type": "select", "default": "continue", "options": ["continue", "skip_next", "stop"]},
            {"key": "on_unknown", "label": "无法判定时", "type": "select", "default": "stop", "options": ["stop", "continue"]},
        ],
    },
    {
        "type": "xiaoying_ai",
        "category": "AI操作屏幕 CUA",
        "name": "小莹 - 自定义 AI 操作屏幕",
        "icon": "✦",
        "desc": "一句话描述任务，小莹边想边操作屏幕；结果存入流程变量",
        "dialog": "xiaoying_ai",
        "fields": [
            {"key": "instruction", "label": "指令输入", "type": "textarea",
             "default": "关闭当前弹窗",
             "hint": "支持自然语言：关闭弹窗 / 提取订单号 / 在搜索框输入关键词并回车"},
            {"key": "max_steps", "label": "最大执行步数", "type": "text", "default": "10",
             "hint": "1-50，默认 10"},
            {"key": "save_to", "label": "结果保存至（变量名）", "type": "text",
             "default": "extracted_data",
             "hint": "后续步骤用 {{变量名}} 引用，例如 {{extracted_data}}"},
        ],
    },
    {
        "type": "custom",
        "category": "AI操作屏幕 CUA",
        "name": "自定义AI操作屏幕（旧版·文本解析）",
        "icon": "✦",
        "desc": "旧版：只做简单文本解析，建议改用上面的「小莹 - 自定义 AI 操作屏幕」",
        "fields": [
            {"key": "instruction", "label": "指令", "type": "text", "default": "打开浏览器搜索 TikTok Shop 马来西亚站并进入商品页"},
            {"key": "max_steps", "label": "最多步数", "type": "text", "default": "15"},
        ],
    },
]

from .ops_std import STD_OPS, STD_RUNNERS  # noqa: E402  （放在末尾避免循环引用）

OPS.extend(STD_OPS)
OP_MAP = {o["type"]: o for o in OPS}
CATEGORIES = [
    "AI操作屏幕 CUA", "流程控制", "内置浏览器", "FastMoss API", "网页自动化", "桌面软件自动化",
    "鼠标键盘", "数据提取", "Excel / WPS 表格",
]


def run_if_text(ctx: Ctx, p: Dict[str, Any]) -> Result:
    """非 AI 的文字条件，复用 condition 的 OCR 判定。"""
    return run_condition(ctx, {"expression": p.get("expression", ""), "mode": "ocr"})


RUNNERS = {
    "pick_date": run_pick_date,
    "extract_data": run_extract_data,
    "fill_form": run_fill_form,
    "captcha": run_captcha,
    "condition": run_condition,
    "custom": run_custom,
    "xiaoying_ai": run_xiaoying_ai,
    "if_text": run_if_text,
}
for k, v in STD_RUNNERS.items():
    if v is not None and k not in RUNNERS:
        RUNNERS[k] = v


def run_op(op_type: str, ctx: Ctx, params: Dict[str, Any]) -> Result:
    fn = RUNNERS.get(op_type)
    if not fn:
        return Result(False, f"未知动作类型：{op_type}")
    return fn(ctx, substitute_vars(params or {}, getattr(ctx, "vars", {}) or {}, ctx.log))


_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_\u4e00-\u9fa5][\w\u4e00-\u9fa5]*)\s*\}\}")


def substitute_vars(params: Dict[str, Any], variables: Dict[str, Any],
                    log=None) -> Dict[str, Any]:
    """把参数里的 {{变量名}} 换成变量值（纯字符串替换，不执行表达式）。"""
    out: Dict[str, Any] = {}
    for k, v in (params or {}).items():
        if isinstance(v, str) and "{{" in v:
            def repl(m):
                name = m.group(1)
                if name in variables:
                    return str(variables[name])
                if log:
                    log(f"变量未定义：{name}（保留占位符）", "warn")
                return m.group(0)
            out[k] = _VAR_RE.sub(repl, v)
        else:
            out[k] = v
    return out
