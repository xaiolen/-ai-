const port = process.argv[2] || "9333";
const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = list.find(t => t.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
let seq = 0; const pending = new Map();
const send = (method, params={}) => new Promise(res => { const id=++seq; pending.set(id,res); ws.send(JSON.stringify({id,method,params})); });
ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m.result ?? m.error); pending.delete(m.id); } };
await new Promise(r => ws.onopen = r);
const expr = `(function(){
  var c = document.createElement('canvas');
  var gl = c.getContext('webgl') || c.getContext('experimental-webgl');
  if (!gl) return {webgl: false};
  var dbg = gl.getExtension('WEBGL_debug_renderer_info');
  return {
    webgl: true,
    vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
    renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
    dpr: window.devicePixelRatio,
    hl: navigator.hardwareConcurrency
  };
})()`;
const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true});
console.log(JSON.stringify(r.result.value));
ws.close();
