/* 小莹果 UI 基础件：确认框 / 抽屉 / 小菜单 / 列设置 / 空态。页面只需引一次。 */
(function () {
  if (window.__xyExtra) return;
  window.__xyExtra = true;

  function el(tag, cls, html) {
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (html != null) d.innerHTML = html;
    return d;
  }

  /* ── 确认框：破坏性动作统一走这里 ── */
  window.xyConfirm = function (o) {
    o = o || {};
    var mask = el('div', 'xy-mask');
    var box = el('div', 'xy-modal');
    box.innerHTML = '<h3></h3><p></p><div class="ft">' +
      '<button class="btn" data-x="no"></button>' +
      '<button class="btn ' + (o.danger ? 'danger' : 'pri') + '" data-x="ok"></button></div>';
    box.querySelector('h3').textContent = o.title || '确认操作';
    box.querySelector('p').textContent = o.text || '';
    box.querySelector('[data-x="no"]').textContent = o.cancel || '取消';
    box.querySelector('[data-x="ok"]').textContent = o.ok || '确定';
    mask.appendChild(box);
    document.body.appendChild(mask);
    requestAnimationFrame(function () { mask.classList.add('on'); });
    function close(ok) {
      mask.classList.remove('on');
      setTimeout(function () { mask.remove(); }, 180);
      document.removeEventListener('keydown', esc);
      if (ok && typeof o.onOk === 'function') o.onOk();
    }
    function esc(e) { if (e.key === 'Escape') close(false); }
    document.addEventListener('keydown', esc);
    box.querySelector('[data-x="no"]').addEventListener('click', function () { close(false); });
    box.querySelector('[data-x="ok"]').addEventListener('click', function () { close(true); });
    mask.addEventListener('click', function (e) { if (e.target === mask) close(false); });
    setTimeout(function () { box.querySelector('[data-x="ok"]').focus(); }, 30);
  };

  /* ── 右侧抽屉：运行历史等次级信息 ── */
  window.xyDrawer = function (o) {
    o = o || {};
    var old = document.querySelector('.xy-drawer-mask');
    if (old) old.remove();
    var mask = el('div', 'xy-drawer-mask');
    var box = el('div', 'xy-drawer');
    box.innerHTML = '<div class="hd"><h3></h3><button class="btn sm gh" data-x="close">关闭</button></div>' +
      '<div class="bd"></div>';
    box.querySelector('h3').textContent = o.title || '详情';
    box.querySelector('.bd').innerHTML = o.html || '';
    mask.appendChild(box);
    document.body.appendChild(mask);
    requestAnimationFrame(function () { mask.classList.add('on'); });
    function close() {
      mask.classList.remove('on');
      setTimeout(function () { mask.remove(); }, 220);
      document.removeEventListener('keydown', esc);
    }
    function esc(e) { if (e.key === 'Escape') close(); }
    document.addEventListener('keydown', esc);
    box.querySelector('[data-x="close"]').addEventListener('click', close);
    mask.addEventListener('click', function (e) { if (e.target === mask) close(); });
    return { close: close, body: box.querySelector('.bd') };
  };

  /* ── 锚点小菜单 ── */
  window.xyMenu = function (anchor, items) {
    var old = document.querySelector('.xy-menu');
    if (old) { var same = old.__anchor === anchor; old.remove(); if (same) return; }
    var m = el('div', 'xy-menu');
    m.__anchor = anchor;
    items.forEach(function (it) {
      if (it.sep) { m.appendChild(el('i', 'sep')); return; }
      var b = el('button', it.on ? 'on' : '', it.label);
      b.appendChild(el('s', '', it.kbd || ''));
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        if (!it.keep) m.remove();
        it.run();
      });
      m.appendChild(b);
    });
    var r = anchor.getBoundingClientRect();
    m.style.left = Math.min(r.left, window.innerWidth - 240) + 'px';
    m.style.top = (r.bottom + 6) + 'px';
    document.body.appendChild(m);
    /* 贴到底部就往上翻，别让菜单被窗口裁掉 */
    var mr = m.getBoundingClientRect();
    if (mr.bottom > window.innerHeight - 8) {
      var above = r.top - mr.height - 6;
      m.style.top = (above > 8 ? above : Math.max(8, window.innerHeight - mr.height - 8)) + 'px';
      m.style.maxHeight = (window.innerHeight - 24) + 'px';
      m.style.overflowY = 'auto';
    }
    setTimeout(function () {
      document.addEventListener('click', function h(e) {
        if (!m.contains(e.target) && e.target !== anchor) { m.remove(); document.removeEventListener('click', h); }
      });
    }, 0);
    return m;
  };

  /* ── 列显示设置：按表头文字生成开关，存到 localStorage ── */
  window.xyCols = function (table, storeKey, anchor, preset) {
    if (!table) return;
    var ths = Array.prototype.slice.call(table.querySelectorAll('thead th'));
    if (!ths.length) return;
    var saved = {};
    try { saved = JSON.parse(localStorage.getItem(storeKey) || '{}'); } catch (e) { saved = {}; }
    /* 首次进来只看核心几列，想看的再勾上 */
    if (preset && preset.length && !localStorage.getItem(storeKey)) {
      ths.forEach(function (th) {
        var n = th.textContent.replace(/[▲▼↑↓\s#]/g, '');
        if (n && preset.indexOf(n) < 0) saved[n] = false;
      });
      try { localStorage.setItem(storeKey, JSON.stringify(saved)); } catch (e) { }
    }
    function apply() {
      ths.forEach(function (th, i) {
        var name = th.textContent.replace(/[▲▼↑↓\s#]/g, '') || ('列' + (i + 1));
        var on = saved[name] !== false;
        th.style.display = on ? '' : 'none';
        var cells = table.querySelectorAll('tbody tr');
        cells.forEach(function (tr) {
          var td = tr.children[i];
          if (td) td.style.display = on ? '' : 'none';
        });
      });
    }
    apply();
    var items = ths.map(function (th) {
      var name = th.textContent.replace(/[▲▼↑↓\s#]/g, '') || ('列' + (th.cellIndex + 1));
      return {
        label: name, keep: true, on: saved[name] !== false,
        run: function () {
          saved[name] = !(saved[name] !== false);
          try { localStorage.setItem(storeKey, JSON.stringify(saved)); } catch (e) { }
          apply();
        }
      };
    });
    items.push({ sep: true });
    items.push({
      label: '恢复默认列', run: function () {
        saved = {};
        try { localStorage.removeItem(storeKey); } catch (e) { }
        apply();
      }
    });
    return window.xyMenu(anchor, items);
  };

  /* ── 只按存好的设置套用列显示，不开菜单（页面加载时用） ── */
  window.xyApplyCols = function (table, storeKey, preset) {
    if (!table) return;
    var ths = Array.prototype.slice.call(table.querySelectorAll('thead th'));
    if (!ths.length) return;
    var saved = {};
    try { saved = JSON.parse(localStorage.getItem(storeKey) || '{}'); } catch (e) { saved = {}; }
    if (preset && preset.length && !localStorage.getItem(storeKey)) {
      ths.forEach(function (th) {
        var n = th.textContent.replace(/[▲▼↑↓\s#]/g, '');
        if (n && preset.indexOf(n) < 0) saved[n] = false;
      });
      try { localStorage.setItem(storeKey, JSON.stringify(saved)); } catch (e) { }
    }
    ths.forEach(function (th, i) {
      var n = th.textContent.replace(/[▲▼↑↓\s#]/g, '') || ('列' + (i + 1));
      var on = saved[n] !== false;
      th.style.display = on ? '' : 'none';
      table.querySelectorAll('tbody tr').forEach(function (tr) {
        var td = tr.children[i];
        if (td) td.style.display = on ? '' : 'none';
      });
    });
  };

  /* ── 顶部通栏提示（会员到期、维护公告等），没有内容就完全不占位 ── */
  window.xyTopBanner = function (text, actionText, onAction) {
    var old = document.querySelector('.xy-topbar');
    if (!text) { if (old) old.remove(); return; }
    if (!old) {
      old = el('div', 'xy-topbar');
      var main = document.querySelector('.main') || document.body;
      main.insertBefore(old, main.firstChild);
    }
    old.innerHTML = '<span></span>';
    old.querySelector('span').textContent = text;
    if (actionText) {
      var a = el('a', 'act', actionText);
      a.addEventListener('click', function () { if (onAction) onAction(); });
      old.appendChild(a);
    }
  };

  /* ── 统一空态：无数据 / 无结果 / 无权限 三种图标 ── */
  window.xyEmpty = function (kind, title, hint, actionHtml) {
    var path = {
      none: '<path d="M4 7h16v12H4z"/><path d="M4 7l8 6 8-6"/>',
      filter: '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
      deny: '<rect x="5" y="10" width="14" height="9" rx="2"/><path d="M8.5 10V8a3.5 3.5 0 0 1 7 0v2"/>'
    }[kind] || '<path d="M4 7h16v12H4z"/>';
    return '<div class="xy-empty-box"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>' +
      '<b>' + title + '</b><span>' + (hint || '') + '</span>' + (actionHtml || '') + '</div>';
  };

  /* ── 表单校验：红框 + 红字定位 ── */
  window.xyInvalid = function (input, msg) {
    if (!input) return;
    input.classList.add('bad');
    var tip = input.parentNode.querySelector('.err-tip');
    if (!tip) {
      tip = el('span', 'err-tip');
      input.parentNode.appendChild(tip);
    }
    tip.textContent = msg;
    input.addEventListener('input', function h() {
      input.classList.remove('bad');
      if (tip && tip.parentNode) tip.remove();
      input.removeEventListener('input', h);
    });
    input.focus();
  };
})();

