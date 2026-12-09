/* 单件利润测算 · 平台 / 国家 引擎
   规则：
   1) 首次进入：平台、国家都为空，所有参数为 0；不给任何示例数，避免"看着像真数据"
   2) 选平台 → 国家列表只列该平台真正开放的国家 → 自动选中第一个 → 自动带出币种、汇率、佣金、支付、提现、税率
   3) 换国家 → 只换币种/汇率/费率，不动用户已经填的售价与成本
   4) 平台没有达人联盟 → 达人佣金行直接不出现（不是填 0 糊过去）
   5) 费率全部是"参考默认值"，右侧备注写明以后台实际为准，可随时覆盖 */
(function () {
  'use strict';

  /* ── 币种：1 CNY 折合本币（2026 参考值） ─────────────────────── */
  var CUR = {
    CNY: ['¥', 1], MYR: ['RM', 0.59], THB: ['฿', 4.60], VND: ['₫', 3600], PHP: ['₱', 8.00],
    IDR: ['Rp', 2270], SGD: ['S$', 0.185], USD: ['$', 0.14], GBP: ['£', 0.105], EUR: ['€', 0.12],
    MXN: ['$', 2.50], BRL: ['R$', 0.78], JPY: ['¥', 21], KRW: ['₩', 192], TWD: ['NT$', 4.45],
    HKD: ['HK$', 1.09], RUB: ['₽', 11.5], AED: ['AED', 0.514], SAR: ['SAR', 0.525], EGP: ['E£', 6.9],
    NGN: ['₦', 215], KES: ['KSh', 18], MAD: ['MAD', 1.40], PLN: ['zł', 0.51], CAD: ['C$', 0.195],
    AUD: ['A$', 0.215], INR: ['₹', 12.2], CLP: ['CLP', 135], COP: ['COP', 560], ARS: ['ARS', 150],
    SEK: ['kr', 1.45], PLN2: ['zł', 0.51], CHF: ['CHF', 0.115], NZD: ['NZ$', 0.23], ZAR: ['R', 2.55],
    KZT: ['₸', 68], BYN: ['Br', 0.46], UAH: ['₴', 5.8], ILS: ['₪', 0.52]
  };
  function cc(code) { return CUR[code] || ['', 0]; }

  /* 国家级费率覆盖：不写就用平台默认 */
  function ct(n, c, o) { var x = { n: n, c: c }; if (o) for (var k in o) x[k] = o[k]; return x; }

  /* ── 平台注册表 ────────────────────────────────────────────────
     aff=是否有达人/联盟佣金；com 佣金；pay 支付通道费；wd 提现打款费；tax 销售税 */
  var PLAT = [
    { id: 'tiktok', n: 'TikTok Shop', aff: 1, com: .02, pay: .02, wd: .01, tax: 0, group: '跨境',
      cs: [ct('马来西亚','MYR',{com:.027}), ct('泰国','THB',{com:.03}), ct('越南','VND',{com:.03}),
           ct('菲律宾','PHP',{com:.03}), ct('印尼','IDR',{com:.03}), ct('新加坡','SGD',{com:.03}),
           ct('美国','USD',{com:.06}), ct('英国','GBP',{com:.06,tax:.2}), ct('德国','EUR',{com:.06,tax:.19}),
           ct('法国','EUR',{com:.06,tax:.2}), ct('意大利','EUR',{com:.06,tax:.22}), ct('西班牙','EUR',{com:.06,tax:.21}),
           ct('爱尔兰','EUR',{com:.06,tax:.23}), ct('墨西哥','MXN',{com:.05,tax:.16}), ct('巴西','BRL',{com:.05}),
           ct('日本','JPY',{com:.05,tax:.1})] },

    { id: 'shopee', n: 'Shopee 虾皮', aff: 1, com: .08, pay: .02, wd: .005, tax: 0, group: '跨境',
      cs: [ct('马来西亚','MYR',{com:.088}), ct('新加坡','SGD',{com:.07}), ct('泰国','THB',{com:.08,tax:.07}),
           ct('越南','VND',{com:.08,tax:.08}), ct('菲律宾','PHP',{com:.08}), ct('印尼','IDR',{com:.08,tax:.11}),
           ct('巴西','BRL',{com:.1}), ct('墨西哥','MXN',{com:.1}), ct('台湾','TWD',{com:.07})] },

    { id: 'lazada', n: 'Lazada', aff: 1, com: .06, pay: .02, wd: .005, tax: 0, group: '跨境',
      cs: [ct('马来西亚','MYR',{com:.065}), ct('新加坡','SGD',{com:.06}), ct('泰国','THB',{com:.07,tax:.07}),
           ct('越南','VND',{com:.07,tax:.08}), ct('菲律宾','PHP',{com:.07}), ct('印尼','IDR',{com:.07,tax:.11})] },

    { id: 'temu', n: 'Temu', aff: 0, com: 0, pay: 0, wd: .01, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('加拿大','CAD'), ct('英国','GBP',{tax:.2}), ct('德国','EUR',{tax:.19}),
           ct('法国','EUR',{tax:.2}), ct('意大利','EUR',{tax:.22}), ct('西班牙','EUR',{tax:.21}),
           ct('荷兰','EUR',{tax:.21}), ct('墨西哥','MXN',{tax:.16}), ct('澳大利亚','AUD'), ct('日本','JPY',{tax:.1}),
           ct('韩国','KRW',{tax:.1})] },

    { id: 'amazon', n: 'Amazon 亚马逊', aff: 0, com: .15, pay: 0, wd: 0, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('加拿大','CAD'), ct('英国','GBP',{tax:.2}), ct('德国','EUR',{tax:.19}),
           ct('法国','EUR',{tax:.2}), ct('意大利','EUR',{tax:.22}), ct('西班牙','EUR',{tax:.21}),
           ct('荷兰','EUR',{tax:.21}), ct('瑞典','SEK',{tax:.25}), ct('波兰','PLN',{tax:.23}),
           ct('日本','JPY',{tax:.1}), ct('澳大利亚','AUD'), ct('墨西哥','MXN',{tax:.16}),
           ct('巴西','BRL'), ct('新加坡','SGD'), ct('阿联酋','AED'), ct('沙特','SAR')] },

    { id: 'aliexpress', n: 'AliExpress 速卖通', aff: 1, com: .05, pay: .02, wd: .01, tax: 0, group: '跨境',
      cs: [ct('俄罗斯','RUB'), ct('西班牙','EUR',{tax:.21}), ct('法国','EUR',{tax:.2}), ct('巴西','BRL'),
           ct('美国','USD'), ct('沙特','SAR'), ct('阿联酋','AED'), ct('韩国','KRW'), ct('波兰','PLN',{tax:.23}),
           ct('荷兰','EUR',{tax:.21})] },

    { id: 'ebay', n: 'eBay', aff: 0, com: .13, pay: 0, wd: 0, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('英国','GBP',{tax:.2}), ct('德国','EUR',{tax:.19}), ct('澳大利亚','AUD'),
           ct('加拿大','CAD'), ct('法国','EUR',{tax:.2}), ct('意大利','EUR',{tax:.22}), ct('西班牙','EUR',{tax:.21})] },

    { id: 'shein', n: 'SHEIN 平台', aff: 0, com: 0, pay: 0, wd: .01, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('英国','GBP',{tax:.2}), ct('德国','EUR',{tax:.19}), ct('法国','EUR',{tax:.2}),
           ct('西班牙','EUR',{tax:.21}), ct('意大利','EUR',{tax:.22}), ct('巴西','BRL'), ct('墨西哥','MXN',{tax:.16}),
           ct('阿联酋','AED'), ct('沙特','SAR')] },

    { id: 'ozon', n: 'Ozon', aff: 0, com: .15, pay: .015, wd: .012, tax: 0, group: '跨境',
      cs: [ct('俄罗斯','RUB'), ct('白俄罗斯','BYN'), ct('哈萨克斯坦','KZT')] },

    { id: 'wildberries', n: 'Wildberries', aff: 0, com: .19, pay: .015, wd: .02, tax: 0, group: '跨境',
      cs: [ct('俄罗斯','RUB')] },

    { id: 'mercadolibre', n: 'Mercado Libre 美客多', aff: 0, com: .13, pay: .03, wd: .01, tax: 0, group: '跨境',
      cs: [ct('墨西哥','MXN',{tax:.16}), ct('巴西','BRL'), ct('阿根廷','ARS'), ct('智利','CLP',{tax:.19}),
           ct('哥伦比亚','COP',{tax:.19})] },

    { id: 'coupang', n: 'Coupang 酷澎', aff: 0, com: .1, pay: .02, wd: .01, tax: .1, group: '跨境',
      cs: [ct('韩国','KRW')] },

    { id: 'rakuten', n: 'Rakuten 乐天', aff: 0, com: .08, pay: .03, wd: .01, tax: .1, group: '跨境',
      cs: [ct('日本','JPY')] },

    { id: 'noon', n: 'Noon', aff: 0, com: .1, pay: .02, wd: .01, tax: .05, group: '跨境',
      cs: [ct('阿联酋','AED'), ct('沙特','SAR'), ct('埃及','EGP')] },

    { id: 'jumia', n: 'Jumia', aff: 0, com: .1, pay: .02, wd: .01, tax: 0, group: '跨境',
      cs: [ct('尼日利亚','NGN'), ct('埃及','EGP'), ct('肯尼亚','KES'), ct('摩洛哥','MAD')] },

    { id: 'allegro', n: 'Allegro', aff: 0, com: .08, pay: .02, wd: .01, tax: .23, group: '跨境',
      cs: [ct('波兰','PLN')] },

    { id: 'etsy', n: 'Etsy', aff: 0, com: .065, pay: .03, wd: .01, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('英国','GBP',{tax:.2}), ct('加拿大','CAD'), ct('澳大利亚','AUD')] },

    { id: 'shopify', n: '独立站 Shopify', aff: 0, com: 0, pay: .029, wd: 0, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('英国','GBP',{tax:.2}), ct('德国','EUR',{tax:.19}), ct('法国','EUR',{tax:.2}),
           ct('澳大利亚','AUD'), ct('日本','JPY',{tax:.1}), ct('新加坡','SGD'), ct('加拿大','CAD')] },

    { id: 'douyin', n: '抖音电商', aff: 1, com: .05, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'kuaishou', n: '快手小店', aff: 1, com: .05, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'pdd', n: '拼多多', aff: 0, com: .006, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'taobao', n: '淘宝 / 天猫', aff: 1, com: .05, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'jd', n: '京东', aff: 0, com: .06, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'xhs', n: '小红书店铺', aff: 1, com: .05, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'wechat', n: '微信小店 / 视频号', aff: 1, com: .02, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'alibaba1688', n: '1688 批发', aff: 0, com: 0, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'dewu', n: '得物(毒)', aff: 1, com: .05, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },
    { id: 'vip', n: '唯品会', aff: 0, com: .08, pay: .006, wd: .001, tax: 0, group: '国内',
      cs: [ct('中国大陆','CNY')] },

    { id: 'walmart', n: 'Walmart 沃尔玛', aff: 0, com: .15, pay: 0, wd: .01, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('加拿大','CAD'), ct('墨西哥','MXN',{tax:.16})] },

    { id: 'wish', n: 'Wish', aff: 0, com: .15, pay: .03, wd: .01, tax: 0, group: '跨境',
      cs: [ct('美国','USD'), ct('英国','GBP',{tax:.2}), ct('德国','EUR',{tax:.19}), ct('法国','EUR',{tax:.2}),
           ct('意大利','EUR',{tax:.22}), ct('西班牙','EUR',{tax:.21}), ct('加拿大','CAD'), ct('澳大利亚','AUD')] },

    { id: 'kaufland', n: 'Kaufland', aff: 0, com: .12, pay: .02, wd: .01, tax: .19, group: '跨境',
      cs: [ct('德国','EUR',{tax:.19}), ct('波兰','PLN',{tax:.23}), ct('捷克','EUR',{tax:.21}),
           ct('奥地利','EUR',{tax:.2}), ct('法国','EUR',{tax:.2}), ct('意大利','EUR',{tax:.22})] },

    { id: 'miravia', n: 'Miravia', aff: 1, com: .1, pay: .02, wd: .01, tax: 0, group: '跨境',
      cs: [ct('西班牙','EUR',{tax:.21}), ct('葡萄牙','EUR',{tax:.23}), ct('意大利','EUR',{tax:.22})] }
  ];

  var byId = {}; PLAT.forEach(function (p) { byId[p.id] = p; });

  /* ── 参数行定义 ───────────────────────────────────────────── */
  var ROWS = [
    ['一 · 收入与平台扣项', [
      ['price', '售价', '按订单实收：商品 + 买家运费 − 买家优惠', 'money'],
      ['fx', '汇率', '商品与头程按 CNY 折算为目标币种（自动带出，可改）', 'fx'],
      ['com', '平台佣金率', '按店铺后台实际佣金（已按所选平台/国家预填）', 'pct'],
      ['pay', '支付手续费率', '按收款渠道实际费率', 'pct'],
      ['withdraw', '提现 / 打款费率', '平台提现到账扣费（含转账、结汇汇损）', 'pct'],
      ['daren', '达人佣金率', '按带货计划设置', 'pct', 'aff'],
      ['tax', '销售税率', '按 SST / VAT / GST / 国内代扣实际值', 'pct'],
      ['ad', '广告费 / 单', '广告花费 ÷ 下单数', 'money'],
      ['target', '目标净利率', '低于该值自动橙色提醒', 'pct']
    ]],
    ['二 · 商品与履约成本', [
      ['cost', '商品成本 CNY/件', '1688 或工厂含税采购价', 'cny'],
      ['pack', '包装成本 CNY/件', '纸箱、气泡袋、标签', 'cny'],
      ['first', '头程运费 CNY/件', '中国 → 目的国头程分摊', 'cny'],
      ['duty', '关税 / 进口税率', '按（商品 + 头程）计', 'pct'],
      ['last', '尾程配送费', '当地派送单件成本', 'money'],
      ['wh', '仓储 / 操作费', '仓库拣货打包', 'money'],
      ['cert', '认证 / 检测分摊', '一次性费用按预计销量分摊', 'money'],
      ['misc', '其他变动成本', '耗材、赠品、退货损耗', 'money']
    ]]
  ];
  var ZERO = { price: 0, com: 0, pay: 0, withdraw: 0, daren: 0, tax: 0, ad: 0, target: .15,
    cost: 0, pack: 0, first: 0, duty: 0, last: 0, wh: 0, cert: 0, misc: 0 };

  var S = { plat: '', country: '', code: '', fx: 0, cur: '', params: Object.assign({}, ZERO) };
  var CHARTS = {};

  /* ── 实时税率层：docs/data/tax-rates.json ──────────────────────
     税率不写死在代码里：JSON 带 updated / from / to / next，
     过了 to 自动切到 next，界面上的日期就是数据版本，点刷新即重新拉取。 */
  var TAX = {}, TAX_DATE = '';
  function taxPick(e) {
    if (!e) return null;
    var today = new Date().toISOString().slice(0, 10);
    if (e.to && today > e.to && e.next != null) return e.next;
    return e.v;
  }
  function taxInfo(country) {
    var e = TAX[country];
    if (!e) return null;
    return { v: taxPick(e), name: e.name || '税率', src: e.src || '', from: e.from || '' };
  }
  /* 云同步：优先拉远端 JSON，失败退回本地缓存 / 内置文件 */
  var TAX_SRC_K = 'xy.tax.src.v1', TAX_CACHE_K = 'xy.tax.cache.v1';
  function taxSrc() { try { return localStorage.getItem(TAX_SRC_K) || ''; } catch (e) { return ''; } }
  function setTaxSrc(u) { try { localStorage.setItem(TAX_SRC_K, u || ''); } catch (e) {} }
  function taxCache() { try { return JSON.parse(localStorage.getItem(TAX_CACHE_K) || 'null'); } catch (e) { return null; } }
  function putTaxCache(j, from) { try { localStorage.setItem(TAX_CACHE_K, JSON.stringify({ at: Date.now(), from: from || '', data: j })); } catch (e) {} }

  function applyTaxData(j) {
    TAX = (j && j.rates) || {};
    TAX_DATE = (j && j.updated) || '';
  }

  function loadLocal(cb) {
    fetch('../data/tax-rates.json?t=' + Date.now(), { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (j) { applyTaxData(j); if (cb) cb(true, 'local'); })
      .catch(function () { if (cb) cb(false, 'none'); });
  }

  function loadTax(cb) {
    var src = (taxSrc() || '').trim();
    if (!src) { loadLocal(cb); return; }
    var url = src + (src.indexOf('?') < 0 ? '?' : '&') + 't=' + Date.now();
    fetch(url, { cache: 'no-store', mode: 'cors' })
      .then(function (r) { if (!r.ok) throw new Error('http ' + r.status); return r.json(); })
      .then(function (j) {
        if (!j || !j.rates) throw new Error('bad json');
        applyTaxData(j); putTaxCache(j, src);
        if (cb) cb(true, 'cloud');
      })
      .catch(function () {
        var c = taxCache();
        if (c && c.data && c.data.rates) { applyTaxData(c.data); if (cb) cb(false, 'cache'); return; }
        loadLocal(function (ok, from) { if (cb) cb(ok, from); });
      });
  }

  /* 设置同步源的浮动小窗（纯 JS 生成，不占页面布局） */
  function openTaxSrc() {
    var old = el('pf-taxdlg'); if (old) old.remove();
    var wrap = document.createElement('div');
    wrap.id = 'pf-taxdlg';
    wrap.style.cssText = 'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.28);'
      + 'display:flex;align-items:center;justify-content:center;backdrop-filter:none';
    var box = document.createElement('div');
    box.style.cssText = 'width:560px;background:#fff;border:1px solid rgba(0,0,0,.08);'
      + 'border-radius:16px;padding:20px 20px 16px;box-shadow:0 24px 60px -24px rgba(0,0,0,.28);color:#1d1d1f;'
      + 'font:13px/1.6 -apple-system,"PingFang SC","Microsoft YaHei UI",sans-serif';
    box.innerHTML = '<div style="font-size:15px;font-weight:600;margin-bottom:6px">税率云同步</div>'
      + '<div style="color:#6e6e73;font-size:12.5px;margin-bottom:12px">填一个可公开访问的 JSON 地址（GitHub / Gitee raw、对象存储、自有服务器都行）。填了就每次启动和点刷新都优先联网拉，失败自动退回缓存。</div>'
      + '<input id="pf-taxurl" style="width:100%;box-sizing:border-box;padding:10px 12px;border-radius:10px;'
      + 'background:#f5f5f7;border:1px solid rgba(0,0,0,.14);color:#1d1d1f;font-size:12.5px;outline:none" '
      + 'placeholder="https://raw.githubusercontent.com/you/repo/main/tax-rates.json">'
      + '<div id="pf-taxmsg" style="color:#8e8e93;font-size:12px;margin-top:10px;min-height:18px"></div>'
      + '<div style="display:flex;gap:10px;justify-content:flex-end;margin-top:14px">'
      + '<button class="btn sm gh" id="pf-taxclr">清除同步源</button>'
      + '<button class="btn sm gh" id="pf-taxclose">关闭</button>'
      + '<button class="btn sm pri" id="pf-taxsave">保存并同步</button></div>';
    wrap.appendChild(box);
    document.body.appendChild(wrap);
    var inp = box.querySelector('#pf-taxurl'), msg = box.querySelector('#pf-taxmsg');
    inp.value = taxSrc();
    function close() { wrap.remove(); }
    wrap.addEventListener('click', function (e) { if (e.target === wrap) close(); });
    box.querySelector('#pf-taxclose').onclick = close;
    box.querySelector('#pf-taxclr').onclick = function () {
      setTaxSrc(''); msg.textContent = '已清除，改回本地内置数据';
      loadTax(function (ok, from) { msg.textContent = '已切回：' + from; });
    };
    box.querySelector('#pf-taxsave').onclick = function () {
      var u = inp.value.trim();
      setTaxSrc(u);
      msg.textContent = u ? '正在同步…' : '未填地址，使用本地数据';
      loadTax(function (ok, from) {
        msg.textContent = ok ? ('同步成功 · ' + TAX_DATE + '（来源：云端）')
          : (from === 'cache' ? '云端不可达，已退回缓存快照 · ' + TAX_DATE : '云端不可达，已退回本地数据');
      });
    };
    setTimeout(function () { inp.focus(); }, 30);
  }

  function el(id) { return document.getElementById(id); }
  function f2(n) { return (isFinite(n) ? n : 0).toFixed(2); }
  function p1(n) { return (isFinite(n) ? n : 0).toFixed(1); }

  /* ── 计算 ─────────────────────────────────────────────────── */
  function calc() {
    var p = S.params, fx = S.fx || 0;
    var freight = (p.cost + p.pack + p.first) * (1 + p.duty) * fx + p.last + p.wh + p.cert + p.misc;
    var rates = p.com + p.pay + p.withdraw + (byId[S.plat] && byId[S.plat].aff ? p.daren : 0) + p.tax;
    var fees = p.price * rates + p.ad;
    var gp = p.price - freight, net = gp - fees;
    var npr = p.price > 0 ? net / p.price : 0;
    var be = (1 - rates) > 0 ? (freight + p.ad) / (1 - rates) : 0;
    return { ff: freight, fees: fees, gp: gp, net: net, npr: npr, be: be,
      gpr: p.price > 0 ? gp / p.price : 0, rates: rates };
  }

  /* ── 苹果风图表基线 ───────────────────────────────────────── */
  var FONT = '-apple-system,"SF Pro Text","PingFang SC","Microsoft YaHei UI",sans-serif';
  var INK = '#1d1d1f', INK2 = '#6e6e73', INK3 = '#8e8e93', LINE = 'rgba(0,0,0,.06)';
  function tipCfg() {
    return { trigger: 'item', backgroundColor: '#fff', borderColor: 'rgba(0,0,0,.08)', borderWidth: 1,
      padding: [8, 11], textStyle: { color: INK, fontSize: 12, fontFamily: FONT },
      extraCssText: 'box-shadow:0 10px 28px -14px rgba(0,0,0,.22);border-radius:10px' };
  }
  /* echarts 按需懒加载：首帧不解析 1.03MB 图表包，首次需要图表时再注入；就绪后注册主题。
     加载期间 chart() 返回 null，文字/数字照常渲染，图表待就绪后补画。 */
  var _echartsPromise = null;
  function ensureEcharts() {
    if (window.echarts) return Promise.resolve(window.echarts);
    if (_echartsPromise) return _echartsPromise;
    _echartsPromise = new Promise(function (resolve) {
      var s = document.createElement('script');
      s.src = '../js/echarts.min.js?v=3.24.99';
      s.onload = function () {
        try { if (window.__xyRegisterEchartsTheme) window.__xyRegisterEchartsTheme(); } catch (e) {}
        resolve(window.echarts || null);
      };
      s.onerror = function () { resolve(null); };
      document.head.appendChild(s);
    });
    return _echartsPromise;
  }
  function chart(id) {
    var e = el(id); if (!e || !window.echarts) return null;
    if (!CHARTS[id]) CHARTS[id] = echarts.init(e, null, { renderer: 'canvas', devicePixelRatio: Math.min(2, devicePixelRatio || 1) });
    return CHARTS[id];
  }

  /* ── 渲染：头部数字 + 环形图 + 结构条 ─────────────────────── */
  function drawHead() {
    var r = calc(), p = S.params, plat = byId[S.plat];
    var ready = !!(plat && p.price > 0);
    el('o-npr').textContent = ready ? (r.npr * 100).toFixed(1) + '%' : '0.0%';
    el('o-npr').style.color = ready ? '' : 'var(--ink3)';
    el('o-tg').textContent = (p.target * 100).toFixed(0) + '%';
    var tag = el('o-tag');
    if (!plat) { tag.className = 'tag'; tag.textContent = '待选平台'; }
    else if (!ready) { tag.className = 'tag'; tag.textContent = '待填售价'; }
    else { tag.className = 'tag ' + (r.npr >= p.target ? 'ok' : 'wa'); tag.textContent = r.npr >= p.target ? '达标' : '低于目标'; }

    var m = function (v) { return ready ? (S.cur + ' ' + f2(v)) : '—'; };
    el('o-gp').textContent = m(r.gp); el('o-gpr').textContent = ready ? p1(r.gpr * 100) + '%' : '—';
    el('o-be').textContent = m(r.be);
    el('o-fee').textContent = m(r.fees); el('o-ff').textContent = m(r.ff);

    var g = chart('gauge');
    if (g) {
      var v = ready ? Number((r.npr * 100).toFixed(1)) : 0;
      g.setOption({
        animation: false,
        series: [{ type: 'gauge', startAngle: 90, endAngle: -270, min: 0, max: 40, radius: '98%', center: ['50%', '50%'],
          progress: { show: true, width: 7, roundCap: true, itemStyle: { color: ready && r.npr >= p.target ? '#0071e3' : '#ff9500' } },
          axisLine: { lineStyle: { width: 7, color: [[1, 'rgba(0,0,0,.07)']] } },
          axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false }, pointer: { show: false }, anchor: { show: false },
          title: { show: true, offsetCenter: [0, '2%'], text: '净利率', color: INK3, fontSize: 10, fontFamily: FONT },
          detail: { show: true, offsetCenter: [0, '-14%'], formatter: ready ? '{value}%' : '—', color: INK, fontSize: 17, fontWeight: 500, fontFamily: FONT },
          data: [{ value: v }] }]
      });
    }
    drawBreak(r, ready);
  }

  function drawBreak(r, ready) {
    var p = S.params;
    var seg = ready ? [
      { n: '履约成本', v: r.ff, c: '#c7c7cc' },
      { n: '平台与推广', v: r.fees, c: '#ff9500' },
      { n: '净利', v: Math.max(0, r.net), c: '#0071e3' }
    ] : [];

    var c = chart('pie');
    if (c) {
      c.setOption({
        animation: false,
        title: { text: ready ? '' : '待填售价', left: 'center', top: 'middle', textStyle: { color: INK3, fontSize: 12, fontFamily: FONT, fontWeight: 400 } },
        tooltip: ready ? Object.assign(tipCfg(), { formatter: function (x) { return x.name + '：' + S.cur + ' ' + f2(x.value) + '（' + p1(x.percent) + '%）'; } }) : { show: false },
        series: [{
          type: 'pie', radius: ['62%', '86%'], center: ['50%', '50%'], avoidLabelOverlap: true,
          itemStyle: { borderColor: '#fff', borderWidth: 3, borderRadius: 6 },
          label: { show: false }, labelLine: { show: false }, silent: !ready,
          data: ready ? seg.map(function (s) { return { name: s.n, value: Number(s.v.toFixed(2)), itemStyle: { color: s.c } }; })
                     : [{ name: '待填售价', value: 1, itemStyle: { color: 'rgba(0,0,0,.06)' } }]
        }]
      }, false);
    }
    var box = el('pbreak');
    if (!box) return;
    if (!ready) {
      box.innerHTML = '<div class="pbrk-empty">填入售价与成本后，自动拆解每 1 元售价的流向</div>';
      return;
    }
    var total = seg.reduce(function (a, s) { return a + Math.max(0, s.v); }, 0) || 1;
    box.innerHTML = seg.map(function (s) {
      var pct = Math.max(0, s.v) / total * 100;
      return '<div class="pbrk-row"><i style="background:' + s.c + '"></i><span class="k">' + s.n + '</span>'
        + '<span class="v">' + S.cur + ' ' + f2(s.v) + '</span>'
        + '<span class="p">' + p1(pct) + '%</span>'
        + '<span class="bar"><b style="width:' + pct.toFixed(1) + '%;background:' + s.c + '"></b></span></div>';
    }).join('');
  }

  /* ── 表格：只建一次 DOM，输入时只改数字，不重建 ───────────── */
  var tableAff = null;
  function buildTable() {
    var aff = !!(byId[S.plat] && byId[S.plat].aff);
    if (tableAff === aff && el('pl-table').childNodes.length) { syncInputs(); return; }
    tableAff = aff;
    var h = '';
    ROWS.forEach(function (g) {
      h += '<thead><tr><th colspan="3">' + g[0] + '</th></tr></thead><tbody>';
      g[1].forEach(function (it) {
        var k = it[0], ty = it[3], need = it[4];
        if (need === 'aff' && !aff) return;
        h += '<tr' + (ty === 'fx' ? ' class="fx"' : '') + '>'
          + '<td style="width:30%"><span class="pname">' + it[1] + '</span></td>'
          + '<td style="width:28%"><span class="fld">'
          + '<input class="inp num" data-k="' + k + '" data-ty="' + ty + '" value="0.00"' + (ty === 'fx' ? '' : '') + '>'
          + '<span class="hint unit"></span></span></td>'
          + '<td class="hint" style="line-height:1.5">' + it[2] + '</td></tr>';
      });
      h += '</tbody>';
    });
    el('pl-table').innerHTML = h;
    syncInputs();
  }

  function syncInputs() {
    var tbl = el('pl-table');
    tbl.querySelectorAll('input[data-k]').forEach(function (inp) {
      var k = inp.getAttribute('data-k'), ty = inp.getAttribute('data-ty');
      var v = S.params[k];
      var unit = inp.parentNode.querySelector('.unit');
      if (ty === 'pct') { inp.value = (v * 100).toFixed(1); if (unit) unit.textContent = '%'; }
      else if (ty === 'fx') { inp.value = f2(S.fx); if (unit) unit.textContent = S.plat ? (S.country + ' ' + S.code) : '—'; }
      else if (ty === 'cny') { inp.value = f2(v); if (unit) unit.textContent = 'CNY'; }
      else { inp.value = f2(v); if (unit) unit.textContent = S.cur || '—'; }
    });
    var tinp = tbl.querySelector('input[data-k="tax"]'), ti = taxInfo(S.country);
    if (tinp && ti) {
      var tcell = tinp.closest('tr').lastElementChild;
      if (tcell) tcell.textContent = ti.name + ' · ' + ti.src;
    }
  }

  var pending = 0;
  function schedule() {
    if (pending) return;
    pending = requestAnimationFrame(function () { pending = 0; drawHead(); });
  }

  function onInput(e) {
    var inp = e.target.closest('input[data-k]'); if (!inp) return;
    var k = inp.getAttribute('data-k'), ty = inp.getAttribute('data-ty');
    var raw = parseFloat(inp.value);
    if (isNaN(raw)) raw = 0;
    if (ty === 'pct') S.params[k] = Math.min(1, Math.max(0, raw / 100));
    else if (ty === 'fx') S.fx = Math.max(0, raw);
    else S.params[k] = Math.max(0, raw);
    schedule();                     /* 不重建 DOM、不丢焦点、不闪 */
    var _k = memKey(), _p = Object.assign({}, S.params), _fx = S.fx;
    clearTimeout(window.__pmem);
    window.__pmem = setTimeout(function () { rememberAt(_k, _p, _fx); }, 400);
  }

  /* ── 平台 / 国家 ─────────────────────────────────────────── */
  function fillPlatforms() {
    var sel = el('pf-plat');
    var groups = { '跨境': [], '国内': [] };
    PLAT.forEach(function (p) { groups[p.group].push(p); });
    var h = '<option value="" disabled selected>选择平台</option>';
    Object.keys(groups).forEach(function (g) {
      h += '<optgroup label="' + g + '">';
      groups[g].forEach(function (p) { h += '<option value="' + p.id + '">' + p.n + '</option>'; });
      h += '</optgroup>';
    });
    sel.innerHTML = h;
    sel.value = S.plat || '';
  }

  /* ── 记忆：按「平台|国家」记住用户在页面里填过的参数 ───────── */
  var MEM = 'xy.profit.mem.v1';
  function loadMem() { try { return JSON.parse(localStorage.getItem(MEM) || '{}') || {}; } catch (e) { return {}; } }
  function memKey() { return (S.plat || '-') + '|' + (S.country || '-'); }
  function rememberAt(key, params, fx) {
    if (!key || key.indexOf('|') < 0 || key.slice(-1) === '-') return;
    try {
      var m = loadMem();
      m[key] = { p: Object.assign({}, params), fx: fx };
      localStorage.setItem(MEM, JSON.stringify(m));
    } catch (e) {}
  }
  function remember() { if (S.plat && S.country) rememberAt(memKey(), S.params, S.fx); }
  function recall() {
    var r = loadMem()[memKey()];
    return (r && r.p) ? r : null;
  }

  function fillCountries() {
    var sel = el('pf-country');
    var plat = byId[S.plat];
    if (!plat) {
      sel.innerHTML = '<option value="" selected>选择国家 / 地区</option>';
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    sel.innerHTML = '<option value="" selected>选择国家 / 地区</option>'
      + plat.cs.map(function (c) { return '<option value="' + c.n + '">' + c.n + '（' + c.c + '）</option>'; }).join('');
    if (S.country && plat.cs.some(function (c) { return c.n === S.country; })) sel.value = S.country;
    else S.country = '';
  }

  /* 选平台：币种/汇率/费率全部归零，国家回到"选择国家"，只保留用户自己的成本口径 */
  function setPlatform(id) {
    S.plat = id; S.country = ''; S.cur = ''; S.code = ''; S.fx = 0;
    S.params = Object.assign({}, ZERO);
    S.params.target = .15;
    fillCountries();
    buildTable();
    drawHead();
  }

  /* 选国家：按「平台 × 国家」带出币种、汇率、佣金、支付、提现、税；平台无达人联盟则不填 */
  function applyCountry() {
    var plat = byId[S.plat]; if (!plat) return;
    var c = plat.cs.filter(function (x) { return x.n === S.country; })[0];
    if (!c) { S.cur = ''; S.code = ''; S.fx = 0; return; }
    var k = cc(c.c);
    S.cur = k[0]; S.fx = k[1]; S.code = c.c;
    S.params.com = (c.com != null ? c.com : plat.com) || 0;
    S.params.pay = (c.pay != null ? c.pay : plat.pay) || 0;
    S.params.withdraw = (c.wd != null ? c.wd : plat.wd) || 0;
    S.params.tax = (function () { var ti = taxInfo(c.n); return ti ? ti.v : ((c.tax != null ? c.tax : plat.tax) || 0); })();
    S.params.daren = plat.aff ? .10 : 0;
  }

  function setCountry(n) {
    S.country = n || '';
    if (!S.country) {
      S.cur = ''; S.code = ''; S.fx = 0;
      S.params = Object.assign({}, ZERO); S.params.target = .15;
    } else {
      applyCountry();
      var r = recall();                                  /* 同一平台同一国家：恢复上次填的售价与参数 */
      if (r) { S.params = Object.assign({}, ZERO, r.p); S.fx = (r.fx != null ? r.fx : S.fx); }
      var tfix = taxInfo(S.country); if (tfix) S.params.tax = tfix.v;   /* 税率永远跟数据走，不用记忆里的旧值 */
      remember();
    }
    syncInputs();
    drawHead();
  }

  function fillSample() {
    var plat = byId[S.plat]; if (!plat) return;
    var p = S.params, fx = S.fx || 1;
    p.cost = 12; p.pack = 1; p.first = 3; p.duty = 0; p.cert = 0; p.misc = .5;
    p.wh = 1.5; p.last = Number((6 * fx).toFixed(2)); p.ad = Number((5 * fx).toFixed(2));
    p.target = .15;
    /* 反推一个"净利率≈18%"的售价，示例才有参考意义 */
    var rates = p.com + p.pay + p.withdraw + (plat.aff ? p.daren : 0) + p.tax;
    var freight = (p.cost + p.pack + p.first) * (1 + p.duty) * fx + p.last + p.wh + p.cert + p.misc;
    var k = 1 - rates - .18;
    p.price = Number((k > .05 ? (freight + p.ad) / k : freight * 2.2).toFixed(2));
    syncInputs(); drawHead();
  }

  function clearAll() {
    S.params = Object.assign({}, ZERO);
    if (byId[S.plat]) applyCountry();
    syncInputs(); drawHead();
  }

  /* ── 启动 ────────────────────────────────────────────────── */
  var LAST = 'xy.profit.last.v1';
  function saveLast() {
    try { localStorage.setItem(LAST, JSON.stringify({ plat: S.plat, country: S.country })); } catch (e) {}
  }

  function boot() {
    var last = null;
    try { last = JSON.parse(localStorage.getItem(LAST) || 'null'); } catch (e) {}
    if (last && last.plat && byId[last.plat]) {
      S.plat = last.plat;
      S.country = (last.country && byId[last.plat].cs.some(function (c) { return c.n === last.country; })) ? last.country : '';
    }
    /* 第一次打开（或换了浏览器档案）没有任何记忆：默认落到第一个跨境平台 + 它第一个国家。
       以前这里留着空平台，扣项、汇率全是 0，点「填充示例」也直接 return，
       新装的人会以为这页坏了。 */
    if (!S.plat || !byId[S.plat]) {
      var first = PLAT.filter(function (p) { return p.group === '跨境'; })[0] || PLAT[0];
      S.plat = first ? first.id : '';
    }
    if (!S.country && byId[S.plat] && byId[S.plat].cs && byId[S.plat].cs.length) {
      S.country = byId[S.plat].cs[0].n;
    }
    fillPlatforms();
    fillCountries();
    if (S.country) {
      applyCountry();
      var r0 = recall();
      if (r0) { S.params = Object.assign({}, ZERO, r0.p); S.fx = (r0.fx != null ? r0.fx : S.fx); }
      var tfix0 = taxInfo(S.country); if (tfix0) S.params.tax = tfix0.v;
    }
    buildTable();
    drawHead();

    el('pf-plat').addEventListener('change', function () { setPlatform(this.value); remember(); saveLast(); });
    el('pf-country').addEventListener('change', function () { setCountry(this.value); saveLast(); });
    el('pf-reset').addEventListener('click', function () { fillSample(); remember(); });
    el('pf-clear').addEventListener('click', function () { clearAll(); remember(); });
    el('pl-table').addEventListener('input', onInput, { passive: true });

    /* 税率：启动拉一次（有云源优先联网），拉到就覆盖当前国家的税率并刷新表格 */
    function applyTax() {
      if (!S.country) return;
      var ti = taxInfo(S.country);
      if (!ti) return;
      S.params.tax = ti.v;
      syncInputs();
      drawHead();
    }
    loadTax(applyTax);
    /* 开着软件也会每 6 小时自动同步一次，长时间不关也能拿到最新税率 */
    setInterval(function () { if (!document.hidden && taxSrc()) loadTax(applyTax); }, 6 * 3600 * 1000);
    var sbtn = el('pf-taxsrc');
    if (sbtn) sbtn.addEventListener('click', openTaxSrc);

    window.addEventListener('resize', function () {
      clearTimeout(window.__pz);
      window.__pz = setTimeout(function () { Object.keys(CHARTS).forEach(function (k) { CHARTS[k].resize(); }); }, 120);
    });
    setTimeout(function () { Object.keys(CHARTS).forEach(function (k) { CHARTS[k].resize(); }); }, 60);
    /* echarts 懒加载就绪后补画一次图表；未就绪期间文字数字已正常显示 */
    ensureEcharts().then(function () { drawHead(); });
  }

  /* 与宿主共用：切页、toast、心跳 */
  var NAV_KEY = { home: 'home', pick: 'selection', lib: 'products', profit: 'profit' };
  window.__profitSetPage = function (k) {
    document.querySelectorAll('.page').forEach(function (p) { p.classList.toggle('on', p.id === 'p-' + k); });
    document.querySelectorAll('#nav button').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-pg') === k); });
    /* resize 走 rAF 合并；隐藏页容器宽高为 0，跳过不做无用测量与重绘 */
    if (window.__pfRaf) cancelAnimationFrame(window.__pfRaf);
    window.__pfRaf = requestAnimationFrame(function () {
      Object.keys(CHARTS).forEach(function (x) {
        var c = CHARTS[x];
        var el = c && c.getDom ? c.getDom() : null;
        if (el && el.offsetWidth > 0 && el.offsetHeight > 0) c.resize();
      });
    });
  };
  window.__xyToast = function (msg, kind) {
    kind = kind || 'info';
    var wrap = document.getElementById('xy-toast-wrap');
    if (!wrap) { wrap = document.createElement('div'); wrap.id = 'xy-toast-wrap'; document.body.appendChild(wrap); }
    var t = document.createElement('div'); t.className = 'xy-toast ' + kind;
    var bar = document.createElement('span'); bar.className = 'bar';
    var tx = document.createElement('span'); tx.textContent = String(msg == null ? '' : msg);
    t.appendChild(bar); t.appendChild(tx); wrap.appendChild(t);
    setTimeout(function () { t.style.transition = 'opacity .25s'; t.style.opacity = '0'; setTimeout(function () { t.remove(); }, 260); }, 3600);
  };

  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-act]'); if (!b) return;
    if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage('act:' + b.getAttribute('data-act'));
  });
  document.getElementById('nav').addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b) return;
    var pg = b.getAttribute('data-pg');
    if (NAV_KEY[pg] && window.chrome && window.chrome.webview) window.chrome.webview.postMessage('page:' + NAV_KEY[pg]);
  });
  (function () {
    function hb() { try { if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage('hb'); } catch (e) {} }
    hb();
    /* 探活阈值 20s，3s 间隔仍有 6 次以上余量；隐藏期跳过，回前台立即补发重置计时 */
    setInterval(function () { if (!document.hidden) hb(); }, 3000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) hb(); });
  })();

  var stage = document.getElementById('stage');
  function fit() { stage.style.zoom = Math.min(window.innerWidth / 1920, window.innerHeight / 1080); }
  window.addEventListener('resize', fit);
  fit();
  window.__profitSetPage('profit');
  boot();
})();