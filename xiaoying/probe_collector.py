# -*- coding: utf-8 -*-
"""内嵌浏览器店铺数据旁听采集（第二实例与旧宿主共用）。

只旁听店铺后台自己发出的 JSON 响应，不点页面、不改返回；平台由域名判定，
不看页面标题，避免两个平台的数据混到一个桶里。落库走
``shop_ingest.record_page``（页面级原值，只追加不覆盖）。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from .config import RUNTIME_DIR
from . import swallow

PROBE_STATUS = RUNTIME_DIR / "shop_probe_status.json"

# 平台域名后缀 → 平台键（抖店 / TikTok 分桶）
SELLER_HOSTS: Tuple[Tuple[str, str], ...] = (
    ("jinritemai.com", "douyin"),
    ("douyinec.com", "douyin"),
    ("tiktokglobalshop.com", "tiktok"),
    ("tiktok.com", "tiktok"),
)

# 注入到每个店铺后台文档的钩子脚本：旁听 fetch / XHR 的 JSON 响应，
# 抽 GMV / 订单 / 曝光 / 访客等指标，经消息桥回传宿主。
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

_state: Dict[str, Any] = {"posted": 0, "got": 0, "skipped": 0,
                          "last": "", "last_at": "", "error": ""}
_seen: set = set()
_lock = threading.Lock()


def seller_platform(host: str) -> Optional[str]:
    """按域名判定平台；不是店铺后台返回 None（不靠页面标题猜）。"""
    h = (host or "").lower().strip()
    for suffix, pf in SELLER_HOSTS:
        if h == suffix or h.endswith("." + suffix):
            return pf
    return None


def _seen_key(platform: str, metrics: Dict[str, Any]) -> str:
    return platform + "|" + json.dumps(metrics, ensure_ascii=False, sort_keys=True)[:400]


def _write_status() -> None:
    try:
        PROBE_STATUS.parent.mkdir(parents=True, exist_ok=True)
        data = dict(_state)
        data["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        PROBE_STATUS.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    except Exception as e:
        swallow.note("probe_collector:_write_status", e)


def status() -> Dict[str, Any]:
    """当前旁听累计计数（posted/got/skipped/last/error）。"""
    return dict(_state)


def record_shop_probe(payload: Dict[str, Any], source: str = "") -> Dict[str, Any]:
    """一条页面旁听到的回传：判平台 → 去重 → 起线程落库。

    解析不了就跳过，绝不补 0。返回受理状态；落库结果在后台线程里更新计数。
    """
    try:
        host = urlparse(source or str(payload.get("page_url") or "")).hostname or ""
        platform = seller_platform(host)
        if not platform:
            return {"ok": False, "why": "unknown_platform"}
        metrics = payload.get("metrics") or {}
        if not isinstance(metrics, dict) or not metrics:
            return {"ok": False, "why": "no_metrics"}
        with _lock:
            key = _seen_key(platform, metrics)
            if key in _seen:
                return {"ok": False, "why": "duplicate"}
            _seen.add(key)
            if len(_seen) > 5000:
                _seen.clear()
        _state["posted"] += 1

        def work() -> None:
            try:
                from . import shop_ingest
                res = shop_ingest.record_page({
                    "platform": platform,
                    "metrics": metrics,
                    "page_url": str(payload.get("page_url") or source or ""),
                    "title": str(payload.get("title") or ""),
                    "captured_at": str(payload.get("captured_at") or ""),
                })
                if res.get("ok"):
                    _state["got"] += int(res.get("got") or 0)
                    _state["skipped"] += int(res.get("skipped") or 0)
                    _state["last"] = "%s 旁听入 %s 条" % (platform, res.get("got"))
                    _state["last_at"] = time.strftime("%H:%M:%S")
                else:
                    _state["error"] = str(res.get("why") or "")
            except Exception as e:
                _state["error"] = repr(e)[:200]
                swallow.note("probe_collector.record", e)
            finally:
                _write_status()

        threading.Thread(target=work, name="probe-collect", daemon=True).start()
        return {"ok": True, "platform": platform}
    except Exception as e:
        swallow.note("probe_collector.record", e)
        return {"ok": False, "error": repr(e)[:200]}
