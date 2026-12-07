/* 滚动状态探测：只维护一个 JS 布尔量 window.__xyScrolling。
 *
 * 为什么不再给 <html> 挂 class：挂/摘 class 会让整页重新算样式，配合随之而来的
 * "滚动期特效下线"规则，一次切换就是整页重绘。滚轮密集时一秒切换二十几次，
 * 帧时 p95 冲到 40ms、最长 133ms——这才是"越滚越卡"的来源。
 * 现在 canvas 那侧直接读这个布尔量，滚起来跳过重画，DOM 一个字节都不动。
 *
 * 松手后保留 220ms 再落旗，避免滚轮一小段一小段点按时反复起落。
 */
(function () {
  var timer = 0;
  window.__xyScrolling = false;

  function poke() {
    window.__xyScrolling = true;
    if (timer) clearTimeout(timer);
    timer = setTimeout(function () { window.__xyScrolling = false; }, 220);
  }

  window.addEventListener('wheel', poke, { passive: true });
  window.addEventListener('touchmove', poke, { passive: true });
  window.addEventListener('scroll', poke, { passive: true, capture: true });
  document.addEventListener('keydown', function (e) {
    var k = e.key;
    if (k === 'PageDown' || k === 'PageUp' || k === ' ' ||
        k === 'ArrowDown' || k === 'ArrowUp' || k === 'Home' || k === 'End') {
      poke();
    }
  }, true);
})();