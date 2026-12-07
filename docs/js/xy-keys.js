/* 全局快捷键 · 网页侧只负责「按键 → 报给 Python」，不决定绑哪个键。
 *
 * 为什么要有这个文件：驾驶舱和三个业务页都跑在 WebView2 里，焦点在网页上时
 * 按键不会传给 Tk，主程序那套 bind_all 一条都收不到。这里把带 Ctrl/Alt 的
 * 组合键原样上报，Python 那边按当前配置判断该执行什么——
 * 键位配置只有一份（config.json），网页不缓存、不改界面、不拦默认行为。
 */
(function () {
  if (!(window.chrome && window.chrome.webview)) { return; }

  function keyName(e) {
    var k = e.key;
    if (!k || k === "Unidentified") { return ""; }
    if (k === " ") { return "Space"; }
    if (k === "Escape") { return "Esc"; }
    if (k === "ArrowLeft") { return "Left"; }
    if (k === "ArrowRight") { return "Right"; }
    if (k === "ArrowUp") { return "Up"; }
    if (k === "ArrowDown") { return "Down"; }
    if (k.length === 1) { return k.toUpperCase(); }
    return k;
  }

  function combo(e) {
    // 裸键不报：会和输入、翻页抢字符
    if (!e.ctrlKey && !e.altKey) { return ""; }
    var parts = [];
    if (e.ctrlKey) { parts.push("Ctrl"); }
    if (e.altKey) { parts.push("Alt"); }
    if (e.shiftKey) { parts.push("Shift"); }
    var name = keyName(e);
    if (!name) { return ""; }
    parts.push(name);
    return parts.join("+");
  }

  window.addEventListener("keydown", function (e) {
    var spec = combo(e);
    if (!spec) { return; }
    try { window.chrome.webview.postMessage("hot:" + spec); } catch (_err) { /* 没桥就当没按 */ }
  }, true);

  // 一行自证：加载成功会在 cockpit.log 里留 "web probe:xy-keys loaded"，
  // 省得以后怀疑「脚本到底有没有进页面」。
  try { window.chrome.webview.postMessage("probe:xy-keys loaded"); } catch (_err) { /* 同上 */ }
})();