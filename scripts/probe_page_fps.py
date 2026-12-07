# -*- coding: utf-8 -*-
"""页面真实帧率探针：在 WebView2 里跑真页面，量"静止"和"滚动中"的帧时。

    py\\python.exe scripts\\probe_page_fps.py [页面相对路径]

输出：每个阶段的中位帧率 / p95 帧时（ms）。探针挂在页面 rAF 上，只用 postMessage 回传，
不依赖 CDP 端口，也不会留在页面里（注入的是一次性函数）。
"""
from __future__ import annotations

import json
import os
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xiaoying.cockpit_host import CockpitHost  # noqa: E402

DOCS = ROOT / "docs"
RUNTIME = ROOT / "runtime" / "webview2"
STORAGE = ROOT / "runtime" / "webview2" / "probe_storage"
ENTRY = sys.argv[1] if len(sys.argv) > 1 else "pages/pick.html"
EXTRA_CSS = os.environ.get("XY_PROBE_CSS", "")

PROBE_T = r"""
(function () {
  var EXTRA = __EXTRA__;
  function scroller() {
    var all = document.querySelectorAll('*');
    var best = document.scrollingElement || document.documentElement, bestGap = 0;
    for (var i = 0; i < all.length; i++) {
      var el = all[i];
      var gap = el.scrollHeight - el.clientHeight;
      if (gap > bestGap && el.clientHeight > 200) { best = el; bestGap = gap; }
    }
    return best;
  }
  if (EXTRA) { var st = document.createElement("style"); st.textContent = EXTRA; document.head.appendChild(st); }
  var box = scroller();
  var deltas = [];
  var last = 0, phase = 'idle', t0 = performance.now(), scroller_tick = 0;
  var idleEnd = 0, scrollEnd = 0;
  function startScroll() {
    phase = 'scroll';
    scroller_tick = setInterval(function () {
      box.scrollTop += 48;
      if (box.scrollTop + box.clientHeight >= box.scrollHeight - 4) box.scrollTop = 0;
    }, 8);
  }
  function frame(ts) {
    if (last) deltas.push(ts - last);
    last = ts;
    var now = performance.now();
    if (phase === 'idle' && now - t0 > 1200) { idleEnd = deltas.length; startScroll(); }
    if (phase === 'scroll' && now - t0 > 1200 + 1600) {
      clearInterval(scroller_tick);
      var idle = deltas.slice(1, idleEnd);
      var scroll = deltas.slice(idleEnd + 1);
      function stat(a) {
        if (!a.length) return null;
        var s = a.slice().sort(function (x, y) { return x - y; });
        var sum = 0; for (var i = 0; i < s.length; i++) sum += s[i];
        return { fps: Math.round(1000 / (sum / s.length)), p95: Math.round(s[Math.floor(s.length * 0.95)]) };
      }
      var msg = 'xyfps:' + JSON.stringify({
        box: box.tagName + '.' + (box.className || ''),
        gap: box.scrollHeight - box.clientHeight,
        idle: stat(idle), scroll: stat(scroll)
      });
      try { chrome.webview.postMessage(msg); } catch (e) {}
      try { webkit.messageHandlers.host.postMessage(msg); } catch (e) {}
      return;
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
"""
PROBE = PROBE_T.replace("__EXTRA__", json.dumps(EXTRA_CSS))

res = {}


def main() -> int:
    root = tk.Tk()
    root.geometry(os.environ.get("XY_PROBE_GEO", "1500x950+40+30"))
    frame = tk.Frame(root, width=1460, height=900)
    frame.pack(fill="both", expand=True)
    root.update()

    def on_message(text: str) -> None:
        if text.startswith("xyping"):
            res["ping"] = True
            return
        if text.startswith("xyfps:"):
            res["probe"] = json.loads(text[6:])
            root.after(60, finish)

    def finish() -> None:
        payload = res.get("probe") or {"error": res.get("err", "没有回传"), "ping": res.get("ping", False)}
        sys.stdout.write(json.dumps({"entry": ENTRY, **payload}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        try:
            res["host"].stop()
        except Exception:
            res["stop_err"] = True
        root.after(120, root.destroy)

    def start() -> None:
        host = CockpitHost(
            frame, DOCS, STORAGE,
            webview2_runtime=RUNTIME if (RUNTIME / "msedgewebview2.exe").exists() else None,
            entry=ENTRY, cdp_port=0, on_message=on_message,
        )
        res["host"] = host
        res["t0"] = time.time()
        host.start()
        root.after(300, poll)

    def poll() -> None:
        host = res["host"]
        if host._ready.is_set():
            root.after(1200, inject)
        elif time.time() - res["t0"] > 45:
            res["err"] = "宿主没就绪"
            finish()
        else:
            root.after(300, poll)

    def inject() -> None:
        host = res["host"]
        host.js("try{chrome.webview.postMessage('xyping')}catch(e){}")
        root.after(300, lambda: host.js(PROBE))

    root.after(200, start)
    root.after(60000, finish)
    root.mainloop()
    if "probe" not in res and "err" in res:
        sys.stdout.write(json.dumps({"entry": ENTRY, "error": res["err"]}, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())