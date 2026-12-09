/* 全局快捷键 · 网页侧只负责「按键 → 报给 Python」，不决定绑哪个键。
 *
 * 为什么要有这个文件：网页层和三个业务页都跑在 WebView2 里，焦点在网页上时
 * 按键不会传给 Tk，主程序那套 bind_all 一条都收不到。这里把带 Ctrl/Alt 的
 * 组合键原样上报，Python 那边按当前配置判断该执行什么——
 * 键位配置只有一份（config.json），网页不缓存、不改界面、不拦默认行为。
 */
/* 全局快捷键已停用：界面不再绑定任何 Ctrl/Alt 组合键，按键不上报、不触发动作。
 * 文件保留是为了兼容各页面 <script> 引用，避免加载 404；RPA 自动化流程里的
 * 组合键模拟（action_protocol / input.hotkey）走的是另一套，不受这里影响。
 */
(function () {
  // 一行自证：加载成功会在 cockpit.log 里留 "web probe:xy-keys loaded"。
  function send(msg) {
    try {
      if (typeof window.__xyPost === "function") { window.__xyPost(msg); return; }
      if (window.chrome && window.chrome.webview) { window.chrome.webview.postMessage(msg); }
    } catch (_err) { /* 没桥就当没按 */ }
  }
  send("probe:xy-keys loaded");
})();