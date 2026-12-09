# -*- coding: utf-8 -*-
"""内嵌浏览器页面操作探针脚本（从旧独立宿主搬入，供 browser.py 求值注入）。

所有脚本都在 IIFE 内 return 结构化结果；宿主经求值回传通道取回 JSON。
变量名前缀 __xy_ 避免与页面脚本冲突。
"""

FIND_JS = r"""
const __xy_norm = s => String(s || '').replace(/\s+/g, ' ').trim();
const __xy_visible = e => {
  try {
    const r = e.getBoundingClientRect();
    const st = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden'
      && parseFloat(st.opacity || '1') > 0.01 && r.bottom > 0 && r.right > 0
      && r.top < Math.max(innerHeight * 3, 3000) && r.left < Math.max(innerWidth * 3, 3000);
  } catch (e) { return false; }
};
"""

PICK_JS = FIND_JS + r"""
const esc = s => (window.CSS && CSS.escape) ? CSS.escape(String(s)) : String(s).replace(/["\\]/g, '\\$&');
const xpathOf = el => {
  const seg = [];
  while (el && el.nodeType === 1 && el.tagName.toLowerCase() !== 'html') {
    let i = 1, sib = el;
    while ((sib = sib.previousElementSibling)) if (sib.tagName === el.tagName) i++;
    seg.unshift(el.tagName.toLowerCase() + '[' + i + ']');
    el = el.parentElement;
  }
  return '/' + seg.join('/');
};
const stableCss = el => {
  const tag = el.tagName.toLowerCase();
  if (el.id) return '#' + esc(el.id);
  for (const a of ['data-testid','data-test','data-qa','name','aria-label','placeholder']) {
    const v = el.getAttribute(a);
    if (v && v.length < 80) {
      const s = tag + '[' + a + '="' + esc(v) + '"]';
      try { if (document.querySelectorAll(s).length === 1) return s; } catch (e) {}
    }
  }
  const cls = Array.from(el.classList || []).filter(c => c && c.length < 40
      && !/^(css|sc|jsx|_)|[0-9a-f]{6,}/i.test(c)).slice(0, 2);
  if (cls.length) {
    const s = tag + '.' + cls.map(esc).join('.');
    try { if (document.querySelectorAll(s).length === 1) return s; } catch (e) {}
  }
  return '';
};
if (window.__xy_pick_cleanup) { try { window.__xy_pick_cleanup(); } catch (e) {} }
window.__xy_picked = null;
window.__xy_pick_error = null;
const layer = document.createElement('div');
layer.id = '__xy_pick_layer';
layer.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:rgba(0,0,0,0.06);cursor:crosshair;pointer-events:none';
const tip = document.createElement('div');
tip.textContent = '点击要拾取的元素 · Esc 取消';
tip.style.cssText = 'position:fixed;left:50%;top:16px;transform:translateX(-50%);background:#1d1d1f;color:#fff;'
  + 'font:13px/1.6 Microsoft YaHei,sans-serif;padding:7px 14px;border-radius:9px;z-index:2147483647;pointer-events:none';
const box = document.createElement('div');
box.style.cssText = 'position:fixed;border:2px solid #ff4d4f;background:rgba(255,77,79,0.08);'
  + 'z-index:2147483647;pointer-events:none;display:none';
document.documentElement.appendChild(layer);
document.documentElement.appendChild(tip);
document.documentElement.appendChild(box);
const done = ok => {
  try { layer.remove(); tip.remove(); box.remove(); } catch (e) {}
  document.removeEventListener('mousemove', onMove, true);
  document.removeEventListener('click', onClick, true);
  document.removeEventListener('keydown', onKey, true);
  window.__xy_pick_cleanup = null;
  if (!ok) window.__xy_pick_error = 'cancelled';
};
const onMove = e => {
  const el = document.elementFromPoint(e.clientX, e.clientY);
  if (!el || el === document.documentElement || el === document.body) { box.style.display = 'none'; return; }
  const r = el.getBoundingClientRect();
  box.style.display = 'block';
  box.style.left = r.left + 'px'; box.style.top = r.top + 'px';
  box.style.width = r.width + 'px'; box.style.height = r.height + 'px';
};
const onClick = e => {
  e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
  const el = document.elementFromPoint(e.clientX, e.clientY);
  if (!el || el === document.documentElement || el === document.body) {
    window.__xy_pick_error = '未拾取到有效元素，请点具体按钮/输入框';
    return done(false);
  }
  const r = el.getBoundingClientRect();
  const attrs = {};
  for (const a of Array.from(el.attributes || []).slice(0, 12)) {
    if (a.value && a.value.length < 120) attrs[a.name] = a.value;
  }
  window.__xy_picked = {
    ok: true, tag: el.tagName.toLowerCase(), id: el.id || '',
    class_name: String(el.className || '').slice(0, 200),
    text: __xy_norm(el.innerText || el.value || el.getAttribute('aria-label')
                    || el.getAttribute('title') || '').slice(0, 160),
    role: el.getAttribute('role') || '', name: el.getAttribute('name') || '',
    type: el.getAttribute('type') || '', placeholder: el.getAttribute('placeholder') || '',
    aria_label: el.getAttribute('aria-label') || '', href: el.getAttribute('href') || '',
    css: stableCss(el), css_path: '', xpath: xpathOf(el),
    rect: [r.left, r.top, r.width, r.height],
    url: location.href, title: document.title, attrs
  };
  let path = '', node = el;
  while (node && node.nodeType === 1 && node.tagName.toLowerCase() !== 'html') {
    let i = 1, sib = node;
    while ((sib = sib.previousElementSibling)) if (sib.tagName === node.tagName) i++;
    path = node.tagName.toLowerCase() + ':nth-of-type(' + i + ')' + (path ? '>' + path : '');
    node = node.parentElement;
  }
  window.__xy_picked.css_path = path;
  done(true);
};
const onKey = e => {
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(false); }
};
document.addEventListener('mousemove', onMove, true);
document.addEventListener('click', onClick, true);
document.addEventListener('keydown', onKey, true);
return {ok:true};
"""

XPATH_CLICK_JS = r"""
const xpath = __xy_xpath;
const idx = __xy_index || 0;
let el = null;
try {
  const snap = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
  el = snap.snapshotItem(Math.min(idx, Math.max(0, snap.snapshotLength - 1)));
} catch (e) { return {ok:false, reason:'XPath 无效', xpath}; }
if (!el) return {ok:false, reason:'XPath 未命中', xpath};
el.scrollIntoView({block:'center', inline:'center'});
const r = el.getBoundingClientRect();
const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
for (const type of ['pointerover','pointerenter','pointerdown','mousedown','pointerup','mouseup','click']) {
  try { el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, clientX:cx, clientY:cy, button:0})); } catch (e) {}
}
try { el.click(); } catch (e) {}
return {ok:true, via:'xpath', tag:el.tagName, text:(el.innerText || el.value || '').slice(0,80)};
"""

XPATH_INPUT_JS = r"""
const xpath = __xy_xpath;
const value = __xy_value;
const clear = __xy_clear;
const submit = __xy_submit;
let el = null;
try {
  const snap = document.evaluate(xpath, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
  el = snap.snapshotItem(0);
} catch (e) { return {ok:false, reason:'XPath 无效', xpath}; }
if (!el) return {ok:false, reason:'XPath 未命中', xpath};
el.scrollIntoView({block:'center', inline:'center'});
try { el.focus(); } catch (e) {}
try {
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
  setter.call(el, clear ? value : String(el.value || '') + value);
} catch (e) { el.value = clear ? value : String(el.value || '') + value; }
for (const type of ['input','change']) {
  try { el.dispatchEvent(new Event(type, {bubbles:true})); } catch (e) {}
}
if (submit) {
  for (const type of ['keydown','keypress','keyup']) {
    try { el.dispatchEvent(new KeyboardEvent(type, {key:'Enter', code:'Enter', keyCode:13, which:13, bubbles:true})); } catch (e) {}
  }
  const form = el.form;
  if (form && form.requestSubmit) { try { form.requestSubmit(); } catch (e) {} }
}
return {ok:true, via:'xpath', tag:el.tagName, value:String(el.value || '').slice(0,120)};
"""

CLICK_JS = FIND_JS + r"""
const target = __xy_target;
const sel = __xy_selector;
const idx = __xy_index || 0;
let pool = [];
if (sel) {
  pool = Array.from(document.querySelectorAll(sel)).filter(__xy_visible);
} else {
  const all = Array.from(document.querySelectorAll('button,a,[role=button],input[type=button],input[type=submit],span,div,li,label,td'));
  for (const e of all) {
    if (!__xy_visible(e)) continue;
    const t = __xy_norm(e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '');
    if (!t) continue;
    let sc = -1e9;
    if (t === target) sc = 100;
    else if (t.startsWith(target)) sc = 70;
    else if (t.includes(target)) sc = 45;
    else continue;
    const tag = e.tagName;
    if (tag === 'BUTTON' || tag === 'A' || e.getAttribute('role') === 'button') sc += 30;
    if (e.querySelector('button,a')) sc -= 25;
    const r = e.getBoundingClientRect();
    const area = r.width * r.height;
    if (area > 600000) sc -= 50; else if (area < 80000) sc += 10;
    if (r.top < 0 || r.top > innerHeight) sc -= 15;
    sc += Math.min(t.length, 40) / 100;
    pool.push({e, sc});
  }
  pool.sort((a, b) => b.sc - a.sc);
  pool = pool.map(x => x.e);
}
if (!pool.length) return {ok:false, reason:'未找到可点击目标', target, selector:sel};
const el = pool[Math.min(idx, pool.length - 1)];
el.scrollIntoView({block:'center', inline:'center'});
const r = el.getBoundingClientRect();
const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
for (const type of ['pointerover','pointerenter','pointerdown','mousedown','pointerup','mouseup','click']) {
  try { el.dispatchEvent(new MouseEvent(type, {bubbles:true, cancelable:true, clientX:cx, clientY:cy, button:0})); } catch (e) {}
}
try { el.click(); } catch (e) {}
return {ok:true, text:__xy_norm(el.innerText || el.value || '').slice(0,120), x:Math.round(cx), y:Math.round(cy), count:pool.length};
"""

INPUT_JS = FIND_JS + r"""
const target = __xy_target;
const sel = __xy_selector;
const val = __xy_value;
const wantClear = __xy_clear;
const wantSubmit = __xy_submit;
let el = null;
if (sel) {
  el = Array.from(document.querySelectorAll(sel)).filter(__xy_visible)[0] || null;
} else {
  const all = Array.from(document.querySelectorAll('input,textarea')).filter(__xy_visible);
  let best = -1e9;
  for (const e of all) {
    if (e.type && ['hidden','radio','checkbox','file','button','submit'].includes(e.type)) continue;
    const hay = [
      e.placeholder || '', e.getAttribute('aria-label') || '', e.name || '', e.id || '',
      e.getAttribute('title') || '', (e.labels && e.labels.length ? e.labels[0].innerText : '')
    ].join(' ');
    let sc = -1e9;
    if (target && hay.includes(target)) sc = 100;
    else if (target && String(e.value || '') === target) sc = 80;
    else if (!target) sc = 0;
    else continue;
    const r = e.getBoundingClientRect();
    sc += Math.max(0, 40 - Math.abs(r.top - innerHeight * 0.25) / 20);
    sc += Math.min(20, r.width / 30);
    if (sc > best) { best = sc; el = e; }
  }
}
if (!el) return {ok:false, reason:'未找到输入框', target, selector:sel};
el.scrollIntoView({block:'center', inline:'center'});
el.focus();
const desc = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value');
if (wantClear) {
  if (desc && desc.set) desc.set.call(el, ''); else el.value = '';
  el.dispatchEvent(new Event('input', {bubbles:true}));
}
if (desc && desc.set) desc.set.call(el, val); else el.value = val;
try {
  el.dispatchEvent(new InputEvent('input', {bubbles:true, cancelable:true, inputType:'insertText', data:val}));
} catch (e) { el.dispatchEvent(new Event('input', {bubbles:true})); }
el.dispatchEvent(new Event('change', {bubbles:true}));
if (wantSubmit) {
  let btn = Array.from(document.querySelectorAll('button.ant-input-search-button,button[class*="search-button"]')).filter(__xy_visible)[0] || null;
  if (!btn) {
    const r = el.getBoundingClientRect();
    const near = Array.from(document.querySelectorAll('button,[role=button]'))
      .filter(__xy_visible)
      .map(e => ({e, rr:e.getBoundingClientRect()}))
      .filter(x => Math.abs((x.rr.top + x.rr.height/2) - (r.top + r.height/2)) < 55
        && x.rr.left >= r.right - 5 && x.rr.left < r.right + 420)
      .sort((a,b) => a.rr.left - b.rr.left);
    for (const x of near) {
      const t = __xy_norm(x.e.innerText || x.e.getAttribute('aria-label') || '');
      if (/翻译|图搜/.test(t)) continue;
      if (x.e.querySelector && x.e.querySelector('svg')) { btn = x.e; break; }
    }
  }
  if (btn) {
    btn.click();
    return {ok:true, submitted:'button', buttonText:__xy_norm(btn.innerText||''), buttonClass:String(btn.className||'').slice(0,80), text:__xy_norm(el.value), placeholder:el.placeholder};
  }
  for (const type of ['keydown','keypress','keyup']) {
    try { el.dispatchEvent(new KeyboardEvent(type, {bubbles:true, cancelable:true, key:'Enter', code:'Enter', keyCode:13, which:13})); } catch (e) {}
  }
  if (el.form && el.form.requestSubmit) { try { el.form.requestSubmit(); } catch (e) {} }
  return {ok:true, submitted:'enter', text:__xy_norm(el.value), placeholder:el.placeholder};
}
return {ok:true, text:__xy_norm(el.value), placeholder:el.placeholder, value:el.value};
"""

PRESS_JS = FIND_JS + r"""
const key = __xy_key;
const el = document.activeElement || document.body;
const code = ({enter:'Enter', esc:'Escape', escape:'Escape', tab:'Tab', backspace:'Backspace',
  delete:'Delete', up:'ArrowUp', down:'ArrowDown', left:'ArrowLeft', right:'ArrowRight',
  space:'Space', pageup:'PageUp', pagedown:'PageDown'})[String(key).toLowerCase()] || key;
for (const type of ['keydown','keypress','keyup']) {
  try { el.dispatchEvent(new KeyboardEvent(type, {bubbles:true, cancelable:true, key:code, code:code, keyCode: 13, which: 13})); } catch (e) {}
}
if (String(code) === 'Escape') { try { document.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, key:'Escape', code:'Escape', keyCode:27})); } catch(e) {} }
return {ok:true, key:code};
"""

TEXT_JS = FIND_JS + r"""
const sel = __xy_selector || 'body';
const limit = __xy_limit || 20000;
const el = document.querySelector(sel) || document.body;
return {ok:true, text: (el.innerText || el.textContent || '').replace(/\n{3,}/g,'\n\n').slice(0, limit), length: (el.innerText||'').length};
"""

ROWS_JS = FIND_JS + r"""
const max = __xy_max || 50;
const out = [];
for (const tr of Array.from(document.querySelectorAll('table tbody tr, table tr'))) {
  if (!__xy_visible(tr)) continue;
  const cells = Array.from(tr.querySelectorAll('td,th')).map(c => __xy_norm(c.innerText)).filter(Boolean);
  if (cells.length >= 3) out.push(cells);
  if (out.length >= max) break;
}
if (!out.length) {
  const cands = Array.from(document.querySelectorAll('[class*="product"],[class*="item"],[class*="card"],[class*="row"]'));
  for (const e of cands) {
    if (!__xy_visible(e)) continue;
    const t = __xy_norm(e.innerText);
    if (t.length < 25 || t.length > 900) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 250 || r.height < 40) continue;
    if (out.filter(x => x[0] === t).length) continue;
    out.push([t]);
    if (out.length >= Math.min(max, 30)) break;
  }
}
return {ok:true, rows:out, count:out.length};
"""

STATE_JS = r"""
return {
  ok:true,
  url: location.href,
  title: document.title,
  ready: document.readyState,
  textLength: document.body ? (document.body.innerText || '').length : 0,
  guest: /游客权限不足|请登录\/注册|Sign in/i.test(document.body ? document.body.innerText : ''),
  inputs: Array.from(document.querySelectorAll('input,textarea')).filter(e=>e.offsetWidth>0).length
};
"""

DOCK_JS = r"""
(() => {
  try {
    if (!/\.fastmoss\.com$/.test(location.hostname)) return {ok:false, host:location.hostname};
    if (document.getElementById('xy-fm-dock')) return {ok:true, exists:true};
    const dock = document.createElement('div');
    dock.id = 'xy-fm-dock';
    dock.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:2147483647;display:flex;gap:8px;align-items:center;font-family:Microsoft YaHei UI,Segoe UI,sans-serif;';
    const btn = document.createElement('button');
    btn.textContent = 'FastMoss API';
    btn.style.cssText = 'height:38px;padding:0 16px;border-radius:9px;border:1px solid transparent;background:#0071e3;color:#fff;font-size:12px;font-weight:500;cursor:pointer;box-shadow:0 1px 2px rgba(0,0,0,.05);';
    btn.onclick = () => {
      if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage('open:panel');
      else alert('浏览器桥还没就绪，请稍等 1 秒再点');
    };
    const web = document.createElement('button');
    web.textContent = 'API 选品';
    web.style.cssText = 'height:38px;padding:0 14px;border-radius:9px;border:1px solid rgba(0,0,0,.16);background:#ffffff;color:#5f5f66;font-size:12px;cursor:pointer;';
    web.onclick = () => { location.href = '/zh/e-commerce/search?region=MY'; };
    dock.appendChild(web);
    dock.appendChild(btn);
    document.documentElement.appendChild(dock);
    return {ok:true, url:location.href};
  } catch (e) { return {ok:false, error:String(e)}; }
})()
"""
