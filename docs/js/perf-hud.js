/* 帧率小贴片：把"我觉得卡"变成屏幕右上角的一个数字。
 *
 * - F9 开/关（关着的时候也有代价，只是一个 rAF 采样器，几乎为零）
 * - 默认隐藏；只要连续出现慢帧（>32ms）就自动浮出来 4 秒，让你看得见"到底掉到多少"
 * - 显示：帧率 · 单帧耗时 p95 · 屏幕刷新率 · 是否已经降级
 */
(function () {
  if (window.__xyHud) return;
  window.__xyHud = true;

  var deltas = [];
  var last = 0;
  var alarmUntil = 0;
  // 默认隐藏：常驻会压住右上角时钟/状态字，违反"文字不许重叠"。
  // F9 随时调出；真掉帧时自己浮出来 4 秒——那才是需要证据的时刻。
  var shown = false;
  var box = null;
  var txt = null;
  var hz = 0;

  // 估一次刷新率：取中位帧间隔，避免被偶发慢帧带偏
  var probe = [];
  (function measure() {
    requestAnimationFrame(function (ts) {
      probe.push(ts);
      if (probe.length < 30) { measure(); return; }
      var g = [];
      for (var i = 1; i < probe.length; i++) g.push(probe[i] - probe[i - 1]);
      g.sort(function (a, b) { return a - b; });
      var med = g[Math.floor(g.length / 2)] || 16.7;
      hz = Math.round(1000 / med);
    });
  })();

  function build() {
    box = document.createElement('div');
    box.id = 'xy-hud';
    box.setAttribute('aria-hidden', 'true');
    txt = document.createElement('span');
    box.appendChild(txt);
    document.body.appendChild(box);
  }

  function fmt(v) { return (Math.round(v * 10) / 10).toFixed(1); }

  // 贴片每秒只重绘 4 次：它自己也是被测量对象，不能每帧改一次 DOM
  var paintAt = 0;

  function tickPaint(ts) {
    if (!box) return;
    if (ts - paintAt < 250) return;
    paintAt = ts;
    paint();
  }

  function paint() {
    if (!box) return;
    if (!deltas.length) return;
    var d = deltas.slice().sort(function (a, b) { return a - b; });
    var n = d.length;
    var sum = 0;
    for (var i = 0; i < n; i++) sum += d[i];
    var fps = 1000 / Math.max(0.1, sum / n);
    var p95 = d[Math.floor((n - 1) * 0.95)] || 0;
    var low = document.documentElement.classList.contains('perf-low');
    txt.textContent = fmt(fps) + ' fps  ·  ' + fmt(p95) + ' ms  ·  ' + hz + ' Hz' + (low ? '  ·  已降级' : '');
  }

  function sample(ts) {
    if (last) {
      var dt = ts - last;
      if (dt > 0 && dt < 400) {
        deltas.push(dt);
        if (deltas.length > 90) deltas.shift();
        if (dt > 32) alarmUntil = ts + 4000;
      }
    }
    last = ts;
    var want = shown || ts < alarmUntil;
    if (want !== !!box) {
      if (want) build();
      else if (box) {
        if (box.parentNode) box.parentNode.removeChild(box);
        box = null;
      }
    }
    if (box) tickPaint(ts);
    requestAnimationFrame(sample);
  }

  window.addEventListener('keydown', function (e) {
    if (e.key === 'F9') {
      shown = !shown;
      alarmUntil = 0;
      e.preventDefault();
    }
  }, true);

  requestAnimationFrame(sample);
})();