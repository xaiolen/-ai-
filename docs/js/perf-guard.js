/* 自适应性能守门员：自己量帧时，掉帧就降级装饰，恢复就还原。
 *
 * 为什么要有它：页面能不能一直顺，取决于这台机器的显卡、缩放、窗口大小，
 * 光靠"写的时候少用点效果"保证不了。这里不改布局、不改文案，只在一段
 * 时间窗内持续掉帧时给 <html> 挂 perf-low（见 perf-guard.css），
 * 并把 xy-perf-low 事件抛给页面自己的 canvas 动画决定要不要停。
 */
(function () {
  if (window.__xyPerfGuard) return;
  window.__xyPerfGuard = true;

  var WINDOW = 120;         // 统计最近 120 帧
  var CHECK_MS = 2000;      // 每 2 秒判一次
  var LOW_P95 = 22;         // p95 超过 22ms 视为掉帧（60 帧预算 16.7ms 的 1.3 倍）
  var OK_P95 = 15;          // 低于 15ms 视为恢复
  var WARMUP = 1500;        // 首屏一秒半内的帧不参与判定（本来就有加载开销）

  var deltas = [];
  var last = 0;
  var low = false;
  var lowStreak = 0;
  var okStreak = 0;
  var started = performance.now();

  function sample(now) {
    if (last) {
      var d = now - last;
      if (d > 0 && d < 300) {
        deltas.push(d);
        if (deltas.length > WINDOW) deltas.shift();
      }
    }
    last = now;
    requestAnimationFrame(sample);
  }

  function p95(list) {
    var s = list.slice().sort(function (a, b) { return a - b; });
    return s[Math.floor((s.length - 1) * 0.95)] || 0;
  }

  function apply(on) {
    if (on === low) return;
    low = on;
    var root = document.documentElement;
    if (on) root.classList.add('perf-low');
    else root.classList.remove('perf-low');
    try {
      window.dispatchEvent(new CustomEvent('xy-perf', { detail: { low: on } }));
    } catch (e) {
      /* 老内核不支持 CustomEvent 构造器：样式已生效，动画不停也没关系 */
    }
  }

  function judge() {
    if (document.hidden) return;
    if (performance.now() - started < WARMUP || deltas.length < 30) return;
    var v = p95(deltas);
    if (v > LOW_P95) {
      okStreak = 0;
      lowStreak++;
      if (lowStreak >= 2) apply(true);
    } else if (v < OK_P95) {
      lowStreak = 0;
      okStreak++;
      if (okStreak >= 5) apply(false);
    } else {
      lowStreak = 0;
      okStreak = 0;
    }
  }

  /* 回前台清空隐藏期攒下的过期帧，重新暖机判定，避免拿旧数据误降级 */
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) { deltas.length = 0; started = performance.now(); lowStreak = 0; okStreak = 0; }
  });

  setInterval(judge, CHECK_MS);
  requestAnimationFrame(sample);
})();