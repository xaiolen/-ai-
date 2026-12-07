// 用 CDP 给真窗口派发真滚动，量真帧时 + 查 GPU 到底启没启。
// 用法: node scripts/probe_cdp.mjs [端口]
const port = process.argv[2] || '9333';

const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = list.find((t) => t.type === 'page');
if (!page) {
  console.log(JSON.stringify({ error: '没找到页面' }));
  process.exit(1);
}

const ws = new WebSocket(page.webSocketDebuggerUrl);
let seq = 0;
const pending = new Map();
const send = (method, params = {}) =>
  new Promise((resolve) => {
    const id = ++seq;
    pending.set(id, resolve);
    ws.send(JSON.stringify({ id, method, params }));
  });

ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg.result ?? { error: msg.error });
    pending.delete(msg.id);
  }
};
await new Promise((r) => (ws.onopen = r));

const out = { url: page.url };

// 1) GPU 状态：软件渲染的话再好的 CSS 也白搭
const info = await send('SystemInfo.getInfo');
const gpu = info.gpu || {};
out.gpu = {
  devices: (gpu.devices || []).map((d) => d.deviceString).slice(0, 2),
  auxAttributes: undefined,
  featureStatus: (gpu.featureStatus || []).filter((f) =>
    ['gpu_compositing', 'rasterization', 'webgl', 'canvas', 'video_decode'].includes(f.name)),
  driverBugWorkarounds: (gpu.driverBugWorkarounds || []).length,
};

// 2) 采帧器
await send('Runtime.evaluate', {
  expression: `
  window.__xy = { d: [], on: false, last: 0, scrollEl: null };
  (function tick(now){
    if (window.__xy.on) {
      if (window.__xy.last) {
        const dt = now - window.__xy.last;
        if (dt > 0 && dt < 400) window.__xy.d.push(dt);
      }
      window.__xy.last = now;
    }
    requestAnimationFrame(tick);
  })(performance.now());
  window.__xyStart = function () { window.__xy.d = []; window.__xy.last = 0; window.__xy.on = true; };
  window.__xyStop = function () {
    window.__xy.on = false;
    const d = window.__xy.d.slice(8).sort((a,b)=>a-b);   // 丢掉起手 8 帧：CDP 往返 + 上一段收尾会污染开头
    const n = d.length || 1;
    let sum = 0; for (const v of d) sum += v;
    const q = p => Math.round((d[Math.min(n-1, Math.floor(n*p))] || 0) * 10) / 10;
    let long = 0; for (const v of d) if (v > 32) long++;
    return {
      frames: d.length,
      fps: Math.round((1000 / Math.max(0.1, sum / n)) * 10) / 10,
      p50: q(0.5), p95: q(0.95), max: Math.round((d[n-1]||0)*10)/10,
      long32: long,
      dpr: window.devicePixelRatio,
      size: [window.innerWidth, window.innerHeight],
      scrollY: Math.round(window.scrollY),
      docGap: document.documentElement.scrollHeight - document.documentElement.clientHeight
    };
  };
  'ok'`,
  returnByValue: true,
});

async function measure(label, action) {
  // 先让渲染器静一下再开始计时，否则量到的是"上一段收尾 + CDP 往返"的尾巴
  await new Promise((r) => setTimeout(r, 320));
  await send('Runtime.evaluate', { expression: 'window.__xyStart()' });
  await action();
  const r = await send('Runtime.evaluate', { expression: 'window.__xyStop()', returnByValue: true });
  out[label] = r.result && r.result.value ? r.result.value : r;
}

// 找页内真正的滚动容器（页面本身常常不滚，滚的是内部面板/表格）
const findScroller = `
(function () {
  var all = document.querySelectorAll('*'), best = null, gap = 0;
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    var g = el.scrollHeight - el.clientHeight;
    if (g > gap && el.clientHeight > 160 && el.clientWidth > 240) { best = el; gap = g; }
  }
  if (!best) return { found: false };
  window.__xyScroller = best;
  var r = best.getBoundingClientRect();
  return {
    found: true,
    cls: (best.tagName + '.' + (best.className || '')).slice(0, 60),
    gap: gap,
    box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    top: Math.round(best.scrollTop)
  };
})()`;
const sc = await send('Runtime.evaluate', { expression: findScroller, returnByValue: true });
out.scroller = sc.result ? sc.result.value : sc;
const box = out.scroller && out.scroller.box;
const cx = box ? Math.round(box[0] + box[2] / 2) : 900;
const cy = box ? Math.round(box[1] + Math.min(box[3] / 2, 300)) : 520;

// 6) 对内部容器真滚（这才是用户在滚的那块）
await measure('innerWheel', async () => {
  for (let i = 0; i < 24; i++) {
    await send('Input.dispatchMouseEvent', {
      type: 'mouseWheel', x: cx, y: cy, deltaX: 0, deltaY: 120, pointerType: 'mouse',
    });
    await new Promise((r) => setTimeout(r, 40));
  }
  await new Promise((r) => setTimeout(r, 400));
  const t = await send('Runtime.evaluate', {
    expression: 'window.__xyScroller ? Math.round(window.__xyScroller.scrollTop) : null',
    returnByValue: true,
  });
  out.innerScrollTopAfter = t.result ? t.result.value : null;
});

// 3) 静止 1.5 秒
await measure('idle', async () => {
  await new Promise((r) => setTimeout(r, 2200));
});

// 4) 真滚动手势（滚下去再滚回来），走浏览器自己的惯性/合成路径
await measure('scroll', async () => {
  await send('Input.synthesizeScrollGesture', {
    x: 900, y: 520, xDistance: 0, yDistance: -1200,
    speed: 1200, gestureSourceType: 'mouse', repeatCount: 1,
  });
  await new Promise((r) => setTimeout(r, 300));
  await send('Input.synthesizeScrollGesture', {
    x: 900, y: 520, xDistance: 0, yDistance: 1200,
    speed: 1200, gestureSourceType: 'mouse', repeatCount: 1,
  });
});

// 5) 滚轮连点（用户"按按钮/滚一格一格"那种）
await measure('wheel', async () => {
  for (let i = 0; i < 20; i++) {
    await send('Input.dispatchMouseEvent', {
      type: 'mouseWheel', x: 900, y: 520, deltaX: 0, deltaY: 120,
      pointerType: 'mouse',
    });
    await new Promise((r) => setTimeout(r, 40));
  }
});

console.log(JSON.stringify(out, null, 1));
ws.close();