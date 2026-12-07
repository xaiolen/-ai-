const port = process.argv[2] || "9333";
const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = list.find(t => t.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
let seq=0; const pending=new Map();
const send=(m,p={})=>new Promise(r=>{const id=++seq;pending.set(id,r);ws.send(JSON.stringify({id,method:m,params:p}));});
ws.onmessage=ev=>{const m=JSON.parse(ev.data); if(m.id&&pending.has(m.id)){pending.get(m.id)(m.result??m.error);pending.delete(m.id);}};
await new Promise(r=>ws.onopen=r);
const E = async (e) => (await send("Runtime.evaluate", {expression:e, returnByValue:true})).result;

const sc = await E(`(function(){var all=document.querySelectorAll('*'),best=null,gap=0;
 for(var i=0;i<all.length;i++){var el=all[i];var g=el.scrollHeight-el.clientHeight;
  if(g>gap&&el.clientHeight>160&&el.clientWidth>240){best=el;gap=g;}}
 if(!best) return {found:false};
 var r=best.getBoundingClientRect();
 return {found:true, cls:(best.tagName+'.'+(best.className||'')).slice(0,50), gap:gap,
   box:[Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)]};})()`);
console.log("可滚容器:", JSON.stringify(sc.value));
const b = sc.value.box; const cx = Math.round(b[0]+b[2]/2), cy = Math.round(b[1]+Math.min(b[3]/2,200));

await E(`window.__m={d:[]};(function L(t){if(!window.__m)return;if(window.__m.last){var dt=t-window.__m.last;if(dt>0&&dt<400)window.__m.d.push(dt);}window.__m.last=t;requestAnimationFrame(L);})();1`);
for (let i=0;i<30;i++){
  await send('Input.dispatchMouseEvent',{type:'mouseWheel',x:cx,y:cy,deltaX:0,deltaY:180,pointerType:'mouse'});
  await new Promise(r=>setTimeout(r,50));
}
await new Promise(r=>setTimeout(r,500));
console.log(JSON.stringify(await E(`(function(){var d=window.__m.d.slice(8).sort(function(a,b){return a-b});var n=d.length;var s=0;d.forEach(function(v){s+=v});
 var long=0;d.forEach(function(v){if(v>32)long++;});
 return {frames:n, fps:+(1000/(s/n)).toFixed(1), p50:+d[Math.floor(n*0.5)].toFixed(1), p95:+d[Math.floor(n*0.95)].toFixed(1), max:+d[n-1].toFixed(1), long32:long};})()`)));
ws.close();
