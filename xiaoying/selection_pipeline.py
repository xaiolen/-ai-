# -*- coding: utf-8 -*-
"""小莹半自动选品：严格顺序的榜单流水线。

设计原则：
1. 一次只跑一条：第 1 名→详情→回榜→第 2 名……绝不并发、绝不跳过；
2. FastMoss 优先用官方 API（额度模式），额度不可用时自动回落网页模式；
3. 郑和只维护自己的一套国家与一级类目，不跟 FastMoss 混用；
4. 详情打不开时保留榜单行数据，并在风险提示里写明“详情未取到”。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from . import fastmoss_api, selection_store
from . import imagefetch
from . import page_eye
from . import self_heal
from . import swallow
from . import zh_dom
from .browser import browser
from .config import ROOT
from .logsetup import get_logger
from .retry import backoff_delay
from .selection_adaptive import get_rules
from .selection_brain import SelectionBrain
from .selection_data import (
    PLATFORMS, FEIGUA_SUB_RANK_PATHS,
    ai_judge, estimate_profit, image_path,
    list_row, normalize_profit_cfg, normalize_row, num, parse_ad_text,
    parse_detail_text, pct, validate_row,
)

# 流水线日志同时进文件：界面级别 → logging 级别
_LOG_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "ok": logging.INFO,
               "warn": logging.WARNING, "error": logging.ERROR}


def _logger() -> logging.Logger:
    return get_logger("selection")

FASTMOSS_BASE = "https://www.fastmoss.com"
ZHENGHE_BASE = "https://zhenghedata.com"
FEIGUA_BASE = "https://dy.feigua.cn"

# 开跑前巡检 / 榜单校验：各平台预期表头。must 缺失提示改版或未登录；
# numeric 列用于判断单元格是不是数字形态，串成文字/乱码时标可疑。
_REQUIRED_HEADS = {
    "fastmoss": {
        "must": ["商品", "所属店铺"],
        "numeric": ["销量", "销售额", "总销量", "总销售额", "佣金比例"],
    },
    "zhenghe": {
        "must": ["商品信息", "店铺信息"],
        "numeric": ["销量", "销售额", "总销量"],
    },
    "feigua": {
        "must": ["商品"],
        "numeric": ["销量", "销售额", "佣金"],
    },
}

# 视觉兜底：截图 OCR / VL 复核时用来判断页面到底是什么状态。
_LIST_HINTS = ["商品", "店铺", "销量", "销售额", "售价", "价格", "佣金",
               "排行", "排名", "gmv", "销量榜", "新品榜"]
_BLOCK_HINTS = [
    ("登录", "平台要求登录或登录状态失效；请在内置浏览器登录后重跑。"),
    ("注册", "平台要求登录或登录状态失效；请在内置浏览器登录后重跑。"),
    ("验证", "页面弹出人机验证；请手动完成验证后重跑。"),
    ("滑块", "页面弹出人机验证；请手动完成验证后重跑。"),
    ("暂无数据", "当前榜单为空（暂无数据）；请换国家/类目或稍后再试。"),
    ("没有找到", "当前榜单为空；请换国家/类目或稍后再试。"),
    ("开通会员", "该内容需要开通会员或更高权限解锁；当前账号看不到榜单。"),
    ("权限", "该内容需要更高权限解锁；当前账号看不到榜单。"),
]

# 自愈归类状态 → 主链路阻断话术（补充 _BLOCK_HINTS 没覆盖的限流/额度/权限/新空态词）
_STATE_BLOCK_MSG: Dict[str, str] = {
    "captcha": "页面弹出人机验证；请手动完成验证后重跑。",
    "blocked": "被平台限流或风控提示，先等一会儿再跑；持续出现请稍后重试。",
    "login_required": "平台要求登录或登录状态失效；请在内置浏览器登录后重跑。",
    "quota": "额度/套餐/次数不足；请人工确认后再继续。",
    "forbidden": "当前账号没有查看该内容的权限，跳过并记录。",
    "empty": "当前榜单为空（暂无数据）；请换国家/类目或稍后再试。",
}
def _block_message(text: str) -> str:
    """页面文本是否命中阻断状态，返回人话话术；未命中返回空串。

    先走既有 _BLOCK_HINTS，再用自愈归类补充限流/额度/权限/新空态词；加载中不阻断。
    纯函数，便于脱离浏览器单测。
    """
    low = str(text or "").lower()
    for kw, msg in _BLOCK_HINTS:
        if kw in low:
            return msg
    state = self_heal.classify_body(text).get("state") or ""
    return _STATE_BLOCK_MSG.get(state, "")


IMAGE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_JS_FILTER = r"""
(() => {
 const title=__TITLE__, value=__VALUE__;
 const norm=s=>String(s||'').replace(/[\s\u00a0]+/g,'').replace(/[：:]/g,'');
 const vis=e=>{const r=e.getBoundingClientRect(); return r.width>0 && r.height>0;};
 let cands=[...document.querySelectorAll('label,td,div,span')].filter(e=>{
   return vis(e) && e.children.length<=2 && norm(e.innerText)===norm(title);
 });
 const t=cands[0];
 if(!t) return {ok:false, err:'no-title'};
 let row=t.closest('.ant-row,tr');
 if(!row){
   let p=t.parentElement;
   for(let i=0;i<6&&p;i++){
     if(p.querySelectorAll('label,div.pointer.item').length>3){row=p;break;}
     p=p.parentElement;
   }
 }
 if(!row) return {ok:false, err:'no-row'};
 const vals=[...row.querySelectorAll('label,div.pointer.item,button,span')].filter(e=>{
   return vis(e) && norm(e.innerText)===norm(value);
 });
 if(!vals.length) return {ok:false, err:'no-value', row:(row.innerText||'').slice(0,300)};
 const e=vals[0];
 const target=e.querySelector('span')||e.querySelector('input')||e;
 const r=target.getBoundingClientRect();
 const opts={bubbles:true,cancelable:true,view:window,clientX:r.x+2,clientY:r.y+2,button:0};
 for(const t of ['pointerdown','mousedown','pointerup','mouseup','click']){
   target.dispatchEvent(new MouseEvent(t,opts));
 }
 try{(e.closest('label')||e).click();}catch(_){}
 const checked=[...row.querySelectorAll(
   '.ant-radio-button-wrapper-checked,.ant-segmented-item-selected,.activte,.active,'+
   '.ant-select-selection-item,[aria-checked="true"],[aria-selected="true"],input:checked'
 )].map(x=>norm(x.innerText||x.value||x.getAttribute('aria-label')||'')).filter(Boolean);
 return {ok:true, clicked:norm(e.innerText), checked:checked};
})()
"""

_JS_SELECTED = r"""
(() => {
 const title=__TITLE__;
 const norm=s=>String(s||'').replace(/[\s\u00a0]+/g,'').replace(/[：:]/g,'');
 const t=[...document.querySelectorAll('label,td,div,span')].find(e=>{
   const r=e.getBoundingClientRect();
   return r.width>0 && r.height>0 && e.children.length<=2 && norm(e.innerText)===norm(title);
 });
 if(!t) return '';
 let row=t.closest('.ant-row,tr');
 if(!row){let p=t.parentElement;for(let i=0;i<6&&p;i++){if(p.querySelectorAll('label,div.pointer.item').length>3){row=p;break;}p=p.parentElement;}}
 if(!row) return '';
 const checked=[...row.querySelectorAll(
   '.ant-radio-button-wrapper-checked,.ant-segmented-item-selected,.activte,.active,'+
   '.ant-select-selection-item,[aria-checked="true"],[aria-selected="true"],input:checked'
 )].filter(e=>{
   const r=e.getBoundingClientRect();
   return r.width>0 || e.tagName==='INPUT';
 }).map(e=>norm(e.innerText||e.value||e.getAttribute('aria-label')||'')).filter(Boolean);
 return checked.join('|');
})()
"""

# FastMoss 新版侧栏：筛选项是“折叠按钮(标题+当前值)”，点击后弹出 fixed 浮层 button 列表。
_SIDE_ALIASES = {
    "国家/地区": ["国家", "地区"],
    "商品分类": ["商品类目", "类目"],
    "商品类目": ["商品分类", "类目"],
    "店铺类型": ["卖家类型", "店铺类型"],
}

# 榜单表格“国家/地区”列可能的写法：中文名 / 两位码 / 英文名。
# 榜单地址带 region=XX 时，用它核对页面确实按该国家过滤（避免把错国家数据静默写进结果）。
_FASTMOSS_COUNTRY_ALIASES = {
    "MY": ("马来西亚", "malaysia", "my"),
    "US": ("美国", "united states", "usa", "us"),
    "GB": ("英国", "united kingdom", "uk", "gb"),
    "ID": ("印度尼西亚", "印尼", "indonesia", "id"),
    "VN": ("越南", "vietnam", "vn"),
    "TH": ("泰国", "thailand", "th"),
    "PH": ("菲律宾", "philippines", "ph"),
    "SG": ("新加坡", "singapore", "sg"),
    "MX": ("墨西哥", "mexico", "mx"),
    "BR": ("巴西", "brazil", "br"),
    "JP": ("日本", "japan", "jp"),
    "ES": ("西班牙", "spain", "es"),
    "DE": ("德国", "germany", "de"),
    "FR": ("法国", "france", "fr"),
    "IT": ("意大利", "italy", "it"),
}

_JS_SIDE_OPEN = r"""
(() => {
 const title=__TITLE__, value=__VALUE__, aliases=__ALIASES__;
 const norm=s=>String(s||'').replace(/[\s\u00a0:：]+/g,'');
 const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};
 const aside=document.querySelector('aside[data-filter-sidebar]')||document.querySelector('aside');
 const scope=aside||document;
 const titles=[title,...(aliases||[])];
 const btn=[...scope.querySelectorAll('button')].find(e=>{
   if(!vis(e)) return false;
   const spans=[...e.querySelectorAll('span')].map(s=>norm(s.innerText));
   return spans.some(t=>titles.includes(t));
 });
 if(!btn) return {ok:false, err:'no-title'};
 const spans=[...btn.querySelectorAll('span')].map(s=>norm(s.innerText)).filter(Boolean);
 const cur=spans.filter(t=>!titles.includes(t)).join('')||spans[spans.length-1]||'';
 if(cur && norm(value) && norm(cur).includes(norm(value))) return {ok:true, already:true, current:cur};
 btn.click();
 return {ok:true, opened:true, current:cur};
})()
"""

_JS_SIDE_PICK = r"""
(() => {
 const value=__VALUE__;
 const norm=s=>String(s||'').replace(/[\s\u00a0:：]+/g,'');
 const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};
 const pops=[...document.querySelectorAll('div.fixed,[class*="fixed"]')].filter(p=>{
   const r=p.getBoundingClientRect(); return r.width>60&&r.height>40&&vis(p);
 });
 let target=null;
 for(const p of pops){
   const btns=[...p.querySelectorAll('button,li,[role="option"]')].filter(e=>vis(e));
   const hit=btns.find(e=>norm(e.innerText)===norm(value));
   if(hit){target=hit;break;}
 }
 if(!target){
   const all=[...document.querySelectorAll('button,li,[role="option"]')].filter(e=>vis(e)&&norm(e.innerText)===norm(value));
   target=all[0];
 }
 if(!target) return {ok:false, err:'no-value'};
 const t=target.querySelector('span')||target;
 const r=t.getBoundingClientRect();
 const opts={bubbles:true,cancelable:true,view:window,clientX:r.x+2,clientY:r.y+2,button:0};
 for(const ev of ['pointerdown','mousedown','pointerup','mouseup','click']){t.dispatchEvent(new MouseEvent(ev,opts));}
 try{target.click();}catch(_){}
 return {ok:true, clicked:norm(target.innerText)};
})()
"""

_JS_SIDE_CURRENT = r"""
(() => {
 const title=__TITLE__, aliases=__ALIASES__;
 const norm=s=>String(s||'').replace(/[\s\u00a0:：]+/g,'');
 const aside=document.querySelector('aside[data-filter-sidebar]')||document.querySelector('aside');
 const scope=aside||document;
 const titles=[title,...(aliases||[])];
 const btn=[...scope.querySelectorAll('button')].find(e=>{
   const spans=[...e.querySelectorAll('span')].map(s=>norm(s.innerText));
   return spans.some(t=>titles.includes(t));
 });
 if(!btn) return '';
 const spans=[...btn.querySelectorAll('span')].map(s=>norm(s.innerText)).filter(Boolean);
 return spans.filter(t=>!titles.includes(t)).join('')||spans[spans.length-1]||'';
})()
"""

# 通用自适应：不依赖 aside / ant-row / fixed 等结构类，只按“可见可点元素 + 文本语义”枚举。
# 前端换皮、换布局、行内改浮层，只要文案语义还在就能匹配到；旧结构选择器仅作兜底。
_JS_ENUM_ITEMS = r"""
(() => {
 const norm=s=>String(s||'').replace(/[\s\u00a0:：]+/g,'');
 const vis=e=>{const r=e.getBoundingClientRect();return r.width>2&&r.height>2;};
 const sel='button,a,li,label,option,[role="button"],[role="option"],[role="menuitem"],div.pointer.item,div[class*="pointer"],span[class*="pointer"]';
 const items=[]; const seen=new Set();
 for(const e of [...document.querySelectorAll(sel)]){
   if(!vis(e)) continue;
   const txt=(e.innerText||e.getAttribute('aria-label')||'').trim();
   if(!txt) continue;
   const r=e.getBoundingClientRect();
   if(r.width>380||r.height>140) continue;
   const role=(e.tagName||'').toLowerCase()||e.getAttribute('role')||'';
   const key=role+'|'+norm(txt)+'|'+Math.round(r.x)+','+Math.round(r.y);
   if(seen.has(key)) continue;
   seen.add(key);
   items.push({tag:role, text:txt.slice(0,60), norm:norm(txt),
     x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
     w:Math.round(r.width), h:Math.round(r.height)});
 }
 return {ok:true, items};
})()
"""

_JS_CLICK_TEXT = r"""
(() => {
 const want=__WANT__, mode=__MODE__;
 const norm=s=>String(s||'').replace(/[\s\u00a0:：]+/g,'');
 const vis=e=>{const r=e.getBoundingClientRect();return r.width>2&&r.height>2;};
 const sel='button,a,li,label,option,[role="button"],[role="option"],[role="menuitem"],div.pointer.item,span.pointer';
 const scope=document.querySelector('aside[data-filter-sidebar]')||document.querySelector('aside')||document.querySelector('[class*="sidebar"],[class*="filter"]')||document;
 const pops=[...document.querySelectorAll('div.fixed,[class*="fixed"],[role="listbox"],[role="menu"]')]
   .filter(p=>!String(p.className||'').includes('agent'));
 const w=norm(want);
 function match(list){
   let pool=list.filter(e=>norm(e.innerText||e.getAttribute('aria-label')||'')===w);
   if(mode!=='exact'&&!pool.length){
     pool=list.filter(e=>{const t=norm(e.innerText||'');return t&&t.includes(w)&&t.length<=w.length+14;});
   }
   return pool;
 }
 // 分层候选：侧栏 → 弹出浮层 → 全页；顶部导航条(y<50)在选项匹配时降权，避免同名误点。
 const layers=[
   [...scope.querySelectorAll(sel)].filter(vis),
   pops.flatMap(p=>[...p.querySelectorAll(sel)]).filter(vis),
   [...document.querySelectorAll(sel)].filter(vis)
 ];
 let pool=[];
 for(const layer of layers){
   pool=match(layer);
   if(pool.length) break;
 }
 if(!pool.length) return {ok:false, err:'no-match'};
 pool.sort((a,b)=>{
   const ra=a.getBoundingClientRect(), rb=b.getBoundingClientRect();
   const ya=ra.top<50?1:0, yb=rb.top<50?1:0;
   return (ya-yb)||(ra.width-rb.width);
 });
 const e=pool[0];
 const t=e.querySelector('span')||e.querySelector('input')||e;
 const r=t.getBoundingClientRect();
 const opts={bubbles:true,cancelable:true,view:window,clientX:r.x+2,clientY:r.y+2,button:0};
 for(const ev of ['pointerdown','mousedown','pointerup','mouseup','click']){t.dispatchEvent(new MouseEvent(ev,opts));}
 try{e.click();}catch(_){}
 return {ok:true, clicked:norm(e.innerText||e.getAttribute('aria-label')||'')};
})()
"""

_JS_READ_VALUE = r"""
(() => {
 const titles=__TITLES__;
 const norm=s=>String(s||'').replace(/[\s\u00a0:：]+/g,'');
 const titleSet=new Set(titles.map(norm));
 const hasTitle=e=>[...e.querySelectorAll('span')].map(s=>norm(s.innerText)).some(t=>titleSet.has(t));
 let btn=[...document.querySelectorAll('button,[role="button"],label,li')].filter(e=>{
   const r=e.getBoundingClientRect(); return r.width>2&&r.height>2&&hasTitle(e);
 })[0];
 if(!btn){
   btn=[...document.querySelectorAll('div,span')].filter(e=>{
     const r=e.getBoundingClientRect();
     return r.width>2&&r.height>2&&r.width<360&&r.height<120&&hasTitle(e);
   })[0];
 }
 let current='';
 if(btn){
   const all=[...btn.querySelectorAll('span')].map(s=>norm(s.innerText)).filter(Boolean);
   current=all.filter(t=>!titleSet.has(t)).join('')||all[all.length-1]||'';
 }
 const checked=[...document.querySelectorAll('.ant-radio-button-wrapper-checked,.ant-segmented-item-selected,.active,[aria-checked="true"],[aria-selected="true"],input:checked')]
   .map(x=>norm(x.innerText||x.value||x.getAttribute('aria-label')||''))
   .filter(t=>t&&!/^(caret|down|up|▾|▸|›|>)$/.test(t));
 return {ok:true, current, checked};
})()
"""

_JS_PREFLIGHT = r"""
(() => {
 const ready=document.readyState;
 const body=(document.body&&document.body.innerText)||'';
 // 有的站（如郑和 AntD 冻结表头）表头与表体分属两张 table，第一张还可能是个空壳，
 // 所以按「谁有 thead th」来选表头，行数按全页数据行统计。
 const tables=[...document.querySelectorAll('table')];
 let heads=[];
 for(const t of tables){
   const hs=[...t.querySelectorAll('thead th')].map(e=>(e.innerText||'').trim().replace(/[\s\u00a0]+/g,' ')).filter(Boolean);
   if(hs.length){heads=hs;break;}
 }
 const rows=[...document.querySelectorAll('tbody tr')]
   .filter(tr=>tr.querySelector('td')&&!(tr.className||'').includes('measure-row')).length;
 const blockKeys=['暂无数据','暂无相关','No data','没有找到','加载失败','滑块','登录后查看','请先登录'];
 const blocked=blockKeys.filter(k=>body.includes(k));
 return {ok:true, ready, textLen:body.length, heads, rowCount:rows, blocked, head:body.slice(0,300)};
})()
"""

_JS_ROWS_FASTMOSS = r"""
(() => {
 const table=document.querySelector('table');
 if(!table) return {ok:false, err:'no-table'};
 const heads=[...table.querySelectorAll('thead th')].map(e=>(e.innerText||'').trim().replace(/[\s\u00a0]+/g,' ')).filter(Boolean);
 const rows=[...table.querySelectorAll('tbody tr')].map(tr=>{
   const a=tr.querySelector('a[href*="/e-commerce/detail/"]');
   if(!a && !(tr.innerText||'').includes('RM')) return null;
   const cells=[...tr.querySelectorAll('td')].map(td=>(td.innerText||'').trim().replace(/[ \t\u00a0]+/g,' '));
   return {cells, href: a?a.getAttribute('href'):'', title:a?(a.innerText||'').split('\n')[0].trim():''};
 }).filter(Boolean);
 return {ok:true, heads, rows};
})()
"""

_JS_ROWS_ZHENGHE = r"""
(() => {
 const link=[...document.querySelectorAll('span.link')].find(e=>!String(e.className).includes('pointer') && e.getBoundingClientRect().width>0);
 if(!link) return {ok:false, err:'no-link'};
 const wrap=link.closest('.ant-table');
 if(!wrap) return {ok:false, err:'no-table'};
 const heads=[...wrap.querySelectorAll('.ant-table-thead th')].map(e=>(e.innerText||'').trim().replace(/[\s\u00a0]+/g,' ')).filter(Boolean);
 const rows=[...wrap.querySelectorAll('.ant-table-tbody tr')].filter(tr=>tr.querySelector('span.link')).map(tr=>{
   const cells=[...tr.querySelectorAll('td')].map(td=>(td.innerText||'').trim().replace(/[ \t\u00a0]+/g,' '));
   const a=tr.querySelector('span.link:not(.pointer)');
   return {cells, href:'', title:a?(a.innerText||'').trim():''};
 });
 return {ok:true, heads, rows};
})()
"""

_JS_ROWS_FEIGUA = r"""
(() => {
 const norm=s=>String(s||'').trim().replace(/[\s\u00a0]+/g,' ');
 const imgsOf=root=>[...root.querySelectorAll('img')].map(i=>i.src||'').filter(s=>s&&!/icon|static|avatar|logo/i.test(s));
 const tables=[...document.querySelectorAll('table')].filter(t=>{
   const r=t.getBoundingClientRect(); return r.width>0&&r.height>0;
 });
 if(tables.length){
   const scored=t=>{const h=[...t.querySelectorAll('thead th')].map(e=>norm(e.innerText)).join(' ');
     return (h.match(/商品|销量|佣金|销售额|浏览|价格|达人|排行/)||[]).length;};
   const table=tables.slice().sort((a,b)=>scored(b)-scored(a))[0];
   const heads=[...table.querySelectorAll('thead th')].map(e=>norm(e.innerText)).filter(Boolean);
   const rows=[...table.querySelectorAll('tbody tr')].map(tr=>{
     const a=tr.querySelector('a[href]');
     const imgs=imgsOf(tr);
     const cells=[...tr.querySelectorAll('td')].map(td=>norm(td.innerText).replace(/[ \t\u00a0]+/g,' '));
     return {cells, href:a?a.getAttribute('href'):'', title:a?norm(a.innerText).split('\n')[0].trim():'', img:imgs[0]||''};
   }).filter(r=>r.title || r.cells.length);
   return {ok:true, heads, rows};
 }
 // 卡片兜底：页面不是 table 布局时，取含链接的最内层列表项/卡片。
 const items=[...document.querySelectorAll('li,.ant-list-item,[class*="card"],[class*="item"]')].filter(e=>{
   const r=e.getBoundingClientRect(); return r.width>40&&r.height>20&&e.querySelector('a[href]');
 });
 const seen=new Set(); const rows=[];
 for(const el of items){
   const a=el.querySelector('a[href]');
   const cells=el.innerText.split('\n').map(x=>norm(x)).filter(Boolean);
   const row={cells, href:a?a.getAttribute('href'):'', title:a?norm(a.innerText).split('\n')[0].trim():'', img:imgsOf(el)[0]||''};
   const key=row.href+'|'+row.title;
   if((row.title||row.img)&&!seen.has(key)){seen.add(key); rows.push(row);}
 }
 return {ok:rows.length>0, heads:[], rows, err:rows.length?'':'no-table'};
})()
"""

_JS_GOTO_FASTMOSS = r"""
(() => {
 const box=document.querySelector('.ant-pagination-options-quick-jumper');
 if(!box) return {ok:false, err:'no-jump'};
 const inp=box.querySelector('input');
 if(!inp) return {ok:false, err:'no-input'};
 const proto=Object.getPrototypeOf(inp);
 const setter=Object.getOwnPropertyDescriptor(proto,'value').set;
 setter.call(inp,String(__PAGE__));
 inp.dispatchEvent(new Event('input',{bubbles:true}));
 inp.dispatchEvent(new Event('change',{bubbles:true}));
 for(const t of ['keydown','keypress','keyup']){
   inp.dispatchEvent(new KeyboardEvent(t,{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true}));
 }
 return {ok:true, val:inp.value};
})()
"""

_JS_NEXT_PAGE = r"""
(() => {
 const cands=[...document.querySelectorAll('button,a,div,span,li')].filter(e=>{
   const r=e.getBoundingClientRect();
   if(!r.width||!r.height) return false;
   const t=String(e.innerText||'').trim();
   return ['下一页','下页','>','›','Next'].includes(t) || String(e.className).includes('next');
 });
 if(!cands.length) return {ok:false, err:'no-next'};
 const btn=cands[0];
 const disabled=btn.disabled || String(btn.className).includes('disabled');
 if(disabled) return {ok:false, err:'last-page'};
 const target=btn.querySelector('button,a,span')||btn;
 const r=target.getBoundingClientRect();
 const opts={bubbles:true,cancelable:true,view:window,clientX:r.x+2,clientY:r.y+2,button:0};
 for(const t of ['pointerdown','mousedown','pointerup','mouseup','click']){
   target.dispatchEvent(new MouseEvent(t,opts));
 }
 return {ok:true};
})()
"""

# 表格指纹：翻页后页码读不到时，用它判断"内容到底变没变"。
# 只取行数 + 头两行的前 40 字，够区分页与页，又不把整页数据搬进内存。
_JS_TABLE_SIG = r"""
(() => {
 const rows=[...document.querySelectorAll('table tbody tr')];
 const cell=r=>String(r.innerText||'').replace(/\s+/g,' ').trim().slice(0,40);
 return {ok:true, n:rows.length, sig:rows.slice(0,2).map(cell).join('|')};
})()
"""

_JS_PAGE_STATE = r"""
(() => {
 const act=document.querySelector('.ant-pagination-item-active');
 const num=act ? Number(String(act.innerText||'').trim()) : 0;
 return {ok:true, page:Number.isFinite(num)?num:0};
})()
"""

# 飞瓜分页结构未确认是 Ant：兼容 ant 高亮项、通用高亮/选中页码按钮、aria-current。
_JS_PAGE_STATE_FEIGUA = r"""
(() => {
 const norm=s=>String(s||'').trim();
 const act=document.querySelector('.ant-pagination-item-active, .ant-pagination-item-selected, [aria-current="page"], [class*="active"][class*="page"], [class*="selected"][class*="page"]');
 let num=act?Number(norm(act.innerText)):0;
 if(!Number.isFinite(num)||num<=0){
   const cand=[...document.querySelectorAll('li,button,a,span')].filter(e=>{
     const r=e.getBoundingClientRect(); if(!r.width||!r.height) return false;
     const t=norm(e.innerText); return /^[0-9]{1,3}$/.test(t) && (e.className||'').match(/active|selected|current/);
   });
   if(cand.length) num=Number(norm(cand[0].innerText));
 }
 return {ok:true, page:Number.isFinite(num)?num:0};
})()
"""

_JS_RANK_PERIOD = r"""
(() => {
 const value=__VALUE__;
 const norm=s=>String(s||'').replace(/[\s\u00a0]+/g,'');
 const cands=[...document.querySelectorAll('div,span,button,a,li')].filter(e=>{
   const r=e.getBoundingClientRect();
   return r.width>0 && r.height>0 && e.children.length<=1 && norm(e.innerText)===norm(value);
 });
 if(!cands.length) return {ok:false,err:'no-period'};
 const e=cands[0];
 const target=e.querySelector('span')||e;
 const r=target.getBoundingClientRect();
 const opts={bubbles:true,cancelable:true,view:window,clientX:r.x+2,clientY:r.y+2,button:0};
 for(const t of ['pointerdown','mousedown','pointerup','mouseup','click']){
   target.dispatchEvent(new MouseEvent(t,opts));
 }
 return {ok:true};
})()
"""

_JS_SET_DATE = r"""
(() => {
 const which=__WHICH__, value=__VALUE__;
 const inp=[...document.querySelectorAll('input')].find(e=>{
   const ph=String(e.placeholder||'');
   return which==='start' ? ph.includes('开始') : ph.includes('结束');
 });
 if(!inp) return {ok:false, err:'no-date-input'};
 const proto=Object.getPrototypeOf(inp);
 const setter=Object.getOwnPropertyDescriptor(proto,'value').set;
 setter.call(inp,value);
 inp.dispatchEvent(new Event('input',{bubbles:true}));
 inp.dispatchEvent(new Event('change',{bubbles:true}));
 for(const t of ['keydown','keypress','keyup']){
   inp.dispatchEvent(new KeyboardEvent(t,{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true}));
 }
 return {ok:true, val:inp.value};
})()
"""

_JS_GET_DATE = r"""
(() => {
 const which=__WHICH__;
 const inp=[...document.querySelectorAll('input')].find(e=>{
   const ph=String(e.placeholder||'');
   return which==='start' ? ph.includes('开始') : ph.includes('结束');
 });
 return inp ? String(inp.value||'') : '';
})()
"""

_JS_IMAGE = r"""
(() => {
 const imgs=[...document.querySelectorAll('img')].map(e=>{
   const src=e.currentSrc||e.src||'';
   const r=e.getBoundingClientRect();
   return {src, w:r.width, h:r.height, area:r.width*r.height};
 }).filter(x=>x.src && x.w>80 && x.h>80);
 const prefer=imgs.filter(x=>/tt_product|500fd|fastmoss|product/i.test(x.src)).sort((a,b)=>b.area-a.area);
 const any=imgs.sort((a,b)=>b.area-a.area);
 return (prefer[0]||any[0]||{}).src || '';
})()
"""

_JS_ROW_KEYS_ZHENGHE = r"""
(() => {
 // 郑和列表每行的商品ID就在 tr[data-row-key]（形如 "1738227849494693751undefined"），
 // 直接从 DOM 取比点标题开新标签稳：新标签在 WebView2 里读不到正文。
 const rows=[...document.querySelectorAll('tr[data-row-key]')]
   .filter(tr=>tr.querySelector('span.link'));
 const keys=rows.map(tr=>String(tr.getAttribute('data-row-key')||''));
 return {ok:keys.length>0, keys};
})()
"""

_JS_ECHARTS_TREND = r"""
(() => {
 // 趋势图只有 canvas，文本读不到；只能从 ECharts 实例里取 getOption()。
 // 页面上可能有多个图（销售趋势、投流趋势、达人画像…），挑第一个带时间轴的。
 const out = {ok:false, series:{}, nodes:0, urls:[]};
 try {
   const nodes = [...document.querySelectorAll('div[_echarts_instance_]')];
   out.nodes = nodes.length;
   const ec = window.echarts;
   if (ec && ec.getInstanceByDom) {
     for (const n of nodes) {
       let op = null;
       try { const inst = ec.getInstanceByDom(n); op = inst && inst.getOption(); } catch (e) {}
       if (!op) continue;
       const xs = op.xAxis && op.xAxis[0] && op.xAxis[0].data;
       if (!xs || xs.length < 2) continue;
       const sers = op.series || [];
       const bag = {};
       sers.forEach((s, i) => {
         const name = String(s.name || ('series' + i));
         const d = s.data || [];
         if (!d.length) return;
         bag[name] = d.map((v, j) => {
           const val = (v && typeof v === 'object') ? (v.value != null ? v.value : null) : v;
           return [String(xs[j] != null ? xs[j] : ''), val];
         });
       });
       const keys = Object.keys(bag);
       if (keys.length) {
         out.series = bag;
         out.ok = true;
         out.xlen = xs.length;
         break;
       }
     }
   }
 } catch (e) { out.err = String(e && e.message || e); }
 try {
   performance.getEntriesByType('resource').forEach(e => {
     const u = String(e.name || '');
     if (/trend|chart|statistic|analysis|overview|sale/i.test(u) && /api|\/v\d\//.test(u)) out.urls.push(u);
   });
 } catch (e) {}
 out.urls = (out.urls || []).slice(0, 6);
 return out;
})()
"""


def _trend_metric(name: str) -> str:
    """图表系列名 → 指标键。认不出就返回空，宁可不画也不乱对应。"""
    s = str(name or "")
    if "销售额" in s or "GMV" in s.upper():
        return "gmv"
    if "销量" in s:
        return "sales"
    if "曝光" in s:
        return "impressions"
    if "转化" in s:
        return "cvr"
    return ""


def _trend_from_res(res: Any) -> Dict[str, List[List[Any]]]:
    """把页面里读到的 ECharts 系列整理成 {指标: [[日期, 值], ...]}。"""
    raw = (res or {}).get("series") if isinstance(res, dict) else None
    if not isinstance(raw, dict) or not raw:
        return {}
    out: Dict[str, List[List[Any]]] = {}
    for name, points in raw.items():
        key = _trend_metric(name)
        if not key or not isinstance(points, (list, tuple)):
            continue
        clean: List[List[Any]] = []
        for p in points:
            try:
                day, val = str(p[0])[:10], p[1]
            except (TypeError, IndexError):
                continue
            if not day or day[:2] != "20":
                continue
            try:
                val = float(val)
            except (TypeError, ValueError):
                continue
            clean.append([day, val])
        if len(clean) >= 2:
            out[key] = clean
    return out


def fetch_zhenghe_detail(pid: str, title: str = "") -> Dict[str, Any]:
    """单商品按需抓郑和详情（商品库双击 / 详情页「重新抓取」用）。

    走 ``zh_dom``：只读页面 DOM，所见即所得。
    概览卡片、趋势日表、投流明细、评论全部由 DOM 直接读，
    读不到就空着并带回原因，不拿总销量编一条线。
    """
    pid = re.sub(r"[^0-9A-Za-z]", "", str(pid or ""))
    if not pid:
        return {"ok": False, "row": {}, "trend": {}, "why": "没有商品ID，无法定位详情页"}
    b = browser()
    try:
        cap = zh_dom.capture(b, pid, ZHENGHE_BASE, wait=12.0, log=lambda m: None)
    except Exception as e:  # noqa: BLE001
        swallow.note("fetch_zhenghe_detail:capture", e)
        return {"ok": False, "row": {}, "trend": {},
                "why": "%s: %s" % (type(e).__name__, e)}
    if not cap.get("ok"):
        return {"ok": False, "row": {}, "trend": {},
                "why": cap.get("why") or "详情页没读到内容"}

    row = zh_dom.to_row(cap, title)
    row["商品ID"] = pid
    try:
        img = _result(b.eval(_JS_IMAGE)) or ""
        if img and str(img).lower().startswith("http"):
            row["主图"] = img
    except Exception as e:  # noqa: BLE001
        swallow.note("fetch_zhenghe_detail:img", e)

    tables = cap.get("tables") or []
    trend_tbl = next((t for t in tables if "日期" in (t.get("head") or [])), {})
    trend_full = zh_dom.parse_trend_full(trend_tbl)
    trend: Dict[str, List[List[Any]]] = {}
    for key in ("sales", "gmv", "impressions", "cvr"):
        pts = [[d["date"], d[key]] for d in trend_full if d.get(key) is not None]
        if len(pts) >= 2:
            trend[key] = pts

    splits = zh_dom.parse_splits(tables)
    ads = zh_dom.parse_ads(tables, limit=20)
    reviews = zh_dom.parse_reviews(tables, limit=20)
    extra: Dict[str, Any] = {}
    if ads:
        extra["投流明细"] = ads
    if splits.get("带货方式"):
        extra["带货方式"] = splits["带货方式"]
    if splits.get("销售渠道"):
        extra["销售渠道"] = splits["销售渠道"]
    if cap.get("marks"):
        extra["读取标记"] = cap["marks"]
    # 改版留痕：这次读到的页面骨架 + 跟上一次比变了什么，界面上要能看见
    if cap.get("fp"):
        extra["页面指纹"] = cap["fp"]
    extra["结构变更"] = cap.get("shift") or []
    # 结构变更连续 3 条都一样才升级为告警，单条抖动不吓人
    extra["结构告警"] = cap.get("告警") or {}
    extra["缺块"] = cap.get("缺块") or []
    extra["采集耗时"] = cap.get("timing") or {}
    extra["弹回重试"] = int(cap.get("retry_home") or 0)
    # 投流合计 vs 明细求和：对不上说明页面口径变了或读串了
    try:
        ads_total = ""
        for ln in cap.get("head_lines") or []:
            if "合计消耗" in ln or "总消耗" in ln:
                ads_total = ln
                break
        extra["投流核对"] = zh_dom.check_ads_total(ads or [], ads_total)
    except Exception as e:  # noqa: BLE001
        swallow.note("zhenghe_detail:ads_total", e)
    # 评论受套餐限制（郑和只放出 10-15 条），实际抓到几条就记几条，不写 20 凑数
    extra["评论实得"] = len(reviews or [])
    # 「采集档案」里的时间必须是这一次的，不能拿上次入库时间冒充
    extra["采集时间"] = time.strftime("%Y-%m-%d %H:%M:%S")

    return {"ok": True, "row": row, "trend": trend, "trend_full": trend_full,
            "reviews": reviews, "ads": ads, "splits": splits, "extra": extra,
            "extra_note": zh_dom.summarize(cap), "why": ""}


_JS_TIKTOK_REVIEWS = r"""
(() => {
 // TikTok Shop 商品页的评论卡片没有稳定的公开类名，这里按「多种可能标记取命中最多的一种」，
 // 并把每种选择器命中数带回给 Python 记日志 —— 抓不到时至少知道是页面没评论还是选择器失效。
 const sels = ['[data-e2e="review-item"]', '[data-e2e*="review"]',
               '[class*="review-item"]', '[class*="ReviewItem"]',
               '[class*="reviewItem"]', '[class*="comment-item"]'];
 const probe = {};
 let nodes = [];
 for (const s of sels) {
   let n = [];
   try { n = [...document.querySelectorAll(s)]; } catch (e) { n = []; }
   probe[s] = n.length;
   if (n.length > nodes.length) nodes = n;
 }
 const starOf = (el) => {
   // 优先 aria-label / alt 里的 "5 star"，其次数实心星图标
   const t = (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '');
   const m = t.match(/([1-5])\s*(?:star|星)/i);
   if (m) return Number(m[1]);
   const imgs = el.querySelectorAll('img');
   let solid = 0;
   imgs.forEach(i => { if (/star/i.test(i.src || '') && !/empty|grey|gray|off/i.test(i.src || '')) solid++; });
   if (solid >= 1 && solid <= 5) return solid;
   const txt = el.innerText || '';
   const m2 = txt.match(/([1-5])\s*(?:star|星|bintang)/i);
   return m2 ? Number(m2[1]) : null;
 };
 const rows = nodes.slice(0, 400).map((el, i) => {
   const txt = String(el.innerText || '').replace(/\s+/g, ' ').trim();
   const t = (el.querySelector('time') || {}).textContent || '';
   return {i: i, rating: starOf(el), body: txt.slice(0, 600), when: String(t).trim(),
           id: el.getAttribute('data-review-id') || el.id || ('r' + i)};
 }).filter(r => r.body && r.body.length >= 4);
 const hasNext = !!document.querySelector('[data-e2e*="next"], [aria-label*="next" i]');
 // 区分「这个商品真的没评价」和「我没读到评论区」：
 // 前者页面会明说 no reviews / 暂无评价，后者什么都不说。
 const boxSels = ['[data-e2e*="review"]', '[class*="review"]', '[class*="Review"]',
                  '[class*="comment"]', '[class*="Comment"]'];
 let foundBox = false;
 for (const s of boxSels) {
   try { if (document.querySelector(s)) { foundBox = true; break; } } catch (e) {}
 }
 const bodyText = String(document.body.innerText || '');
 const zeroRe = /(no reviews?|no review yet|belum ada ulasan|tiada ulasan|暂无评价|还没有评价|沒有評價|no ratings?)/i;
 probe.foundBox = foundBox;
 probe.zeroHint = zeroRe.test(bodyText) ? 'no-reviews' : '';
 return {ok: rows.length > 0, rows, probe, url: location.href,
         title: document.title, hasNext, foundBox, zeroHint: probe.zeroHint};
})()
"""

# 好评/差评归类的关键词表。按“问题点”归并，中英马印尼混着写，
# 因为马来站评论三种语言都有。命中即计数，一条评论可命中多个点。
_REVIEW_TOPICS = (
    ("气味", ("smell", "scent", "aroma", "fragrance", "bau", "wangi", "harum", "气味", "香味", "味道")),
    ("持久度", ("last long", "long lasting", "lasting", "longlasting", "tahan lama", "持久", "留香", "keep")),
    ("颜色/色差", ("colour", "color", "warna", "shade", "色差", "颜色", "色号")),
    ("干裂/滋润", ("dry", "drying", "kering", "crack", "干", "干裂", "滋润", "moist")),
    ("包装/密封", ("packaging", "package", "box", "sealed", "包装", "盒子", "漏")),
    ("物流/发货", ("shipping", "delivery", "penghantaran", "courier", "物流", "发货", "快递", "slow")),
    ("价格/性价比", ("price", "cheap", "murah", "worth", "value", "价格", "便宜", "划算", "贵")),
    ("正品/真伪", ("original", "authentic", "ori", "asli", "fake", "palsu", "正品", "假货", "真伪")),
    ("质地/触感", ("texture", "tekstur", "creamy", "sticky", "质地", "滋润度", "粘")),
    ("客服/售后", ("seller", "service", "customer", "refund", "客服", "售后", "退货")),
)


def classify_reviews(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把评论按星级分成好评/差评/中立，并按关键词点归类计数。

    返回的每个结论都带条数和样例原文 —— 界面要能点开看原话，
    不做「普遍反映」这种没有出处的概括。
    """
    good: List[Dict[str, Any]] = []
    bad: List[Dict[str, Any]] = []
    mid: List[Dict[str, Any]] = []
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    for r in rows:
        # 平台自己给了情绪（郑和评论表第四格就是 好评/中评/差评）就以平台为准，
        # 没有星级时才退回到 classify 的关键词判断 —— 别把郑和标好的好评算成中立。
        pre = str(r.get("sentiment") or "").strip().lower()
        if pre in ("good", "bad", "mid"):
            {"good": good, "bad": bad, "mid": mid}[pre].append(r)
            continue
        rate = r.get("rating")
        try:
            rate = float(rate) if rate not in (None, "") else None
        except (TypeError, ValueError):
            rate = None
        if rate is None:
            mid.append(r)
        elif rate >= 4:
            good.append(r)
        elif rate <= 2:
            bad.append(r)
        else:
            mid.append(r)

    def topics(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out = []
        for name, keys in _REVIEW_TOPICS:
            hits = []
            for r in items:
                low = str(r.get("body") or "").lower()
                if any(k in low for k in keys):
                    hits.append(r)
            if hits:
                out.append({"topic": name, "count": len(hits),
                            "samples": [str(h.get("body") or "")[:120] for h in hits[:3]]})
        out.sort(key=lambda x: -x["count"])
        return out

    return {
        "good": len(good), "bad": len(bad), "mid": len(mid), "total": len(rows),
        "good_topics": topics(good), "bad_topics": topics(bad),
        "good_samples": [str(r.get("body") or "")[:200] for r in good[:5]],
        "bad_samples": [str(r.get("body") or "")[:200] for r in bad[:5]],
    }


def fetch_tiktok_reviews(pid: str, max_scroll: int = 6, limit: int = 20) -> Dict[str, Any]:
    """抓 TikTok 商城商品页的评论。抓不到就返回原因，不编内容。

    条数按老板的口径：一个商品前面 20 条就够看共性问题，抓多了纯属给自己找限流。
    页面本来就没有评论的商品，返回 ``empty=True`` 和一句「没有评价」，
    而不是报错——没评价是事实，不是失败。
    """
    pid = re.sub(r"[^0-9A-Za-z]", "", str(pid or ""))
    if not pid:
        return {"ok": False, "rows": [], "why": "没有商品ID"}
    limit = max(1, int(limit or 20))
    b = browser()
    url = "https://shop.tiktok.com/view/product/%s" % pid
    rows: List[Dict[str, Any]] = []
    probe: Dict[str, Any] = {}
    why = ""
    empty = False
    try:
        b.open(url, wait=6.0)
        _settle(b, 2.0)
        # 有的站点评论要手动切到 Reviews 页签
        for kw in ("Reviews", "Ulasan", "评论", "Ulasan Pembeli"):
            try:
                b.click(text=kw, timeout=1.5)
                _settle(b, 1.2)
                break
            except Exception as e:  # noqa: BLE001
                swallow.note("fetch_tiktok_reviews:tab", e)
        seen: Dict[str, Dict[str, Any]] = {}
        for _ in range(max(1, int(max_scroll))):
            res = _result(b.eval(_JS_TIKTOK_REVIEWS)) or {}
            if isinstance(res, dict):
                probe = res.get("probe") or probe
                for r in res.get("rows") or []:
                    rid = str(r.get("id") or "")
                    if rid and rid not in seen:
                        seen[rid] = r
            if len(seen) >= limit:
                break
            try:
                b.eval("(() => { window.scrollBy(0, 1400); return 1; })()")
            except Exception as e:  # noqa: BLE001
                swallow.note("fetch_tiktok_reviews:scroll", e)
            _settle(b, 1.0)
        rows = list(seen.values())[:limit]
        if not rows:
            # 区分「页面明确说没有评价」和「我压根没读到评论区」
            zero = str(probe.get("zeroHint") or "")
            if probe.get("foundBox") or zero:
                empty = True
                why = "这个商品还没有评价"
            else:
                why = ("页面上没读到评论卡片（可能未登录 TikTok、区域不对，"
                       "或该商品无评论）")
    except Exception as e:  # noqa: BLE001
        why = "%s: %s" % (type(e).__name__, e)
    return {"ok": bool(rows), "rows": rows, "probe": probe, "why": why,
            "empty": empty, "limit": limit, "url": url}


_JS_CLICK_ZHENGHE = r"""
(() => {
 const links=[...document.querySelectorAll('span.link')].filter(e=>!String(e.className).includes('pointer') && e.getBoundingClientRect().width>0);
 const e=links[__INDEX__];
 if(!e) return {ok:false, err:'no-row'};
 const target=e;
 const r=target.getBoundingClientRect();
 const opts={bubbles:true,cancelable:true,view:window,clientX:r.x+3,clientY:r.y+3,button:0};
 for(const t of ['pointerdown','mousedown','pointerup','mouseup','click']){
   target.dispatchEvent(new MouseEvent(t,opts));
 }
 return {ok:true, title:(e.innerText||'').slice(0,80)};
})()
"""


def _js(template: str, **kwargs: Any) -> str:
    text = template
    for k, v in kwargs.items():
        text = text.replace("__" + k.upper() + "__", json.dumps(v, ensure_ascii=False))
    return text


def _result(resp: Dict[str, Any], default: Any = None) -> Any:
    if isinstance(resp, dict) and resp.get("ok"):
        return resp.get("result", default)
    return default


def _settle(b: Any, max_wait: float, poll: float = 0.15) -> float:
    """等页面「安静下来」，最多等 max_wait 秒；返回实际等了多久。

    原来的写法是翻页后死等 2.2 秒：机器快时白等，机器慢时又不够。
    这里改成轮询页面签名（行数 + 文本长度 + 页码），一变就往下走，
    没变就把 max_wait 等满——行为和原来一致，只是快的时候能提前走。
    """
    js = ("try{return {r:document.querySelectorAll('table tbody tr').length,"
          "t:(document.body.innerText||'').length}}catch(e){return {r:-1,t:-1}}")
    def sig() -> Any:
        try:
            return _safe_eval(b, js, None)
        except Exception:
            return None
    start = time.time()
    base = sig()
    waited = 0.0
    while waited < max_wait:
        step = min(poll, max_wait - waited)
        time.sleep(step)
        waited += step
        now = sig()
        if base is None or now is None:
            continue
        if now != base:
            # 变了之后再给一点收尾时间，避免读到半张表
            time.sleep(min(0.25, max(0.0, max_wait - waited)))
            waited += min(0.25, max(0.0, max_wait - waited))
            break
    return round(time.time() - start, 3)


def _wait_open(b: Any, tabs_before: int, url_before: str, max_wait: float = 2.2) -> Dict[str, Any]:
    """点开详情后等「新标签页出现」或「当前 URL 变了」，最多等 max_wait 秒。

    原来固定 sleep(2.2) 再查：快机器白等 1.8 秒，一条商品白等、50 条就是 90 秒。
    """
    start = time.time()
    st: Dict[str, Any] = {}
    while time.time() - start < max_wait:
        try:
            st = b.state() or {}
        except Exception as e:
            swallow.note("selection_pipeline._wait_open", e)
            st = {}
        tabs = st.get("tabs") or []
        url = (st.get("window") or {}).get("url") or ""
        if len(tabs) > tabs_before or (url and url != url_before):
            return st
        time.sleep(0.15)
    return st or {}


def _safe_eval(b: Any, js: str, default: Any = None) -> Any:
    """浏览器 eval 掉线/抛错时回落默认值，不让翻页/读表因异常冒泡中断整轮。

    兜底仍兜底，但要记账：读表 JS 挂了就是「跑完了没数据」的典型现场，
    以前这里一声不响，现在会进异常账本，跑完一轮在日志里点名。
    """
    try:
        return _result(b.eval(js), default)
    except Exception as e:
        # note() 自己内部已全兜住，这里不再套一层 try，免得账本记自己
        swallow.note("selection_pipeline._safe_eval", e)
        return default


class SelectionPipeline:
    def __init__(self, cfg: Dict[str, Any], emit: Callable[[Dict[str, Any]], None],
                 stop_event: Optional[threading.Event] = None,
                 pause_event: Optional[threading.Event] = None) -> None:
        self.cfg = dict(cfg or {})
        self.emit = emit
        self.stop_event = stop_event or threading.Event()
        self.pause_event = pause_event or threading.Event()
        self.platform = str(self.cfg.get("platform") or "fastmoss")
        self.meta = PLATFORMS.get(self.platform, PLATFORMS["fastmoss"])
        self._prefs = self._load_memory_prefs()
        self.rank_type = str(self.cfg.get("rank_type")
                             or self._pick_pref(["榜单", "排行", "榜单类型", "排名类型"])
                             or "销量榜")
        self.country = self._resolve_country(str(self.cfg.get("country") or ""))
        self.category = str(self.cfg.get("category")
                             or self._pick_pref(["类目", "品类", "一级类目", "类别"]) or "全部")
        self.category1 = str(self.cfg.get("category1") or self.category or "全部")
        self.category2 = str(self.cfg.get("category2") or "")
        self.category3 = str(self.cfg.get("category3") or "")
        self.sub_rank = str(self.cfg.get("sub_rank") or "全部")
        if self.platform == "fastmoss" and not self._country_code():
            raise ValueError(
                f"FastMoss 国家/地区“{self.country or '空'}”没有明确 country code；"
                "不允许用马来西亚兜底并继续标成其它国家，请在选品页明确选择国家。"
            )
        # 佣金（利润代理口径）下限：配置显式指定优先，其次长期记忆偏好；0/未设表示不过滤。
        self.min_commission = self._resolve_min_commission()
        # 估算净利率口径：成本率假设来自 config profit 段；缺售价时回落佣金代理口径。
        self.profit_cfg = self._resolve_profit_cfg()
        self.profit_enabled = bool(self.profit_cfg.get("enabled"))
        self.min_margin = self._resolve_min_margin()
        self.rejected_by_threshold = 0
        # 全部保留（默认开）：佣金/净利率/店铺价格带只打分、写建议，不再把商品整条丢掉。
        # 用户口径是「先把品都拉出来，人工再审核」，所以任何门槛都只做标注。
        self.keep_all = bool(self.cfg.get("collect_all", True))
        # 店铺真实画像：能取到就按真实客单价收窄价格带并给每行打「店铺适配」分；
        # 取不到就明说不约束，绝不拿示例客单价推算。
        self.shop_profile: Dict[str, Any] = {}
        self.price_from_shop = False
        self.shop_strict = bool(self.cfg.get("shop_strict"))
        self.rejected_by_shop = 0
        try:
            from . import shop_baseline
            code = self._country_code()
            had_price = bool(str(self.cfg.get("price_min") or "").strip()
                             or str(self.cfg.get("price_max") or "").strip())
            self.shop_profile = shop_baseline.profile(
                platform=("douyin" if code == "CN" else ("tiktok" if code else "")),
                country=code)
            self.cfg = shop_baseline.apply_to_cfg(self.shop_profile, self.cfg)
            self.price_from_shop = (not had_price
                                    and bool(str(self.cfg.get("price_min") or "").strip()))
        except Exception as e:
            swallow.note("selection:shop_profile", e)
        # 参数先校验再进流水线：起止名次/页码填成 "3页"、"" 、负数时，
        # 以前是一路跑到下游才炸（报错还看不懂）。这里当场给中文原因。
        self.start_rank = self._int_cfg("start_rank", 1, 1, 500)
        self.end_rank = self._int_cfg("end_rank", self.start_rank, self.start_rank, 500)
        self.start_page = self._int_cfg("start_page", 0, 0, 999)
        self.end_page = self._int_cfg("end_page", 0, 0, 999)
        if self.start_page and self.end_page and self.end_page < self.start_page:
            self.end_page = self.start_page
        if self.page_mode:
            self.start_rank, self.end_rank = 1, 500
        self.use_api = bool(self.cfg.get("use_api")) and not self.page_mode
        self.rows: List[Dict[str, Any]] = []
        self._seen: set[str] = set()
        self.current_page = 0
        self.page_size = 10
        self.produced = 0
        self.processed = 0
        self.list_only = False
        self.detail_warned = False
        # 本轮页面结构与上一轮不一致时的说明（空 = 没变化），会被写进批次备注
        self.structure_changed = ""
        self.applied_category = self.category
        self.filter_fallback = False
        # 兜底方式：parent=退回上级类目；all=一级也没生效、按全量采集；空=未兜底
        self.fallback_kind = ""
        self.run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        self.store: Optional[selection_store.SelectionStore] = None
        self._pending_commits = 0      # 攒批提交计数（每 50 行或 2 秒落一次盘）
        self._last_commit_ts = 0.0     # 上次落盘时间，用来卡住写事务的时长
        self._last_progress_ts = 0.0   # 进度事件节流时间戳
        # 阶段耗时埋点：跑完打一行，下次优化就不用再猜时间花在哪一步。
        self.stage_time = {"page": 0.0, "table": 0.0, "prefetch": 0.0,
                           "detail": 0.0, "row": 0.0, "gap": 0.0}
        self.dup_skipped = 0           # 本轮内重复商品跳过的条数
        self.failed_rows = 0           # 单条采集/写库失败跳过的条数
        # 决策留痕：本轮每条「为什么跳过 / 为什么回落」，跑完一次性写进库，可事后按 run 查。
        self.decisions: List[Dict[str, Any]] = []
        self.incomplete = ""           # 非空表示本轮没采完（翻页失败/中止），内容是原因
        self.store_error = False
        self.new_count = 0
        self.update_count = 0
        # ---- 本轮新增的可控开关（都从配置读，界面不加控件）----
        # dry_run：全流程照跑（解析/判定/利润都算），只是不写库，用来先看效果再落数据。
        self.dry_run = self._bool_cfg("dry_run")
        # max_seconds：总时长闸门，0=不限。到点就停，并标记本轮未采完。
        self.max_seconds = self._int_cfg("max_seconds", 0, 0, 24 * 3600)
        # detail_wait：详情页最长等多久（原写死 30 秒，卡住就卡满）。
        self.detail_wait = self._int_cfg("detail_wait", 20, 5, 90)
        # detail_grace：详情页单次等待秒数。等满还没内容 → 刷新一次 → 再等同样秒数 →
        # 仍无内容就记「详情超时」跳过该条（默认 7 秒，单条最坏约 15 秒）。
        self.detail_grace = self._int_cfg("detail_grace", 7, 3, 20)
        # stall_timeout：整轮「无进展」兜底。既没有日志也没有进度超过这个秒数，
        # 就判卡死、强制重启内置浏览器并中止本轮（详情 7+7 秒、榜单开页都落在这里面）。
        self.stall_timeout = self._int_cfg("stall_timeout", 90, 30, 600)
        self._hb = time.time()          # 最近一次「有进展」的时间戳
        self._aborted = False           # 兜底触发后置真，行循环会主动退出
        self.resume_skip = 0           # 断点续采时跳过的已完成名次数
        self.resume_run_id = ""
        self._t_start = time.perf_counter()
        # 视觉兜底惰性句柄：DOM/文本失效时才构造，正常路径不加载模型/OCR。
        self._llm: Any = None
        self._ocr: Any = None
        self._vision_tried = False
        # 选品大脑（AI 语义补缺 / 改版诊断）惰性构造；不可用时安静降级规则解析。
        self._brain: Optional[SelectionBrain] = None
        self._brain_tried = False
        # 自适应规则库：大脑反推并经回跑校验通过的表头别名，运行期优先于内置别名。
        self._rules: Any = None
        self._rules_tried = False
        self._aliases: Dict[str, str] = {}

    # ---------- 长期记忆偏好兜底 ----------
    @staticmethod
    def _load_memory_prefs() -> Dict[str, str]:
        # 长期记忆模块已断链：不再读取本地记忆偏好，返回空字典走规则兜底。
        return {}

    def _pick_pref(self, aliases: List[str]) -> str:
        for a in aliases:
            for k, v in self._prefs.items():
                if a in str(k) and str(v).strip():
                    return str(v).strip()
        return ""

    @staticmethod
    def _parse_pct(text: Any) -> float:
        """从「18」「18%」「≥18%」「佣金不低于 18」里抽百分比数值；抽不到返回 0。"""
        if text is None:
            return 0.0
        m = re.search(r"(\d+(?:\.\d+)?)", str(text))
        return float(m.group(1)) if m else 0.0

    def _int_cfg(self, key: str, default: int, lo: int, hi: int) -> int:
        """读一个整数配置并当场校验范围；填错给中文原因，不放它到下游炸。"""
        raw = self.cfg.get(key)
        if raw is None or str(raw).strip() == "":
            return int(default)
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            m = re.search(r"-?\d+", str(raw))
            if not m:
                raise ValueError(f"「{key}」应填整数，当前是「{raw}」；请在选品页改正后再跑。") from None
            val = int(m.group(0))
        if val < lo or val > hi:
            raise ValueError(f"「{key}」应在 {lo}~{hi} 之间，当前是 {val}；请在选品页改正后再跑。")
        return val

    def _bool_cfg(self, key: str) -> bool:
        """读布尔开关：接受 true/1/yes/on，也接受字符串（界面传过来常是字符串）。"""
        raw = self.cfg.get(key)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        return str(raw or "").strip().lower() in ("1", "true", "yes", "on", "是", "开")

    def _resolve_min_commission(self) -> float:
        raw = ""
        for k in ("min_commission", "commission_floor", "min_profit_margin", "profit_margin"):
            if str(self.cfg.get(k) or "").strip():
                raw = str(self.cfg.get(k))
                break
        if not raw:
            raw = self._pick_pref(["利润率下限", "佣金下限", "最低佣金", "佣金比例下限",
                                   "利润阈值", "利润率", "佣金"])
        return round(self._parse_pct(raw), 2)

    def _resolve_profit_cfg(self) -> Dict[str, Any]:
        """成本假设：全局 config profit 段兜底，本次 cfg 显式覆盖，再统一规整口径。

        走 normalize_profit_cfg：比率 clamp 到 0..1、固定费用 ≥0、阈值归一；
        避免手改 config 把率写成 >1 的百分数或负数，直接进估算利润算出失真结果。
        """
        base: Dict[str, Any] = {}
        try:
            from .config import load_config
            base = dict(load_config().get("profit") or {})
        except Exception:
            base = {}
        extra = self.cfg.get("profit")
        if isinstance(extra, dict):
            base.update(extra)
        try:
            out = normalize_profit_cfg(base)
        except Exception as e:
            swallow.note("_resolve_profit_cfg:701", e)
            out = dict(base)
        # 当日联网口径：汇率（1 本币 = ? CNY）与平台费率按天刷新；
        # normalize 会瘦身配置，这里把模式开关补回去，再交给 rates 合并。
        for k in ("rate_source", "fee_feed_url", "auto_rates", "auto_tax"):
            if k in base:
                out[k] = base.get(k)
        if not bool(out.get("auto_rates", True)):
            return out
        try:
            from . import rates as _rates
            feed = str(base.get("fee_feed_url") or "").strip()
            merged, meta = _rates.apply_to_profit_cfg(
                out, platform=self.platform, country=self.country, feed_url=feed)
            desc = _rates.describe(meta)
            if desc:
                self.log("成本口径已按联网数据刷新 → " + desc)
            return merged
        except Exception as e:
            swallow.note("_resolve_profit_cfg:rates", e)
            return out

    def _resolve_min_margin(self) -> float:
        """估算净利率下限，统一返回小数（0.18=18%）；0/未设表示不按净利率过滤。"""
        raw = ""
        for k in ("min_margin", "min_profit_margin", "profit_margin"):
            if str(self.cfg.get(k) or "").strip():
                raw = str(self.cfg.get(k))
                break
        if not raw:
            raw = self._pick_pref(["净利率下限", "利润率下限", "最低净利率", "利润阈值"])
        if str(raw).strip():
            pct_val = self._parse_pct(raw)  # 文本抽出的数值，如 18 或 0.18
            if "%" in str(raw):
                val = pct_val / 100.0
            else:
                val = pct_val / 100.0 if pct_val > 1 else pct_val
            return round(val, 4)
        try:
            val = float(self.profit_cfg.get("min_margin") or 0)
        except Exception:
            val = 0.0
        # 配置段本身是小数；若被误写成 >1 的百分数值，也归一到小数。
        return round(val / 100.0 if val > 1 else val, 4)

    def _resolve_country(self, raw: str) -> str:
        raw = str(raw or "").strip()
        if raw:
            return raw
        pref = self._pick_pref(["目标市场", "国家", "站点", "地区", "市场"])
        if not pref:
            return str(self.meta.get("default_country") or "")
        # 记忆值可能带备注（如“马来西亚（MY）”），在国家列表里做包含匹配取标准名。
        for name, _code in self.meta.get("countries", []):
            if name == pref or name in pref:
                return name
        return pref

    # ---------- 事件 ----------
    def log(self, text: str, level: str = "info") -> None:
        # 心跳：任何一条日志都算「还在干活」，整轮无进展兜底靠它判断死活。
        self._hb = time.time()
        self.emit({"type": "log", "text": str(text), "level": level, "time": time.strftime("%H:%M:%S")})
        # 同时落盘：以前日志只在界面里，事后根本复盘不了「是哪一页错了」。
        # 界面照旧即时显示，这里只是多一份可查的记录（写失败不影响采集）。
        try:
            _logger().log(_LOG_LEVELS.get(str(level), logging.INFO),
                          "[%s/%s] %s", self.platform, self.run_id, text)
        except Exception as e:
            swallow.note("selection_pipeline:896", e, level=swallow.RETRY)

    def friendly_error(self, exc: Any) -> str:
        text = str(exc or "")
        low = text.lower()
        if "登录" in text:
            return "平台要求登录或登录状态失效；请在内置浏览器登录后重跑。"
        if "筛选" in text or "没找到" in text or "类目" in text:
            return text
        if "timeout" in low or "超时" in text:
            return "页面加载超时；请检查网络或平台是否卡住，稍后重跑。"
        if "10061" in text or "refused" in low or "连不上" in text:
            return "本地浏览器调试端口没起来；请关闭内置浏览器后重开小莹，或运行自检修复。"
        if "额度" in text or "quota" in low or "401" in text or "403" in text:
            return "FastMoss 接口额度或 Key 不可用；已尝试自动回落网页模式。"
        return f"流水线中止：{text}" if text else "流水线中止：未知原因"

    def progress(self, done: int, total: int, text: str = "") -> None:
        self._last_progress_ts = time.time()
        self._hb = time.time()
        self.emit({"type": "progress", "done": done, "total": total, "text": text})

    def _progress_due(self) -> bool:
        """进度事件节流：最多 8 次/秒，避免每行一次事件把界面刷爆。

        行数据（type=row）不参与节流，表格仍然逐条冒出来，只是进度条不再抢帧。
        """
        now = time.time()
        if now - getattr(self, "_last_progress_ts", 0.0) < 0.12:
            return False
        self._last_progress_ts = now
        return True

    def stopped(self) -> bool:
        return self.stop_event.is_set()

    def _wait_page(self, page: int, max_wait: float = 2.2, poll: float = 0.12) -> int:
        """等页码真的变成 page，返回读到的当前页码（0 表示读不到）。

        原来是翻页后无条件 _settle 2.0~2.2 秒：页码其实 300ms 就变了，剩下 1.8 秒纯白等。
        这里直接轮询页码，一到就返回；读不到页码则等满 max_wait 交给调用方报错。
        """
        start = time.time()
        last = 0
        while time.time() - start < max_wait:
            try:
                state = _safe_eval(browser(), _JS_PAGE_STATE, {}) or {}
                last = int(state.get("page") or 0) if isinstance(state, dict) else 0
            except Exception:
                last = 0
            if last == page:
                return last
            time.sleep(poll)
        return last

    def _note_decision(self, stage: str, reason: str, rank: Any = 0, title: str = "",
                       product_key: str = "", detail: Optional[Dict[str, Any]] = None) -> None:
        """记一条决策（跳过/回落原因）。先攒内存，跑完一次性写库。

        界面日志只留一行、翻过去就没了；这里进库后可以按 run_id 查
        「第 37 名为什么被跳过」，也能统计「哪个阶段跳过最多」。
        """
        try:
            self.decisions.append({
                "rank": int(num(rank) or 0), "title": str(title or ""),
                "product_key": str(product_key or ""), "stage": str(stage or ""),
                "reason": str(reason or ""), "detail": detail or {},
            })
        except Exception as e:
            swallow.note("selection_pipeline:964", e, level=swallow.RETRY)

    def _flush_decisions(self) -> None:
        """把本轮决策一次性落库（失败只提示一次，不影响采到的数据）。"""
        items = getattr(self, "decisions", None) or []
        if not items:
            return
        try:
            n = selection_store.record_decisions_bulk(self.run_id, self.platform, items)
            if n:
                self.log(f"决策留痕：本轮 {n} 条跳过/回落原因已写入选品库（可按本次运行查询）。", "info")
        except Exception as e:
            swallow.note("_flush_decisions", e)
        finally:
            self.decisions = []

    def _audit_rows(self) -> None:
        """采完自检：多少行缺主图 / 缺佣金 / 7 天销量为 0 / 缺链接。

        以前「抓取失败」和「确实没数据」在界面上长得一样，现在跑完直接告诉你
        缺的是哪几类字段、缺多少行，要不要先登录再重跑一目了然。
        """
        rows = self.rows or []
        total = len(rows)
        if not total:
            return
        miss_img = miss_com = zero_sales = miss_link = miss_shop = 0
        for r in rows:
            if not str(r.get("主图") or "").strip():
                miss_img += 1
            if num(r.get("佣金比例")) <= 0:
                miss_com += 1
            if num(r.get("近7天销量")) <= 0:
                zero_sales += 1
            if not str(r.get("商品链接") or "").strip():
                miss_link += 1
            if not str(r.get("店铺") or "").strip():
                miss_shop += 1
        bad = miss_img + miss_com + zero_sales + miss_link + miss_shop
        # 这是采集质量的诊断信息，不是程序出错：最高只到 warn。
        # 以前缺字段过半就写 ERROR，日志里 158 条 ERROR 有 132 条是它，
        # 真正的故障全被淹了。
        level = "ok" if bad == 0 else "warn"
        self.log(
            f"数据自检（共 {total} 行）：缺主图 {miss_img}、缺佣金 {miss_com}、"
            f"7天销量为 0/缺 {zero_sales}、缺链接 {miss_link}、缺店铺 {miss_shop}。"
            + ("字段齐全。" if bad == 0 else "缺得多的先确认是否未登录或平台改版，再决定要不要重跑。"),
            level)

    def _log_eta(self, total: int) -> None:
        """每页跑完报一次「均摊 + 剩余还要多久」。

        用本轮已经跑出来的实测耗时推算，不用「经验值 8 秒」糊一个数字；
        样本不足 3 条就先不报，免得第一页偏慢把人吓着。
        """
        done = self.processed
        if done < 3:
            return
        elapsed = sum(self.stage_time.values())
        per = elapsed / done
        remain = max(0, int(total) - done)
        if remain <= 0:
            return
        self.log(f"进度预估：已跑 {done} 条，本轮均摊 {per:.1f}s/条；"
                 f"剩余约 {remain} 条 → 预计还需约 {remain * per / 60:.0f} 分钟（按本轮实测推算）。",
                 "info")

    def _log_run_summary(self) -> None:
        """跑完给一行「时间花在哪 + 采到什么/跳了多少」，事后可复盘不用猜。"""
        st = self.stage_time
        total = sum(st.values())
        if total <= 0:
            return
        self.log(
            "耗时拆解（秒）：详情 {detail:.1f} / 判定写库 {row:.1f} / 翻页 {page:.1f} / "
            "读表 {table:.1f} / 预取图 {prefetch:.1f} / 间隔等待 {gap:.1f} · 合计 {total:.1f}".format(
                detail=st["detail"], row=st["row"], page=st["page"], table=st["table"],
                prefetch=st["prefetch"], gap=st["gap"], total=total), "info")
        rows_n = len(self.rows)
        per = (total / rows_n) if rows_n else 0.0
        if getattr(self, "keep_all", True):
            self.log(
                f"本次产出 {rows_n} 条，全部入库（库内新增 {self.new_count}、更新 {self.update_count}，"
                f"单条均摊 {per:.1f}s）；只做标注不丢条：佣金偏低 {self.rejected_by_threshold}、"
                f"店铺价格带偏离 {self.rejected_by_shop}、本轮重复跳过 {self.dup_skipped}；失败 {self.failed_rows} 条。",
                "ok")
        else:
            self.log(
                f"本次产出 {rows_n} 条（库内新增 {self.new_count}、更新 {self.update_count}，"
                f"单条均摊 {per:.1f}s）；跳过：净利率不达标 {self.rejected_by_threshold}、"
                f"店铺适配不符 {self.rejected_by_shop}、本轮重复 {self.dup_skipped}；失败 {self.failed_rows} 条。",
                "ok")
        if getattr(self, "incomplete", ""):
            self.log(f"注意：本轮未采完（{self.incomplete}），"
                     f"覆盖到第 {self.produced or len(self.rows)} 名，后面名次需要重跑补齐。", "warn")

    @property
    def page_mode(self) -> bool:
        return bool(self.start_page or self.end_page)

    def _total_hint(self) -> int:
        if self.page_mode:
            first = self.start_page or 1
            last = self.end_page or first
            return max(1, (last - first + 1) * max(1, self.page_size))
        return max(1, self.end_rank - self.start_rank + 1)

    def _wait_if_paused(self) -> None:
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.2)

    def _attach_resume(self) -> None:
        """断点续采：同一口径上次没跑完就接着跑，不重复采已经拿到的那几名。

        只读不改：进度由界面写（record_run_progress），这里只负责把
        「上次跑到第几」翻译成「这次从第几名开始」。
        """
        try:
            last = selection_store.last_unfinished_run(
                self.platform, self.country, self.rank_type, self.category)
        except Exception as e:
            swallow.note("selection:_attach_resume", e)
            return
        if not last:
            self.log("续采：没有找到未完成的同口径运行，本次从头采。", "info")
            return
        done = int(last.get("done") or 0)
        if done <= 0:
            return
        self.resume_skip = done
        self.resume_run_id = str(last.get("run_id") or "")
        resumed_at = self.start_rank + done
        if resumed_at > self.end_rank:
            self.log(f"续采：上次已采到 {done} 条，起点 {self.start_rank} + {done} 已超过终点 "
                     f"{self.end_rank}，本次没有新名次可采。", "warn")
        else:
            self.log(f"续采：接上次 {self.resume_run_id}（{last.get('status')}，已采 {done} 条，"
                     f"开始于 {last.get('started_at')}），本次从第 {resumed_at} 名继续。", "ok")

    def _log_pref_sources(self) -> None:
        """本次未显式指定、由长期记忆偏好兜底的参数，启动时标注出来。"""
        src: List[str] = []
        if not str(self.cfg.get("country") or "").strip() and self.country:
            src.append(f"地区={self.country}")
        if not str(self.cfg.get("category") or "").strip() and self.category and self.category != "全部":
            src.append(f"类目={self.category}")
        if not str(self.cfg.get("rank_type") or "").strip() and self.rank_type:
            src.append(f"榜单={self.rank_type}")
        if src:
            self.log("以下参数来自长期记忆偏好：" + "、".join(src), "info")
        if self.min_commission > 0:
            self.log(f"佣金/利润下限：{self.min_commission:.1f}%（佣金已知且低于该值的商品将被跳过；佣金缺失不剔除）。", "info")
        if self.profit_enabled and self.min_margin > 0:
            self.log(f"估算净利率下限：{self.min_margin * 100:.1f}%（成本率假设估算，非真实采购价；"
                     "售价缺失的商品回落佣金口径，不按净利率剔除）。", "info")
        elif not self.profit_enabled:
            self.log("估算净利率过滤未启用：批量筛选仍按佣金代理口径；可在 config.json 的 profit 段开启。", "info")
        try:
            from . import shop_baseline
            self.log(shop_baseline.describe(self.shop_profile),
                     "info" if self.shop_profile.get("ok") else "warn")
            if self.shop_profile.get("ok") and self.price_from_shop:
                self.log("价格带取自真实店铺客单价，可在选品页手动覆盖；严格模式（shop_strict）"
                         "会把离客单价 0.3–3 倍以外的品直接跳过。", "info")
        except Exception as e:
            swallow.note("selection:shop_log", e)

    # ---------- 主流程 ----------
    def run(self) -> None:
        total = self._total_hint()
        try:
            swallow.reset()
        except Exception as e:
            swallow.note("run:804", e)
        self.log(f"流水线启动：{self.meta.get('name')} / {self.rank_type} / {self.country} / {self.category}")
        self._log_pref_sources()
        if self.dry_run:
            self.log("空跑模式（dry_run）：解析、判定、利润照常算，但一条都不写库；"
                     "确认效果没问题再关掉空跑重跑。", "warn")
        if self.max_seconds:
            self.log(f"总时长闸门：跑满 {self.max_seconds} 秒自动停止（已采的保留）。", "info")
        if self._bool_cfg("resume"):
            self._attach_resume()
        if self.page_mode:
            self.log(f"按页跑：第 {self.start_page or 1}–{self.end_page or self.start_page or 1} 页；"
                     "按页面实际行数换算名次，不先翻前面的页。")
        else:
            self.log(f"名次 {self.start_rank}–{self.end_rank}，共 {total} 条；严格逐条，不并发、不跳过。")
        self.progress(0, total, "准备中")
        api_done = False
        if self.platform == "fastmoss" and self.use_api:
            try:
                self._run_api()
                api_done = True
            except Exception as exc:
                self.log(f"额度模式不可用：{exc}；自动切到网页流水线。", "warn")
                self.emit({"type": "quota_fallback", "reason": str(exc)})
        try:
            stop_run_watch = self._arm_run_watchdog()
            try:
                if not api_done:
                    self._run_browser()
            finally:
                stop_run_watch()
        except Exception as exc:
            friendly = self.friendly_error(exc)
            self.log(f"流水线中止：{friendly}", "error")
            self.emit({"type": "error", "text": friendly})
        finally:
            self.close_store()
            self._flush_decisions()
            self._discard_temp_shot()
            # 跑完结算：哪些异常被忽略了，直接影响数据完整性，必须在日志里点名
            try:
                lines = swallow.summary()
                for line in lines:
                    self.log(line, "warn")
                if lines:
                    path = swallow.dump("selection:%s" % self.platform)
                    if path:
                        self.log(f"异常账本已写入 {path}", "info")
                    self.emit({"type": "swallowed", "count": len(swallow.items()),
                               "items": swallow.items()[:20]})
                # 分级告警：可重试的记一笔就够，"需人工/致命"必须顶到界面上去，
                # 否则还是"屏幕上一个字都不显示"。
                alerts = swallow.alert_lines()
                if alerts:
                    self.log("本轮有需要人工确认的问题：" + "；".join(alerts[:5]), "error")
                    self.emit({"type": "error", "level": "manual",
                               "text": "；".join(alerts[:5]),
                               "replay": swallow.replay_hint(swallow.items()[0]["where"])})
            except Exception as e:
                swallow.note("run.finally", e, level=swallow.MANUAL)
            self.emit({"type": "done", "rows": self.rows, "count": len(self.rows),
                       "new": self.new_count, "updated": self.update_count})

    def _run_api(self) -> None:
        key = fastmoss_api.load_key()
        if not key:
            raise RuntimeError("未配置 FastMoss API Key")
        if self.rank_type not in (self.meta.get("api_rank_types") or ["销量榜", "新品榜"]):
            raise RuntimeError(f"FastMoss API 只支持销量榜/新品榜，当前“{self.rank_type}”改走网页流水线")
        region = self._country_code()
        if region == "":
            raise RuntimeError("FastMoss API 缺少明确国家 code，已中止；不会用 MY 兜底。")
        category_id = ""
        cat_path = [str(x) for x in (self.category1, self.category2, self.category3)
                    if str(x or "").strip() and str(x).strip() not in ("全部", "全站")]
        if not cat_path and self.category and self.category != "全部":
            cat_path = [self.category]
        if cat_path:
            cats = fastmoss_api.fetch_categories(region, key=key).get("categories") or []
            target = cat_path[-1]
            category_id = next((c["id"] for c in cats if str(c.get("name")) == target), "")
            if not category_id:
                # 不能静默丢掉类目过滤，否则会把别的类目商品混进来。
                raise RuntimeError(f"API 类目树里没找到“{target}”，改走网页类目筛选")
        pagesize = 100
        start_page = (self.start_rank - 1) // pagesize + 1
        end_page = (self.end_rank - 1) // pagesize + 1
        ranked: List[tuple[int, Dict[str, Any]]] = []
        for page in range(start_page, end_page + 1):
            if self.stopped():
                break
            self._wait_if_paused()
            self.log(f"API 拉取第 {page} 页（每页 {pagesize}）")
            data = fastmoss_api.rank_products(
                self.rank_type, region=region, category_id=category_id,
                pagesize=pagesize, page=page,
                date_start=str(self.cfg.get("date_start") or ""),
                date_end=str(self.cfg.get("date_end") or ""),
                key=key,
            )
            products = data.get("products") or []
            # 关键：按“页偏移”编号，不能把多页拼成一个列表再从 1 重排。
            # 空页/短页/限流时，后续页仍然保留真实名次，不会前移。
            for idx, p in enumerate(products, 1):
                rank = (page - 1) * pagesize + idx
                if self.start_rank <= rank <= self.end_rank:
                    ranked.append((rank, p))
            self.progress(min(len(ranked), self.end_rank - self.start_rank + 1),
                          self.end_rank - self.start_rank + 1, f"API 第 {page} 页")
        # 先完整拉完再写库，避免 API 半途失败后网页重跑产生本次重复行。
        if not ranked:
            raise RuntimeError("FastMoss API 没返回商品（可能额度、类目或日期无数据）")
        for rank, p in ranked:
            if self.stopped():
                break
            self._wait_if_paused()
            raw = {
                "排名": rank, "平台": "FastMoss", "榜单": self.rank_type,
                "国家/地区": self.country, "商品ID": p.get("商品ID"),
                "标题": p.get("标题"), "店铺": p.get("店铺"), "类目": p.get("类目"),
                "售价下限": p.get("售价数值"), "售价上限": p.get("售价数值"),
                "币种": "MYR" if region == "MY" else "",
                "近7天销量": p.get("近7天销量"), "近7天销售额": p.get("近7天销售额"),
                "总销量": p.get("总销量"), "总销售额": p.get("总销售额"),
                "佣金比例": p.get("佣金比例"), "关联达人": p.get("关联达人数"),
                "商品链接": p.get("商品链接"), "TikTok链接": p.get("TikTok链接"),
                "采集方式": "FastMoss API",
                "运费": "", "商品卡占比": "", "视频占比": "", "直播占比": "",
                "7天数据来源": "API",
                "销量口径": "API近7天",
                "数据可信度": ("高" if (num(p.get("近7天销量")) > 0 and p.get("商品ID"))
                              else ("中" if p.get("商品ID") else "低")),
            }
            try:
                self._add_row(raw)
            except Exception as exc:
                self.log(f"API 第 {rank} 名入库失败，已跳过该条：{exc}", "warn")
            time.sleep(0.05)
        self.log(f"额度模式完成，{len(self.rows)} 条。", "ok")

    # ---------- 页面巡检 / 榜单校验 ----------
    def _ensure_vision(self) -> None:
        """视觉模型链路已断：不再构造本地 LLM/OCR，句柄恒 None。

        截图兜底仍在 _vision_recheck 内做规则阻断判断；OCR / VL 二级复核跳过。
        """
        if self._vision_tried:
            return
        self._vision_tried = True
        self._llm = None
        self._ocr = None

    def _ensure_brain(self) -> Optional[SelectionBrain]:
        """惰性构造选品大脑；模型未配置/禁用 lite-pro/不可用都返回 None，主流程走规则。"""
        if self._brain_tried:
            return self._brain
        self._brain_tried = True
        try:
            if "llm" not in self.cfg:
                from .config import load_config
                self.cfg.setdefault("llm", (load_config().get("llm")))
            self._brain = SelectionBrain(self.cfg)
            if not self._brain.available:
                self.log(f"选品大脑未启用（{self._brain.last_status}），本次按规则解析；"
                         "页面改版缺字段时不会自动语义补全。", "info")
        except Exception as e:  # noqa: BLE001
            self._brain = None
            self.log(f"选品大脑初始化失败，已降级规则解析：{e}", "warn")
        return self._brain

    def _ensure_rules(self) -> Any:
        """惰性加载自适应规则库，并缓存当前生效的表头别名。"""
        if self._rules_tried:
            return self._rules
        self._rules_tried = True
        try:
            self._rules = get_rules()
            self._aliases = self._rules.aliases(self.platform)
        except Exception as e:  # noqa: BLE001
            self._rules = None
            self._aliases = {}
            self.log(f"自适应规则库加载失败，按内置别名解析：{e}", "warn")
        return self._rules

    def _adapt_first_screen(self, table: Dict[str, Any]) -> None:
        """首屏自愈：套用上轮别名；对比基线判断改版；命中率低时大脑反推映射并回跑采纳。"""
        rules = self._ensure_rules()
        heads = table.get("heads") or []
        rows = table.get("rows") or []
        if rules is None or not heads:
            return
        cmp = rules.compare_baseline(self.platform, heads)
        if cmp.get("changed"):
            self.log(f"页面表头与上次基线偏离 {float(cmp.get('ratio') or 0):.0%}，疑似改版："
                     f"新增 {cmp.get('added')}，消失 {cmp.get('removed')}。", "warn")
        sample = [list(r.get("cells") or []) for r in rows[:5]]
        from .selection_adaptive import evaluate
        base_eval = evaluate(self.platform, heads, sample, aliases=self._aliases)
        brain = self._ensure_brain()
        if brain is not None and sample and base_eval["rate"] < 0.5:
            prop = brain.propose_head_mapping(heads, sample, self.platform)
            if prop.get("mapping"):
                rep = rules.propose(self.platform, prop["mapping"],
                                    float(prop.get("confidence") or 0.6),
                                    heads, sample, sample="; ".join(heads))
                if rep.get("accepted"):
                    self._aliases = rules.aliases(self.platform)
                    rules.mark_healed(self.platform)
                    self.log(f"自适应规则已更新：{rep.get('reason')}", "ok")
                else:
                    self.log(f"大脑表头建议未通过回跑校验：{rep.get('reason')}", "info")
        if rows:
            rules.record_success(self.platform, heads)

    def _diagnose_empty(self, heads: List[str]) -> Dict[str, Any]:
        """首屏读不到行时，让大脑判断是登录墙/空榜/验证码/改版；失败返回 unknown。"""
        brain = self._ensure_brain()
        try:
            text = browser().text(limit=6000).get("text") or ""
        except Exception:
            text = ""
        if brain is None:
            return {"verdict": "unknown", "layout": "", "candidate_heads": heads,
                    "suggestion": "大脑不可用，按规则结果为准", "confidence": 0.0}
        try:
            return brain.diagnose(text, self.platform, heads, 0)
        except Exception as e:  # noqa: BLE001
            self.log(f"页面改版诊断失败：{e}", "warn")
            return {"verdict": "unknown", "layout": "", "candidate_heads": heads,
                    "suggestion": "", "confidence": 0.0}

    def _vision_recheck(self, reason: str) -> None:
        """DOM/文本读不到时的截图兜底：OCR 规则为主，VL 是/否二级确认。

        看到榜单内容 → 记告警继续；命中登录墙/验证/空榜/权限 → 按人话中止；
        都判不出 → 保守中止并提示人工看截图。兜底本身失败不掩盖原始原因。
        """
        self._ensure_vision()
        rt = ROOT / "runtime"
        rt.mkdir(parents=True, exist_ok=True)
        shot = rt / "browser_shot.png"
        img = None
        try:
            browser().screenshot(str(shot))
            from PIL import Image
            if shot.exists():
                img = Image.open(shot).convert("RGB")
        except Exception as e:
            self.log(f"视觉兜底截图失败：{e}", "warn")

        ocr_text = ""
        if img is not None and self._ocr is not None:
            try:
                ocr_text = self._ocr.read_text(img)
            except Exception as e:
                self.log(f"OCR 复核失败：{e}", "warn")

        def _blocked(text: str) -> str:
            return _block_message(text)

        # 一级：本地 OCR 规则判断（离线、不依赖模型服务）。
        if ocr_text.strip():
            block = _blocked(ocr_text)
            if block:
                raise RuntimeError(block)
            if any(h in ocr_text.lower() for h in _LIST_HINTS):
                self.log("视觉兜底：DOM 未读到表头，但截图 OCR 识别到榜单内容，继续尝试采集。", "warn")
                return
            # OCR 有文字但既不像榜单也不像阻断：落到 VL 二级。

        # 二级：本地 VL 是/否确认（OCR 不可用/为空/判不出时）。
        if img is not None and self._llm is not None:
            try:
                ok = self._llm.ask_yes_no(
                    img, "截图里是否显示一个可浏览的商品榜单表格，包含商品名、价格、销量或销售额等列？")
                if ok:
                    self.log("视觉兜底：模型确认截图里是商品榜单，DOM 结构可能已改版，继续尝试采集。", "warn")
                    return
                raise RuntimeError("视觉兜底：模型判断当前页面不是可浏览的商品榜单；请刷新页面或核对平台状态。")
            except RuntimeError:
                raise
            except Exception as e:
                self.log(f"VL 复核失败：{e}", "warn")

        # 都判不出：保守中止，保留原始原因。
        raise RuntimeError(f"{reason}；截图兜底也未能确认页面状态，请人工查看内置浏览器后重跑。")

    def _inspect_page(self) -> None:
        """开跑前先上前看页面：加载、表头、阻断提示。通过才放行采集。"""
        b = browser()
        res = _safe_eval(b, _JS_PREFLIGHT, {}) or {}
        if not res:
            self._vision_recheck("读不到页面状态，可能浏览器卡住或页面被拦截")
            return
        ready = str(res.get("ready") or "")
        text_len = int(res.get("textLen") or 0)
        heads = res.get("heads") or []
        blocked = res.get("blocked") or []
        if ready != "complete" or text_len < 120:
            self._vision_recheck("页面尚未加载完成或正文为空；请检查网络或平台是否卡住")
            return
        if not heads:
            self._vision_recheck("没读到榜单表头，表格可能未渲染或页面已改版")
            return
        norm_heads = [self._norm_text(h) for h in heads]
        spec = _REQUIRED_HEADS.get(self.platform, _REQUIRED_HEADS["fastmoss"])
        missing = [m for m in spec["must"] if not any(m in h for h in norm_heads)]
        if missing:
            self.log(f"页面巡检：未找到预期表头 {missing}（当前：{heads}），可能是页面改版或未登录。", "warn")
        if blocked:
            self.log(f"页面巡检：检测到页面提示「{('、'.join(blocked))}」，可能是登录墙/空榜/验证弹窗。", "warn")
        # 眼睛：记住这次的表头长什么样，跟上一轮比。界面改版（多一列/改名/换位置）
        # 不会提前通知，按位置读就会整体错一格，这里必须留痕。
        try:
            seen = page_eye.remember(self.platform, heads)
            if seen.get("changed"):
                self.log(f"页面结构有变化：{page_eye.describe(seen)}。"
                         "关键列还在就继续采，读到的可疑值会被置空并标注。", "warn")
                self.structure_changed = page_eye.describe(seen)
            else:
                self.log(f"页面结构核对：{page_eye.describe(seen)}（{len(heads)} 列）。", "ok")
        except Exception as e:  # noqa: BLE001
            swallow.note("_inspect_page:page_eye", e)
        self.log(f"页面巡检通过：表头 {len(heads)} 列，当前 {res.get('rowCount')} 行；"
                 f"{'、'.join(heads)}", "ok")

    def _audit_table(self, heads: List[str], rows: List[Dict[str, Any]]) -> None:
        """整页行列对齐 + 数值形态前置校验。样本多数异常才中止，个别存疑只标记。"""
        if not heads or not rows:
            return
        norm_heads = [self._norm_text(h) for h in heads]
        spec = _REQUIRED_HEADS.get(self.platform, _REQUIRED_HEADS["fastmoss"])
        placeholder = {"", "-", "--", "—", "－", "n/a", "N/A", "null"}
        num_idx = [i for i, h in enumerate(norm_heads)
                   if "环比" not in h and any(k in h for k in spec["numeric"])]
        sample = rows[:10]
        issues = 0
        for item in sample:
            cells = item.get("cells") or []
            if len(cells) < len(heads) - 1:
                issues += 1
                continue
            for i in num_idx:
                if i < len(cells):
                    txt = str(cells[i] or "").strip()
                    if txt in placeholder:
                        continue
                    if num(txt) == 0.0 and pct(txt) == 0.0:
                        issues += 1
        bad_ratio = issues / max(1, len(sample))
        if bad_ratio >= 0.5:
            raise RuntimeError(
                f"榜单行列对齐/数值校验异常：{issues}/{len(sample)} 个样本行疑似串行或数值错乱，"
                "已中止以避免采错数据；请刷新页面或核对平台是否改版。")
        if issues:
            self.log(f"榜单校验：{issues} 个样本行数值形态存疑，将在对应行标记可信度。", "warn")
        else:
            self.log("榜单校验：表头与行列对齐，销量/销售额等数值列形态正常。", "ok")

    # ---------- 网页 ----------
    def _run_browser(self) -> None:
        b = browser()
        url = self._page_url()
        self.log(f"打开榜单：{url}")
        # 详情页/榜单页最长等待从 30 秒改成可配（默认 20）：卡住时不再干等满。
        st = b.open(url, wait=self.detail_wait)
        win = (st or {}).get("window") or {}
        if not (st or {}).get("ok"):
            # 郑和是 SPA：首开常超过一次等待（返回 ok=false + 错误「页面加载超时」，
            # 但地址已经跳过去了）。这种情况再给一次机会，不能一次超时判死整轮。
            win0 = ((st or {}).get("state") or {}).get("window") or {}
            landed = str(win0.get("url") or "").startswith(url.split("?")[0])
            if landed:
                self.log("榜单页首次加载超时，但地址已到位，再等一轮。", "warn")
                st = b.open(url, wait=self.detail_wait)
                win = (st or {}).get("window") or {}
        if not (st or {}).get("ok"):
            if getattr(self, "_aborted", False):
                raise RuntimeError(f"内置浏览器无响应：榜单页 {int(self.stall_timeout)} 秒没能打开，"
                                   "已强制重启浏览器，本轮中止。")
            raise RuntimeError("内置浏览器打不开榜单页")
        try:
            wait_text = "商品类目" if self.platform == "zhenghe" else "商品分类"
            b.wait_for(text=wait_text, timeout=20)
            row_sel = ("table tbody tr, li a[href], [class*='card'] a[href], [class*='item'] a[href]"
                       if self.platform == "feigua" else "table tbody tr")
            b.wait_for(selector=row_sel, timeout=20)
        except Exception as e:
            swallow.note("_run_browser:1146", e)
        time.sleep(1.2)
        self._inspect_page()
        if win.get("guest") and self.platform == "fastmoss":
            self.list_only = True
            self.log("FastMoss 当前未登录：只采榜单行（标题/价格/销量/佣金），详情和主图跳过；"
                     "登录后重跑可补全。不会因为未登录整条流水线中止。", "warn")
            self._notify_login("FastMoss 当前未登录：仅采榜单行，详情与主图跳过；登录后重跑可补全。")
        if self.platform == "zhenghe" and self._zhenghe_needs_login():
            self.list_only = True
            self.log("郑和当前未登录。榜单行仍可采，详情页会跳过；登录后重跑即可拿全字段。", "warn")
            self._notify_login("郑和当前未登录：榜单行仍可采，详情页跳过；登录后重跑拿全字段。")
        if self.platform == "feigua" and self._feigua_needs_login():
            self.list_only = True
            self.log("飞瓜数据当前未登录。榜单行仍可采，详情页会跳过；登录后重跑即可拿全字段。", "warn")
            self._notify_login("飞瓜数据当前未登录：榜单行仍可采，详情页跳过；登录后重跑拿全字段。")

        self._apply_page_filters()
        time.sleep(1.5)
        first = self._read_table()
        # 郑和切周期/切榜后首屏常只渲染 10 行，剩下 10 行稍后才补上；
        # 按 10 行算 page_size 会让「第 N 名」换算出的页码整体错位。
        if (self.platform == "zhenghe" and first.get("rows")
                and len(first["rows"]) < 20):
            time.sleep(1.3)
            again = self._read_table()
            if len(again.get("rows") or []) > len(first["rows"]):
                first = again
        if not first.get("rows"):
            diag = self._diagnose_empty(first.get("heads") or [])
            hint = diag.get("suggestion") or ""
            verdict = diag.get("verdict") or "unknown"
            rules = self._ensure_rules()
            if rules is not None:
                rules.record_fail(self.platform, first.get("heads") or [], verdict, hint)
            msg = "筛选后没有读到榜单行；请确认账号状态或页面是否为空"
            if hint:
                msg += f"。AI 页面诊断（{verdict}）：{hint}"
            raise RuntimeError(msg)
        self._adapt_first_screen(first)
        self._audit_table(first.get("heads") or [], first["rows"])
        self.page_size = max(1, len(first["rows"]))
        self.log(f"榜单每页 {self.page_size} 行，开始按名次逐条进入详情。")
        total = self._total_hint()
        self.progress(0, total, "开始采集")
        # 间隔与总量在循环外算一次：原来每行都重新解析配置、重算 total，
        # 行数上千时是纯浪费（也解释了进度条为什么会跳）。
        try:
            interval = float(self.cfg.get("interval") or 0.9)
        except (TypeError, ValueError):
            interval = 0.9
        interval = min(10.0, max(0.2, interval))

        # 按页模式直接打开用户填的页；按名次模式按起点换算页码。
        start_page = self.start_page or ((self.start_rank - 1) // self.page_size + 1)
        max_page = self.end_page or ((self.end_rank - 1) // self.page_size + 1)
        page = start_page
        # 用页码而不是“已采条数”控制循环：起点 500 时只读第 50 页，不会继续翻空页。
        while page <= max_page and not self.stopped():
            t_page = time.perf_counter()
            if page > 1:
                if not self._goto_page(page):
                    self.stage_time["page"] += time.perf_counter() - t_page
                    self.incomplete = f"第 {page} 页翻页失败"
                    self.log(f"翻到第 {page} 页失败，停止。已采的 {len(self.rows)} 条已保留，"
                             "但本轮覆盖名次不完整（会写进本次运行记录）。", "error")
                    break
            self.stage_time["page"] += time.perf_counter() - t_page
            t_tab = time.perf_counter()
            table = self._read_table()
            self.stage_time["table"] += time.perf_counter() - t_tab
            rows = table.get("rows") or []
            heads = table.get("heads") or []
            if not rows:
                self.log(f"第 {page} 页没有数据，停止。", "warn")
                break
            self._audit_table(heads, rows)
            base_rank = (page - 1) * self.page_size
            # 先把本页商品图并发拉到本地：原来每条 curl 串行，100 张图是纯排队，
            # 现在 4 路并行，详情阶段取图基本命中本地缓存。
            t_pre = time.perf_counter()
            self._prefetch_images(rows, base_rank)
            self.stage_time["prefetch"] += time.perf_counter() - t_pre
            for idx, item in enumerate(rows):
                if self.stopped():
                    break
                # 整轮兜底已判定卡死：不再进入下一条，本轮按中止收尾。
                if getattr(self, "_aborted", False):
                    break
                # 总时长闸门：到了上限就收工，把已采的留着并标记未采完，而不是硬跑到底。
                if self.max_seconds and (time.perf_counter() - self._t_start) >= self.max_seconds:
                    self.incomplete = f"已达总时长上限 {self.max_seconds} 秒"
                    self.log(f"已跑满 {self.max_seconds} 秒，按设定停止；"
                             f"已采的 {len(self.rows)} 条保留，本轮覆盖名次不完整。", "warn")
                    break
                rank = base_rank + idx + 1
                if rank < self.start_rank:
                    continue
                if rank > self.end_rank:
                    break
                # 断点续采：上次跑到第 N 名，这次直接从 N+1 开始，不重复跑已采部分。
                if self.resume_skip and rank < self.start_rank + self.resume_skip:
                    continue
                self._wait_if_paused()
                row_start = time.perf_counter()
                stop_watch = self._arm_detail_watchdog(rank)
                try:
                    t1 = time.perf_counter()
                    detail = self._capture_one(idx, item, heads, rank)
                    self.stage_time["detail"] += time.perf_counter() - t1
                    t1 = time.perf_counter()
                    self._add_row(detail)
                    self.stage_time["row"] += time.perf_counter() - t1
                except Exception as exc:
                    # 单条解析/归一化/写库异常不能中断整页采集；记 warn 跳过该条继续下一条。
                    self.failed_rows += 1
                    self._note_decision("失败", f"{type(exc).__name__}: {exc}", rank,
                                        str(item.get("title") or ""))
                    self.log(f"第 {rank} 名采集失败，已跳过该条：{exc}", "warn")
                finally:
                    stop_watch()
                self.processed += 1
                # 进度事件做节流：原来每行都推一次 progress（还带着重复算的 total），
                # 界面上就是事件风暴。行事件（row）仍逐条推，不影响表格逐行出现。
                if self._progress_due():
                    self.emit({"type": "progress", "done": self.processed,
                               "total": total, "text": f"第 {rank} 名",
                               "dup": self.dup_skipped})
                # interval 是「最小间隔」而不是「额外再睡一段」：
                # 详情本身已经花了几秒时，这里直接进入下一条，不再白等 0.9 秒。
                gap = interval - (time.perf_counter() - row_start)
                if gap > 0.01:
                    self.stage_time["gap"] += gap
                    time.sleep(gap)
            if self.incomplete:
                # 总时长闸门/翻页失败/整轮兜底都会设 incomplete，别继续翻下一页。
                break
            if getattr(self, "_aborted", False):
                break
            page += 1
            self._log_eta(total)
        if getattr(self, "_aborted", False) and not self.rows:
            raise RuntimeError("内置浏览器无响应，本轮已中止（榜单页没能打开）")
        self._audit_rows()
        self._log_run_summary()
        self.log(f"网页流水线完成，{len(self.rows)} 条。", "ok")

    def _arm_run_watchdog(self):
        """整轮「无进展」兜底：连续 stall_timeout 秒既没日志也没进度，就判卡死。

        详情看门狗只管单条详情；实测还有一种更糟的形态：点「开始选品」后
        「打开榜单」这一句之后 3 分钟零日志，内置浏览器命令锁被占死，
        连外部调用都超时，界面上一直「正在采集」。这里补一个整轮级上限：
        到点记 error 日志、强制结束浏览器宿主（taskkill，不走命令锁）、
        置 _aborted 让行循环退出，本轮按「中止」收尾而不是假装还在跑。
        """
        import threading

        self._hb = time.time()
        stop = threading.Event()
        limit = float(self.stall_timeout or 90)

        def _watch() -> None:
            while not stop.wait(5.0):
                idle = time.time() - getattr(self, "_hb", time.time())
                if idle < limit:
                    continue
                self._aborted = True
                self.incomplete = f"连续 {int(limit)} 秒没有任何进展，判为卡死"
                self.log(f"连续 {int(idle)} 秒没有任何进展（既没日志也没进度），判为卡死："
                         "强制结束后台浏览器，本轮中止，已采到的保留。", "error")
                self._note_decision("失败", "整轮无进展，判定内置浏览器卡死", 0, "")
                try:
                    browser().close()
                except Exception as exc:  # noqa: BLE001
                    swallow.note("run_watchdog:close", exc)
                return

        threading.Thread(target=_watch, name="run-watchdog", daemon=True).start()
        return stop.set

    def _arm_detail_watchdog(self, rank: int, budget: Optional[float] = None):
        """单条详情给一个硬上限：到点还没回来，就把卡住的指令顶回来。

        以前详情页白屏/宿主假死时，指令一直挂着，整轮既不报错也不推进，
        界面上就是永远「正在采集」（实测有一轮 12 分钟零进展、外部也调不动）。
        这里只做两件事：记一条错误日志 + 关掉内置浏览器让阻塞的调用立刻返回；
        下一行开头会自动把浏览器重新拉起来，不会把整轮带死。
        """
        import threading

        if budget is None:
            # 硬兜底：软超时（7+刷新+7）走完最多约 15 秒，这里给 30 秒，
            # 只在浏览器调用本身挂死（连 text 都不返回）时才会先到点。
            budget = max(30.0, float(self.detail_grace or 7) * 2 + 16.0)
        done = threading.Event()
        self._wd_tripped = getattr(self, "_wd_tripped", 0)

        def _fire() -> None:
            if done.wait(budget):
                return
            self._wd_tripped += 1
            self.log(f"第 {rank} 名详情超过 {int(budget)} 秒没有任何返回，先当它卡死："
                     "已把这个标签关掉、继续下一条（本条记失败）。", "error")
            self._note_decision("失败", "详情超时，判为内置浏览器卡死", rank, "")
            try:
                browser().close()
            except Exception as exc:  # noqa: BLE001
                swallow.note("watchdog:close-browser", exc)

        threading.Thread(target=_fire, name="detail-watchdog", daemon=True).start()
        return done.set

    def _detail_text_grace(self, b: Any, rank: int, url: str, need: str,
                           keys: Tuple[str, ...] = ("商品详情", "商品信息", "总GMV",
                                                    "数据总览", "佣金率"),
                           min_len: int = 200) -> str:
        """详情页取正文：等 7 秒没内容就刷新，再等 7 秒还没有就判「详情超时」。

        卡死那轮的真实形态是：详情页白屏，`wait_for` 每次吃满超时、失败路径又不
        打日志，十条下来十几分钟零进展，界面一直「正在采集」。这里把节奏钉死：
        7 秒 → 刷新 → 7 秒 → 记一条「详情超时」并返回空串（调用方按失败处理），
        单条最坏约 15 秒，不会再出现「看不出在干什么」的长静默。
        """
        budget = float(self.detail_grace or 7)
        for attempt in (1, 2):
            try:
                if need:
                    b.wait_for(text=need, timeout=budget)
            except Exception as e:  # noqa: BLE001
                swallow.note("detail_grace:wait", e)
            try:
                text = b.text(limit=22000).get("text") or ""
            except Exception as e:  # noqa: BLE001
                swallow.note("detail_grace:text", e)
                text = ""
            if len(text) >= min_len and any(k in text for k in keys):
                return text
            if attempt == 1:
                self.log(f"第 {rank} 名详情等 {int(budget)} 秒还没内容，刷新一次再等 "
                         f"{int(budget)} 秒。", "info")
                reloaded = False
                try:
                    b.call("reload", {}, timeout=10)
                    reloaded = True
                except Exception as e:  # noqa: BLE001
                    swallow.note("detail_grace:reload", e)
                if not reloaded and url:
                    try:
                        b.open(url, wait=min(budget, 6))
                    except Exception as e:  # noqa: BLE001
                        swallow.note("detail_grace:reopen", e)
                _settle(b, 0.6)
        self.log(f"第 {rank} 名详情超时：刷新后再等 {int(budget)} 秒仍没内容，跳过该条。",
                 "error")
        self._note_decision("失败", f"详情超时（{int(budget)} 秒 + 刷新 + {int(budget)} 秒仍无内容）",
                            rank, "")
        return ""

    def _page_url(self) -> str:
        path = str(self.meta.get("rank_paths", {}).get(self.rank_type) or "")
        if self.platform == "fastmoss":
            code = self._country_code()
            if not code:
                raise RuntimeError("FastMoss 缺少明确国家 code，已中止；不会用 MY 兜底。")
            sep = "&" if "?" in path else "?"
            return f"{FASTMOSS_BASE}{path}{sep}region={code}"
        if self.platform == "feigua":
            sub_path = FEIGUA_SUB_RANK_PATHS.get(self.sub_rank or "")
            if sub_path and self.sub_rank not in ("全部", ""):
                return FEIGUA_BASE + sub_path
            if path.startswith("http"):
                return path
            return FEIGUA_BASE + (path or "/home/Product")
        return f"{ZHENGHE_BASE}{path or '/product/sales'}"

    def _country_code(self) -> str:
        for name, code in self.meta.get("countries", []):
            if name == self.country:
                return code
        return ""

    def _notify_login(self, msg: str) -> None:
        """检测到未登录时弹非模态浮层提示（不中止流程）；壳未就绪则静默跳过。"""
        try:
            from . import web_shell
            web_shell.notify(msg)
        except Exception as e:
            swallow.note("selection_pipeline.notify_login", e)

    def _zhenghe_needs_login(self) -> bool:
        try:
            text = (browser().text(limit=4000).get("text") or "")
        except Exception as e:
            swallow.note("_zhenghe_needs_login:1254", e)
            return False
        # 「个人版」只有在登录后才出现；有这个就不要因为页头残留的「注册 / 登录」
        # 字样把整轮降级成只采榜单行（详情/主图全丢）。
        if "个人版" in text:
            return False
        return "注册 / 登录" in text or "注册/登录" in text

    def _feigua_needs_login(self) -> bool:
        try:
            text = (browser().text(limit=4000).get("text") or "")
        except Exception as e:
            swallow.note("_feigua_needs_login:1261", e)
            return False
        return ("注册 / 登录" in text or "注册/登录" in text or "请先登录" in text
                or "开通会员" in text)

    def _apply_page_filters(self) -> None:
        b = browser()
        if self.platform == "zhenghe":
            period = str(self.cfg.get("period") or "")
            if period:
                r = _safe_eval(b, _js(_JS_RANK_PERIOD, value=period), {})
                self.log(f"榜单周期：{period} {'已切换' if r else '切换失败'}", "info" if r else "warn")
                time.sleep(1.2)
        cat_title = "商品类目" if self.platform == "zhenghe" else "商品分类"
        if self.platform == "feigua":
            self.log("国内抖音榜单，不做国家/地区筛选。")
            # 飞瓜榜单/成交渠道的真实深链需会员态复测回填；未配置直达路径时明确告知，
            # 避免用户以为所选榜单/渠道已经生效。
            rank_path = str(self.meta.get("rank_paths", {}).get(self.rank_type) or "")
            if not rank_path:
                self.log(f"所选榜单「{self.rank_type}」尚未配置直达链接，已进入商品库首页；"
                         "请在内置浏览器页面内点选对应榜单后再采。", "warn")
        elif self.country and self.country not in ("全球", "全部"):
            # 榜单地址本来就带 region=XX（站点按地址参数过滤）。
            # 新版页面把筛选栏挪走/改结构后，硬点"国家/地区"会整条流水线中止；
            # 所以先按表格国家列核对，核对通过就不再点 UI。
            if self.platform == "fastmoss" and self._url_region_matches():
                ok, detail = self._verify_country_column(self.country)
                code = self._country_code()
                if ok:
                    self.log(f"国家/地区 → {self.country} 已生效（榜单地址带 region={code}，"
                             f"表格国家列核对一致：{detail}）")
                elif detail.startswith("SKIP"):
                    self.log(f"国家/地区 → {self.country}：榜单地址带 region={code}，"
                             "页面没有国家列可核对，按地址参数采信。")
                else:
                    self.log(f"榜单地址带 region={code} 但表格国家列核对不一致（{detail}），"
                             "回退点选筛选。", "warn")
                    self._apply_filter("国家/地区", self.country)
            else:
                self._apply_filter("国家/地区", self.country)
        else:
            self.log("国家/地区：全球/全部，不点筛选，直接采全量。")
        # 类目逐级：一级 → 二级 → 三级逐一点选；点不中的级别退回上一级，并在口径里标注。
        cat_path = [str(x) for x in (self.category1, self.category2, self.category3)
                    if str(x or "").strip() and str(x).strip() not in ("全部", "全站")]
        if not cat_path and self.category and self.category not in ("全部", "全站"):
            cat_path = [self.category]
        if cat_path:
            applied: List[str] = []
            for node in cat_path:
                try:
                    self._apply_filter(cat_title, node)
                    applied.append(node)
                except RuntimeError as exc:
                    # 细分是人工猜的词，页面没有该标签时不能硬中止，也不能假装筛成功。
                    if applied:
                        self.log(f"细分类目“{node}”页面不支持，退回“{applied[-1]}”：{exc}", "warn")
                        self.applied_category = applied[-1]
                        self.fallback_kind = "parent"
                    else:
                        self.log(f"一级类目“{node}”页面不支持，按全量处理：{exc}", "warn")
                        self.applied_category = "全部"
                        self.fallback_kind = "all"
                    self.filter_fallback = True
                    break
            else:
                self.applied_category = applied[-1]
        else:
            self.log(f"{cat_title}：全部，不点筛选。")

        if self.platform == "feigua" and self.sub_rank and self.sub_rank not in ("全部", ""):
            self.log(f"飞瓜成交渠道：{self.sub_rank}（渠道路由待会员态复测，当前按全量渠道采集）。", "warn")

        if self.platform == "fastmoss":
            shop_type = str(self.cfg.get("shop_type") or "全部")
            if shop_type and shop_type != "全部":
                self._apply_filter("店铺类型", shop_type)
            # 上架时间写完后必须读回校验；失败就中止，不能让用户以为已经按日期过滤。
            for which, key, label in (("start", "date_start", "开始"), ("end", "date_end", "结束")):
                val = str(self.cfg.get(key) or "")
                if not val:
                    continue
                r = _safe_eval(b, _js(_JS_SET_DATE, which=which, value=val), {})
                time.sleep(0.8)
                readback = str(_safe_eval(b, _js(_JS_GET_DATE, which=which), "") or "")
                norm_val = val.replace("/", "-").replace(".", "-").strip()
                norm_read = readback.replace("/", "-").replace(".", "-").strip()
                if not r or norm_val not in norm_read:
                    raise RuntimeError(
                        f"上架时间{label}写入后读回不一致：目标“{val}”，页面“{readback or '空'}”；"
                        "为避免误采全量数据，已中止。"
                    )
                self.log(f"上架时间{label}：{val} 已写入并读回校验")
            time.sleep(1.0)

    @staticmethod
    def _norm_text(s: str) -> str:
        return re.sub(r"[\s\u00a0:：]+", "", str(s or ""))

    def _discard_temp_shot(self) -> None:
        """视觉兜底若临时截过图，看完即删，不在 runtime 留档。"""
        rt = ROOT / "runtime"
        for name in ("browser_shot.png", "browser_shot.jpg"):
            try:
                p = rt / name
                if p.exists():
                    p.unlink()
            except Exception as e:
                swallow.note("_discard_temp_shot:1358", e)

    def _apply_generic(self, title: str, value: str) -> bool:
        """结构无关的通用筛选：枚举全页可见可点元素，按文本语义匹配；
        找不到/读回不一致返回 False，交上层走既有结构路径兜底。"""
        b = browser()
        aliases = _SIDE_ALIASES.get(title, [])
        titles = [title, *aliases]
        want = self._norm_text(value)
        if not want:
            return False

        def read_current() -> str:
            r = _safe_eval(b, _js(_JS_READ_VALUE, titles=titles), {}) or {}
            cur = self._norm_text(str(r.get("current") or ""))
            checked = [self._norm_text(x) for x in (r.get("checked") or [])]
            return cur + "|" + "|".join(checked)

        def click_by_text(kw: str, mode: str) -> bool:
            r = _safe_eval(b, _js(_JS_CLICK_TEXT, want=kw, mode=mode), {})
            return isinstance(r, dict) and bool(r.get("ok"))

        # 已是目标值则短路。
        if want in read_current():
            self.log(f"{title} → {value} 已生效（页面当前即为目标）")
            return True

        # 展开标题按钮：标题优先，别名逐个补试。
        opened = False
        for _ in range(2):
            if click_by_text(title, "contains"):
                opened = True
                break
            if any(click_by_text(al, "contains") for al in aliases):
                opened = True
                break
            time.sleep(0.8)
        if not opened:
            return False

        time.sleep(1.0)

        def pick_value() -> bool:
            for mode in ("exact", "contains"):
                for _ in range(2):
                    if click_by_text(value, mode):
                        return True
                    time.sleep(0.8)
            return False

        if not pick_value():
            return False

        time.sleep(1.2)
        # 读回校验；不一致再重试一轮展开+选择。
        if want not in read_current():
            self.log(f"{title} 读回不一致，重试一轮通用匹配。", "warn")
            click_by_text(title, "contains")
            time.sleep(1.0)
            pick_value()
            time.sleep(1.2)
            if want not in read_current():
                return False
        self.log(f"{title} → {value} 已生效（通用语义匹配）")
        return True

    def _url_region_matches(self) -> bool:
        """榜单地址的 region 参数是否已经是目标国家。"""
        code = self._country_code()
        if not code:
            return False
        try:
            href = str(_result(browser().eval("location.href")) or "")
        except Exception as e:
            swallow.note("_url_region_matches:1432", e)
            return False
        return f"region={code}" in href

    def _verify_country_column(self, value: str) -> "tuple[bool, str]":
        """按表格“国家/地区”列核对目标国家；表头缺列时返回 SKIP 前缀。"""
        table = self._read_table()
        heads = [str(h) for h in (table.get("heads") or [])]
        rows = table.get("rows") or []
        idx = None
        for i, h in enumerate(heads):
            hl = h.lower()
            if "国家" in h or "地区" in h or "country" in hl or "region" in hl:
                idx = i
                break
        if idx is None:
            return False, "SKIP: 表头没有国家/地区列"
        if not rows:
            return False, "表格没有数据行"
        code = self._country_code() or ""
        aliases = {self._norm_text(value).lower()}
        if code:
            aliases.add(code.lower())
            for a in _FASTMOSS_COUNTRY_ALIASES.get(code, ()):
                aliases.add(self._norm_text(a).lower())
        hits, miss = 0, []
        for r in rows[:8]:
            cells = r.get("cells") or []
            txt = self._norm_text(cells[idx] if idx < len(cells) else "").lower()
            if not txt:
                continue
            if any(a and a in txt for a in aliases):
                hits += 1
            else:
                miss.append(txt)
        if hits and not miss:
            return True, f"{hits} 行均为 {value}"
        if hits and miss:
            return False, f"{hits} 行一致、{len(miss)} 行不一致（例：{miss[0]}）"
        return False, "国家列内容与目标不一致"

    def _apply_filter(self, title: str, value: str) -> None:
        b = browser()
        if not value or value in ("全部", "全球", "全站"):
            self.log(f"{title}：{value or '空'}，按全量处理，不点击。")
            return
        # 首选：结构无关的通用语义匹配（前端改版自适应，不依赖固定选择器）。
        try:
            if self._apply_generic(title, value):
                return
        except Exception as exc:
            self.log(f"通用筛选“{title}”未生效，回退既有结构路径：{exc}", "warn")
        # 回退1：FastMoss 侧栏折叠按钮 + 浮层列表旧路径。
        if self.platform == "fastmoss" and title in _SIDE_ALIASES:
            try:
                self._apply_side_filter(title, value)
                return
            except RuntimeError as exc:
                self.log(f"侧栏筛选“{title}”未生效，回退行内筛选：{exc}", "warn")
        res: Any = {}
        for attempt in range(3):
            res = _safe_eval(b, _js(_JS_FILTER, title=title, value=value), {})
            if isinstance(res, dict) and res.get("ok"):
                break
            time.sleep(1.0)
        if not (isinstance(res, dict) and res.get("ok")) and title in ("商品分类", "商品类目"):
            # FastMoss 类目折叠时先展开
            if isinstance(res, dict) and res.get("err") in ("no-value", "no-row"):
                for label in ("展开", "更多", "全部类目"):
                    try:
                        b.click(text=label)
                        time.sleep(0.8)
                        res = _safe_eval(b, _js(_JS_FILTER, title=title, value=value), {})
                        if isinstance(res, dict) and res.get("ok"):
                            break
                    except Exception as e:
                        swallow.note("_apply_filter:1507", e)
                        continue
        if isinstance(res, dict) and res.get("ok"):
            time.sleep(1.2)
            sel = _safe_eval(b, _js(_JS_SELECTED, title=title), "") or ""
            sel = str(sel)
            target = re.sub(r"[\s\u00a0:：]+", "", str(value))
            if target not in re.sub(r"[\s\u00a0:：]+", "", sel):
                raise RuntimeError(
                    f"{title} 筛选未生效：目标“{value}”，页面选中态“{sel or '未知'}”；"
                    "为避免把错误国家/类目数据写进结果，已中止。"
                )
            self.log(f"{title} → {value} 已生效")
        else:
            err = res.get("err") if isinstance(res, dict) else "未知"
            raise RuntimeError(
                f"{title} 切换“{value}”失败：{err}；为避免静默错数据，已中止。"
            )

    def _apply_side_filter(self, title: str, value: str) -> None:
        """FastMoss 侧栏折叠按钮 + fixed 浮层的筛选路径。"""
        b = browser()
        aliases = _SIDE_ALIASES.get(title, [])
        opened = False
        res: Any = {}
        for _ in range(3):
            res = _safe_eval(b, _js(_JS_SIDE_OPEN, title=title, value=value, aliases=aliases), {})
            if isinstance(res, dict) and res.get("ok"):
                if res.get("already"):
                    self.log(f"{title} → {value} 已生效（页面当前即为目标）")
                    return
                opened = True
                break
            time.sleep(1.0)
        if not opened:
            err = res.get("err") if isinstance(res, dict) else "未知"
            raise RuntimeError(f"{title} 展开筛选失败：{err}")
        time.sleep(1.2)
        picked = False
        for _ in range(3):
            res = _safe_eval(b, _js(_JS_SIDE_PICK, value=value), {})
            if isinstance(res, dict) and res.get("ok"):
                picked = True
                break
            time.sleep(1.0)
        if not picked:
            err = res.get("err") if isinstance(res, dict) else "未知"
            raise RuntimeError(f"{title} 浮层里没找到“{value}”：{err}")
        time.sleep(1.2)
        cur = str(_safe_eval(b, _js(_JS_SIDE_CURRENT, title=title, aliases=aliases), "") or "")
        target = re.sub(r"[\s\u00a0:：]+", "", str(value))
        if target not in re.sub(r"[\s\u00a0:：]+", "", cur):
            raise RuntimeError(
                f"{title} 筛选未生效：目标“{value}”，页面选中态“{cur or '未知'}”；"
                "为避免把错误国家/类目数据写进结果，已中止。"
            )
        self.log(f"{title} → {value} 已生效")

    def _read_table(self) -> Dict[str, Any]:
        if self.platform == "feigua":
            js = _JS_ROWS_FEIGUA
        elif self.platform == "fastmoss":
            js = _JS_ROWS_FASTMOSS
        else:
            js = _JS_ROWS_ZHENGHE
        res: Dict[str, Any] = {}
        for _ in range(3):
            res = _safe_eval(browser(), js, {}) or {}
            if isinstance(res, dict) and res.get("rows"):
                return res
            # 表还没出来：等它变化（最多 1.2 秒），比死等更容易在慢机器上读到数据
            _settle(browser(), 1.2)
        return res if isinstance(res, dict) else {}

    def _table_sig(self) -> str:
        """当前榜单表格的指纹（行数 + 头两行文本）。读不到返回空串。"""
        try:
            res = _safe_eval(browser(), _JS_TABLE_SIG, {}) or {}
        except Exception as exc:
            app_log.warn("selection-pipeline:table_sig", exc)
            return ""
        if isinstance(res, dict) and res.get("ok"):
            return "%s#%s" % (res.get("n"), res.get("sig"))
        return ""

    def _goto_page(self, page: int) -> bool:
        b = browser()
        if self.platform == "fastmoss":
            for attempt in range(3):
                before = self._table_sig()
                res = _safe_eval(b, _js(_JS_GOTO_FASTMOSS, page=page), {})
                jumped = isinstance(res, dict) and res.get("ok")
                if not jumped:
                    # 跳页框没了（改版/未登录/虚拟滚动）就退回点「下一页」，
                    # 比直接判失败多一条活路。
                    nxt = _safe_eval(b, _JS_NEXT_PAGE, {})
                    if not (isinstance(nxt, dict) and nxt.get("ok")):
                        self.log(f"第 {page} 页：跳页框和下一页都点不到（{attempt + 1}/3）。", "warn")
                        time.sleep(0.6)
                        continue
                    self.log(f"跳页框不可用，改用「下一页」尝试到第 {page} 页。", "warn")
                actual = self._wait_page(page, 2.2)
                if actual == page:
                    return True
                # 页码元素读不到时，用表格内容变化做第二证据：
                # 以前这种情况直接判失败，导致明明翻过去了也停在上一页。
                after = self._table_sig()
                if actual == 0 and before and after and before != after:
                    self.log(f"页码读不到，但表格内容已变化，按已到第 {page} 页继续。", "warn")
                    return True
                if actual == 0:
                    self.log(f"翻页校验读不到当前页码，表格内容也没变（目标第 {page} 页），重试。", "error")
                else:
                    self.log(f"翻页校验失败：目标第 {page} 页，实际第 {actual} 页，重试。", "warn")
                time.sleep(0.8)
            return False

        # 飞瓜：分页结构与郑和不一定相同，用兼容型页码探测；读不到页码时不假装翻页成功。
        if self.platform == "feigua":
            state = _safe_eval(b, _JS_PAGE_STATE_FEIGUA, {}) or {}
            current = int(state.get("page") or 0) if isinstance(state, dict) else 0
            if current == 0:
                self.log("飞瓜分页结构未适配：读不到当前页码，本次只采第一页；"
                         "需要更多页请在内置浏览器手动翻页后重跑。", "error")
                return False
            attempts = 0
            while current < page and attempts < page + 2:
                before = self._table_sig()
                res = _safe_eval(b, _JS_NEXT_PAGE, {})
                self._wait_page(current + 1, 2.0)
                if not (isinstance(res, dict) and res.get("ok")):
                    self.log("飞瓜没有可点的“下一页”，已到最后一页。", "warn")
                    return False
                state = _safe_eval(b, _JS_PAGE_STATE_FEIGUA, {}) or {}
                nxt = int(state.get("page") or 0) if isinstance(state, dict) else 0
                if nxt == 0:
                    # 页码元素读不到（改版常见），用表格内容变化判断是否真的翻过去了。
                    after = self._table_sig()
                    if before and after and before != after:
                        self.log("飞瓜页码读不到，但表格内容已变化，按已翻页继续。", "warn")
                        current += 1
                        attempts += 1
                        continue
                if nxt == 0 or nxt <= current:
                    self.log(f"飞瓜翻页没有前进：当前第 {current} 页，目标第 {page} 页。", "error")
                    return False
                current = nxt
                attempts += 1
            return current == page

        # 郑和没有“跳到第 N 页”，按当前页码逐页点下一页；读不到页码就失败，
        # 不再用“点两次下一页”假装成功。
        state = _safe_eval(b, _JS_PAGE_STATE, {}) or {}
        current = int(state.get("page") or 0) if isinstance(state, dict) else 0
        if current == 0:
            self.log("郑和分页状态读不到当前页码，已中止，避免重复/错位。", "error")
            return False
        attempts = 0
        while current < page and attempts < page + 2:
            before = self._table_sig()
            res = _safe_eval(b, _JS_NEXT_PAGE, {})
            self._wait_page(current + 1, 2.0)
            if not (isinstance(res, dict) and res.get("ok")):
                return False
            state = _safe_eval(b, _JS_PAGE_STATE, {}) or {}
            nxt = int(state.get("page") or 0) if isinstance(state, dict) else 0
            if nxt == 0:
                # 同飞瓜：页码读不到时用表格内容变化兜底，没变仍旧判失败。
                after = self._table_sig()
                if before and after and before != after:
                    self.log("郑和页码读不到，但表格内容已变化，按已翻页继续。", "warn")
                    current += 1
                    attempts += 1
                    continue
            if nxt == 0 or nxt <= current:
                self.log(f"郑和翻页没有前进：当前第 {current} 页，目标第 {page} 页。", "error")
                return False
            current = nxt
            attempts += 1
        return current == page

    def _prefetch_images(self, rows: List[Dict[str, Any]], base_rank: int) -> None:
        """本页商品图并发预取（4 路），只写本地文件、不改任何数据。

        - 只处理 http(s) 链接，别的格式直接跳过；
        - 已存在且大于 1KB 的图不再下载；
        - 任何一张失败都只是少一张图，不影响采集主流程。
        """
        targets: List[tuple] = []
        for idx, item in enumerate(rows):
            rank = base_rank + idx + 1
            if rank < self.start_rank or rank > self.end_rank:
                continue
            url = str(item.get("img") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                continue
            targets.append((rank, url))
        if len(targets) < 2:
            return
        referer = FASTMOSS_BASE + "/" if self.platform == "fastmoss" else ZHENGHE_BASE + "/"

        def _one(pair: tuple) -> None:
            rank, url = pair
            try:
                path = image_path(rank, "", url)
                if path.exists() and path.stat().st_size > 1024:
                    return
                imagefetch.save(url, path, timeout=15, referer=referer)
            except Exception as e:
                swallow.note("selection_pipeline:2051", e, level=swallow.RETRY)

        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(_one, targets[:60]))
        except Exception as e:
            swallow.note("_prefetch_images", e)

    def _capture_one(self, idx: int, item: Dict[str, Any], heads: List[str], rank: int) -> Dict[str, Any]:
        self._ensure_rules()
        fallback = list_row(heads, item.get("cells") or [], self.platform, rank=rank,
                            rank_type=self.rank_type, country=self.country,
                            url=item.get("href") or "", extra_aliases=self._aliases)
        if self.filter_fallback:
            if self.fallback_kind == "all":
                cat_suffix = "（类目未生效，按全量采集）"
            else:
                cat_suffix = "（细分未生效，已退回上级类目「%s」）" % self.applied_category
        else:
            cat_suffix = ""
        fallback["筛选口径"] = self.applied_category + cat_suffix
        if item.get("img"):
            fallback["主图"] = self._download_image(rank, "", item["img"]) or item["img"]
        # 大脑：规则快路径之后，对仍缺失的榜单字段做语义补缺；失败保留规则结果。
        brain = self._ensure_brain()
        if brain is not None:
            try:
                brain.fill_list_row(fallback, heads, item.get("cells") or [], self.platform, rank=rank)
            except Exception as e:  # noqa: BLE001
                self.log(f"第 {rank} 名榜单行 AI 补缺失败，保留规则结果：{e}", "warn")
        fallback_source = ("榜单行"
                           if (num(fallback.get("近7天销量")) or
                               num(fallback.get("近7天销售额")))
                           else "")
        detail: Optional[Dict[str, Any]] = None
        if self.platform == "fastmoss":
            href = item.get("href") or ""
            if href and self.list_only and not self.detail_warned:
                # 实测（2026-12-08）：FastMoss 游客态详情页仍然给出标题、店铺、销量、GMV，
                # 只是主图和部分深度字段拿不到。所以游客态也去读一次详情，能落多少落多少，
                # 以前一刀切跳过详情，结果入库的是「标题未识别」这种残数据。
                self.log("FastMoss 游客态：详情页能读到的字段照常入库（标题/店铺/销量），"
                         "主图和深度字段可能缺；登录后重跑可补全。", "warn")
                self.detail_warned = True
            if href:
                # 详情失败原来是「重试 1 次、固定等 2 秒」，再失败整条商品的详情字段全丢。
                # 现在按统一退避重试 2 次（1.2s / 2.4s，带抖动），失败才落回榜单行。
                for attempt in range(3):
                    detail = self._fastmoss_detail(
                        urljoin(FASTMOSS_BASE, href), rank, fallback.get("标题") or "")
                    if detail or self.stopped() or attempt >= 2:
                        break
                    delay = backoff_delay(attempt + 1, base=1.2, factor=2.0, cap=3.0, jitter=0.2)
                    self.log(f"第 {rank} 名详情失败，{delay:.1f} 秒后重试（第 {attempt + 2}/3 次）。", "warn")
                    time.sleep(delay)
                if not detail:
                    self._note_decision("失败", "详情页三次都没打开，只保留榜单行字段",
                                        rank, fallback.get("标题") or "")
            elif href and not self.detail_warned:
                self.log("详情链接缺失，只保留榜单行字段。", "warn")
                self.detail_warned = True
        elif self.platform == "feigua":
            href = item.get("href") or ""
            if href and not self.list_only:
                for attempt in range(2):
                    detail = self._feigua_detail(
                        urljoin(FEIGUA_BASE, href), rank, fallback.get("标题") or "")
                    if detail or self.stopped():
                        break
                    delay = backoff_delay(attempt + 1, base=1.2, factor=2.0, cap=2.4, jitter=0.2)
                    self.log(f"第 {rank} 名飞瓜详情失败，{delay:.1f} 秒后重试。", "warn")
                    time.sleep(delay)
            elif href and self.list_only:
                if not self.detail_warned:
                    self.log("未登录模式：只采榜单行，飞瓜详情/主图跳过；不把未知字段当 0。", "warn")
                    self.detail_warned = True
        else:
            if not self.detail_warned and not self.list_only:
                detail = self._zhenghe_detail(idx, rank, fallback.get("标题") or "")
            if detail is None:
                # 详情没拿到也别丢链接：用行上的商品ID补出来，商品库还能点开复核
                pid_fb = str(fallback.get("商品ID") or getattr(self, "_zh_last_pid", "") or "")
                if pid_fb and not fallback.get("商品链接"):
                    fallback["商品链接"] = "%s/product/search/detail?id=%s" % (ZHENGHE_BASE, pid_fb)
                if not self.detail_warned:
                    self.log("郑和详情页打不开（多半是未登录）。后续名次只保留榜单行数据。", "warn")
                    self.detail_warned = True

        detail_text = ""
        trend: Dict[str, List[List[Any]]] = {}
        row = dict(fallback)
        row["7天数据来源"] = fallback_source
        row["数据可信度"] = ("高" if fallback_source and num(fallback.get("售价下限"))
                             else ("中" if fallback_source else "低"))
        row["GMV校验"] = ""
        if detail:
            detail_text = str(detail.pop("__detail_text", "") or "")
            trend = detail.pop("__trend", {}) or {}
            old_total = num(fallback.get("总销量"))
            new_total = num(detail.get("总销量"))
            old_gmv = num(fallback.get("总销售额"))
            new_gmv = num(detail.get("总GMV")) or num(detail.get("总销售额"))
            gmv_check = ""
            if old_gmv and new_gmv:
                ratio = max(old_gmv, new_gmv) / max(1.0, min(old_gmv, new_gmv))
                if ratio > 1.2:
                    gmv_check = (f"榜单总销售额与详情总GMV差异大"
                                 f"（{old_gmv:.0f} vs {new_gmv:.0f}），保留榜单值")
            if old_total and new_total:
                ratio = max(old_total, new_total) / max(1.0, min(old_total, new_total))
                if ratio > 1.2 and not gmv_check:
                    gmv_check = f"榜单总销量与详情差异大（{old_total:.0f} vs {new_total:.0f}），请核对"
            for k, v in detail.items():
                if v in ("", 0, 0.0, None):
                    continue
                if k in ("数据可信度", "GMV校验", "7天数据来源"):
                    continue
                if k == "总销售额" and old_gmv:
                    # 榜单行已有总销售额时，详情里的“总销售额”可能是别的周期口径，
                    # 不覆盖榜单值；详情的总GMV单独保留在“总GMV”字段。
                    continue
                if k in ("近7天销量", "近7天销售额") and not detail.get("7天数据来源"):
                    continue
                row[k] = v
            row["采集方式"] = "网页逐条详情"
            if detail.get("7天数据来源") == "详情页":
                row["7天数据来源"] = "详情页"
            row["GMV校验"] = gmv_check
            if gmv_check:
                row["数据可信度"] = "中"
            elif row.get("7天数据来源"):
                row["数据可信度"] = "高" if num(row.get("售价下限")) else "中"
            else:
                row["数据可信度"] = "低"
        # 大脑：详情正文语义补缺（只补规则仍为空的字段；数值必须来自原文）。
        if detail_text:
            brain = self._ensure_brain()
            if brain is not None:
                try:
                    brain.fill_detail(row, detail_text, self.platform,
                                      title=str(row.get("标题") or ""))
                except Exception as e:  # noqa: BLE001
                    self.log(f"第 {rank} 名详情 AI 补缺失败，保留规则结果：{e}", "warn")
        row = normalize_row(row, self.platform)
        row = validate_row(row)
        # 眼睛：值级校验。日期不像日期、比例超出 0~100、7 天销量比累计还大，
        # 这类值一律置空（页面显示「—」），并记下是哪一条哪个字段，不悄悄放过。
        try:
            bad = page_eye.check_row(row, self.platform)
            if bad:
                self.log(f"第 {rank} 名有 {len(bad)} 个字段校验没过，已置空："
                         f"{page_eye.summary(bad)}", "warn")
                row["字段校验"] = page_eye.summary(bad)
        except Exception as e:  # noqa: BLE001
            swallow.note("_capture_one:page_eye", e)
        row.update(ai_judge(row))
        if detail is None:
            note = ("未登录，只采榜单行（详情/主图未取到）" if self.list_only
                    else "详情未取到（未登录或页面拦截），仅榜单行数据")
            risk = str(row.get("风险提示") or "")
            if note not in risk:
                row["风险提示"] = (risk + "；" if risk else "") + note
        row["排名"] = rank
        row["国家/地区"] = self.country
        row["榜单"] = self.rank_type
        if trend:
            # 全量进 product_trends（详情页画图用），列表只带最近 30 天的销量/销售额
            # 画迷你折线 —— 列表一次读 20+ 行，不能每行塞几十上百个点。
            try:
                key = selection_store.product_key(self.platform, row)
                selection_store.save_trends(self.platform, key, trend)
                mini = {m: trend[m][-30:] for m in ("sales", "gmv") if m in trend}
                if mini:
                    row["__trend"] = mini
            except Exception as e:  # noqa: BLE001
                swallow.note("_capture_one:save_trends", e)
        return row

    def _fastmoss_detail(self, url: str, rank: int, title: str) -> Optional[Dict[str, Any]]:
        b = browser()
        st = b.new_tab(url, activate=True)
        tabs = (st or {}).get("tabs") or []
        if not (st or {}).get("ok"):
            self.log(f"第 {rank} 名详情标签打开失败", "warn")
            return None
        time.sleep(1.0)
        try:
            # 首屏不再一次性等 10 秒再补两轮：等 7 秒 → 刷新 → 再 7 秒 → 判详情超时。
            text = self._detail_text_grace(b, rank, url, "总GMV")
            if not text:
                st2 = b.state()
                if (st2.get("window") or {}).get("guest"):
                    self.log("详情页要求登录，已跳过详情。", "warn")
                    self._notify_login("FastMoss 详情页要求登录，已跳过该商品详情。")
                return None
            for kw in ("佣金率",):
                try:
                    b.wait_for(text=kw, timeout=6)
                except Exception as e:
                    swallow.note("_fastmoss_detail:1778", e)
            try:
                b.wait_for(selector="img[src*='tt_product']", timeout=4)
            except Exception as e:
                swallow.note("_fastmoss_detail:1782", e)
            time.sleep(0.4)
            # 补完佣金率/主图后重读一次，把后加载的字段带进来
            text = b.text(limit=22000).get("text") or text
            actual_url = (b.state().get("window") or {}).get("url") or url
            row = parse_detail_text(text, "fastmoss", title=title, url=actual_url,
                                    rank=rank, rank_type=self.rank_type, country=self.country)
            row["__detail_text"] = text
            if bool(self.cfg.get("collect_ads")):
                try:
                    hit = b.click(text="投流分析")
                    time.sleep(1.5)
                    ad_text = b.text(limit=12000).get("text") or ""
                    ad = parse_ad_text(ad_text)
                    for k, v in ad.items():
                        if v not in ("", 0, 0.0, None):
                            row[k] = v
                    self.log(f"第 {rank} 名投流分析：{'已采到' if any(ad.values()) else '页面未返回数据'}",
                             "info" if any(ad.values()) else "warn")
                except Exception as ad_exc:
                    self.log(f"第 {rank} 名投流分析跳过：{ad_exc}", "warn")
            img = _result(b.eval(_JS_IMAGE)) or ""
            if img:
                row["主图"] = self._download_image(rank, row.get("商品ID") or "", img) or img
            return row
        except Exception as exc:
            self.log(f"第 {rank} 名详情解析失败：{exc}", "warn")
            return None
        finally:
            try:
                b.close_tab()
            except Exception as e:
                swallow.note("_fastmoss_detail:1819", e)

    def _feigua_detail(self, url: str, rank: int, title: str) -> Optional[Dict[str, Any]]:
        b = browser()
        st = b.new_tab(url, activate=True)
        if not (st or {}).get("ok"):
            self.log(f"第 {rank} 名飞瓜详情标签打开失败", "warn")
            return None
        time.sleep(1.0)
        try:
            # 与 FastMoss 同一套节奏：7 秒 → 刷新 → 7 秒 → 详情超时跳过。
            text = self._detail_text_grace(b, rank, url, "佣金",
                                           keys=("佣金", "销量", "销售额", "店铺", "小店"))
            if not text:
                return None
            try:
                b.wait_for(selector="img", timeout=4)
            except Exception as e:
                swallow.note("_feigua_detail:1836", e)
            time.sleep(0.3)
            text = b.text(limit=22000).get("text") or text
            actual_url = (b.state().get("window") or {}).get("url") or url
            row = parse_detail_text(text, "feigua", title=title, url=actual_url,
                                    rank=rank, rank_type=self.rank_type, country=self.country)
            row["__detail_text"] = text
            img = _result(b.eval(_JS_IMAGE)) or ""
            if img:
                row["主图"] = self._download_image(rank, row.get("商品ID") or "", img) or img
            return row
        except Exception as exc:
            self.log(f"第 {rank} 名飞瓜详情解析失败：{exc}", "warn")
            return None
        finally:
            try:
                b.close_tab()
            except Exception as e:
                swallow.note("_feigua_detail:1857", e)

    def _zhenghe_trends(self, b: Any) -> Dict[str, List[List[Any]]]:
        """读郑和详情页「销售趋势」的序列。

        页面是 ECharts，数据只活在实例里，DOM 上只有 canvas，文本读不到。
        所以从 echarts 实例的 getOption() 里取 xAxis.data + series[].data。
        取不到就返回空 dict —— 不拿总销量编一条线出来。

        另外顺手记下疑似趋势接口的 URL，登录后方便直接补抓。
        """
        res = _result(b.eval(_JS_ECHARTS_TREND)) or {}
        if isinstance(res, dict) and res.get("urls"):
            self.log("郑和趋势接口（供补抓参考）：%s" % ", ".join(res["urls"][:3]), "info")
        return _trend_from_res(res)

    def _zhenghe_detail(self, idx: int, rank: int, title: str) -> Optional[Dict[str, Any]]:
        """郑和详情：先拿行上的商品ID直开详情页，拿不到再退回点标题。

        点标题会开新标签，WebView2 里新标签的正文读不到（text 返回空），
        所以主路径改成「读 data-row-key → 同标签打开 /product/search/detail?id=xxx」。
        """
        b = browser()
        pid = ""
        keys: List[str] = []
        # 榜单刚刷新/刚翻页时行还没铺满，keys 会短于 idx：
        # 以前这时回退到「点标题」，点在错误的 link 上会把第 1 名的详情写进第 3 名。
        for _ in range(5):
            res = _result(b.eval(_JS_ROW_KEYS_ZHENGHE)) or {}
            keys = (res.get("keys") if isinstance(res, dict) else None) or []
            if len(keys) > idx:
                break
            _settle(b, 0.8)
        if 0 <= idx < len(keys):
            m = re.match(r"([0-9]{6,})", str(keys[idx]))
            pid = m.group(1) if m else ""
        if not pid:
            return self._zhenghe_detail_click(idx, rank, title)

        list_url = ""
        try:
            list_url = str((b.state().get("window") or {}).get("url") or "")
        except Exception as e:
            swallow.note("_zhenghe_detail:list-url", e)
        detail_url = "%s/product/search/detail?id=%s" % (ZHENGHE_BASE, pid)
        # 详情失败时调用方用它把详情链接补进榜单行，商品库仍可点开复核
        self._zh_last_pid = pid
        row: Optional[Dict[str, Any]] = None
        try:
            for attempt in range(2):
                try:
                    st = b.open(detail_url, wait=self.detail_wait)
                    if not (st or {}).get("ok"):
                        _settle(b, 2.2)
                    text = b.text(limit=18000).get("text") or ""
                    if len(text) >= 400 and "商品类目" in text:
                        img = _result(b.eval(_JS_IMAGE)) or ""
                        row = parse_detail_text(text, "zhenghe", title=title, url=detail_url,
                                                rank=rank, rank_type=self.rank_type,
                                                country=self.country)
                        row["商品ID"] = pid
                        row["__detail_text"] = text
                        # 标题兜底校验：详情页标题和榜单行对不上，说明开错了商品，
                        # 宁可当这行失败，也不把别人的数据写进来。
                        if title and row.get("标题"):
                            a = re.sub(r"\s+", "", str(title))[:10].lower()
                            bb = re.sub(r"\s+", "", str(row["标题"]))[:10].lower()
                            if a and bb and a not in bb and bb not in a:
                                self.log(f"第 {rank} 名详情标题与榜单行不一致，按失败处理（防止错位写库）。", "warn")
                                row = None
                                break
                        if img:
                            row["主图"] = self._download_image(rank, pid, img) or img
                        try:
                            trend = self._zhenghe_trends(b)
                        except Exception as e:  # noqa: BLE001
                            swallow.note("_zhenghe_detail:trend", e)
                            trend = {}
                        if trend:
                            row["__trend"] = trend
                        break
                    # 详情没渲染出来（慢/网关抖动）：再来一次，第二次仍空才放弃
                    self.log(f"第 {rank} 名详情页未渲染，重试一次。", "warn")
                    time.sleep(1.2)
                except Exception as e:
                    swallow.note("_zhenghe_detail:open", e)
                    time.sleep(1.0)
            return row
        finally:
            # 回榜单：详情是直接 open 的，必须自己走回来，否则下一名会点空
            if list_url:
                try:
                    b.open(list_url, wait=self.detail_wait)
                    b.wait_for(selector="tbody tr", timeout=8)
                    # 回来时列表还在铺行，只等到 1 行就开始下一名会拿到错位的行
                    for _ in range(8):
                        n = _result(b.eval(
                            "(() => document.querySelectorAll('tr[data-row-key]').length)()")) or 0
                        try:
                            n = int(n)
                        except (TypeError, ValueError):
                            n = 0
                        if n >= 5:
                            break
                        _settle(b, 0.6)
                except Exception as e:
                    swallow.note("_zhenghe_detail:back", e)

    def _zhenghe_detail_click(self, idx: int, rank: int, title: str) -> Optional[Dict[str, Any]]:
        b = browser()
        before = b.state()
        before_url = (before.get("window") or {}).get("url") or ""
        tabs_before = len(before.get("tabs") or [])
        opened_new = False
        navigated = False
        try:
            res = _result(b.eval(_js(_JS_CLICK_ZHENGHE, index=idx)))
            if not (isinstance(res, dict) and res.get("ok")):
                return None
            after = _wait_open(b, tabs_before, before_url, 2.2)
            tabs = after.get("tabs") or []
            after_url = (after.get("window") or {}).get("url") or before_url
            if len(tabs) > tabs_before:
                opened_new = True
                time.sleep(1.0)
                text = b.text(limit=18000).get("text") or ""
                img = _result(b.eval(_JS_IMAGE)) or ""
                row = parse_detail_text(text, "zhenghe", title=title, url=after_url,
                                        rank=rank, rank_type=self.rank_type, country=self.country)
                row["__detail_text"] = text
                if img:
                    row["主图"] = self._download_image(rank, row.get("商品ID") or "", img) or img
                return row
            if after_url and after_url != before_url:
                navigated = True
                time.sleep(0.8)
                text = b.text(limit=18000).get("text") or ""
                img = _result(b.eval(_JS_IMAGE)) or ""
                row = parse_detail_text(text, "zhenghe", title=title, url=after_url,
                                        rank=rank, rank_type=self.rank_type, country=self.country)
                row["__detail_text"] = text
                if img:
                    row["主图"] = self._download_image(rank, row.get("商品ID") or "", img) or img
                return row
            return None
        finally:
            # 异常也要关闭新标签/返回榜单，避免漏标签、后续名次点错页。
            if opened_new:
                try:
                    b.close_tab()
                except Exception as e:
                    swallow.note("_zhenghe_detail:1903", e)
            elif navigated:
                try:
                    b.back()
                    time.sleep(1.5)
                except Exception as e:
                    swallow.note("_zhenghe_detail:1909", e)

    def _download_image(self, rank: int, product_id: str, url: str) -> str:
        try:
            if not url.lower().startswith("http"):
                return ""
            path = image_path(rank, product_id, url)
            # 预取阶段已经落盘的直接用，省一次 curl 进程
            if path.exists() and path.stat().st_size > 1024:
                return str(path)
            referer = FASTMOSS_BASE + "/" if self.platform == "fastmoss" else ZHENGHE_BASE + "/"
            # FASTmoss 图床对 Python TLS 指纹回 567，统一用 imagefetch（curl 优先）
            if imagefetch.save(url, path, timeout=15, referer=referer):
                return str(path)
            return ""
        except Exception as e:
            swallow.note("_download_image:1922", e)
            return ""

    def close_store(self) -> None:
        if self.store:
            try:
                self.store.commit()
                self._pending_commits = 0
                self.store.close()
            except Exception as e:
                swallow.note("close_store:1929", e)
            self.store = None

    # 影响 AI 分与利润估算的输入字段：这组值没变，就不用重算第二遍。
    _PROFIT_SIG_KEYS = ("售价下限", "售价上限", "佣金比例", "1688采购价", "国家/地区",
                        "近7天销量", "近7天销售额", "总销量", "总销售额",
                        "SKU数", "关联达人", "商品卡占比", "视频占比", "直播占比",
                        "达人分销占比", "广告流量占比", "商品简介", "数据可信度",
                        "7天数据来源")

    def _profit_sig(self, row: Dict[str, Any]) -> tuple:
        return tuple(str(row.get(k) or "") for k in self._PROFIT_SIG_KEYS)

    def _add_row(self, row: Dict[str, Any]) -> None:
        if not row.get("标题") or not str(row.get("标题")).strip():
            row["标题"] = "（标题未识别）"
        row = normalize_row(row, self.platform)
        if "AI分" not in row or not row.get("AI分"):
            ai_part = ai_judge(row)
            row.update(ai_part)
        else:
            ai_part = {}
        sig_before = self._profit_sig(row)
        # 用本次成本假设重算估算利润，覆盖 ai_judge 的默认假设结果。
        est = estimate_profit(row, self.profit_cfg)
        row.update(est)
        # 店铺适配：按真实客单价给行打 0-100 分；严格模式把明显不对价格带的品跳过
        if self.shop_profile.get("ok"):
            try:
                from . import shop_baseline
                row.update(shop_baseline.fit(self.shop_profile, row))
                if self.shop_strict:
                    far = shop_baseline.out_of_band(self.shop_profile, row)
                    if far is True:
                        self.rejected_by_shop += 1
                        price = (row.get("价格") or row.get("售价")
                                 or row.get("售价下限") or "—")
                        self._note_decision("店铺适配",
                                            f"价格 {price} 明显偏离店铺客单价 {self.shop_profile.get('aov')}，严格模式跳过",
                                            row.get("排名"), row.get("标题") or "")
                        if self.keep_all:
                            row["人工复核"] = "价格偏离店铺客单价，需人工看"
                            self.log(f"第 {row.get('排名', '?')} 名价格 {price} 偏离店铺客单价 "
                                     f"{self.shop_profile.get('aov')}，已标注仍入库（全部保留）。", "warn")
                        else:
                            self.log(f"第 {row.get('排名', '?')} 名价格 {price} 明显偏离店铺客单价 "
                                     f"{self.shop_profile.get('aov')}，严格模式下跳过。", "warn")
                            return
            except Exception as e:
                swallow.note("selection:shop_fit", e)
        # 估算净利率过滤：仅对可估算（有售价）的行剔除；售价缺失回落佣金口径，不冒充。
        if self.profit_enabled and self.min_margin > 0:
            if est.get("可估算"):
                margin = num(est.get("估算净利率"))
                if margin < self.min_margin:
                    self.rejected_by_threshold += 1
                    self._note_decision("净利率",
                                        f"估算净利率 {margin * 100:.1f}% 低于下限 {self.min_margin * 100:.1f}%",
                                        row.get("排名"), row.get("标题") or "",
                                        detail={"margin": margin, "floor": self.min_margin})
                    if self.keep_all:
                        row["人工复核"] = f"估算净利率 {margin * 100:.1f}% 偏低"
                        self.log(f"第 {row.get('排名', '?')} 名估算净利率 {margin * 100:.1f}% 低于下限 "
                                 f"{self.min_margin * 100:.1f}%，已标注仍入库（全部保留）。", "warn")
                    else:
                        self.log(f"第 {row.get('排名', '?')} 名估算净利率 {margin * 100:.1f}% 低于下限 "
                                 f"{self.min_margin * 100:.1f}%，已按估算口径跳过。", "warn")
                        return
            else:
                self._note_decision("售价缺失", "售价为空，无法估算净利率，回落佣金口径",
                                    row.get("排名"), row.get("标题") or "")
                self.log(f"第 {row.get('排名', '?')} 名售价缺失，无法估算净利率，"
                         "回落佣金口径，暂不按净利率剔除。", "warn")
        # 佣金（利润代理口径）阈值过滤：仅对佣金已知的行剔除；佣金缺失不冒充、不剔除。
        if self.min_commission > 0:
            commission = num(row.get("佣金比例"))
            if commission > 0 and commission < self.min_commission:
                self.rejected_by_threshold += 1
                self._note_decision("佣金门槛",
                                    f"佣金 {commission:.1f}% 低于下限 {self.min_commission:.1f}%",
                                    row.get("排名"), row.get("标题") or "",
                                    detail={"commission": commission, "floor": self.min_commission})
                if self.keep_all:
                    row["人工复核"] = f"佣金 {commission:.1f}% 偏低"
                    self.log(f"第 {row.get('排名', '?')} 名佣金 {commission:.1f}% 低于下限 "
                             f"{self.min_commission:.1f}%，已标注仍入库（全部保留）。", "warn")
                else:
                    self.log(f"第 {row.get('排名', '?')} 名佣金 {commission:.1f}% 低于下限 "
                             f"{self.min_commission:.1f}%，已按阈值跳过。", "warn")
                    return
            if commission <= 0:
                self._note_decision("佣金门槛", "佣金未返回，未按阈值剔除（待补详情）",
                                    row.get("排名"), row.get("标题") or "")
                self.log(f"第 {row.get('排名', '?')} 名佣金未返回，暂不按阈值剔除（待补详情）。", "warn")
        row["排名"] = int(num(row.get("排名")) or (len(self.rows) + 1))
        key = selection_store.product_key(self.platform, row)
        if key in self._seen:
            self.dup_skipped += 1
            self._note_decision("重复", "本轮内重复商品（同一 product_key 已采过）",
                                row.get("排名"), row.get("标题") or "", product_key=key)
            self.log(f"第 {row['排名']} 名与本次已采商品重复（{key}），已跳过重复行。", "warn")
            return
        self._seen.add(key)
        # 持续更新库：同一商品只保留一行最新数据，同时追加一条历史观测。
        # 这里不去重、不丢弃，今天的 10 单会被明天的 20 单更新。
        try:
            if self.dry_run:
                # 空跑：判定和利润都算完了，只是不落地。row 仍推给界面，效果和真跑一样。
                enriched = dict(row)
                enriched["更新状态"] = "空跑"
            else:
                if self.store is None:
                    self.store = selection_store.SelectionStore(self.platform, self.run_id)
                    self._last_commit_ts = time.time()
                enriched = self.store.upsert(row, commit=False)
            # 攒批提交，但绝不把写事务拖到秒级：
            # 一条详情要 3–4 秒，原来「攒满 50 行再提交」等于整轮都攥着写锁，
            # 界面那边每一帧进度落库都会撞 database is locked。
            # 现在满 50 行或超过 2 秒就先落一次，把锁窗压到毫秒级。
            self._pending_commits += 1
            if self.store is not None and (
                    self._pending_commits >= 50
                    or time.time() - getattr(self, "_last_commit_ts", 0.0) >= 2.0):
                self.store.commit()
                self._pending_commits = 0
                self._last_commit_ts = time.time()
            # 合并旧值后必须重新算 AI：否则导出的销量是旧+新合并值，AI 分却按合并前算。
            enriched = normalize_row(enriched, self.platform)
            enriched = validate_row(enriched)
            # 输入没变（upsert 没合并出新值）就不再算第二遍：原来每行 ai_judge +
            # estimate_profit 各跑两次，同样输入算两遍，纯浪费。
            if self._profit_sig(enriched) == sig_before:
                enriched.update(ai_part)
                enriched.update(est)
            else:
                enriched.update(ai_judge(enriched))
                enriched.update(estimate_profit(enriched, self.profit_cfg))
            if enriched.get("更新状态") == "新增":
                self.new_count += 1
            else:
                self.update_count += 1
            row = enriched
        except Exception as exc:
            if not self.store_error:
                self.store_error = True
                self.log(f"持续更新库写入失败，本次仍会导出：{exc}", "warn")
        self.rows.append(row)
        self.produced = max(self.produced, int(num(row.get("排名"))))
        self.emit({"type": "row", "row": row})
        self.log(f"第 {row['排名']} 名完成：{row.get('更新状态', '')} · AI {row.get('AI分')} 分 · {row.get('AI标签')}")
