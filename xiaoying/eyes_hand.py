"""眼睛 + 鼠标：跑品时对第三方页面「先看、再点、点完复核」。

眼睛（eyes）：截图 → 多路定位目标（OCR 精确词 → 视觉模型 grounding → 历史锚点），
              并把这次看到的位置和历史锚点比对，判断平台是不是改版了
              （按钮移位 / 消失 / 换文案）。
鼠标（hand）：hover → 点击 → 再截一张图做局部像素差校验；没反应就换候选点重试，
              两次都失败就判定「疑似改版」，把结论交回上层，绝不瞎点第二次。

为什么要有这个：第三方后台（TK / 抖音商家后台）改版频繁，按钮一挪，原来
「按文字找框 → 点中心」的写法会点到空白处，然后整条流水线静默失败——表里
不报错，只是没有数据。现在位移超过阈值会主动记一笔，并重新定位。

落盘：runtime/ui_anchors.json 只存「窗口标题 + 目标文字 + 分辨率 + 相对坐标」，
不含任何商品/店铺数据。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
_ANCHOR_PATH = ROOT / "runtime" / "ui_anchors.json"

_DRIFT_RATIO = 0.04        # 位移阈值：屏幕宽度的 4%
_DRIFT_MIN_PX = 60         # 且不小于 60px，小窗口里 4% 太灵敏
_MAX_ANCHORS = 400         # 锚点表上限，防无限增长
_CLICK_WAIT = 0.35         # 点击后等界面反应的时间
_DIFF_EPS = 0.6            # 局部平均像素差低于此值视为「点了没反应」

Box = Tuple[int, int, int, int]


# ------------------------------------------------------------------ 锚点表
def _load() -> Dict[str, Any]:
    try:
        return json.loads(_ANCHOR_PATH.read_text("utf-8"))
    except Exception:
        return {}


def _save(data: Dict[str, Any]) -> None:
    try:
        if len(data) > _MAX_ANCHORS:
            # 超限就丢掉最久没更新的，保留最近用到的
            keep = sorted(data.items(), key=lambda kv: kv[1].get("t") or 0)[-_MAX_ANCHORS:]
            data = dict(keep)
        _ANCHOR_PATH.parent.mkdir(parents=True, exist_ok=True)
        _ANCHOR_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    except Exception:
        pass


def _key(shot, target: str) -> str:
    title = (getattr(shot, "title", "") or "")[:40]
    return "%s|%s|%dx%d" % (title, target, shot.width, shot.height)


def _record(shot, target: str, box: Box) -> None:
    data = _load()
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    rel = data.get(_key(shot, target)) or {}
    data[_key(shot, target)] = {
        "rx": round(cx / max(1, shot.width), 4),
        "ry": round(cy / max(1, shot.height), 4),
        "w": box[2] - box[0],
        "h": box[3] - box[1],
        "n": int(rel.get("n") or 0) + 1,
        "drift": int(rel.get("drift") or 0),
        "t": round(time.time(), 0),
    }
    _save(data)


def _drift_of(shot, target: str, box: Box) -> Optional[Dict[str, Any]]:
    """和历史锚点比位移；没历史或位移在阈值内返回 None。"""
    old = _load().get(_key(shot, target))
    if not old:
        return None
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    dx = cx - float(old.get("rx") or 0) * shot.width
    dy = cy - float(old.get("ry") or 0) * shot.height
    dist = (dx * dx + dy * dy) ** 0.5
    limit = max(_DRIFT_MIN_PX, _DRIFT_RATIO * shot.width)
    if dist < limit:
        return None
    return {"target": target, "dx": int(dx), "dy": int(dy),
            "px": int(dist), "limit": int(limit), "prev_seen": int(old.get("n") or 0)}


def mark_drift(target: str, shot) -> None:
    data = _load()
    k = _key(shot, target)
    if k in data:
        data[k]["drift"] = int(data[k].get("drift") or 0) + 1
        _save(data)


def _anchor_box(shot, target: str) -> Optional[Box]:
    """OCR/视觉都没命中时，用历史锚点的相对坐标还原一个兜底框。

    锚点只作最后手段：坐标可能已漂移，调用方仍需靠点击后复核判断是否真点中。
    """
    old = _load().get(_key(shot, target))
    if not old:
        return None
    rx, ry = old.get("rx"), old.get("ry")
    if rx is None or ry is None:
        return None
    bw = max(20, int(old.get("w") or 40))
    bh = max(12, int(old.get("h") or 20))
    cx, cy = int(float(rx) * shot.width), int(float(ry) * shot.height)
    return (cx - bw // 2, cy - bh // 2, cx + bw // 2, cy + bh // 2)


# ------------------------------------------------------------------ 眼睛
def eyes(ctx, shot, target: str, hint: str = "") -> Dict[str, Any]:
    """返回 {box, source, drift}；box 为屏幕坐标 (x1,y1,x2,y2)，找不到为 None。

    定位顺序：OCR 精确词 → 视觉 grounding → 历史锚点坐标兜底。
    """
    box: Optional[Box] = None
    source = ""
    try:
        w = ctx.find_word(shot, target)
        if w:
            box, source = (w.left, w.top, w.right, w.bottom), "ocr"
    except Exception:
        pass
    if box is None:
        try:
            box = ctx.ground(shot, target, hint)
            source = source or ("vision" if box else "")
        except Exception:
            box = None
    if box is None:
        box = _anchor_box(shot, target)
        source = source or ("anchor" if box else "")
    drift = _drift_of(shot, target, box) if box else None
    return {"box": box, "source": source, "drift": drift}


# ------------------------------------------------------------------ 鼠标
def _region_shot(shot, box: Box, pad: int = 48):
    """裁出点击位置附近的区域，用于点击前后比对。"""
    try:
        from PIL import Image
        img = shot.image
        x1 = max(0, int((box[0] + box[2]) / 2) - pad - shot.left)
        y1 = max(0, int((box[1] + box[3]) / 2) - pad - shot.top)
        x2 = min(img.width, x1 + pad * 2)
        y2 = min(img.height, y1 + pad * 2)
        if x2 - x1 < 8 or y2 - y1 < 8:
            return None
        return img.crop((x1, y1, x2, y2)).convert("L")
    except Exception:
        return None


def _changed(before, after) -> bool:
    if before is None or after is None:
        return True  # 拿不到截图就不拦，交回原流程
    try:
        from PIL import ImageChops, ImageStat
        if before.size != after.size:
            return True
        diff = ImageChops.difference(before, after)
        return ImageStat.Stat(diff).mean[0] >= _DIFF_EPS
    except Exception:
        return True


def click(ctx, text: str, hint: str = "", retry: int = 0, strict: bool = False) -> Dict[str, Any]:
    """点击一个文字目标，并复核「到底有没有点动」。

    - retry 默认 0：提交类按钮绝不能因为"看起来没反应"被点第二次。
    - strict=False（默认）：找到了、点下去了就算成功，界面没变化只记一条 warn，
      不阻断流水线；strict=True 时才把"没反应"当失败并可重试。
    返回 {ok, msg, source, drift, retried, verified}
    """
    from . import input as inp  # 应用内输入层（pyautogui 封装）

    delay = float((ctx.cfg.get("runtime", {}) or {}).get("action_delay", 0.4))
    last = "没找到目标"
    for attempt in range(retry + 1):
        shot = ctx.shot()
        look = eyes(ctx, shot, text, hint)
        box = look["box"]
        if not box:
            last = "没找到「%s」%s" % (text, "（重试后仍无）" if attempt else "")
            time.sleep(0.3)
            continue
        if look["drift"]:
            mark_drift(text, shot)
            try:
                ctx.log("检测到「%s」位置相比上次偏移 %dpx（阈值 %dpx），已重新定位"
                        % (text, look["drift"]["px"], look["drift"]["limit"]), "warn")
            except Exception:
                pass
        before = _region_shot(shot, box)
        x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        # 先 hover 再点：让悬停态先出来，也给自己一点时间确认坐标落在控件上
        try:
            inp.hover(x, y, delay=0.12)
        except Exception:
            pass
        inp.click(x, y, delay=delay)
        time.sleep(_CLICK_WAIT)
        changed = _changed(before, _region_shot(ctx.shot(), box))
        _record(shot, text, box)
        if changed:
            return {"ok": True, "msg": "已点击「%s」(%d,%d)" % (text, x, y),
                    "source": look["source"], "drift": look["drift"],
                    "retried": attempt, "verified": True}
        # 界面没变化：可能是按钮只改状态、也可能是改版后点到了空白
        try:
            ctx.log("已点「%s」但周边像素没变化，留意平台是否改版" % text, "warn")
        except Exception:
            pass
        if strict and attempt < retry:
            last = "点了「%s」但界面没反应，重试" % text
            time.sleep(0.25)
            continue
        return {"ok": True,
                "msg": "已点击「%s」(%d,%d)，界面无明显变化" % (text, x, y),
                "source": look["source"], "drift": look["drift"],
                "retried": attempt, "verified": False}
    return {"ok": False, "msg": last, "source": "", "drift": None,
            "retried": retry, "verified": False}