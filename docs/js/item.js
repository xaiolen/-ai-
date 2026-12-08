/* 商品详情：抽屉渲染器 + 趋势折线 + 评论归类展示。
 *
 * 数据只认后端 __xyItem 推来的一包（xiaoying/web_actions._item_bundle）：
 *   {item:{中文键...}, trends:{sales|gmv|impressions|cvr:[[日期,值]]}, review_summary}
 * 页面上没有的字段一律显示「—」，不补 0、不编数：这条品就是没抓到详情，
 * 和「抓到了但是 0」是两件事。
 */
(function () {
  'use strict';

  var CSS = ''
    + '.xid-mask{position:fixed;inset:0;background:rgba(0,0,0,.18);opacity:0;pointer-events:none;transition:opacity .28s cubic-bezier(.22,1,.36,1);z-index:60}'
    + '.xid-mask.on{opacity:1;pointer-events:auto}'
    + '.xid{position:fixed;top:0;right:0;bottom:0;width:min(860px,92vw);background:#fff;'
    + 'border-radius:22px 0 0 22px;box-shadow:-24px 0 64px rgba(0,0,0,.14);z-index:61;'
    + 'transform:translateX(102%);transition:transform .34s cubic-bezier(.22,1,.36,1);'
    + 'display:flex;flex-direction:column;overflow:hidden}'
    + '.xid.on{transform:translateX(0)}'
    + '.xid-h{display:flex;gap:16px;padding:22px 26px 18px;border-bottom:1px solid rgba(0,0,0,.06);flex:none}'
    + '.xid-img{width:96px;height:96px;border-radius:14px;object-fit:cover;background:#f2f2f4;flex:none}'
    + '.xid-hm{flex:1;min-width:0}'
    + '.xid-t{font-size:15px;line-height:1.4;font-weight:600;color:#1d1d1f;margin:0 0 8px;'
    + 'display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}'
    + '.xid-k{display:flex;flex-wrap:wrap;gap:6px 12px;font-size:12px;color:#6e6e73}'
    + '.xid-k b{color:#1d1d1f;font-weight:500}'
    + '.xid-hb{display:flex;flex-direction:column;gap:8px;align-items:flex-end;flex:none}'
    + '.xid-x{width:28px;height:28px;border-radius:50%;border:0;background:#f2f2f4;color:#6e6e73;'
    + 'font-size:16px;line-height:1;cursor:pointer;transition:transform .2s,background .2s}'
    + '.xid-x:hover{background:#e8e8ed;transform:scale(1.06)}'
    + '.xid-b{flex:1;overflow:auto;padding:18px 26px 40px;scrollbar-width:thin}'
    + '.xid-sec{margin:0 0 22px}'
    + '.xid-sec h4{font-size:12px;font-weight:600;color:#86868b;letter-spacing:.06em;'
    + 'text-transform:uppercase;margin:0 0 10px}'
    + '.xid-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}'
    + '.xid-c{background:#fafafa;border-radius:14px;padding:12px 14px;transition:transform .2s,background .2s}'
    + '.xid-c:hover{transform:translateY(-2px);background:#f5f5f7}'
    + '.xid-c .l{font-size:11px;color:#86868b;margin-bottom:6px}'
    + '.xid-c .v{font-size:18px;font-weight:600;color:#1d1d1f;letter-spacing:-.01em}'
    + '.xid-c .s{font-size:11px;color:#a1a1a6;margin-top:4px}'
    + '.xid-chips{display:flex;gap:8px;margin:0 0 10px}'
    + '.xid-chip{border:1px solid rgba(0,0,0,.1);background:#fff;border-radius:999px;padding:5px 12px;'
    + 'font-size:12px;color:#6e6e73;cursor:pointer;transition:all .2s}'
    + '.xid-chip.on{background:#0071e3;border-color:#0071e3;color:#fff}'
    + '.xid-chart{position:relative;background:#fafafa;border-radius:14px;padding:10px 8px 4px}'
    + '.xid-chart svg{display:block;width:100%;height:190px;overflow:visible}'
    + '.xid-tip{position:absolute;pointer-events:none;background:rgba(29,29,31,.92);color:#fff;'
    + 'font-size:11px;line-height:1.5;border-radius:8px;padding:6px 9px;opacity:0;transition:opacity .12s;white-space:nowrap;z-index:2}'
    + '.xid-bars{display:grid;gap:8px}'
    + '.xid-bar{display:grid;grid-template-columns:78px 1fr 52px;align-items:center;gap:10px;font-size:12px;color:#6e6e73}'
    + '.xid-bar.has-u{grid-template-columns:78px 1fr 56px 66px}'
    + '.xid-bar b{font-weight:600;color:#1d1d1f;text-align:right;font-variant-numeric:tabular-nums}'
    + '.xid-bar u{text-decoration:none;color:#86868b;text-align:right;font-variant-numeric:tabular-nums}'
    + '.xid-sub{margin:14px 0 8px;font-size:11px;font-weight:600;color:#86868b;letter-spacing:.4px}'
    + '.xid-sec h4 + .xid-sub{margin-top:0}'
    + '.xid-tb{margin-top:12px;overflow:hidden;border:1px solid rgba(0,0,0,.07);border-radius:12px}'
    + '.xid-tb table{width:100%;border-collapse:collapse;font-size:11.5px}'
    + '.xid-tb th{background:#fafafa;color:#86868b;font-weight:500;text-align:right;padding:7px 10px;white-space:nowrap}'
    + '.xid-tb th:first-child{text-align:left}'
    + '.xid-tb td{padding:7px 10px;text-align:right;color:#1d1d1f;border-top:1px solid rgba(0,0,0,.05);'
    + 'font-variant-numeric:tabular-nums;white-space:nowrap}'
    + '.xid-tb td.ads-s{text-align:left;color:#48484a;max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
    + '.xid-bar i{display:block;height:7px;border-radius:999px;background:#ececf0;overflow:hidden}'
    + '.xid-bar i em{display:block;height:100%;border-radius:999px;background:#0071e3;width:0;transition:width .6s cubic-bezier(.22,1,.36,1)}'
    + '.xid-two{display:grid;grid-template-columns:1fr 1fr;gap:12px}'
    + '.xid-panel{background:#fafafa;border-radius:14px;padding:14px}'
    + '.xid-panel h5{margin:0 0 10px;font-size:13px;font-weight:600;color:#1d1d1f;display:flex;align-items:center;gap:6px}'
    + '.xid-dot{width:7px;height:7px;border-radius:50%;display:inline-block}'
    + '.xid-tag{display:inline-flex;align-items:center;gap:6px;background:#fff;border:1px solid rgba(0,0,0,.07);'
    + 'border-radius:999px;padding:3px 9px;font-size:11px;color:#48484a;margin:0 6px 6px 0}'
    + '.xid-tag b{color:#0071e3;font-weight:600}'
    + '.xid-quote{font-size:12px;line-height:1.6;color:#48484a;padding:7px 0;border-top:1px dashed rgba(0,0,0,.07)}'
    + '.xid-quote:first-of-type{border-top:0}'
    + '.xid-empty{font-size:12px;color:#a1a1a6;line-height:1.7;padding:10px 0}'
    + '.xid-foot{display:flex;gap:8px;align-items:center;padding:12px 26px;border-top:1px solid rgba(0,0,0,.06);'
    + 'font-size:11px;color:#a1a1a6;flex:none}'
    + '.xid-btn{border:1px solid rgba(0,0,0,.1);background:#fff;border-radius:999px;padding:7px 14px;'
    + 'font-size:12px;color:#1d1d1f;cursor:pointer;transition:all .2s}'
    + '.xid-btn:hover{background:#f5f5f7;transform:translateY(-1px)}'
    + '.xid-btn.pri{background:#0071e3;border-color:#0071e3;color:#fff}'
    + '.xid-btn.pri:hover{background:#0064c8}'
    + '.xid-btn[disabled]{opacity:.5;cursor:default;transform:none}';

  var state = { key: '', platform: '', pid: '', title: '', data: null, metric: 'both' };

  function n(v) {
    var f = parseFloat(String(v == null ? '' : v).replace(/[^0-9.\-]/g, ''));
    return isFinite(f) ? f : null;
  }
  function money(v) {
    var f = n(v);
    if (f === null || f === 0) return v === 0 || v === '0' || v === '0.0' ? '0' : '—';
    if (f >= 1e8) return (f / 1e8).toFixed(2) + '亿';
    if (f >= 1e4) return (f / 1e4).toFixed(2) + '万';
    return f.toFixed(f >= 100 ? 0 : 2).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }
  function int(v) {
    var f = n(v);
    return f === null ? '—' : (f >= 1e8 ? (f / 1e8).toFixed(2) + '亿'
      : f >= 1e4 ? (f / 1e4).toFixed(2) + '万' : String(Math.round(f)));
  }
  /* 币种符号：郑和页面一条商品只有一个币种，页面别写死 RM（印尼盾/越南盾会全错） */
  var CUR_SYM = { IDR: 'Rp', VND: '₫', USD: '$', MYR: 'RM', THB: '฿', PHP: '₱', SGD: 'S$', BRL: 'R$' };
  function curSym(it) {
    var code = String((it && it['币种']) || state.cur || '').toUpperCase();
    if (!code && state.platform === 'fastmoss') code = 'MYR';
    return CUR_SYM[code] || (code ? '' : '');
  }
  function cur(it) { var s = curSym(it); return s ? s + ' ' : ''; }
  function strim(s, n2) {
    s = String(s == null ? '' : s);
    return s.length > n2 ? s.slice(0, n2 - 1) + '…' : s;
  }
  function pf(v, it) {
    var f = n(v);
    if (f === null) return '—';
    var s = curSym(it);
    var body = f >= 1e7 ? (f / 1e4).toFixed(0).replace(/\B(?=(\d{3})+(?!\d))/g, ',') + '万'
      : f.toFixed(f >= 100 ? 0 : 2);
    return s ? s + ' ' + body : body;
  }
  function txt(v) { return (v === undefined || v === null || v === '' || v === 0 || v === '0') ? '—' : String(v); }
  /* 日期：0 / 空 / 非日期都算没有，别把 0 当成 1970-01-01 或 "0" 显示出来 */
  function day(v) {
    var s = String(v == null ? '' : v).trim();
    if (!s || s === '0' || s.startsWith('1970')) return '—';
    return s.slice(0, 10);
  }
  function pctv(v) {
    var f = n(v);
    return f === null ? '—' : f.toFixed(2) + '%';
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function css() {
    if (document.getElementById('xid-css')) return;
    var st = document.createElement('style');
    st.id = 'xid-css';
    st.textContent = CSS;
    document.head.appendChild(st);
  }

  /* ---------------- 折线 ---------------- */

  function seriesOf(metric) {
    var t = (state.data && state.data.trends) || {};
    return Array.isArray(t[metric]) ? t[metric] : [];
  }

  function polyline(pts, w, h, pad) {
    if (!pts.length) return { d: '', min: 0, max: 0 };
    var vals = pts.map(function (p) { return p[1]; });
    var min = Math.min.apply(null, vals), max = Math.max.apply(null, vals);
    if (max === min) { max = min + 1; }
    var iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
    var step = pts.length > 1 ? iw / (pts.length - 1) : 0;
    var d = pts.map(function (p, i) {
      var x = pad.l + step * i;
      var y = pad.t + ih - (p[1] - min) / (max - min) * ih;
      return (i ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1);
    }).join(' ');
    return { d: d, min: min, max: max, step: step, iw: iw, ih: ih };
  }

  function chartHTML() {
    var w = 620, h = 190, pad = { l: 6, r: 6, t: 14, b: 22 };
    var sales = seriesOf('sales'), gmv = seriesOf('gmv');
    var useBoth = state.metric === 'both' || state.metric === 'sales';
    var main = useBoth ? sales : seriesOf(state.metric);
    if (!main.length && gmv.length) main = gmv;
    if (!main.length) {
      return '<div class="xid-empty">这个品还没有趋势数据。郑和详情页里抓到「销售趋势」后才会出现，'
        + '在未登录或没进详情时本来就没有。</div>';
    }
    var a = polyline(main, w, h, pad);
    var svg = '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none">';
    // 网格
    for (var g = 0; g <= 3; g++) {
      var y = pad.t + (h - pad.t - pad.b) * g / 3;
      svg += '<line x1="' + pad.l + '" x2="' + (w - pad.r) + '" y1="' + y.toFixed(1)
        + '" y2="' + y.toFixed(1) + '" stroke="rgba(0,0,0,.05)" stroke-width="1"/>';
    }
    // 面积
    var dArea = a.d + ' L' + (pad.l + a.iw).toFixed(1) + ' ' + (h - pad.b) + ' L' + pad.l + ' ' + (h - pad.b) + ' Z';
    svg += '<path d="' + dArea + '" fill="url(#xid-g)" opacity=".5"/>';
    svg += '<defs><linearGradient id="xid-g" x1="0" y1="0" x2="0" y2="1">'
      + '<stop offset="0%" stop-color="#0071e3" stop-opacity=".22"/>'
      + '<stop offset="100%" stop-color="#0071e3" stop-opacity="0"/></linearGradient></defs>';
    // 主线
    svg += '<path d="' + a.d + '" fill="none" stroke="#0071e3" stroke-width="2" '
      + 'stroke-linecap="round" stroke-linejoin="round"/>';
    // 副线（销售额）
    if (useBoth && gmv.length && gmv.length === main.length) {
      var b = polyline(gmv, w, h, pad);
      svg += '<path d="' + b.d + '" fill="none" stroke="#ff375f" stroke-width="1.6" '
        + 'stroke-dasharray="4 3" stroke-linecap="round" opacity=".85"/>';
    }
    // 首尾日期
    svg += '<text x="' + pad.l + '" y="' + (h - 6) + '" font-size="10" fill="#a1a1a6">'
      + esc(main[0][0]) + '</text>';
    svg += '<text x="' + (w - pad.r) + '" y="' + (h - 6) + '" font-size="10" fill="#a1a1a6" '
      + 'text-anchor="end">' + esc(main[main.length - 1][0]) + '</text>';
    svg += '<g id="xid-hover" opacity="0"><line y1="' + pad.t + '" y2="' + (h - pad.b)
      + '" stroke="#0071e3" stroke-width="1" stroke-dasharray="3 3"/>'
      + '<circle r="3.4" fill="#fff" stroke="#0071e3" stroke-width="2"/></g>';
    svg += '</svg><div class="xid-tip" id="xid-tip"></div>';
    return '<div class="xid-chart" data-w="' + w + '" data-h="' + h + '" data-pad="' + [pad.l, pad.t, pad.b].join(',') + '">'
      + svg + '</div>';
  }

  function bindChart(root) {
    var box = root.querySelector('.xid-chart');
    if (!box) return;
    var svg = box.querySelector('svg');
    var tip = box.querySelector('.xid-tip');
    var hov = box.querySelector('#xid-hover');
    var line = hov && hov.querySelector('line');
    var dot = hov && hov.querySelector('circle');
    var main = (state.metric === 'both' || state.metric === 'sales') ? seriesOf('sales') : seriesOf(state.metric);
    if (!main.length) main = seriesOf('gmv');
    var gmv = seriesOf('gmv');
    var W = 620, H = 190, padL = 6, padT = 14, padB = 22;
    function move(ev) {
      var r = svg.getBoundingClientRect();
      var x = (ev.clientX - r.left) / r.width * W;
      var n = main.length;
      var step = n > 1 ? (W - padL * 2) / (n - 1) : 0;
      var i = Math.max(0, Math.min(n - 1, Math.round((x - padL) / (step || 1))));
      var vals = main.map(function (p) { return p[1]; });
      var mn = Math.min.apply(null, vals), mx = Math.max.apply(null, vals);
      if (mx === mn) mx = mn + 1;
      var px = padL + step * i;
      var py = padT + (H - padT - padB) - (main[i][1] - mn) / (mx - mn) * (H - padT - padB);
      if (line) { line.setAttribute('x1', px); line.setAttribute('x2', px); }
      if (dot) { dot.setAttribute('cx', px); dot.setAttribute('cy', py); }
      if (hov) hov.setAttribute('opacity', '1');
      var html = '<b>' + esc(main[i][0]) + '</b><br>销量 ' + int(main[i][1]);
      if (gmv.length === main.length) html += '<br>销售额 ' + money(gmv[i][1]);
      tip.innerHTML = html;
      tip.style.left = Math.min(r.width - 108, Math.max(4, (px / W) * r.width - 40)) + 'px';
      tip.style.top = '6px';
      tip.style.opacity = '1';
    }
    svg.addEventListener('mousemove', move);
    svg.addEventListener('mouseleave', function () {
      tip.style.opacity = '0';
      if (hov) hov.setAttribute('opacity', '0');
    });
  }

  /* ---------------- 分区 ---------------- */

  function headHTML(it) {
    var price = n(it['售价下限']);
    var price2 = n(it['售价上限']);
    var priceTxt = price === null ? '—' : pf(it['售价下限'], it);
    var slash = (price2 && price && price2 > price)
      ? '<s style="color:#a1a1a6;font-weight:400">' + pf(it['售价上限'], it) + '</s>' : '';
    var img = state.data && state.data.img ? state.data.img : '';
    return '<div class="xid-h">'
      + (img ? '<img class="xid-img" src="' + esc(img) + '" alt="" onerror="this.style.visibility=\'hidden\'">'
        : '<div class="xid-img"></div>')
      + '<div class="xid-hm"><h3 class="xid-t">' + esc(txt(it['标题'])) + '</h3>'
      + '<div class="xid-k">'
      + '<span>类目 <b>' + esc(txt(it['类目'])) + '</b></span>'
      + '<span>店铺 <b>' + esc(txt(it['店铺'])) + '</b></span>'
      + '<span>更新 <b>' + esc(txt(it['最近详情时间'] || it['采集时间'])) + '</b></span>'
      + '</div>'
      + '<div class="xid-k" style="margin-top:8px;font-size:15px;color:#1d1d1f;font-weight:600">'
      + priceTxt + ' ' + slash + '</div>'
      + '</div>'
      + '<div class="xid-hb">'
      + '<button class="xid-x" data-xid="close" title="关闭">×</button>'
      + '<button class="xid-btn" data-xid="tiktok">打开 TikTok 商品主页</button>'
      + (state.platform === 'zhenghe'
        ? '<button class="xid-btn pri" data-xid="fetch">抓取详情</button>' : '')
      + '</div></div>';
  }

  function overviewHTML(it) {
    var cards = [
      ['总销量', int(it['总销量']), '件（累计）'],
      ['总销售额', cur(it) + money(it['总销售额']), '累计成交'],
      ['近30天销量', it['近30天销量'] ? int(it['近30天销量']) : '—', '郑和口径'],
      ['近30天销售额', it['近30天销售额'] ? (cur(it) + money(it['近30天销售额'])) : '—', '郑和口径'],
      ['曝光量', it['曝光量'] ? int(it['曝光量']) : '—', '同周期'],
      ['转化率', it['转化率'] ? pctv(it['转化率']) : '—', '曝光→成交'],
      ['库存', int(it['库存']), 'SKU'],
      ['佣金', it['佣金比例'] ? pctv(it['佣金比例']) : '—', '达人可拿'],
      ['商品评分', it['评分'] ? (it['评分'] + ' / 5') : '—', '商城评分'],
      ['评价数量', int(it['评论数']), '条'],
      ['预估上架', day(it['上架时间']), '郑和推算'],
      ['最低售价', it['最低售价'] ? (cur(it) + money(it['最低售价'])) : '—', '同周期']
    ];
    return '<div class="xid-sec"><h4>商品概览</h4><div class="xid-cards">'
      + cards.map(function (c) {
        return '<div class="xid-c"><div class="l">' + esc(c[0]) + '</div><div class="v">'
          + esc(c[1]) + '</div><div class="s">' + esc(c[2]) + '</div></div>';
      }).join('') + '</div></div>';
  }

  function trendHTML() {
    var chips = [['both', '销量 + 销售额'], ['sales', '销量'], ['gmv', '销售额'],
    ['impressions', '曝光量'], ['cvr', '转化率']];
    return '<div class="xid-sec"><h4>销售趋势</h4><div class="xid-chips">'
      + chips.map(function (c) {
        return '<button class="xid-chip' + (state.metric === c[0] ? ' on' : '') + '" data-xid-metric="'
          + c[0] + '">' + c[1] + '</button>';
      }).join('') + '</div>' + chartHTML() + '</div>';
  }

  function shareHTML(it) {
    function arr(k) {
      var v = it[k];
      if (!Array.isArray(v) && typeof v === 'string') {
        try { v = JSON.parse(v); } catch (e) { v = null; }
      }
      return Array.isArray(v) ? v.filter(function (x) { return x && n(x['占比']) !== null; }) : [];
    }
    function bars(title, list) {
      return '<h5 class="xid-sub">' + title + '</h5><div class="xid-bars">'
        + list.map(function (r) {
          var v = Math.max(0, Math.min(100, n(r['占比']) || 0));
          return '<div class="xid-bar' + (n(r['销量']) !== null ? ' has-u' : '') + '"><span>'
            + esc(String(r['来源'] || '—')) + '</span>'
            + '<i><em style="width:' + v + '%"></em></i>'
            + '<b>' + v.toFixed(2) + '%</b>'
            + (n(r['销量']) !== null ? '<u>' + int(r['销量']) + '</u>' : '')
            + '</div>';
        }).join('') + '</div>';
    }
    var byMode = arr('带货方式');
    var byCh = arr('销售渠道');
    if (byMode.length || byCh.length) {
      return '<div class="xid-sec"><h4>销售分析</h4>'
        + (byMode.length ? bars('带货方式', byMode) : '')
        + (byCh.length ? bars('销售渠道', byCh) : '')
        + '</div>';
    }
    var rows = [['视频', it['视频占比']], ['直播', it['直播占比']],
    ['店铺自营', it['店铺自营占比']], ['达人分销', it['达人分销占比']],
    ['商品卡', it['商品卡占比']]];
    var has = rows.some(function (r) { return n(r[1]) !== null && n(r[1]) > 0; });
    if (!has) {
      return '<div class="xid-sec"><h4>销售分析</h4><div class="xid-empty">'
        + '没有成交渠道拆分。这块要进郑和详情页才会返回，榜单行本身不带。</div></div>';
    }
    return '<div class="xid-sec"><h4>销售分析 · 带货方式占比</h4><div class="xid-bars">'
      + rows.map(function (r) {
        var v = n(r[1]) || 0;
        return '<div class="xid-bar"><span>' + r[0] + '</span><i><em style="width:' + v + '%"></em></i>'
          + '<span style="text-align:right">' + v.toFixed(1) + '%</span></div>';
      }).join('') + '</div>'
      + '<div class="xid-two" style="margin-top:12px">'
      + '<div class="xid-panel"><h5>关联达人</h5><div class="xid-k">'
      + '<span>新增 <b>' + int(it['达人新增']) + '</b></span>'
      + '<span>总量 <b>' + int(it['达人总数'] || it['关联达人']) + '</b></span></div></div>'
      + '<div class="xid-panel"><h5>关联视频 / 直播</h5><div class="xid-k">'
      + '<span>视频 <b>' + int(it['视频新增']) + '/' + int(it['视频总数'] || it['视频数']) + '</b></span>'
      + '<span>直播 <b>' + int(it['直播新增']) + '/' + int(it['直播总数']) + '</b></span></div></div>'
      + '</div></div>';
  }

  function adHTML(it) {
    var list = it['投流明细'];
    if (!Array.isArray(list) && typeof list === 'string') {
      try { list = JSON.parse(list); } catch (e) { list = null; }
    }
    var spend = it['广告消耗'];
    var roas = it['广告ROI'];
    if (!(Array.isArray(list) && list.length) && !it['投流播放量'] && !it['投流素材数'] && !spend) {
      return '<div class="xid-sec"><h4>投流分析</h4><div class="xid-empty">'
        + '这个品在郑和里没有投流数据（未投放或没读到投流页）。点「抓取详情」重读一次。</div></div>';
    }
    if (Array.isArray(list) && list.length) {
      var sumSpend = 0, sumPlay = 0, sumSales = 0;
      list.forEach(function (a) {
        sumSpend += n(a['消耗']) || 0;
        sumPlay += n(a['播放量']) || 0;
        sumSales += n(a['销售额']) || 0;
      });
      var cards = [
        ['投流素材', list.length + ' 条', '郑和投流表行数'],
        ['合计消耗', sumSpend ? (cur(it) + money(sumSpend)) : '—', '按素材累加'],
        ['合计播放', sumPlay ? int(sumPlay) : '—', '素材带来播放'],
        ['合计成交额', sumSales ? (cur(it) + money(sumSales)) : '—', '素材带来销售额']
      ];
      var head = ['素材', '消耗', '销量', '销售额', 'ROAS', '播放量', '发布'];
      var body = list.map(function (a) {
        return '<tr><td class="ads-s" title="' + esc(a['素材']) + '">' + esc(strim(a['素材'], 26)) + '</td>'
          + '<td>' + (n(a['消耗']) === null ? '—' : cur(it) + money(a['消耗'])) + '</td>'
          + '<td>' + int(a['销量']) + '</td>'
          + '<td>' + (n(a['销售额']) === null ? '—' : cur(it) + money(a['销售额'])) + '</td>'
          + '<td>' + txt(a['ROAS']) + '</td>'
          + '<td>' + int(a['播放量']) + '</td>'
          + '<td>' + esc(String(a['发布时间'] || '').slice(0, 10)) + '</td></tr>';
      }).join('');
      return '<div class="xid-sec"><h4>投流分析</h4><div class="xid-cards">'
        + cards.map(function (c) {
          return '<div class="xid-c"><div class="l">' + c[0] + '</div><div class="v">' + esc(c[1])
            + '</div><div class="s">' + c[2] + '</div></div>';
        }).join('') + '</div>'
        + '<div class="xid-tb"><table><thead><tr>'
        + head.map(function (h) { return '<th>' + h + '</th>'; }).join('')
        + '</tr></thead><tbody>' + body + '</tbody></table></div></div>';
    }
    var cards2 = [
      ['视频播放量', int(it['投流播放量']), '素材带来的播放'],
      ['素材数', int(it['投流素材数']), '条'],
      ['预估广告消耗', spend ? (cur(it) + money(spend)) : '—', '郑和估算'],
      ['ROAS', txt(roas), '每 1 元广告带回的成交']
    ];
    return '<div class="xid-sec"><h4>投流分析</h4><div class="xid-cards">'
      + cards2.map(function (c) {
        return '<div class="xid-c"><div class="l">' + c[0] + '</div><div class="v">' + esc(c[1])
          + '</div><div class="s">' + c[2] + '</div></div>';
      }).join('') + '</div></div>';
  }

  function reviewsHTML() {
    var s = (state.data && state.data.review_summary) || {};
    var rows = (state.data && state.data.reviews) || [];
    if (!rows.length) {
      /* 三种情况要分开说：真没评价 / 抓过没抓到原因 / 还没抓 */
      var why = (state.data && state.data.fetch_why) || '';
      var noRev = !!(state.data && state.data.no_reviews);
      var msg = noRev
        ? '这个商品还没有评价。'
        : (why
          ? '没抓到评论：' + why
          : '还没抓评论。\n点「抓评论」会打开 TikTok 商城商品页读评价；'
            + '没登录 TikTok 或该商品没评价时抓不到，这里就保持空白，不会编。');
      return '<div class="xid-sec"><h4>商品评论</h4>'
        + '<div class="xid-empty" style="white-space:pre-line">' + esc(msg) + '</div>'
        + '<div style="margin-top:8px"><button class="xid-btn" data-xid="reviews">'
        + (noRev ? '重新抓一次' : '抓评论') + '</button></div></div>';
    }
    function panel(title, count, color, topics, samples) {
      return '<div class="xid-panel"><h5><span class="xid-dot" style="background:' + color + '"></span>'
        + title + ' · ' + count + ' 条</h5>'
        + (topics && topics.length
          ? topics.slice(0, 6).map(function (t) {
            return '<span class="xid-tag">' + esc(t.topic) + ' <b>' + t.count + '</b></span>';
          }).join('')
          : '<div class="xid-empty">没有明显的集中问题点。</div>')
        + (samples && samples.length
          ? samples.slice(0, 3).map(function (q) {
            return '<div class="xid-quote">' + esc(q) + '</div>';
          }).join('')
          : '')
        + '</div>';
    }
    return '<div class="xid-sec"><h4>商品评论 · 抓到的 ' + (s.total || rows.length) + ' 条</h4>'
      + '<div class="xid-two">'
      + panel('好评', s.good || 0, '#34c759', s.good_topics, s.good_samples)
      + panel('差评', s.bad || 0, '#ff3b30', s.bad_topics, s.bad_samples)
      + '</div>'
      + '<div class="xid-k" style="margin-top:10px;font-size:11px">'
      + '<span>中立 / 中评 <b>' + (s.mid || 0) + '</b></span>'
      + '<span>好评好坏按郑和原表情绪，关键词只用来归类问题点</span></div></div>';
  }

  function bodyHTML() {
    var d = state.data;
    if (!d || !d.ok) {
      return '<div class="xid-sec"><div class="xid-empty">'
        + esc((d && d.why) || '正在读本机商品库…') + '</div></div>';
    }
    var it = d.item || {};
    /* 每个来源能给的字段不一样：郑和有曝光/转化/投流/评论归类，FastMoss 只有榜单那几列。
       不把郑和的区块套到 FastMoss 头上显示一排「—」，缺的就说清楚这个来源不提供。 */
    var src = state.platform || (d.platform || '');
    if (src !== 'zhenghe') {
      var rows = [['排名', txt(it['排名'])], ['国家/地区', txt(it['国家/地区'])],
      ['店铺', txt(it['店铺'])], ['类目', txt(it['类目'])],
      ['售价', it['售价下限'] ? pf(it['售价下限'], it) : '—'],
      ['佣金', it['佣金比例'] ? pctv(it['佣金比例']) : '—'],
      ['近 7 天销量', int(it['近7天销量'])], ['近 7 天销售额', it['近7天销售额'] ? cur(it) + money(it['近7天销售额']) : '—'],
      ['总销量', int(it['总销量'])], ['总销售额', it['总销售额'] ? cur(it) + money(it['总销售额']) : '—']];
      return '<div class="xid-sec"><h4>榜单数据</h4><div class="xid-tb"><table><tbody>'
        + rows.map(function (r) {
          return '<tr><td class="ads-s">' + esc(r[0]) + '</td><td>' + esc(String(r[1])) + '</td></tr>';
        }).join('') + '</tbody></table></div>'
        + '<div class="xid-empty" style="margin-top:12px">这个来源只采到榜单行：曝光量、转化率、'
        + '关联达人/视频/直播明细、投流、评论都不在榜单页上，所以这里不显示，也不拿空值冒充 0。'
        + '要这些指标请换成郑和来源的同一商品。</div></div>';
    }
    return overviewHTML(it) + trendHTML() + shareHTML(it)
      + adHTML(it) + gatherHTML(d) + reviewsHTML();
  }

  /* 采集档案：这条数据哪次采的、花多久、缺哪块。界面自己交代清楚，不用去翻日志 */
  function gatherHTML(d) {
    var g = d.gather || {};
    if (!g.采集时间 && !g.表数) return '';
    var bits = [];
    if (g.采集时间) bits.push(['采集时间', String(g.采集时间).replace('T', ' ').slice(0, 19)]);
    if (g.表数) bits.push(['读到表格', g.表数 + ' 张']);
    var tm = g.采集耗时 || {};
    if (tm.合计) bits.push(['耗时', tm.合计 + ' 秒']);
    if (g.投流条数) bits.push(['投流素材', g.投流条数 + ' 条']);
    if (g.评论实得) bits.push(['评论实得', g.评论实得 + ' 条']);
    if (g.采集次数) bits.push(['累计采集', g.采集次数 + ' 次']);
    if (g.表数 || g.缺块) bits.push(['原始读取标记', JSON.stringify({
      表数: g.表数, 投流: g.投流条数, 评论: g.评论实得, 缺块: g.缺块 || []
    })]);
    var warn = '';
    if (g.数据不全) {
      warn = '<div class="xid-empty" style="margin-top:10px;color:#b25000">'
        + '数据不全：缺 ' + esc((g.缺字段 || []).join('、')) + '，这几项不是 0，是没采到。</div>';
    } else if (g.缺块 && g.缺块.length) {
      warn = '<div class="xid-empty" style="margin-top:10px">这次没读到：'
        + esc(g.缺块.join('、')) + '</div>';
    }
    if (!bits.length && !warn) return '';
    return '<div class="xid-sec"><h4>采集档案</h4><div class="xid-tb"><table><tbody>'
      + bits.map(function (r) {
        return '<tr><td class="ads-s">' + esc(r[0]) + '</td><td>' + esc(String(r[1])) + '</td></tr>';
      }).join('') + '</tbody></table></div>' + warn + '</div>';
  }

  function render(root) {
    root.innerHTML = headHTML((state.data && state.data.item) || {}) + '<div class="xid-b">'
      + bodyHTML() + '</div><div class="xid-foot">'
      + '<span>商品ID ' + esc(state.pid || '—') + '</span>'
      + '<span style="flex:1"></span>'
      + (state.platform === 'zhenghe'
        ? '<button class="xid-btn" data-xid="reviews">抓评论</button>' : '')
      + '</div>';
    bindChart(root);
    bind(root);
  }

  function post(msg) {
    try {
      if (window.__xyPost) { window.__xyPost(msg); return; }
      if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage(msg);
    } catch (e) { }
  }

  function req(act, extra) {
    var p = { platform: state.platform, key: state.key, pid: state.pid, title: state.title };
    Object.keys(extra || {}).forEach(function (k) { p[k] = extra[k]; });
    post('act:' + act + ':' + JSON.stringify(p));
  }

  function bind(root) {
    root.querySelectorAll('[data-xid]').forEach(function (b) {
      b.onclick = function () {
        var a = b.getAttribute('data-xid');
        if (a === 'close') api.close();
        else if (a === 'tiktok') req('open_tiktok');
        else if (a === 'fetch') req('item_fetch');
        else if (a === 'reviews') req('item_reviews');
      };
    });
    root.querySelectorAll('[data-xid-metric]').forEach(function (b) {
      b.onclick = function () {
        state.metric = b.getAttribute('data-xid-metric');
        render(root);
      };
    });
  }

  /* ---------------- 对外 ---------------- */

  var api = {
    open: function (info) {
      css();
      state.key = info.key || '';
      state.platform = info.platform || '';
      state.pid = info.pid || '';
      state.title = info.title || '';
      state.metric = 'both';
      state.data = null;
      var mask = document.getElementById('xid-mask');
      var box = document.getElementById('xid-box');
      if (!mask) {
        mask = document.createElement('div');
        mask.className = 'xid-mask';
        mask.id = 'xid-mask';
        document.body.appendChild(mask);
        mask.addEventListener('click', api.close);
      }
      if (!box) {
        box = document.createElement('aside');
        box.className = 'xid';
        box.id = 'xid-box';
        document.body.appendChild(box);
      }
      render(box);
      requestAnimationFrame(function () {
        mask.classList.add('on');
        box.classList.add('on');
      });
      req('item_detail');
    },
    close: function () {
      var mask = document.getElementById('xid-mask');
      var box = document.getElementById('xid-box');
      if (box) box.classList.remove('on');
      if (mask) mask.classList.remove('on');
    },
    /* 宿主推数据进来（lib.html 里 window.__xyItem 就是转给这里） */
    receive: function (bundle) {
      if (!bundle) return;
      state.data = bundle;
      if (bundle.item && bundle.item['商品ID']) state.pid = String(bundle.item['商品ID']);
      var box = document.getElementById('xid-box');
      if (box) render(box);
      else if (document.getElementById('xid-page')) {
        render(document.getElementById('xid-page'));
      }
      if (bundle.fetch_why) {
        if (window.__xyToast) window.__xyToast(bundle.fetch_why, bundle.fetch_ok ? 'ok' : 'error');
      }
    },
    /* 独立详情页用：挂在 #xid-page 上整页渲染 */
    mountPage: function (info) {
      css();
      state.key = info.key || '';
      state.platform = info.platform || '';
      state.pid = info.pid || '';
      state.title = info.title || '';
      var host = document.getElementById('xid-page');
      if (!host) return;
      var box = document.createElement('div');
      box.className = 'xid on';
      box.style.position = 'relative';
      box.style.width = '100%';
      box.style.transform = 'none';
      box.style.borderRadius = '22px';
      box.style.boxShadow = '0 12px 40px rgba(0,0,0,.08)';
      host.appendChild(box);
      render(box);
      req('item_detail');
    }
  };

  window.xyItem = api;
})();