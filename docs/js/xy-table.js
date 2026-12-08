/* ============================================================================
   小莹 · 网页版虚拟表格
   为什么要有它：选品结果表和商品库之前是把全部行一次性拼成 HTML 塞进 innerHTML，
   行数一多（几百上千行 × 十来列 × 行内还有主图），一次渲染就是几百毫秒，
   滚动时整张表都在图层里重绘，掉帧就是这么来的。
   这里只把"看得见的那一段"放进 DOM，上下用两条占位行撑起滚动高度，
   行高一致（行高由样式决定），所以滚动条位置和真实内容始终对得上。
   用法：var t = xyTable('host-id', ['列1','列2'], build, count, {emptyText, overscan});
        build(i) 返回第 i 行每个单元格的 HTML 字符串数组；t.setLoading(true) 出骨架屏。
   行数变了重新调一次 xyTable 即可（会尽量保留原来的滚动位置）。
   ========================================================================== */
(function(){
  'use strict';

  function _loadWidths(key){
    try{ if(!key) return {}; var s = localStorage.getItem('xy.colw.' + key); return s ? JSON.parse(s) : {}; }
    catch(e){ return {}; }
  }
  function _saveWidths(key, w){
    try{ if(!key) return; localStorage.setItem('xy.colw.' + key, JSON.stringify(w)); }catch(e){}
  }

  function XYTable(host, head, build, count, opts){
    opts = opts || {};
    this.host = (typeof host === 'string') ? document.getElementById(host) : host;
    this.head = head || [];
    this.build = build;
    this.count = Math.max(0, count | 0);
    this.ov = opts.overscan == null ? 8 : opts.overscan;
    this.emptyHTML = opts.emptyHTML || '';
    this.emptyText = opts.emptyText || '暂无数据';
    this.emptyHint = opts.emptyHint || '';
    this.rowH = opts.rowH || 0;
    this.loading = !!opts.loading;
    this.colKey = opts.colKey || '';
    this.freezeCols = opts.freezeCols == null ? 1 : opts.freezeCols;
    this.widths = _loadWidths(this.colKey);
    this.start = -1; this.end = -1; this.raf = 0;
    this.table = null; this.tbody = null; this.headH = 38;
    this._onScroll = null; this._onResize = null;
    this.mount();
  }

  XYTable.prototype.headHTML = function(from, extra){
    var self = this;
    var html = this.head.map(function(h, c){
      var right = typeof h === "string" && h.charAt(0) === "#";
      var name = right ? h.slice(1) : h;
      var cls = right ? 'r' : '';
      if(c < self.freezeCols){ cls = cls ? cls + ' xy-frz' : 'xy-frz'; }
      return '<th' + (cls ? ' class="' + cls + '"' : '') + '>' + name + '</th>';
    }).join('');
    return '<thead><tr>' + html + (extra || '') + '</tr></thead>';
  };

  XYTable.prototype.emptyState = function(){
    if(this.emptyHTML) return this.emptyHTML;
    return '<div class="xy-empty-box">'
      + '<div class="lib-empty-t">' + this.emptyText + '</div>'
      + (this.emptyHint ? '<div class="lib-empty-s">' + this.emptyHint + '</div>' : '')
      + '</div>';
  };

  XYTable.prototype.skeleton = function(n){
    n = n || 6;
    var cols = this.head.length || 1;
    var out = [];
    for(var i = 0; i < n; i++){
      var cells = [];
      for(var c = 0; c < cols; c++){
        var w = c === 0 ? '76%' : (30 + ((c * 17) % 40)) + '%';
        cells.push('<td><span class="sk" style="display:block;height:11px;width:' + w + '"></span></td>');
      }
      out.push('<tr class="xy-row">' + cells.join('') + '</tr>');
    }
    return out.join('');
  };

  XYTable.prototype.mount = function(){
    var h = this.host;
    if(!h) return;
    var st = h.scrollTop || 0;
    h.innerHTML = '';
    var t = document.createElement('table');
    t.className = 'xy-t';
    t.innerHTML = this.headHTML() + '<tbody></tbody>';
    h.appendChild(t);
    this.table = t;
    this.tbody = t.tBodies[0];
    this._buildColgroup();
    this._bindResize();
    this.headH = t.tHead.offsetHeight || 38;
    if(!this.count && !this.loading){
      this.tbody.innerHTML = '<tr><td class="xy-empty" colspan="' + (this.head.length || 1) + '">'
        + this.emptyState() + '</td></tr>';
      return;
    }
    this.render(true);
    this._applyFrzLefts();
    h.scrollTop = st;
    var self = this;
    if(!this._wired){
      this._wired = true;
      this._onScroll = function(){ self.schedule(); };
      this._onResize = function(){
        self.headH = self.table ? self.table.tHead.offsetHeight || 38 : 38;
        self.schedule();
      };
      h.addEventListener('scroll', this._onScroll, { passive: true });
      window.addEventListener('resize', this._onResize);
    }
  };

  /* 重建 / 卸载时解绑 host 滚动与窗口尺寸监听，避免闭包持有旧实例累积。 */
  XYTable.prototype.destroy = function(){
    if(this.host && this._onScroll) this.host.removeEventListener('scroll', this._onScroll);
    if(this._onResize) window.removeEventListener('resize', this._onResize);
    this._onScroll = null;
    this._onResize = null;
    this.table = null;
    this.tbody = null;
  };

  /* 列宽：colgroup 承载各列宽度，宽表按固定布局严格对齐。
     没拖过、也没有本地宽度偏好时，取该列表头自己的 CSS 宽度——
     以前这里对第 1 列硬写 220px，商品库第 1 列是复选框（CSS 38px），
     被撑成 220 再被拉伸到 274，主图前面就空出一大块白。 */
  XYTable.prototype._buildColgroup = function(){
    if(!this.table) return;
    var old = this.table.querySelector('colgroup');
    if(old) old.remove();
    var colg = document.createElement('colgroup');
    var ths = this.table.tHead ? this.table.tHead.querySelectorAll('th') : [];
    for(var c = 0; c < this.head.length; c++){
      var col = document.createElement('col');
      var w = this.widths[c];
      if(w){
        col.style.width = w + 'px';
      } else if(ths[c]){
        var cw = 0;
        try{ cw = parseFloat(window.getComputedStyle(ths[c]).width) || 0; }catch(e){ cw = 0; }
        if(cw > 0) col.style.width = cw + 'px';
      }
      colg.appendChild(col);
    }
    this.table.insertBefore(colg, this.table.tHead);
  };

  /* 表头右缘拖拽调宽，宽偏好按 colKey 落本地；冻结列不参与拖拽 */
  XYTable.prototype._bindResize = function(){
    if(!this.table || !this.table.tHead) return;
    var self = this;
    var ths = this.table.tHead.querySelectorAll('th');
    ths.forEach(function(th, ci){
      if(ci < self.freezeCols) return;
      if(th.querySelector('.xy-col-resize')) return;
      var handle = document.createElement('span');
      handle.className = 'xy-col-resize';
      th.appendChild(handle);
      handle.addEventListener('mousedown', function(ev){
        ev.preventDefault(); ev.stopPropagation();
        var startX = ev.clientX, startW = th.offsetWidth;
        var col = self.table.querySelector('colgroup').children[ci];
        function onMove(m){
          var w = Math.max(48, startW + m.clientX - startX);
          th.style.width = w + 'px';
          if(col) col.style.width = w + 'px';
          self.widths[ci] = w;
        }
        function onUp(){
          document.removeEventListener('mousemove', onMove);
          document.removeEventListener('mouseup', onUp);
          _saveWidths(self.colKey, self.widths);
        }
        document.addEventListener('mousemove', onMove);
        document.addEventListener('mouseup', onUp);
      });
    });
  };

  /* 行高按实测：密度切换 / 字号变化后自动跟上 */
  XYTable.prototype.measure = function(){
    var r = this.tbody && this.tbody.querySelector('tr.xy-row');
    if(!r) return;
    var h = r.getBoundingClientRect().height;
    if(h > 20) this.rowH = Math.round(h);
  };

  XYTable.prototype.schedule = function(){
    if(this.raf) return;
    var self = this;
    this.raf = requestAnimationFrame(function(){ self.raf = 0; self.render(false); });
  };

  /* 多列冻结：第 0 列 left:0，其后每列的 left 按前序冻结列实测宽度累加。
     单列冻结时首列 left 由 CSS 兜 0，这里不回填。 */
  XYTable.prototype._applyFrzLefts = function(){
    if(!this.table || this.freezeCols <= 1) return;
    var ths = this.table.tHead ? this.table.tHead.querySelectorAll('th') : [];
    var acc = 0;
    for(var c = 0; c < this.freezeCols; c++){
      var th = ths[c]; if(!th) continue;
      th.style.left = acc + 'px';
      acc += th.offsetWidth || 0;
    }
    var rows = this.tbody ? this.tbody.querySelectorAll('tr.xy-row') : [];
    for(var r = 0; r < rows.length; r++){
      var tds = rows[r].querySelectorAll('td');
      var acc2 = 0;
      for(var k = 0; k < this.freezeCols; k++){
        var td = tds[k]; if(!td) continue;
        td.style.left = acc2 + 'px';
        acc2 += td.offsetWidth || 0;
      }
    }
  };

  XYTable.prototype.render = function(force){
    if(!this.tbody) return;
    var self = this;
    var host = this.host;
    if(this.loading){
      this.tbody.innerHTML = this.skeleton(6);
      this.start = -1; this.end = -1;
      return;
    }
    if(!this.count){
      this.tbody.innerHTML = '<tr><td class="xy-empty" colspan="' + (this.head.length || 1) + '">'
        + this.emptyState() + '</td></tr>';
      return;
    }
    if(!this.rowH) this.measure();
    var rowH = this.rowH || 52;
    var top = host.scrollTop || 0;
    var ch = host.clientHeight || 0;
    var start = Math.max(0, Math.floor(top / rowH) - this.ov);
    var vis = Math.ceil(Math.max(0, ch - this.headH) / rowH) + 1;
    var end = Math.min(this.count, start + vis + this.ov);
    if(!force && start === this.start && end === this.end) return;
    this.start = start; this.end = end;

    var rest = 0, out = [], i;
    if(start > 0) out.push('<tr class="xy-sp"><td colspan="' + this.head.length + '" style="height:' + (start * rowH) + 'px"></td></tr>');
    for(i = start; i < end; i++){
      out.push('<tr class="xy-row">' + this.build(i).map(function(c, ci){
        var frz = ci < self.freezeCols ? ' class="xy-frz"' : '';
        return '<td' + frz + '>' + c + '</td>';
      }).join('') + '</tr>');
    }
    rest = this.count - end;
    if(rest > 0) out.push('<tr class="xy-sp"><td colspan="' + this.head.length + '" style="height:' + (rest * rowH) + 'px"></td></tr>');
    this.tbody.innerHTML = out.join('');
    if(!this.rowH) this.measure();
    this._applyFrzLefts();
  };

  /* 行数变了但结构没变：直接刷新窗口，不重挂 DOM，滚动位置也不动 */
  XYTable.prototype.refresh = function(count, build){
    count = Math.max(0, count | 0);
    if(build) this.build = build;
    this.count = count;
    if(!this.tbody || (!count && !this.loading)){ this.mount(); return; }
    this.start = -1; this.end = -1;
    this.render(true);
  };

  /* 骨架屏开关：开跑瞬间给个"正在来数据"的形，不要空白 */
  XYTable.prototype.setLoading = function(on){
    on = !!on;
    if(this.loading === on) return;
    this.loading = on;
    if(on){ this.mount(); return; }
    this.start = -1; this.end = -1;
    this.render(true);
  };

  /* 排序指示：表头点某一列时给个小箭头 */
  XYTable.prototype.markSort = function(col, dir){
    if(!this.table || !this.table.tHead) return;
    var ths = this.table.tHead.querySelectorAll('th');
    for(var i = 0; i < ths.length; i++) ths[i].classList.remove('asc', 'desc');
    if(col >= 0 && ths[col]) ths[col].classList.add(dir === 'desc' ? 'desc' : 'asc');
  };

  window.xyTable = function(host, head, build, count, opts){
    return new XYTable(host, head, build, count, opts);
  };
  window.XYTable = XYTable;
})();