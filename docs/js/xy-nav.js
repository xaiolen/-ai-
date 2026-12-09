/* 侧边栏导航（公共）：导航按钮注入、当前页高亮同步、点击桥接。
 * 各页只在 <nav class="nav" id="nav"> 留占位，body 用 data-nav 声明当前页；
 * 不再内联 NAV_KEY / KEY_TO_PG / __xyNavSync 副本。
 */
(function () {
  if (window.__xyNav) return;
  window.__xyNav = true;

  var NAV = {
    browser: 'browser', pick: 'selection', lib: 'products', profit: 'profit',
    calendar: 'festival', policy: 'policy', settings: 'settings'
  };
  var KEY_TO_PG = {
    selection: 'pick', products: 'lib', profit: 'profit', festival: 'calendar',
    policy: 'policy', settings: 'settings'
  };
  var ITEMS = [
    { pg: 'browser', label: '浏览器', svg: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 3.8 5.7 3.8 9S14.5 18.4 12 21c-2.5-2.6-3.8-5.7-3.8-9S9.5 5.6 12 3z"/>' },
    { pg: 'pick', label: '半自动选品', svg: '<path d="M4 6h16M7 12h10M10 18h4"/>' },
    { pg: 'lib', label: '商品库', svg: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M4 10h16M10 4v16"/>' },
    { pg: 'profit', label: '利润测算', svg: '<path d="M5 19V7m7 12V5m7 14v-8"/>' },
    { pg: 'calendar', label: '节日日历', svg: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h16M8 3v4M16 3v4"/>' },
    { pg: 'policy', label: '平台政策', svg: '<path d="M6 3h9l4 4v14H6z"/><path d="M9 12h6M9 16h6"/>' },
    { pg: 'settings', label: '设置', svg: '<path d="M10.3 3.8a1.8 1.8 0 0 1 3.4 0l.2.7a1.8 1.8 0 0 0 1.3 1.2l.7.2a1.8 1.8 0 0 1 1.1 2.6l-.3.6a1.8 1.8 0 0 0 .2 1.6l.4.5a1.8 1.8 0 0 1-.6 2.6l-.6.4a1.8 1.8 0 0 0-1 1.3l-.1.7a1.8 1.8 0 0 1-3.4.2l-.5-.5a1.8 1.8 0 0 0-1.6-.2l-.6.3a1.8 1.8 0 0 1-2.6-1.1l-.2-.7a1.8 1.8 0 0 0-1.2-1.3l-.7-.2a1.8 1.8 0 0 1-.2-3.4l.5-.5a1.8 1.8 0 0 0 .2-1.6l-.3-.6a1.8 1.8 0 0 1 1.1-2.6l.7-.2a1.8 1.8 0 0 0 1.3-1.2l.2-.7z"/><circle cx="12" cy="12" r="2.6"/>' }
  ];

  var nav = document.getElementById('nav');
  if (!nav) return;

  var active = document.body.getAttribute('data-nav') || '';
  ITEMS.forEach(function (it) {
    var b = document.createElement('button');
    b.setAttribute('data-pg', it.pg);
    if (it.pg === active) b.classList.add('on');
    b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">' + it.svg + '</svg>' + it.label;
    nav.appendChild(b);
  });

  function sync(key) {
    var pg = KEY_TO_PG[key];
    nav.querySelectorAll('button').forEach(function (b) {
      b.classList.toggle('on', !!pg && b.getAttribute('data-pg') === pg);
    });
  }
  window.__xyNavSync = sync;

  nav.addEventListener('click', function (e) {
    var b = e.target.closest('button');
    if (!b) return;
    var k = NAV[b.getAttribute('data-pg')];
    if (k && typeof window.__xyPost === 'function') window.__xyPost('page:' + k);
  });

  try { if (window.parent && window.parent.xyViewKey) sync(window.parent.xyViewKey()); } catch (e) { }
})();
