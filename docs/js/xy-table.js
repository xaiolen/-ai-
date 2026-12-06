/* ============================================================================
   小莹 · 网页版虚拟表格
   为什么要有它：选品结果表和商品库之前是把全部行一次性拼成 HTML 塞进 innerHTML，
   行数一多（几百上千行 × 十来列 × 行内还有主图），一次渲染就是几百毫秒，
   滚动时整张表都在图层里重绘，掉帧就是这么来的。
   这里只把"看得见的那一段"放进 DOM，上下用两条占位行撑起滚动高度，
   行高一致（行高由样式决定），所以滚动条位置和真实内容始终对得上。
   用法：var t = xyTable('host-id', ['列1','列2'], build, count, {emptyHTML, overscan});
        build(i) 返回第 i 行每个单元格的 HTML 字符串数组。
   行数变了重新调一次 xyTable 即可（会尽量保留原来的滚动位置）。
   ========================================================================== */
(function(){
  'use strict';

  function XYTable(host, head, build, count, opts){
    opts = opts || {};
    this.host = (typeof host === 'string') ? document.getElementById(host) : host;
    this.head = head || [];
    this.build = build;
    this.count = Math.max(0, count | 0);
    this.ov = opts.overscan == null ? 8 : opts.overscan;
    this.emptyHTML = opts.emptyHTML || '';
    this.emptyText = opts.emptyText || '暂无数据';
    this.rowH = opts.rowH || 0;
    this.start = -1; this.end = -1; this.raf = 0;
    this.table = null; this.tbody = null; this.headH = 36;
    this.mount();
  }

  XYTable.prototype.headHTML = function(){
    return '<thead><tr>' + this.head.map(function(h){ return '<th>' + h + '</th>'; }).join('') + '</tr></thead>';
  };

  XYTable.prototype.mount = function(){
    var h = this.host;
    if(!h) return;
    var st = h.scrollTop || 0;
    h.innerHTML = '';
    if(!this.count){
      h.innerHTML = '<table class="xy-t">' + this.headHTML() + '<tbody><tr><td class="xy-empty" colspan="'
        + this.head.length + '">' + (this.emptyHTML || this.emptyText) + '</td></tr></tbody></table>';
      return;
    }
    var t = document.createElement('table');
    t.className = 'xy-t';
    t.innerHTML = this.headHTML() + '<tbody></tbody>';
    h.appendChild(t);
    this.table = t;
    this.tbody = t.tBodies[0];
    this.headH = t.tHead.offsetHeight || 36;
    this.render(true);
    h.scrollTop = st;
    var self = this;
    if(!this._wired){
      this._wired = true;
      h.addEventListener('scroll', function(){ self.schedule(); }, { passive: true });
      window.addEventListener('resize', function(){ self.headH = self.table ? self.table.tHead.offsetHeight || 36 : 36; self.render(true); });
    }
  };

  /* 行高按实测：站台整体用 zoom 缩放，这里先量出缩放比再换算回布局像素 */
  XYTable.prototype.measure = function(){
    var r = this.tbody && this.tbody.querySelector('tr.xy-row');
    if(!r) return;
    var scale = 1;
    var box = this.host.getBoundingClientRect().height;
    var ch = this.host.clientHeight;
    if(ch > 0 && box > 0) scale = box / ch;
    var h = r.getBoundingClientRect().height / (scale || 1);
    if(h > 20) this.rowH = Math.round(h);
  };

  XYTable.prototype.schedule = function(){
    if(this.raf) return;
    var self = this;
    this.raf = requestAnimationFrame(function(){ self.raf = 0; self.render(false); });
  };

  XYTable.prototype.render = function(force){
    if(!this.tbody) return;
    var host = this.host;
    if(!this.rowH) this.measure();
    var rowH = this.rowH || 62;
    var top = host.scrollTop || 0;
    var ch = host.clientHeight || 0;
    var start = Math.max(0, Math.floor(top / rowH) - this.ov);
    var vis = Math.ceil(Math.max(0, ch - this.headH) / rowH) + 1;
    var end = Math.min(this.count, start + vis + this.ov);
    if(!force && start === this.start && end === this.end) return;
    this.start = start; this.end = end;

    var li = 0, rest = 0, out = [], i;
    if(start > 0) out.push('<tr class="xy-sp"><td colspan="' + this.head.length + '" style="height:' + (start * rowH) + 'px"></td></tr>');
    for(i = start; i < end; i++){
      out.push('<tr class="xy-row">' + this.build(i).map(function(c){ return '<td>' + c + '</td>'; }).join('') + '</tr>');
    }
    rest = this.count - end;
    if(rest > 0) out.push('<tr class="xy-sp"><td colspan="' + this.head.length + '" style="height:' + (rest * rowH) + 'px"></td></tr>');
    this.tbody.innerHTML = out.join('');
    if(!this.rowH) this.measure();
  };

  /* 行数变了但结构没变：直接刷新窗口，不重挂 DOM，滚动位置也不动 */
  XYTable.prototype.refresh = function(count, build){
    count = Math.max(0, count | 0);
    if(!this.tbody || !count){ this.count = count; this.mount(); return; }
    this.count = count;
    if(build) this.build = build;
    this.start = -1; this.end = -1;
    this.render(true);
  };

  window.xyTable = function(host, head, build, count, opts){
    return new XYTable(host, head, build, count, opts);
  };
  window.XYTable = XYTable;
})();