/* ============================================================
   IC_AUTOTEST · 面板设计 (图形面板 / 控件组态 + 运行模式)
   对标 ZXDoc 面板仿真: 工具箱 / 画布 / 属性 / 对象查看器
   依赖 app.js 的全局: esc(), api(), CLIENT_ID, CLIENT_NAME
   ============================================================ */
(function(){
'use strict';

/* ---------------------------------------------------------------- 常量/工具 */
const CTRL_META = {
 // 显示(只读)
 label:       {cat:'显示', icon:'🅣', name:'静态文本', w:180, h:28,  mode:'r',  props:{text:'文本',format:'',fontSize:14,color:'',align:'left'}},
 numeric:     {cat:'显示', icon:'#',  name:'数值显示', w:120, h:32,  mode:'r',  props:{decimals:1,unit:'',suffix:'',fontSize:18,color:''}},
 led:         {cat:'显示', icon:'●',  name:'LED 指示灯', w:28, h:28, mode:'r',  props:{valueMap:[],onColor:'',offColor:'',shape:'circle'}},
 gauge:       {cat:'显示', icon:'◔',  name:'仪表盘', w:160, h:160, mode:'r',  props:{min:0,max:100,ticks:6,unit:'',color:''}},
 progress:    {cat:'显示', icon:'▬',  name:'进度条', w:200, h:22,  mode:'r',  props:{min:0,max:100,color:'',showValue:true,vertical:false}},
 image:       {cat:'显示', icon:'🖼', name:'图片', w:120, h:80,    mode:'r',  props:{src:'',valueMap:[],fit:'contain'}},
 // 输入(读写)
 switch:      {cat:'输入', icon:'⏻',  name:'开关', w:66, h:30,    mode:'rw', props:{onValue:1,offValue:0,onLabel:'ON',offLabel:'OFF',color:''}},
 slider:      {cat:'输入', icon:'▭',  name:'滑动条', w:240, h:34,  mode:'rw', props:{min:0,max:100,step:1,unit:'',decimals:0,color:''}},
 numinput:    {cat:'输入', icon:'⌨',  name:'输入框', w:110, h:30,  mode:'rw', props:{min:null,max:null,step:1,decimals:1,intOnly:false,unit:''}},
 combo:       {cat:'输入', icon:'▾',  name:'下拉框', w:140, h:30,  mode:'rw', props:{choices:[]}},
 // 按钮(写)
 button:      {cat:'按钮', icon:'▣',  name:'按钮', w:100, h:36,    mode:'w',  props:{text:'按钮',pressValue:1,releaseValue:0,color:''}},
 trigger:     {cat:'按钮', icon:'⚡',  name:'触发按钮', w:100, h:36, mode:'w',  props:{text:'触发',triggerValue:1,color:''}},
 statebtn:    {cat:'按钮', icon:'⇄',  name:'状态按钮', w:100, h:36, mode:'w',  props:{text:'状态',choices:[],color:'',value:null}},
 radiogroup:  {cat:'按钮', icon:'◉',  name:'单选组', w:220, h:34,  mode:'rw', props:{choices:[],columns:1,vertical:false,color:''}},
 checkbox:    {cat:'按钮', icon:'☑',  name:'复选框', w:130, h:28,  mode:'rw', props:{text:'复选',onValue:1,offValue:0}},
 // 容器
 group:       {cat:'容器', icon:'▢',  name:'分组框', w:320, h:200, mode:'r',  props:{title:'分组',scrollable:false}},
 tabs:        {cat:'容器', icon:'❏',  name:'选项卡', w:420, h:260, mode:'r',  props:{tabs:[{id:'t1',name:'页签1'}]}}
};
const CAT_ORDER = ['显示','输入','按钮','容器'];

function uid(p){ return (p||'c')+'_'+Math.random().toString(36).slice(2,10); }
function num(v, d){ const n=parseFloat(v); return isFinite(n)?n:d; }
function intval(v, d){ const n=parseInt(v,10); return isFinite(n)?n:d; }
function boolv(v){ return !!v; }
function clamp(v, lo, hi){ if(lo!=null && v<lo) v=lo; if(hi!=null && v>hi) v=hi; return v; }
function pad2(n){ return String(n).padStart(2,'0'); }

/* 面板内部缓存: 信号目录(按项目装载一次) */
let CATALOG = {messages:[], signal_index:{}, loaded:false};
const SIG_INDEX = {};     // "MSG|SIG" -> meta(含 msg)
const MSG_INDEX = {};     // "MSG" -> {msg,id,cycle_ms,dlc, signals:[...]}

function rebuildIndex(){
 SIG_INDEX && Object.keys(SIG_INDEX).forEach(k=>delete SIG_INDEX[k]);
 Object.keys(MSG_INDEX).forEach(k=>delete MSG_INDEX[k]);
 (CATALOG.messages||[]).forEach(m=>{
  MSG_INDEX[m.msg]=m;
  (m.signals||[]).forEach(s=>{ const x=Object.assign({},s,{msg:m.msg,msg_id:m.msg_id,cycle_ms:m.cycle_ms}); SIG_INDEX[m.msg+'|'+s.name]=x; });
 });
}
function sigMeta(msg,sig){ return SIG_INDEX[msg+'|'+sig]||null; }
function msgMeta(msg){ return MSG_INDEX[msg]||null; }

async function loadCatalog(force){
 if(CATALOG.loaded && !force) return;
 try{
  const j=await (await api('/api/panel/catalog')).json();
  if(j && j.ok){ CATALOG={messages:j.messages||[], signal_index:j.signal_index||{}, source:j.source||'', dbc_name:j.dbc_name||'', project_id:j.project_id||'', project_name:j.project_name||'', loaded:true}; rebuildIndex(); }
 }catch(e){ console.warn('加载信号目录失败', e); }
}

/* 信号默认值/单位/范围(供属性面板/控件默认值用) */
function sigDefaults(binding){
 if(!binding) return {};
 const m=sigMeta(binding.msg,binding.signal);
 if(!m) return {};
 return {unit:m.unit||'', min:m.min, max:m.max, choices:(m.choices||[]).slice(), isSigned:m.is_signed};
}

/* ---------------------------------------------------------------- 多信号绑定辅助
   一个控件可绑定多个 DBC 信号: c.bindings = [{msg, signal, mode}, ...]
   旧文档可能只有 c.binding (单对象) → 读取时自动归一为 bindings[]。 */
function ctlBindings(c){
 if(!c) return [];
 if(Array.isArray(c.bindings)) return c.bindings;
 if(c.bindings===undefined && c.binding) { c.bindings=[c.binding]; delete c.binding; return c.bindings; }
 if(!c.bindings) c.bindings=[];
 return c.bindings;
}
function hasBinding(c){ return ctlBindings(c).length>0; }
function primaryBinding(c){ const bs=ctlBindings(c); return bs.length?bs[0]:null; }
function isWritableBinding(b){ return !!(b && (b.mode==='w'||b.mode==='rw')); }
function isControlWritable(c){ return ctlBindings(c).some(isWritableBinding); }
function sameBinding(a,b){ return !!(a&&b&&a.msg===b.msg&&a.signal===b.signal); }
function bindingLabel(b){ return b ? (b.msg.replace(/^MSG_/,'')+' . '+b.signal) : ''; }

/* ---------------------------------------------------------------- 状态 */
const STATE = {
 doc:null,          // 当前面板文档
 panelList:[],      // 面板列表
 sel:[],            // 选中控件 id 数组
 clip:null,         // 剪贴板(控件副本)
 dirty:false,
 zoom:1.0,
 undoStack:[], redoStack:[],
 mode:'design',     // design | run
 runState:null,     // 运行态(值/占用)
 runTimer:null,
 pageIdx:0,
 assets:[]          // 面板资源(图片)名
};

function docJson(){ return JSON.stringify(STATE.doc); }
function pushUndo(){
 if(!STATE.doc) return;
 STATE.undoStack.push(docJson());
 if(STATE.undoStack.length>50) STATE.undoStack.shift();
 STATE.redoStack.length=0;
 STATE.dirty=true;
 refreshUndoButtons();
}
function refreshUndoButtons(){
 const u=document.getElementById('panel_undo'), r=document.getElementById('panel_redo');
 if(u) u.disabled=!STATE.undoStack.length;
 if(r) r.disabled=!STATE.redoStack.length;
 const s=document.getElementById('panel_save');
 if(s) s.classList.toggle('r', !!STATE.dirty);
}
function markDirty(){ STATE.dirty=true; refreshUndoButtons(); }

/* ---------------------------------------------------------------- 文档操作 */
function curPage(){
 if(!STATE.doc) return null;
 if(!STATE.doc.pages) STATE.doc.pages=[{id:'pg1',name:'页面1',controls:[]}];
 if(STATE.pageIdx<0 || STATE.pageIdx>=STATE.doc.pages.length) STATE.pageIdx=0;
 return STATE.doc.pages[STATE.pageIdx];
}
function curControls(){ const pg=curPage(); return pg?pg.controls:[]; }
function findControl(id){
 const cs=curControls();
 for(const c of cs) if(c.id===id) return c;
 return null;
}
function allControls(){
 const out=[];
 (STATE.doc&&STATE.doc.pages||[]).forEach(pg=>(pg.controls||[]).forEach(c=>out.push(c)));
 return out;
}

/* ---------------------------------------------------------------- toast/状态 */
let _toastTimer=null;
function toast(msg, cls, opts){
 const el=document.getElementById('panel_status');
 if(el){
  el.textContent=msg||'';
  el.className='pstatus'+(cls?(' '+cls):'');
 }
 // 运行态: panel_status 会被 updateStatus 每 250ms 覆盖 → 同时弹一个独立浮层提示
 if(msg){
  let t=document.getElementById('panel_toast');
  if(!t){
   t=document.createElement('div'); t.id='panel_toast'; t.className='ptoast';
   document.body.appendChild(t);
  }
  t.textContent=msg;
  t.className='ptoast on'+(cls?(' '+cls):'')+((opts&&opts.btn)?' hasbtn':'');
  if(opts && opts.btn){
   const b=document.createElement('button');
   b.className='ptoast-btn'; b.textContent=opts.btn.text;
   b.onclick=(ev)=>{ ev.stopPropagation(); try{ opts.btn.onClick(); }catch(e){} };
   t.appendChild(b);
  }
  if(_toastTimer) clearTimeout(_toastTimer);
  const ms=(opts&&opts.ms)||((opts&&opts.btn)?6000:2600);
  _toastTimer=setTimeout(()=>{ try{ t.className='ptoast'; t.innerHTML=''; }catch(e){} }, ms);
 }
}

/* ================================================================
   面板管理 (PanelMgr)
   ================================================================ */
const PanelMgr = {
 async onShow(v){
  if(v!=='panel'){
   // 离开视图: 退出运行模式(停发报文/释放租约)并停止轮询, 避免后台持续发帧
   if(STATE.mode==='run'){ await PanelRun.stop(); }
   PanelRun.stopPolling(); PanelRun.stopCanPolling();
   return;
  }
  await this.refreshList();
  if(!STATE.doc){
   if(STATE.panelList.length) await this.select(STATE.panelList[0].id);
   else await this.createBlank();
  }
  // 与工作台共用的 CAN 连接状态: 进入视图刷新一次并每 2s 轮询(运行态由运行状态接口同步)
  PanelRun.refreshCan(); PanelRun.startCanPolling();
 },
 async createBlank(){
  // 项目下还没有面板时: 直接创建一个空白面板(不弹 prompt, 避免首次进入被对话框挡住)
  const doc={schema:1,id:uid('p'),name:'面板1',canvas:{w:1200,h:720,bg:'',grid:8,showGrid:true,snap:true},
   pages:[{id:'pg1',name:'页面1',controls:[]}]};
  try{
   const j=await (await api('/api/panel/save',{method:'POST',body:JSON.stringify({panel:doc})})).json();
   if(!j||!j.ok){ toast('新建失败: '+((j&&j.error)||''), 'bad'); return; }
   STATE.doc=j.panel; STATE.sel=[]; STATE.undoStack=[]; STATE.redoStack=[]; STATE.dirty=false; STATE.pageIdx=0;
   await PanelMgr.refreshList();
   PanelEd.renderAll();
  }catch(e){ toast('新建失败: '+e, 'bad'); }
 },
 async refreshList(){
  try{
   const j=await (await api('/api/panel/list')).json();
   STATE.panelList=(j&&j.panels)||[];
  }catch(e){ STATE.panelList=[]; }
  const sel=document.getElementById('panel_sel');
  if(sel){
   const cur=STATE.doc?STATE.doc.id:'';
   sel.innerHTML=(STATE.panelList.length?STATE.panelList.map(p=>
     `<option value="${esc(p.id)}" ${p.id===cur?'selected':''}>${esc(p.name)} (${p.controls}控件)</option>`).join('')
    :'<option value="">（暂无面板）</option>');
   if(cur && !STATE.panelList.some(p=>p.id===cur)){ /* 当前面板未保存 */ }
  }
  return STATE.panelList;
 },
 async select(id){
  if(!id) return;
  if(STATE.mode==='run') await PanelRun.stop();
  try{
   const j=await (await api('/api/panel/get?id='+encodeURIComponent(id))).json();
   if(!j || !j.ok){ toast('加载面板失败: '+((j&&j.error)||''), 'bad'); return; }
   STATE.doc=j.panel; STATE.sel=[]; STATE.undoStack=[]; STATE.redoStack=[]; STATE.dirty=false;
   STATE.pageIdx=0; STATE.clip=null;
   PanelEd.renderAll();
   PanelMgr.refreshList();
   toast('已打开面板: '+STATE.doc.name, '');
  }catch(e){ toast('加载面板失败: '+e, 'bad'); }
 },
 async create(silent){
  const name=prompt('新面板名称:', '新面板');
  if(name===null || !name.trim()){ if(!STATE.doc) toast('请先新建或选择一个面板','warn'); return; }
  const canvas={w:1200,h:720,bg:'',grid:8,showGrid:true,snap:true};
  const doc={schema:1,id:uid('p'),name:name.trim(),canvas:canvas,
   pages:[{id:'pg1',name:'页面1',controls:[]}]};
  try{
   const j=await (await api('/api/panel/save',{method:'POST',body:JSON.stringify({panel:doc})})).json();
   if(!j||!j.ok){ toast('新建失败: '+((j&&j.error)||''), 'bad'); return; }
   STATE.doc=j.panel; STATE.sel=[]; STATE.undoStack=[]; STATE.redoStack=[]; STATE.dirty=false; STATE.pageIdx=0;
   await PanelMgr.refreshList();
   PanelEd.renderAll();
   if(!silent) toast('已新建面板: '+STATE.doc.name, 'ok');
  }catch(e){ toast('新建失败: '+e, 'bad'); }
 },
 async rename(){
  if(!STATE.doc) return;
  const name=prompt('面板名称:', STATE.doc.name);
  if(name===null || !name.trim()) return;
  STATE.doc.name=name.trim(); markDirty(); await PanelEd.save(true);
 },
 async duplicate(){
  if(!STATE.doc) return;
  try{
   const j=await (await api('/api/panel/duplicate',{method:'POST',body:JSON.stringify({id:STATE.doc.id})})).json();
   if(!j||!j.ok){ toast('复制失败: '+((j&&j.error)||''), 'bad'); return; }
   await PanelMgr.refreshList(); await PanelMgr.select(j.panel.id);
   toast('已复制为: '+j.panel.name, 'ok');
  }catch(e){ toast('复制失败: '+e, 'bad'); }
 },
 async remove(){
  if(!STATE.doc) return;
  if(!confirm('删除面板「'+STATE.doc.name+'」？此操作不可恢复。')) return;
  try{
   const j=await (await api('/api/panel/delete',{method:'POST',body:JSON.stringify({id:STATE.doc.id})})).json();
   if(!j||!j.ok){ toast('删除失败: '+((j&&j.error)||''), 'bad'); return; }
   STATE.doc=null; STATE.sel=[];
   await PanelMgr.refreshList();
   if(STATE.panelList.length) await PanelMgr.select(STATE.panelList[0].id);
   else PanelEd.renderAll();
  }catch(e){ toast('删除失败: '+e, 'bad'); }
 },

 /* --- 工程: 新建 / 打开(.zcp/.zpo/.json) / 另存为(.zcp/.zpo 到指定路径) --- */
 async newProject(){
  if(STATE.mode==='run'){ await PanelRun.stop(); }
  const name=prompt('新建工程名称:', '面板'+(STATE.panelList.length+1));
  if(name===null || !name.trim()) return;
  const doc={schema:1,id:uid('p'),name:name.trim(),
   canvas:{w:1200,h:720,bg:'',grid:8,showGrid:true,snap:true},
   pages:[{id:'pg1',name:'页面1',controls:[]}]};
  try{
   const j=await (await api('/api/panel/save',{method:'POST',body:JSON.stringify({panel:doc})})).json();
   if(!j||!j.ok){ toast('新建工程失败: '+((j&&j.error)||''), 'bad'); return; }
   STATE.doc=j.panel; STATE.sel=[]; STATE.undoStack=[]; STATE.redoStack=[]; STATE.dirty=false; STATE.pageIdx=0;
   await PanelMgr.refreshList(); PanelEd.renderAll();
   toast('已新建工程: '+STATE.doc.name, 'ok');
  }catch(e){ toast('新建工程失败: '+e, 'bad'); }
 },
 openProject(){
  if(STATE.mode==='run'){ PanelRun.stop(); }
  PanelOpen.open();
 },
 async onOpenFile(input){
  const f=input.files && input.files[0];
  if(!f) return;
  const fd=new FormData(); fd.append('file', f);
  toast('正在打开工程文件: '+f.name+' …','warn');
  try{
   const r=await api('/api/panel/import',{method:'POST',body:fd});
   const j=await r.json();
   if(!j||!j.ok){ toast('打开工程失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad'); return; }
   await PanelMgr.refreshList();
   await PanelMgr.select(j.panel.id);
   toast('已打开工程: '+f.name+' → 面板「'+j.panel.name+'」', 'ok');
  }catch(e){ toast('打开工程失败: '+e, 'bad'); }
  finally{ try{ input.value=''; }catch(e){} }
 },
 async saveAs(){
  if(!STATE.doc) return;
  if(STATE.dirty) await PanelEd.save(true);
  PanelSaveAs.open();
 }
};

/* ================================================================
   另存为工程文件对话框 (PanelSaveAs): 路径输入 + 格式选择(.zcp/.zpo)
   ================================================================ */
const PanelSaveAs = {
 _fmt:'zcp',
 _curDir:'',        // 浏览中的当前目录
 _parent:'',
 _dirs:[],
 _drives:[],
 open(){
  if(!STATE.doc) return;
  const d=document.getElementById('panel_saveas');
  if(!d) return;
  const name=(STATE.doc.name||'panel').replace(/[\\/:*?"<>|]/g,'_');
  this._fmt='zcp';
  const radios=d.querySelectorAll('input[name="saveas_fmt"]');
  radios.forEach(r=>{ r.checked=(r.value==='zcp'); });
  const inp=document.getElementById('saveas_path');
  if(inp){
   // 默认: 数据目录 projects/panels/<工程名>.zcp
   inp.value=this._defPath(name, 'zcp');
   inp.focus();
   try{ inp.select(); }catch(e){}
  }
  const nm=document.getElementById('saveas_name'); if(nm) nm.textContent='当前工程: '+(STATE.doc.name||'');
  // 收起浏览器
  const br=document.getElementById('saveas_browser'); if(br) br.classList.remove('on');
  this._curDir=''; this._parent=''; this._dirs=[]; this._drives=[];
  this.refreshFinal();
  d.classList.add('on');
  document.addEventListener('keydown', this._keyHandler=ev=>{
   if(ev.key==='Escape') this.close();
   else if(ev.key==='Enter' && d.classList.contains('on')){ ev.preventDefault(); this.submit(); }
  });
 },
 close(){
  const d=document.getElementById('panel_saveas');
  if(d) d.classList.remove('on');
  if(this._keyHandler){ document.removeEventListener('keydown', this._keyHandler); this._keyHandler=null; }
 },
 /* ---- 文件夹浏览器 ---- */
 toggleBrowser(){
  const br=document.getElementById('saveas_browser');
  if(!br) return;
  if(br.classList.contains('on')){ br.classList.remove('on'); return; }
  br.classList.add('on');
  // 初始定位: 路径输入里已有的目录(若存在) → 否则数据根目录 → 否则磁盘列表
  const inp=document.getElementById('saveas_path');
  let start='';
  if(inp){
   const v=String(inp.value||'').trim().replace(/^"|"$/g,'');
   if(v){
    // 若输入的是文件路径, 取它的目录部分
    start=/[\\\/]$/.test(v)?v:v.replace(/[\\\/][^\\\/]*$/, '');
   }
  }
  this.goDir(start);
 },
 async goDir(p){
  try{
   const url='/api/panel/fs'+(p?('?path='+encodeURIComponent(p)):'');
   const r=await api(url);
   const j=await r.json();
   if(!r.ok || !j || !j.ok){
    // 目录不存在/无权限: 退回磁盘列表(不再提示错误)
    if(p){
     const r2=await api('/api/panel/fs');
     const j2=await r2.json();
     if(j2 && j2.ok){
      this._curDir=''; this._parent=''; this._dirs=j2.dirs||[]; this._drives=j2.drives||[];
      this.renderBrowser(); return;
     }
    }
    toast('浏览目录失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad'); return;
   }
   this._curDir=j.path||'';
   this._parent=j.parent||'';
   this._dirs=j.dirs||[];
   this._drives=j.drives||[];
   this.renderBrowser();
  }catch(e){ toast('浏览目录失败: '+e, 'bad'); }
 },
 goParent(){
  if(this._parent){ this.goDir(this._parent); }
  else this.goDir('');      // 回到磁盘列表
 },
 renderBrowser(){
  const pathEl=document.getElementById('sb_curpath');
  const listEl=document.getElementById('sb_list');
  const drvEl=document.getElementById('sb_drives');
  const selEl=document.getElementById('sb_sel');
  if(pathEl) pathEl.textContent=this._curDir||'(磁盘列表)';
  // 磁盘按钮(用 data-path 传路径, 避免 Windows 反斜杠在内联 onclick 中转义出错)
  if(drvEl){
   drvEl.innerHTML=(this._drives||[]).map(dr=>
    `<span class="sb-drive${this._curDir&&this._curDir.toUpperCase().startsWith(dr.toUpperCase())?' act':''}" data-path="${esc(dr)}" onclick="PanelSaveAs.goDir(this.dataset.path)">${esc(dr)}</span>`).join('');
  }
  if(listEl){
   if(!this._dirs.length){
    listEl.innerHTML='<div class="sb-empty">（没有子文件夹）</div>';
   }else{
    listEl.innerHTML=this._dirs.map(d=>
     `<div class="sb-dir" data-path="${esc(d.path)}" onclick="PanelSaveAs.goDir(this.dataset.path)">
       <span class="ic">📁</span><span class="nm">${esc(d.name)}</span><span class="go">打开 ›</span></div>`).join('');
   }
  }
  if(selEl) selEl.textContent=this._curDir?('当前文件夹: '+this._curDir):'未选择文件夹';
 },
 /* 选中当前浏览的文件夹 → 写入保存路径(目录 + 工程名 + 扩展名) */
 pickCurrent(){
  if(!this._curDir){ toast('请先进入一个文件夹','warn'); return; }
  const name=(STATE.doc&&STATE.doc.name||'panel').replace(/[\\/:*?"<>|]/g,'_');
  const dir=this._curDir.replace(/[\\\/]+$/,'');
  const p=dir+'\\'+name+'.'+this._fmt;
  const inp=document.getElementById('saveas_path');
  if(inp) inp.value=p;
  this.onPathInput();
  const br=document.getElementById('saveas_browser'); if(br) br.classList.remove('on');
 },
 _defPath(name, fmt){
  // 默认: 当前项目目录下的 panels/ (与面板数据同目录, 便于查找)
  const pid=(STATE.doc && STATE.doc.project_id) || '';
  const base=pid ? ('projects/'+pid+'/panels/'+name+'.'+fmt)
                 : ('projects/panels/'+name+'.'+fmt);
  return base;
 },
 /* 用户改了路径: 若扩展名是 .zcp/.zpo 则自动同步格式单选 */
 onPathInput(){
  const inp=document.getElementById('saveas_path');
  if(!inp) return;
  const ext=(String(inp.value||'').match(/\.([A-Za-z0-9]+)\s*$/)||[])[1];
  if(ext){
   const e=ext.toLowerCase();
   if(e==='zcp'||e==='zpo'){
    this._fmt=e;
    document.querySelectorAll('#panel_saveas input[name="saveas_fmt"]').forEach(r=>{ r.checked=(r.value===e); });
   }
  }
  this.refreshFinal();
 },
 /* 切换格式单选: 同步路径扩展名(.zcp <-> .zpo) */
 setFmt(fmt){
  this._fmt=(fmt==='zpo')?'zpo':'zcp';
  const inp=document.getElementById('saveas_path');
  if(inp){
   let v=String(inp.value||'').trim();
   if(/\.(zcp|zpo)\s*$/i.test(v)){
    v=v.replace(/\.(zcp|zpo)\s*$/i, '.'+this._fmt);
   }else if(v && !/[\\\/]$/.test(v)){
    v=v+'.'+this._fmt;
   }else if(v){
    // 目录(以 / 或 \ 结尾) → 补工程名 + 扩展名
    const name=(STATE.doc&&STATE.doc.name||'panel').replace(/[\\/:*?"<>|]/g,'_');
    v=v+name+'.'+this._fmt;
   }else{
    v=this._defPath((STATE.doc&&STATE.doc.name||'panel').replace(/[\\/:*?"<>|]/g,'_'), this._fmt);
   }
   inp.value=v;
  }
  this.refreshFinal();
 },
 /* 计算最终保存路径(与后端 /api/panel/export 规则一致) */
 _resolvePath(){
  const inp=document.getElementById('saveas_path');
  let p=String(inp?inp.value:'').trim().replace(/^"|"$/g,'');
  if(!p) return '';
  const fmt=this._fmt;
  // 目录 → 自动补 <工程名>.<fmt>
  if(/[\\\/]$/.test(p) || /\.(zcp|zpo)$/i.test(p)){
   if(/[\\\/]$/.test(p)){
    const name=(STATE.doc&&STATE.doc.name||'panel').replace(/[\\/:*?"<>|]/g,'_');
    p=p+name+'.'+fmt;
   }
   // 若已有扩展名与所选格式不一致 → 以所选格式为准
   if(/\.(zcp|zpo)$/i.test(p)) p=p.replace(/\.(zcp|zpo)$/i, '.'+fmt);
  }else{
   const ext=(p.match(/\.([A-Za-z0-9]+)$/)||[])[1];
   if(!ext) p=p+'.'+fmt;
   else if(ext.toLowerCase()!=='zcp' && ext.toLowerCase()!=='zpo') p=p+'.'+fmt;
   else p=p.replace(/\.(zcp|zpo)$/i, '.'+fmt);
  }
  return p;
 },
 refreshFinal(){
  const el=document.getElementById('saveas_final');
  if(el) el.textContent=this._resolvePath()||'(未填写)';
 },
 async submit(){
  if(!STATE.doc) return;
  const p=this._resolvePath();
  if(!p){ toast('请填写保存路径','bad'); return; }
  try{
   const r=await api('/api/panel/export',{method:'POST',body:JSON.stringify({panel:STATE.doc, path:p, format:this._fmt})});
   const j=await r.json();
   if(!j||!j.ok){ toast('另存为失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad'); return; }
   this.close();
   // 保存成功: 提示完整路径 + 打开文件夹按钮(避免找不到文件)
   const savedPath=j.path;
   toast('已保存为 '+String(j.format||'').toUpperCase()+' : '+savedPath, 'ok',
     {btn:{text:'📂 打开文件夹', onClick:()=>PanelSaveAs.openDir(savedPath)}, ms:6000});
   this._lastSavedPath=savedPath;
  }catch(e){ toast('另存为失败: '+e, 'bad'); }
 },
 /* 让服务端用系统资源管理器打开已保存文件所在目录 */
 async openDir(path){
  try{
   const r=await api('/api/panel/open-dir',{method:'POST',body:JSON.stringify({path:path})});
   const j=await r.json();
   if(!j||!j.ok) toast('打开文件夹失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad');
  }catch(e){ toast('打开文件夹失败: '+e, 'bad'); }
 }
};

/* ================================================================
   打开工程文件对话框 (PanelOpen): 浏览本机 .zcp/.zpo/.json 文件
   ================================================================ */
const PanelOpen = {
 _curDir:'', _parent:'', _dirs:[], _drives:[], _files:[],
 _picked:'',
 open(){
  const d=document.getElementById('panel_open');
  if(!d) return;
  const inp=document.getElementById('open_path');
  if(inp){ inp.value=''; inp.focus(); }
  this._curDir=''; this._parent=''; this._dirs=[]; this._drives=[]; this._files=[]; this._picked='';
  const br=document.getElementById('open_browser'); if(br) br.classList.remove('on');
  this.refreshFinal();
  d.classList.add('on');
  document.addEventListener('keydown', this._keyHandler=ev=>{
   if(ev.key==='Escape') this.close();
   else if(ev.key==='Enter' && d.classList.contains('on')){ ev.preventDefault(); this.submit(); }
  });
 },
 close(){
  const d=document.getElementById('panel_open');
  if(d) d.classList.remove('on');
  if(this._keyHandler){ document.removeEventListener('keydown', this._keyHandler); this._keyHandler=null; }
 },
 toggleBrowser(){
  const br=document.getElementById('open_browser');
  if(!br) return;
  if(br.classList.contains('on')){ br.classList.remove('on'); return; }
  br.classList.add('on');
  // 初始定位: 优先数据根目录(便携版=exe目录)的 projects/<id>/panels; 不存在则磁盘列表
  const pid=(STATE.doc && STATE.doc.project_id) || '';
  const start=pid ? ('projects/'+pid+'/panels') : 'projects';
  this.goDir(start);
 },
 async goDir(p){
  try{
   const url='/api/panel/fs?files=1'+(p?('&path='+encodeURIComponent(p)):'');
   const r=await api(url);
   const j=await r.json();
   if(!r.ok || !j || !j.ok){
    // 目录不存在: 退回磁盘列表
    if(p){
     const r2=await api('/api/panel/fs?files=1');
     const j2=await r2.json();
     if(j2 && j2.ok){
      this._curDir=''; this._parent=''; this._dirs=j2.dirs||[]; this._drives=j2.drives||[]; this._files=j2.files||[];
      this.renderBrowser(); return;
     }
    }
    toast('浏览目录失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad'); return;
   }
   this._curDir=j.path||'';
   this._parent=j.parent||'';
   this._dirs=j.dirs||[];
   this._drives=j.drives||[];
   this._files=j.files||[];
   this.renderBrowser();
  }catch(e){ toast('浏览目录失败: '+e, 'bad'); }
 },
 goParent(){
  if(this._parent){ this.goDir(this._parent); }
  else this.goDir('');
 },
 renderBrowser(){
  const pathEl=document.getElementById('ob_curpath');
  const listEl=document.getElementById('ob_list');
  const drvEl=document.getElementById('ob_drives');
  const selEl=document.getElementById('ob_sel');
  if(pathEl) pathEl.textContent=this._curDir||'(磁盘列表)';
  if(drvEl){
   drvEl.innerHTML=(this._drives||[]).map(dr=>
    `<span class="sb-drive${this._curDir&&this._curDir.toUpperCase().startsWith(dr.toUpperCase())?' act':''}" data-path="${esc(dr)}" onclick="PanelOpen.goDir(this.dataset.path)">${esc(dr)}</span>`).join('');
  }
  if(listEl){
   let h='';
   (this._dirs||[]).forEach(d=>{
    h+=`<div class="sb-dir" data-path="${esc(d.path)}" onclick="PanelOpen.goDir(this.dataset.path)">
      <span class="ic">📁</span><span class="nm">${esc(d.name)}</span><span class="go">打开 ›</span></div>`;
   });
   (this._files||[]).forEach(f=>{
    const sz=f.size<1024?(f.size+'B'):(Math.round(f.size/1024)+'KB');
    h+=`<div class="sb-dir sb-file${this._picked===f.path?' act':''}" data-path="${esc(f.path)}" onclick="PanelOpen.pickFile(this.dataset.path)">
      <span class="ic">📄</span><span class="nm">${esc(f.name)}</span><span class="go">${sz}</span></div>`;
   });
   listEl.innerHTML=h||'<div class="sb-empty">（此目录没有文件夹/工程文件）</div>';
  }
  if(selEl) selEl.textContent=this._picked?('已选: '+this._picked):'点击文件选中';
 },
 pickFile(p){
  this._picked=p;
  const inp=document.getElementById('open_path');
  if(inp) inp.value=p;
  this.refreshFinal();
  document.querySelectorAll('#ob_list .sb-file').forEach(el=>{
   el.classList.toggle('act', el.dataset.path===p);
  });
  const selEl=document.getElementById('ob_sel');
  if(selEl) selEl.textContent='已选: '+p;
 },
 openPicked(){
  if(!this._picked){ toast('请先点击选择一个工程文件','warn'); return; }
  this.submit();
 },
 onPathInput(){ this._picked=''; this.refreshFinal(); },
 refreshFinal(){
  const el=document.getElementById('open_final');
  if(el) el.textContent=(this._picked || (document.getElementById('open_path')||{}).value || '').trim() || '(未选择)';
 },
 async submit(){
  const inp=document.getElementById('open_path');
  const p=(this._picked || (inp?inp.value:'') || '').trim();
  if(!p){ toast('请选择要打开的工程文件','bad'); return; }
  try{
   const r=await api('/api/panel/import-path',{method:'POST',body:JSON.stringify({path:p})});
   const j=await r.json();
   if(!j||!j.ok){ toast('打开工程失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad'); return; }
   this.close();
   await PanelMgr.refreshList();
   await PanelMgr.select(j.panel.id);
   toast('已打开工程: '+(j.filename||'')+' → 面板「'+j.panel.name+'」', 'ok');
  }catch(e){ toast('打开工程失败: '+e, 'bad'); }
 }
};

/* ================================================================
   画布渲染 (PanelRender)
   控件渲染: 每个控件一个 div.pctl, 内部由 buildControlHtml() 生成 DOM
   ================================================================ */
function fmtVal(v, decimals){
 if(v===null||v===undefined||isNaN(v)) return '-';
 const d=decimals==null?1:decimals;
 const s=Number(v).toFixed(d);
 return d>0 ? s.replace(/\.?0+$/,'') || '0' : s;
}
function valueLabel(meta, v){
 // 按值表找标签(精确匹配)
 if(!meta || !meta.choices || !meta.choices.length) return null;
 const hit=meta.choices.find(x=>Number(x.value)===Number(v));
 return hit ? hit.label : null;
}
function hexColor(c, fallback){ return c || fallback || ''; }

/* ---------------------------------------------------------------- 值表(valueMap)多值匹配
   条目: {value:4, label, on, color, blink} 或 {values:[2,3], ...}
   支持 值单值 / values 数组 / "2,3" / "2-4" 范围写法 → 统一成数值数组 */
/* 序列触发: "4,5" / "4,5,6" / [4,5] → 数值数组 */
function parseSeq(v){
 if(v===null||v===undefined||v==='') return [];
 if(Array.isArray(v)) return v.map(x=>Number(x)).filter(x=>isFinite(x));
 const out=[];
 String(v).split(/[,，;；\s]+/).forEach(part=>{
  const n=parseFloat(part);
  if(isFinite(n)) out.push(n);
 });
 return out;
}
function _vmValues(entry){
 const out=[];
 const push=(x)=>{
  if(x===null||x===undefined||x==='') return;
  if(typeof x==='string'){
   const s=x.trim();
   if(!s) return;
   // "2,3" / "2-4" / "2~4"
   s.split(/[,，;；]/).forEach(part=>{
    const m=part.trim().match(/^(-?\d+(?:\.\d+)?)\s*[-~～]\s*(-?\d+(?:\.\d+)?)$/);
    if(m){ const a=parseFloat(m[1]), b=parseFloat(m[2]); if(isFinite(a)&&isFinite(b)){
      const lo=Math.min(a,b), hi=Math.max(a,b);
      if(hi-lo<=1000){ for(let i=Math.ceil(lo); i<=Math.floor(hi); i++) out.push(i); }
    } } else { const n=parseFloat(part); if(isFinite(n)) out.push(n); }
   });
   return;
  }
  const n=Number(x); if(isFinite(n)) out.push(n);
 };
 push(entry.value);
 if(Array.isArray(entry.values)) entry.values.forEach(push);
 else if(entry.values!==undefined) push(entry.values);
 return out;
}
/* 在 valueMap 里按值找条目(支持多值/范围) */
function valueMapHit(valueMap, v){
 if(!valueMap || !valueMap.length) return null;
 const n=Number(v);
 for(const e of (valueMap||[])){
  if(!e || typeof e!=='object') continue;
  const vs=_vmValues(e);
  if(vs.some(x=>x===n || Math.abs(x-n)<1e-9)) return e;
 }
 return null;
}
/* 值表行的"信号": 行里指定了 msg+signal 就用它, 否则用主绑定 */
function vmRowBinding(e, c){
 if(e && e.msg && e.signal) return {msg:String(e.msg), signal:String(e.signal)};
 return primaryBinding(c);
}
/* 取某个信号的当前值: valuesMap 是 {"MSG|SIG": {v,...}}; 没有则返回 undefined */
function _valOf(valuesMap, b){
 if(!valuesMap || !b) return undefined;
 const vv=valuesMap[b.msg+'|'+b.signal];
 return (vv && vv.v!==undefined) ? vv.v : undefined;
}
/* LED 状态: 由值表/开色/亮灭/闪烁算出 {on, color, blink}
   值表行可各自指定信号(msg/signal), 不指定则用主绑定; 按行序第一个命中的生效 */
function ledState(c, liveVal, valuesMap){
 const p=(c&&c.props)||{};
 const m=p.valueMap||[];
 let on=false, col=p.onColor||'', blink=false;
 if(m.length){
  let hit=null;
  for(const e of m){
   if(!e || typeof e!=='object') continue;
   const b=vmRowBinding(e, c);
   const v=(valuesMap!==undefined) ? _valOf(valuesMap, b)
                                    : ((e.msg&&e.signal)?undefined:liveVal);
   if(v===undefined) continue;
   const n=Number(v);
   const vs=_vmValues(e);
   if(vs.some(x=>x===n || Math.abs(x-n)<1e-9)){ hit=e; break; }
  }
  if(hit){ on=!!hit.on; col=hit.color||col; blink=!!hit.blink; }
 }else{ on=Number(liveVal)!==0; }
 return {on:on, color:col, blink:blink};
}
/* 图片多状态: 按值表行(可各自指定信号)找命中的 src */
function imageSrcFor(c, liveVal, valuesMap){
 const p=(c&&c.props)||{};
 let src=p.src||'';
 const m=p.valueMap||[];
 for(const e of m){
  if(!e || typeof e!=='object') continue;
  const b=vmRowBinding(e, c);
  const v=(valuesMap!==undefined) ? _valOf(valuesMap, b)
                                   : ((e.msg&&e.signal)?undefined:liveVal);
  if(v===undefined) continue;
  const n=Number(v);
  const vs=_vmValues(e);
  if(vs.some(x=>x===n || Math.abs(x-n)<1e-9)){
   if(e.src) src=e.src;
   break;
  }
 }
 return src;
}

/* 生成控件内部 DOM(设计态/运行态共用; 运行态读 state.values) */
/* 按钮类(按钮/触发按钮/状态按钮)显示文字: 直接用控件「名称」;
   名称未改(仍是类型默认名或空)时再用「文字」属性 p.text, 最后用默认文字。 */
function btnText(c, p, fallback){
 const name=String(c.name||'').trim();
 // 类型默认名(如 "按钮"/"触发按钮"/"状态按钮") 或空 → 用 文字属性 → 默认文字
 const typeDefault=(CTRL_META[c.type]||{}).name||'';
 if(name && name!==typeDefault && name!==fallback) return name;
 return String((p&&p.text)||fallback);
}
function controlInner(c, running, liveVal, valuesMap){
 const p=c.props||{};
 const pb=primaryBinding(c);
 const meta=pb?sigMeta(pb.msg,pb.signal):null;
 const v=(liveVal!==undefined && liveVal!==null) ? liveVal : undefined;
 switch(c.type){
  case 'label':{
   let t=String(p.text==null?'文本':p.text);
   if(meta && v!==undefined){ t=t.replace('{value}', fmtVal(v, 1)); }
   return `<span style="font-size:${intval(p.fontSize,14)}px;color:${hexColor(p.color)};text-align:${esc(p.align||'left')};width:100%">${esc(t)}</span>`;
  }
  case 'numeric':{
   const unit=p.unit||(meta&&meta.unit)||'';
   const s=v!==undefined?fmtVal(v,intval(p.decimals,1)):'--';
   const lab=v!==undefined&&meta?valueLabel(meta,v):null;
   return `<span style="font-size:${intval(p.fontSize,18)}px;color:${hexColor(p.color)}">${esc(s)}</span>`+
          (unit?`<span class="pu">${esc(unit)}</span>`:'')+
          (lab?`<span class="pu">${esc(lab)}</span>`:'');
  }
  case 'led':{
   if(v===undefined && valuesMap===undefined) return '<span class="leddot"></span>';
   const st=ledState(c, v, valuesMap);
   return `<span class="leddot" style="${st.on&&st.color?('--ledc:'+st.color):''}"></span>`;
  }
  case 'gauge': return gaugeSvg(c, v);
  case 'progress':{
   const mn=num(p.min,0), mx=num(p.max,100);
   let pct=v!==undefined?((num(v,mn)-mn)/(mx-mn||1)*100):0; pct=clamp(pct,0,100);
   return `<div class="pbar-fill" style="width:${pct}%;${p.color?('background:'+p.color):''}"></div>`+
          (p.showValue?`<span class="pv">${v!==undefined?fmtVal(v,1):''}</span>`:'');
  }
  case 'image':{
   // 多状态图: 值表行(可各自指定信号)命中时切换图片; 否则用默认 src
   const src=imageSrcFor(c, v, valuesMap);
   if(src) return `<img src="${esc(src)}" style="object-fit:${esc(p.fit||'contain')}" alt="">`;
   return '<span class="imgph">🖼 图片</span>';
  }
  case 'switch':{
   const on=(v!==undefined)?(Number(v)===Number(p.onValue)):(false);
   return `<div class="sw-track"><div class="sw-knob"></div><span class="sw-txt">${esc(on?(p.onLabel||'ON'):(p.offLabel||'OFF'))}</span></div>`;
  }
  case 'slider':{
   const mn=num(p.min,0), mx=num(p.max,100), st=num(p.step,1)||1;
   const val=v!==undefined?v:mn;
   return `<input type="range" min="${mn}" max="${mx}" step="${st}" value="${esc(String(val))}" ${running?'':'disabled'}>`+
          `<span class="sv">${v!==undefined?fmtVal(v,num(p.decimals,0)):(fmtVal(mn,num(p.decimals,0)))}${p.unit?(' '+esc(p.unit)):''}</span>`;
  }
  case 'numinput':{
   const val=v!==undefined?v:0;
   return `<input type="number" value="${esc(String(val))}" ${p.min!=null?('min="'+p.min+'"'):''} ${p.max!=null?('max="'+p.max+'"'):''} step="${num(p.step,1)||1}" ${running?'':'disabled'}>`;
  }
  case 'combo':{
   const ch=(p.choices&&p.choices.length)?p.choices:((meta&&meta.choices)||[]).map(x=>({value:x.value,label:x.label}));
   const opts=(ch.length?ch:[{value:0,label:'--'}]).map(x=>
    `<option value="${esc(String(x.value))}" ${(v!==undefined && Number(v)===Number(x.value))?'selected':''}>${esc(x.label)}</option>`).join('');
   return `<select ${running?'':'disabled'}>${opts}</select>`;
  }
  case 'button': return esc(btnText(c, p, '按钮'));
  case 'trigger': return esc(btnText(c, p, '触发'));
  case 'statebtn': return esc(btnText(c, p, '状态'));
  case 'radiogroup':{
   const ch=p.choices||[];
   return ch.map((x,i)=>`<label><input type="radio" name="rg_${esc(c.id)}" value="${esc(String(x.value))}" ${(v!==undefined&&Number(v)===Number(x.value))?'checked':''} ${running?'':'disabled'}><span>${esc(x.label)}</span></label>`).join('') || '<span style="opacity:.6;font-size:10px">（未设置选项）</span>';
  }
  case 'checkbox':{
   const chk=(v!==undefined && Number(v)===Number(p.onValue));
   return `<label><input type="checkbox" ${chk?'checked':''} ${running?'':'disabled'}><span>${esc(p.text||'复选')}</span></label>`;
  }
  case 'group': return `<div class="grp-title">${esc(p.title||'分组')}</div><div class="grp-body"></div>`;
  case 'tabs':{
   const tabs=p.tabs||[{id:'t1',name:'页签1'}];
   return `<div class="tabs-head">${tabs.map((t,i)=>`<span class="${i===0?'act':''}">${esc(t.name||('页签'+(i+1)))}</span>`).join('')}</div><div class="tabs-body"></div>`;
  }
  default: return '<span style="opacity:.6;font-size:10px">'+esc(c.type)+'</span>';
 }
}

function gaugeSvg(c, v){
 const p=c.props||{};
 const mn=num(p.min,0), mx=num(p.max,100);
 const t = (v!==undefined)?v:mn;
 let frac=(num(t,mn)-mn)/((mx-mn)||1); frac=clamp(frac,0,1);
 const A0=-220, A1=40;   // 角度(度): 从左下到右下
 const ang=(A0 + (A1-A0)*frac)*Math.PI/180;
 const cx=50, cy=52, r=36;
 // 弧线(用 path)
 const s0=A0*Math.PI/180, s1=A1*Math.PI/180;
 const x0=cx+r*Math.cos(s0), y0=cy+r*Math.sin(s0);
 const x1=cx+r*Math.cos(s1), y1=cy+r*Math.sin(s1);
 const arc=`M ${x0} ${y0} A ${r} ${r} 0 1 1 ${x1} ${y1}`;
 // 刻度
 const ticks=intval(p.ticks,6);
 let tk='';
 for(let i=0;i<=ticks;i++){
  const a=(A0+(A1-A0)*(i/ticks))*Math.PI/180;
  const r1=r-3, r2=r+2;
  tk+=`<line x1="${(cx+r1*Math.cos(a)).toFixed(2)}" y1="${(cy+r1*Math.sin(a)).toFixed(2)}" x2="${(cx+r2*Math.cos(a)).toFixed(2)}" y2="${(cy+r2*Math.sin(a)).toFixed(2)}" stroke="currentColor" stroke-width="1.2" opacity=".55"/>`;
 }
 // 指针
 const nx=cx+(r-8)*Math.cos(ang), ny=cy+(r-8)*Math.sin(ang);
 const unit=p.unit||'';
 const txt=(v!==undefined)?fmtVal(v,1):'--';
 return `<svg viewBox="0 0 100 100" preserveAspectRatio="xMidYMid meet">
  <path d="${arc}" fill="none" stroke="currentColor" stroke-width="6" opacity=".18" stroke-linecap="round"/>
  <path d="${arc}" fill="none" stroke="${esc(p.color||'var(--accent)')}" stroke-width="3" stroke-linecap="round"
        stroke-dasharray="${(frac*arcLen(r,A0,A1)).toFixed(1)} 9999"/>
  ${tk}
  <line x1="${cx}" y1="${cy}" x2="${nx.toFixed(2)}" y2="${ny.toFixed(2)}" stroke="${esc(p.color||'var(--accent)')}" stroke-width="2.2" stroke-linecap="round"/>
  <circle cx="${cx}" cy="${cy}" r="3.2" fill="${esc(p.color||'var(--accent)')}"/>
  <text x="50" y="72" text-anchor="middle" font-size="11" fill="currentColor" font-weight="bold">${esc(txt)}${unit?(' '+esc(unit)):''}</text>
  <text x="50" y="84" text-anchor="middle" font-size="7" fill="currentColor" opacity=".6">${esc(fmtVal(mn,0))} ~ ${esc(fmtVal(mx,0))}</text>
 </svg>`;
}
function arcLen(r, a0, a1){ return r * Math.abs((a1-a0)*Math.PI/180); }

/* 控件外层类名 */
function controlClass(c){
 return 'pctl v-'+c.type;
}

/* 在画布上创建一个控件 DOM */
function buildControlEl(c, running, liveVal, valuesMap){
 const d=document.createElement('div');
 d.className=controlClass(c);
 d.dataset.cid=c.id;
 d.style.left=c.x+'px'; d.style.top=c.y+'px';
 d.style.width=c.w+'px'; d.style.height=c.h+'px';
 d.style.zIndex=c.z||0;
 if(c.type==='led'){
  // 状态: 点亮(值表行可指定各自信号; 支持 blink 闪烁)
  if((liveVal!==undefined && liveVal!==null) || (valuesMap!==undefined && c.props && c.props.valueMap && c.props.valueMap.length)){
   const st=ledState(c, liveVal, valuesMap);
   if(st.on) d.classList.add('on');
   if(st.on && st.blink) d.classList.add('blink');
  }
 }
 if(c.type==='switch'){
  const p=c.props||{};
  const on=(liveVal!==undefined && liveVal!==null)?(Number(liveVal)===Number(p.onValue)):false;
  if(on) d.classList.add('on');
 }
 if(c.type==='progress' && (c.props||{}).vertical) d.classList.add('vert');
 if(!hasBinding(c) && c.type!=='group' && c.type!=='tabs' && c.type!=='label' && c.type!=='image') d.classList.add('unbound');
 if(c.locked) d.classList.add('locked');
 if(!running && STATE.sel.indexOf(c.id)>=0) d.classList.add('sel');
 // 控件名称: 默认显示在控件上方; y 很小(贴画布顶部)时放到控件内部左上角避免被裁掉
 const nameInside = (c.y||0) < 18;
 d.innerHTML=`<div class="pctl-name${nameInside?' inside':''}">${esc(c.name||c.type)}</div>`+controlInner(c, running, liveVal);
 d._lastVal=liveVal;
 // 悬浮提示: 控件名 + 各绑定信号(含备注)
 const bs=ctlBindings(c);
 if(bs.length){
  const lines=bs.map(b=>b.msg+'.'+b.signal+(b.label?('  · '+b.label):''));
  d.title=(c.name||c.type)+'\n'+lines.join('\n');
 }
 if(!running && STATE.sel.indexOf(c.id)>=0){
  ['nw','n','ne','e','se','s','sw','w'].forEach(h=>{
   const hd=document.createElement('div'); hd.className='phandle '+h; hd.dataset.handle=h;
   d.appendChild(hd);
  });
  // 选中控件上的"删除"按钮(点击直接删除该控件; 也可用 Delete 键 / 右键菜单 / 工具栏🗑)
  const del=document.createElement('button');
  del.className='pdel'; del.type='button'; del.textContent='✕';
  del.title='删除该控件 (Delete)';
  del.addEventListener('mousedown', ev=>{ ev.stopPropagation(); ev.preventDefault(); });
  del.addEventListener('click', ev=>{ ev.stopPropagation(); ev.preventDefault(); PanelEd.deleteControl(c.id); });
  d.appendChild(del);
 }
 return d;
}

/* ---------------------------------------------------------------- 画布渲染 */
function renderStage(){
 const doc=STATE.doc;
 const stage=document.getElementById('panel_stage');
 if(!stage) return;
 if(!doc){ stage.innerHTML='<div style="padding:40px;color:var(--text-muted)">请先新建或选择一个面板</div>'; stage.style.width='600px'; stage.style.height='400px'; return; }
 const cv=doc.canvas||{w:1200,h:720};
 stage.style.width=cv.w+'px'; stage.style.height=cv.h+'px';
 stage.style.setProperty('--grd', (cv.grid||8)+'px');
 stage.classList.toggle('nogrid', !cv.showGrid);
 stage.classList.toggle('runmode', STATE.mode==='run');
 // 缩放: transform
 stage.style.transform='scale('+STATE.zoom+')';
 const outer=document.getElementById('panel_stage_outer');
 if(outer){ outer.style.width=(cv.w*STATE.zoom)+'px'; outer.style.height=(cv.h*STATE.zoom)+'px'; }
 const zoomv=document.getElementById('panel_zoomval'); if(zoomv) zoomv.textContent=Math.round(STATE.zoom*100)+'%';
 const zr=document.getElementById('panel_zoom'); if(zr) zr.value=Math.round(STATE.zoom*100);
 const gb=document.getElementById('panel_gridbtn'); if(gb) gb.classList.toggle('act', !!cv.showGrid);

 /* --- 画布渲染: 运行态回显值(优先主绑定) --- */
 const running=(STATE.mode==='run');
 stage.innerHTML='';
 const ctrls=curControls();
 // 按 z 排序
 ctrls.slice().sort((a,b)=>(a.z||0)-(b.z||0)).forEach(c=>{
  let liveVal;
  const pb=primaryBinding(c);
  const valuesMap=(running && STATE.runState && STATE.runState.values) ? STATE.runState.values : undefined;
  if(running && valuesMap && pb){
   const vv=valuesMap[pb.msg+'|'+pb.signal];
   if(vv && vv.v!==undefined) liveVal=vv.v;
  }
  const el=buildControlEl(c, running, liveVal, valuesMap);
  stage.appendChild(el);
 });
 if(running){
  // 运行态控件事件绑定
  bindRunEvents(stage);
 }
 renderPages();
 renderObjects();
 PanelProps.render();
 refreshUndoButtons();
 // 操作提示条: 设计态且当前页还没有任何控件绑定信号时显示
 const tip=document.getElementById('panel_stage_tip');
 if(tip){
  const anyBound=curControls().some(c=>ctlBindings(c).length>0);
  tip.classList.toggle('hide', running || anyBound);
 }
}

function renderPages(){
 const el=document.getElementById('panel_pages');
 if(!el || !STATE.doc) return;
 const pages=STATE.doc.pages||[];
 el.innerHTML=pages.map((pg,i)=>
  `<span class="pgtab ${i===STATE.pageIdx?'act':''}" onclick="PanelEd.switchPage(${i})">${esc(pg.name||('页面'+(i+1)))}`+
  (pages.length>1?` <span class="px" onclick="event.stopPropagation();PanelEd.delPage(${i})" title="删除页签">✕</span>`:'')+`</span>`).join('')+
  `<span class="pgadd" onclick="PanelEd.addPage()" title="新增页签">＋ 页面</span>`;
}

/* ---------------------------------------------------------------- 运行态事件 */
/* 一个控件的可写绑定集合(按绑定顺序) */
function writableBindings(c){ return ctlBindings(c).filter(isWritableBinding); }
/* 控件写值: value=主绑定值, 其余绑定按值表/同值规则取值(写全部可写绑定, 一次请求) */
/* LED 点击发送: 按值表(valueMap)里每个信号选中的值生成待发送项
   - 值表行可指定 msg/signal; 没指定 → 归主绑定信号
   - 某信号在值表里没有行(未选值) → 用默认 0/1 循环值(defaultVal)
   - 某信号选了多个值 → 按当前值循环到下一个; 只选了 1 个 → 发该值 */
function ledClickItems(c, defaultVal){
 const p=c.props||{};
 const vm=Array.isArray(p.valueMap)?p.valueMap:[];
 const bs=ctlBindings(c);
 if(!bs.length) return [];
 const pb=primaryBinding(c);
 const out=[];
 const seen=new Set();
 bs.forEach(b=>{
  if(!isWritableBinding(b)) return;
  const key=b.msg+'|'+b.signal;
  if(seen.has(key)) return;
  seen.add(key);
  // 该信号对应的值表行: 行指定了该信号, 或行没指定信号(归主绑定)且该绑定是主绑定
  const rows=vm.filter(e=>{
   if(!e || typeof e!=='object') return false;
   if(e.msg && e.signal) return e.msg===b.msg && e.signal===b.signal;
   return sameBinding(b, pb);
  });
  // 收集该信号在值表里选中的所有值(去重、排序)
  const vals=[];
  rows.forEach(e=>_vmValues(e).forEach(x=>{ if(vals.indexOf(x)<0) vals.push(x); }));
  if(!vals.length){
   // 未选值 → 默认逻辑(0/1 循环值)
   out.push({msg:b.msg, signal:b.signal, value:defaultVal});
   return;
  }
  if(vals.length===1){ out.push({msg:b.msg, signal:b.signal, value:vals[0]}); return; }
  // 多值: 当前值 → 下一个(循环)
  const cur=liveValueOf(c);
  let i=vals.findIndex(x=>Number(x)===Number(cur));
  i=(i+1)%vals.length;
  out.push({msg:b.msg, signal:b.signal, value:vals[i]});
 });
 return out;
}
function bindingValuesFor(c, value){
 const bs=ctlBindings(c);
 const pb=primaryBinding(c);
 const out=[];
 bs.forEach(b=>{
  if(!isWritableBinding(b)) return;
  let v=value;
  if(!sameBinding(b,pb)){
   // 非主绑定: 按值表映射(同下标/同值), 无值表则用同值
   const p=c.props||{};
   const ch=(p.choices&&p.choices.length)?p.choices:((sigMeta(b.msg,b.signal)||{}).choices||[]);
   if(ch.length){
    const pch=(c.props||{}).choices;
    let idx=-1;
    if(pch&&pch.length){ idx=pch.findIndex(x=>Number(x.value)===Number(value)); }
    else { const pm=sigMeta(pb.msg,pb.signal)||{}; idx=(pm.choices||[]).findIndex(x=>Number(x.value)===Number(value)); }
    if(idx>=0 && ch[idx]) v=ch[idx].value;
   }
  }
  out.push({msg:b.msg, signal:b.signal, value:v});
 });
 return out;
}

function bindRunEvents(stage){
 const doc=STATE.doc;
 stage.querySelectorAll('.pctl').forEach(el=>{
  const cid=el.dataset.cid;
  const c=findControl(cid);
  if(!c) return;
  const hasWritable=writableBindings(c).length>0;
  const canWrite=hasWritable && STATE.runState && STATE.runState.is_owner && !STATE.runState.paused && STATE.runState.can && STATE.runState.can.connected;
  el.querySelectorAll('input,select,button').forEach(inp=>{
   inp.disabled=!canWrite;
  });
  if(!canWrite){
   // 只读控件: 点击时提示(避免"点了没反应"的困惑)
   el.onclick=()=>{
    if(!hasWritable){
     toast('该控件只读(仅显示): 点击不会发送信号 — 在「信号绑定」里把方向改为 只写/读写 即可发送','warn');
    }else if(STATE.runState && STATE.runState.is_owner===false){
     toast('面板运行态由他人占用, 当前只读','warn');
    }else if(STATE.runState && STATE.runState.paused){
     toast('测试运行中，面板已暂停','warn');
    }
   };
   return;
  }
  const send=(val)=>PanelRun.write(c, val);
  switch(c.type){
   case 'slider':{
    const inp=el.querySelector('input[type=range]');
    if(inp){ let last=0; inp.oninput=()=>{ const now=Date.now(); if(now-last<60 && !inp._force){ inp._force=true; return; } last=now; const val=num(inp.value,0); el.querySelector('.sv').textContent=fmtVal(val, num((c.props||{}).decimals,0))+((c.props||{}).unit?(' '+(c.props||{}).unit):''); send(val); }; }
    break;
   }
   case 'switch':{
    el.onclick=()=>{ const p=c.props||{}; const cur=liveValueOf(c); const on=(cur!==null && Number(cur)===Number(p.onValue)); send(on?p.offValue:p.onValue); };
    break;
   }
   case 'button':{
    const p=c.props||{};
    // 序列触发(按钮): 配置 sequence 时按下按序写入多个值
    el.onmousedown=()=>{
     el._pressed=true;
     const seq=parseSeq(p.sequence);
     if(seq.length>1){ PanelRun.sendSequence(c, seq, intval(p.interval_ms, 500)); return; }
     send(p.pressValue);
    };
    el.onmouseup=()=>{ el._pressed=false; send(p.releaseValue); };
    el.onmouseleave=()=>{ if(el._pressed){ el._pressed=false; send(p.releaseValue); } };
    break;
   }
   case 'trigger':{
    const p=c.props||{};
    // 序列触发: 配置了 sequence(多值, 如 4,5) 时点一次按序写入多个值(间隔 interval_ms)
    el.onclick=()=>{
     const seq=parseSeq(p.sequence);
     if(seq.length>1){ PanelRun.sendSequence(c, seq, intval(p.interval_ms, 500)); return; }
     send(p.triggerValue);
    };
    break;
   }
   case 'statebtn':{
    const p=c.props||{};
    const ch=(p.choices||[]).length?p.choices:((sigMeta(primaryBinding(c).msg,primaryBinding(c).signal)||{}).choices||[]);
    if(ch.length){
     el.onclick=()=>{ const cur=liveValueOf(c); let i=ch.findIndex(x=>Number(x.value)===Number(cur)); i=(i+1)%ch.length; send(ch[i].value); };
    }
    break;
   }
   case 'radiogroup':{
    el.querySelectorAll('input[type=radio]').forEach(r=>{ r.onchange=()=>{ if(r.checked) send(num(r.value,0)); }; });
    break;
   }
   case 'checkbox':{
    const p=c.props||{};
    el.querySelectorAll('input[type=checkbox]').forEach(r=>{ r.onchange=()=>send(r.checked?p.onValue:p.offValue); });
    break;
   }
   case 'numinput':{
    const inp=el.querySelector('input');
    if(inp) inp.onchange=()=>{ const v=num(inp.value,0); send(v); };
    break;
   }
   case 'combo':{
    const sel=el.querySelector('select');
    if(sel) sel.onchange=()=>send(num(sel.value,0));
    break;
   }
   case 'led':{
    // LED 可写绑定: 点击按"值表里各信号选中的值"发送(每个信号发自己的值);
    // 某信号没选值(无值表行) → 按默认逻辑 0/1 循环
    el.onclick=()=>{
     const cur=liveValueOf(c);
     const defVal=(cur!==null && Number(cur)===1)?0:1;
     const items=ledClickItems(c, defVal);
     if(items.length){ PanelRun.writeItems(c, items); return; }
     send(defVal);
    };
    el.style.cursor='pointer';
    break;
   }
  }
 });
}
function liveValueOf(c){
 if(!STATE.runState || !STATE.runState.values) return null;
 const pb=primaryBinding(c);
 if(pb){
  const vv=STATE.runState.values[pb.msg+'|'+pb.signal];
  if(vv) return vv.v;
 }
 // 主绑定无值时: 用第一个有值的绑定
 const bs=ctlBindings(c);
 for(const b of bs){ const vv=STATE.runState.values[b.msg+'|'+b.signal]; if(vv) return vv.v; }
 return null;
}

/* ================================================================
   编辑器交互 (PanelEd)
   ================================================================ */
let _drag=null, _marquee=null, _guideEls=[];
function stagePoint(ev){
 const stage=document.getElementById('panel_stage');
 const r=stage.getBoundingClientRect();
 const x=(ev.clientX-r.left)/STATE.zoom;
 const y=(ev.clientY-r.top)/STATE.zoom;
 return {x, y};
}
function snapObj(){
 const cv=(STATE.doc&&STATE.doc.canvas)||{grid:8,snap:true};
 return {grid:Math.max(2,intval(cv.grid,8)), on:!!cv.snap};
}
function snapV(v){ const s=snapObj(); return s.on ? Math.round(v/s.grid)*s.grid : Math.round(v); }

const PanelEd = {
 /* --- 整体渲染 --- */
 renderAll(){
  // 工具箱
  this.renderTools();
  renderStage();
  this.updateModeUi();
 },
 renderTools(){
  const el=document.getElementById('panel_tools');
  if(!el) return;
  const byCat={};
  Object.keys(CTRL_META).forEach(t=>{ const m=CTRL_META[t]; (byCat[m.cat]=byCat[m.cat]||[]).push([t,m]); });
  el.innerHTML=CAT_ORDER.map(cat=>{
   const items=byCat[cat]||[];
   if(!items.length) return '';
   return `<div class="ptool-cat">${esc(cat)}</div>`+items.map(([t,m])=>
    `<div class="ptool-item" draggable="true" data-type="${t}" title="拖到画布或点击添加: ${esc(m.name)}">
      <span class="ic">${m.icon}</span><span>${esc(m.name)}</span></div>`).join('');
  }).join('');
  el.querySelectorAll('.ptool-item').forEach(it=>{
   it.addEventListener('dragstart', ev=>{
    ev.dataTransfer.setData('text/plain', 'newctl:'+it.dataset.type);
    ev.dataTransfer.effectAllowed='copy';
   });
   it.addEventListener('click', ev=>{
    // 点击添加到画布中心(便于触屏/无拖拽场景)
    const c=PanelEd.addControl(it.dataset.type);
    if(c){ const stage=document.getElementById('panel_stage'); const cv=STATE.doc.canvas||{w:1200,h:720};
     c.x=snapV(Math.max(0,(cv.w-c.w)/2)); c.y=snapV(Math.max(0,(cv.h-c.h)/2));
     renderStage(); }
   });
  });
 },

 /* --- 添加控件 --- */
 addControl(type, x, y){
  if(!STATE.doc) return null;
  const m=CTRL_META[type]; if(!m) return null;
  pushUndo();
  const props=JSON.parse(JSON.stringify(m.props||{}));
  const c={ id:uid('c'), type:type, name:m.name, x:snapV(x||0), y:snapV(y||0), w:m.w, h:m.h,
            z:(curControls().length||0)+1, locked:false, visible:true,
            binding:null, props:props };
  curControls().push(c);
  STATE.sel=[c.id];
  markDirty();
  return c;
 },

 /* --- 选择 --- */
 select(id, additive){
  if(additive){
   const i=STATE.sel.indexOf(id);
   if(i>=0) STATE.sel.splice(i,1); else STATE.sel.push(id);
  } else STATE.sel=[id];
  renderStage();
 },
 clearSel(){ STATE.sel=[]; renderStage(); },
 selectAll(){ STATE.sel=curControls().map(c=>c.id); renderStage(); },
 selectedControls(){ return STATE.sel.map(id=>findControl(id)).filter(Boolean); },

 /* --- 对齐/等距 --- */
 align(mode){
  const cs=this.selectedControls();
  if(cs.length<2){ toast('请先选择至少 2 个控件','warn'); return; }
  pushUndo();
  const xs=cs.map(c=>c.x), xe=cs.map(c=>c.x+c.w), ys=cs.map(c=>c.y), ye=cs.map(c=>c.y+c.h);
  if(mode==='left'){ const lo=Math.min(...xs); cs.forEach(c=>c.x=lo); }
  else if(mode==='right'){ const hi=Math.max(...xe); cs.forEach(c=>c.x=hi-c.w); }
  else if(mode==='hcenter'){ const mid=(Math.min(...xs)+Math.max(...xe))/2; cs.forEach(c=>c.x=Math.round(mid-c.w/2)); }
  else if(mode==='top'){ const lo=Math.min(...ys); cs.forEach(c=>c.y=lo); }
  else if(mode==='bottom'){ const hi=Math.max(...ye); cs.forEach(c=>c.y=hi-c.h); }
  else if(mode==='vcenter'){ const mid=(Math.min(...ys)+Math.max(...ye))/2; cs.forEach(c=>c.y=Math.round(mid-c.h/2)); }
  markDirty(); renderStage(); this.selDirtyAndSave();
 },
 distribute(axis){
  const cs=this.selectedControls();
  if(cs.length<3){ toast('请先选择至少 3 个控件','warn'); return; }
  pushUndo();
  if(axis==='h'){
   cs.sort((a,b)=>a.x-b.x);
   const total=cs.reduce((s,c)=>s+c.w,0);
   const span=(cs[cs.length-1].x+cs[cs.length-1].w)-cs[0].x;
   const gap=(span-total)/(cs.length-1);
   let x=cs[0].x;
   cs.forEach(c=>{ c.x=Math.round(x); x+=c.w+gap; });
  }else{
   cs.sort((a,b)=>a.y-b.y);
   const total=cs.reduce((s,c)=>s+c.h,0);
   const span=(cs[cs.length-1].y+cs[cs.length-1].h)-cs[0].y;
   const gap=(span-total)/(cs.length-1);
   let y=cs[0].y;
   cs.forEach(c=>{ c.y=Math.round(y); y+=c.h+gap; });
  }
  markDirty(); renderStage(); this.selDirtyAndSave();
 },
 selDirtyAndSave(){ /* 会自动保存(防抖) */ this.scheduleSave(); },

 /* --- 关联信号(工具栏按钮 / 双击 / 右键菜单 共用) --- */
 bindSelected(){
  const cs=this.selectedControls();
  if(!cs.length){ toast('请先选择一个控件(点击画布上的控件)', 'warn'); return; }
  PanelPicker.open();
 },

 /* --- 剪贴板 --- */
 copy(){
  const cs=this.selectedControls();
  if(!cs.length) return;
  STATE.clip=JSON.parse(JSON.stringify(cs));
  toast('已复制 '+cs.length+' 个控件', '');
 },
 paste(){
  if(!STATE.clip || !STATE.clip.length) return;
  pushUndo();
  const added=[];
  STATE.clip.forEach(src=>{
   const c=JSON.parse(JSON.stringify(src));
   c.id=uid('c'); c.x=(c.x||0)+16; c.y=(c.y||0)+16;
   curControls().push(c); added.push(c.id);
  });
  STATE.sel=added; markDirty(); renderStage(); this.scheduleSave();
 },
 cut(){ this.copy(); this.del(); },
 del(){
  const ids=STATE.sel.slice();
  if(!ids.length) return;
  pushUndo();
  const pg=curPage(); if(!pg) return;
  pg.controls=pg.controls.filter(c=>ids.indexOf(c.id)<0);
  STATE.sel=[]; markDirty(); renderStage(); this.scheduleSave();
 },
 /* 删除单个指定控件(选中控件上的 ✕ 按钮 / 属性面板「删除控件」/ 右键菜单) */
 deleteControl(id){
  const pg=curPage(); if(!pg) return;
  if(!pg.controls.some(c=>c.id===id)) return;
  pushUndo();
  pg.controls=pg.controls.filter(c=>c.id!==id);
  STATE.sel=STATE.sel.filter(x=>x!==id);
  markDirty(); renderStage(); this.scheduleSave();
 },
 toggleLock(){
  const cs=this.selectedControls();
  if(!cs.length) return;
  pushUndo();
  const lockAll=!cs.every(c=>c.locked);
  cs.forEach(c=>c.locked=lockAll);
  markDirty(); renderStage(); this.scheduleSave();
 },
 bringFront(){ const cs=this.selectedControls(); if(!cs.length) return; pushUndo(); cs.forEach(c=>c.z=(Math.max(0,...curControls().map(x=>x.z||0))+1)); markDirty(); renderStage(); this.scheduleSave(); },
 sendBack(){ const cs=this.selectedControls(); if(!cs.length) return; pushUndo(); cs.forEach(c=>c.z=0); markDirty(); renderStage(); this.scheduleSave(); },
 toggleGrid(){
  if(!STATE.doc) return;
  const cv=STATE.doc.canvas||(STATE.doc.canvas={w:1200,h:720,grid:8});
  cv.showGrid=!cv.showGrid; markDirty(); renderStage(); this.scheduleSave();
 },
 setZoom(v){ STATE.zoom=clamp(num(v,100)/100,0.4,2.0); renderStage(); },
 setSnap(flag){ if(!STATE.doc) return; const cv=STATE.doc.canvas||(STATE.doc.canvas={w:1200,h:720,grid:8}); cv.snap=!!flag; markDirty(); renderStage(); this.scheduleSave(); },

 /* --- 页签 --- */
 switchPage(i){ STATE.pageIdx=i; STATE.sel=[]; renderStage(); },
 addPage(){
  if(!STATE.doc) return;
  pushUndo();
  const name=prompt('新页签名称:', '页面'+((STATE.doc.pages||[]).length+1));
  if(name===null) return;
  STATE.doc.pages.push({id:uid('pg'), name:name.trim()||('页面'+(STATE.doc.pages.length+1)), controls:[]});
  STATE.pageIdx=STATE.doc.pages.length-1; STATE.sel=[]; markDirty(); renderStage(); this.scheduleSave();
 },
 delPage(i){
  if(!STATE.doc || STATE.doc.pages.length<=1) return;
  if(!confirm('删除页签「'+STATE.doc.pages[i].name+'」及其中的全部控件？')) return;
  pushUndo();
  STATE.doc.pages.splice(i,1);
  STATE.pageIdx=clamp(STATE.pageIdx,0,STATE.doc.pages.length-1); STATE.sel=[];
  markDirty(); renderStage(); this.scheduleSave();
 },

 /* --- 撤销/重做 --- */
 undo(){
  if(!STATE.undoStack.length) return;
  STATE.redoStack.push(docJson());
  STATE.doc=JSON.parse(STATE.undoStack.pop());
  STATE.sel=STATE.sel.filter(id=>findControl(id));
  STATE.pageIdx=clamp(STATE.pageIdx,0,Math.max(0,(STATE.doc.pages||[]).length-1));
  markDirty(); renderStage(); this.scheduleSave();
 },
 redo(){
  if(!STATE.redoStack.length) return;
  STATE.undoStack.push(docJson());
  STATE.doc=JSON.parse(STATE.redoStack.pop());
  STATE.sel=STATE.sel.filter(id=>findControl(id));
  STATE.pageIdx=clamp(STATE.pageIdx,0,Math.max(0,(STATE.doc.pages||[]).length-1));
  markDirty(); renderStage(); this.scheduleSave();
 },

 /* --- 保存 --- */
 _saveTimer:null,
 scheduleSave(){
  if(this._saveTimer) clearTimeout(this._saveTimer);
  this._saveTimer=setTimeout(()=>{ this.save(true); }, 700);
 },
 async save(silent){
  if(!STATE.doc) return;
  try{
   const j=await (await api('/api/panel/save',{method:'POST',body:JSON.stringify({panel:STATE.doc})})).json();
   if(!j||!j.ok){ toast('保存失败: '+((j&&j.error)||''), 'bad'); return; }
   STATE.dirty=false; refreshUndoButtons();
   PanelMgr.refreshList();
   if(!silent) toast('已保存: '+STATE.doc.name, 'ok');
  }catch(e){ toast('保存失败: '+e, 'bad'); }
 },

 /* --- 模式切换 --- */
 updateModeUi(){
  const rb=document.getElementById('panel_run');
  const running=STATE.mode==='run';
  if(rb){ rb.textContent=running?'■ 停止运行':'▶ 运行'; rb.classList.toggle('n', running); rb.classList.toggle('y', !running); }
  const dis=running;
  ['panel_undo','panel_redo'].forEach(id=>{ const b=document.getElementById(id); if(b) b.disabled=dis; });
  const tb=document.getElementById('panel_toolbar');
  if(tb) tb.classList.toggle('dis', running);
  document.querySelectorAll('#panel_toolbar .tbtn').forEach(b=>b.disabled=running);
 },

 /* --- 键盘快捷键 --- */
 onKey(ev){
  if(!STATE.doc) return;
  const t=ev.target;
  const editing = t && (t.tagName==='INPUT'||t.tagName==='TEXTAREA'||t.tagName==='SELECT'||t.isContentEditable);
  if(editing) return;
  const k=ev.key.toLowerCase();
  if(ev.ctrlKey||ev.metaKey){
   if(k==='s'){ ev.preventDefault(); this.save(); }
   else if(k==='z' && !ev.shiftKey){ ev.preventDefault(); this.undo(); }
   else if(k==='y' || (k==='z'&&ev.shiftKey)){ ev.preventDefault(); this.redo(); }
   else if(k==='c'){ ev.preventDefault(); this.copy(); }
   else if(k==='x'){ ev.preventDefault(); this.cut(); }
   else if(k==='v'){ ev.preventDefault(); this.paste(); }
   else if(k==='a'){ ev.preventDefault(); this.selectAll(); }
   return;
  }
  if(STATE.mode==='run') return;
  if(k==='delete'||k==='backspace'){ ev.preventDefault(); this.del(); return; }
  if(k==='escape'){ this.clearSel(); return; }
  if(['arrowleft','arrowright','arrowup','arrowdown'].indexOf(k)>=0){
   const cs=this.selectedControls(); if(!cs.length) return;
   ev.preventDefault();
   const step=ev.shiftKey?snapObj().grid:1;
   const dx=(k==='arrowleft'?-step:(k==='arrowright'?step:0));
   const dy=(k==='arrowup'?-step:(k==='arrowdown'?step:0));
   pushUndo();
   cs.forEach(c=>{ c.x=Math.max(0,(c.x||0)+dx); c.y=Math.max(0,(c.y||0)+dy); });
   markDirty(); renderStage(); this.scheduleSave();
  }
 }
};

/* ---------------------------------------------------------------- 画布鼠标交互 */
function initCanvasEvents(){
 const stage=document.getElementById('panel_stage');
 const wrap=document.getElementById('panel_stage_scroll');
 if(!stage || stage._bound) return;
 stage._bound=true;

 stage.addEventListener('mousedown', ev=>{
  if(STATE.mode==='run') return;
  if(ev.button!==0) return;
  const hd=ev.target.closest && ev.target.closest('.phandle');
  if(hd){ startResize(ev, hd); return; }
  const el=ev.target.closest && ev.target.closest('.pctl');
  if(el){
   const cid=el.dataset.cid;
   const c=findControl(cid);
   if(!c) return;
   if(ev.ctrlKey||ev.metaKey||ev.shiftKey){ PanelEd.select(cid,true); }
   else if(STATE.sel.indexOf(cid)<0){ PanelEd.select(cid); }
   if(c.locked) return;
   startDrag(ev);            // 已选中的集合一起移动
   return;
  }
  // 空白: 开始框选或点击取消
  if(ev.target===stage){ startMarquee(ev); }
 });
/* 双击命中: 以指针位置为中心, 扩大范围查找控件(容忍点在控件外侧几像素/间隙里) */
function controlAtPoint(clientX, clientY, tolerance){
 const stage=document.getElementById('panel_stage');
 if(!stage) return null;
 const sr=stage.getBoundingClientRect();
 const px=(clientX-sr.left)/STATE.zoom;   // 画布坐标(考虑缩放)
 const py=(clientY-sr.top)/STATE.zoom;
 const tol=(tolerance==null?10:tolerance)/STATE.zoom;
 const cs=curControls();
 let best=null, bestZ=-Infinity, bestD=Infinity;
 cs.forEach(c=>{
  const x0=c.x, y0=c.y, x1=c.x+c.w, y1=c.y+c.h;
  if(px>=x0-tol && px<=x1+tol && py>=y0-tol && py<=y1+tol){
   // 优先: 包含点; 其次 z 高; 再其次距离近
   const inside=(px>=x0&&px<=x1&&py>=y0&&py<=y1);
   const dx=Math.max(x0-px, 0, px-x1), dy=Math.max(y0-py, 0, py-y1);
   const d=Math.sqrt(dx*dx+dy*dy);
   const z=(c.z||0);
   if(!best || (inside && !best.inside) ||
      (inside===best.inside && (z>bestZ || (z===bestZ && d<bestD)))){
    best={c:c, inside:inside}; bestZ=z; bestD=d;
   }
  }
 });
 return best ? best.c : null;
}

 stage.addEventListener('dblclick', ev=>{
  if(STATE.mode!=='design') return;
  const el=ev.target.closest && ev.target.closest('.pctl');
  let c=el?findControl(el.dataset.cid):null;
  if(!c){
   // 点空/边缘: 按位置扩大范围找最近的控件(10px 容差, 适配小控件与边缘)
   c=controlAtPoint(ev.clientX, ev.clientY, 10);
  }
  if(!c) return;
  PanelEd.select(c.id);
  // 双击控件 = 关联 DBC 信号(选择器, 可多选); 已绑定时为追加绑定
  if(c.type==='label' && !c.bindings.length) focusProps();
  else PanelPicker.open();
 });
 // 右键菜单: 关联信号 / 追加信号 / 清除绑定 / 复制 / 粘贴 / 删除 / 锁定 / 层级
 stage.addEventListener('contextmenu', ev=>{
  if(STATE.mode!=='design') return;
  const el=ev.target.closest && ev.target.closest('.pctl');
  if(!el) return;
  ev.preventDefault();
  const c=findControl(el.dataset.cid);
  if(!c) return;
  if(STATE.sel.indexOf(c.id)<0) PanelEd.select(c.id);
  showControlMenu(ev.clientX, ev.clientY, c);
 });
 // 从工具箱拖入
 stage.addEventListener('dragover', ev=>{ ev.preventDefault(); ev.dataTransfer.dropEffect='copy'; });
 stage.addEventListener('drop', ev=>{
  if(STATE.mode!=='design') return;
  ev.preventDefault();
  const data=ev.dataTransfer.getData('text/plain')||'';
  if(!data.startsWith('newctl:')) return;
  const type=data.slice(7);
  const pt=stagePoint(ev);
  const m=CTRL_META[type]; if(!m) return;
  const c=PanelEd.addControl(type, pt.x-m.w/2, pt.y-m.h/2);
  renderStage();
  if(c){ PanelEd.scheduleSave(); }
 });
// 滚轮: 画布缩放(Ctrl+滚轮)
 wrap.addEventListener('wheel', ev=>{
  if(ev.ctrlKey){
   ev.preventDefault();
   const dz = ev.deltaY<0 ? 0.08 : -0.08;
   PanelEd.setZoom((STATE.zoom+dz)*100);
  }
 }, {passive:false});
 // 点击空白/其它处 → 关闭右键菜单
 document.addEventListener('mousedown', ev=>{
  const m=document.getElementById('panel_ctx');
  if(m && m.classList.contains('on') && !(ev.target.closest && ev.target.closest('#panel_ctx'))) hideControlMenu();
 });
 document.addEventListener('keydown', ev=>{ if(ev.key==='Escape') hideControlMenu(); });
 // 运行态: 鼠标按下期间不重建控件 innerHTML(否则 mousedown/mouseup 落在不同元素上, click 丢失)
 document.addEventListener('mousedown', ()=>{ STATE._pressing=true; }, true);
 document.addEventListener('mouseup', ()=>{ STATE._pressing=false; }, true);
 document.addEventListener('touchstart', ()=>{ STATE._pressing=true; }, {capture:true, passive:true});
 document.addEventListener('touchend', ()=>{ STATE._pressing=false; }, {capture:true, passive:true});
 window.addEventListener('blur', ()=>{ STATE._pressing=false; });
}

/* ---- 控件右键菜单 ---- */
function hideControlMenu(){ const m=document.getElementById('panel_ctx'); if(m){ m.classList.remove('on'); m.innerHTML=''; } }
function showControlMenu(x, y, c){
 const m=document.getElementById('panel_ctx');
 if(!m) return;
 const bs=ctlBindings(c);
 const multi=STATE.sel.length>1 && STATE.sel.indexOf(c.id)>=0;   // 多选状态右键
 const item=(label, fn, cls)=>`<div class="ctx-item${cls?(' '+cls):''}" data-act="${esc(fn)}">${label}</div>`;
 const acts={
  bind: ()=>PanelPicker.open(),                    // 关联信号(追加)
  replace: ()=>PanelPicker.open({replace:true}),  // 替换首个绑定
  clear: ()=>PanelProps.clearBind(),
  copy: ()=>PanelEd.copy(), paste: ()=>PanelEd.paste(),
  lock: ()=>PanelEd.toggleLock(), front: ()=>PanelEd.bringFront(),
  back: ()=>PanelEd.sendBack(),
  // 多选右键: 删除全部选中的控件; 单选右键: 只删被右键的这个控件
  del: ()=>multi ? PanelEd.del() : PanelEd.deleteControl(c.id)
 };
 let h=`<div class="ctx-hd">${esc(c.name||CTRL_META[c.type]&&CTRL_META[c.type].name||c.type)} · ${bs.length} 个绑定</div>`;
 h+=`<div class="ctx-item" data-act="bind">🔗 关联信号…${bs.length?'（追加）':''}</div>`;
 if(bs.length){
  h+=`<div class="ctx-item" data-act="replace">⇄ 替换首个信号…</div>`;
  h+=`<div class="ctx-item" data-act="clear">✕ 清除全部绑定</div>`;
 }
 h+=`<div class="ctx-sep"></div>`;
 h+=`<div class="ctx-item" data-act="copy">⧉ 复制</div><div class="ctx-item" data-act="paste">📋 粘贴</div>`;
 h+=`<div class="ctx-item" data-act="lock">🔒 ${c.locked?'解锁':'锁定'}</div>`;
 h+=`<div class="ctx-item" data-act="front">⬆ 置顶</div><div class="ctx-item" data-act="back">⬇ 置底</div>`;
 h+=`<div class="ctx-sep"></div><div class="ctx-item danger" data-act="del">${multi?('🗑 删除所选 '+STATE.sel.length+' 个控件'):'🗑 删除该控件'}</div>`;
 m.innerHTML=h;
 m.style.left=Math.min(x, window.innerWidth-200)+'px';
 m.style.top=Math.min(y, window.innerHeight-260)+'px';
 m.classList.add('on');
 m.querySelectorAll('.ctx-item').forEach(it=>{
  it.onclick=()=>{ const fn=acts[it.dataset.act]; hideControlMenu(); if(fn) fn(); };
 });
}

function startDrag(ev){
 const stage=document.getElementById('panel_stage');
 const pt=stagePoint(ev);
 const cs=PanelEd.selectedControls().filter(c=>!c.locked);
 if(!cs.length) return;
 _drag={start:pt, items:cs.map(c=>({c:c, x0:c.x, y0:c.y, w0:c.w, h0:c.h})), moved:false, undoPushed:false,
        left:cs.map(c=>c.x), right:cs.map(c=>c.x+c.w), top:cs.map(c=>c.y), bottom:cs.map(c=>c.y+c.h)};
 document.addEventListener('mousemove', onDragMove);
 document.addEventListener('mouseup', onDragUp);
 ev.preventDefault();
}
function onDragMove(ev){
 if(!_drag) return;
 const stage=document.getElementById('panel_stage');
 if(!stage) return;
 const pt=stagePoint(ev);
 let dx=pt.x-_drag.start.x, dy=pt.y-_drag.start.y;
 if(!_drag.moved && Math.abs(dx)<2 && Math.abs(dy)<2) return;
 if(!_drag.undoPushed){ pushUndo(); _drag.undoPushed=true; }
 _drag.moved=true;
 const s=snapObj();
 let ndx=dx, ndy=dy;
 // 吸附: 网格 + 其它控件边缘/中线对齐
 if(s.on){ ndx=Math.round((_drag.items[0].x0+dx)/s.grid)*s.grid-_drag.items[0].x0;
           ndy=Math.round((_drag.items[0].y0+dy)/s.grid)*s.grid-_drag.items[0].y0; }
 _drag.items.forEach(it=>{
  it.c.x=Math.max(0, it.x0+ndx); it.c.y=Math.max(0, it.y0+ndy);
 });
 updateGuideLines();
 // 直接改 DOM(避免整帧重绘)
 _drag.items.forEach(it=>{
  const el=stage.querySelector('.pctl[data-cid="'+it.c.id+'"]');
  if(el){ el.style.left=it.c.x+'px'; el.style.top=it.c.y+'px'; }
 });
}
function clearGuides(){
 const stage=document.getElementById('panel_stage');
 if(!stage) return;
 stage.querySelectorAll('.pguide').forEach(e=>e.remove());
}
function updateGuideLines(){
 const stage=document.getElementById('panel_stage');
 const doc=STATE.doc;
 if(!stage||!doc) return;
 clearGuides();
 const selIds=_drag?_drag.items.map(it=>it.c.id):[];
 const others=curControls().filter(c=>selIds.indexOf(c.id)<0);
 if(!others.length) return;
 const cv=doc.canvas||{w:1200,h:720};
 const sel=_drag.items.map(it=>it.c);
 const tours=[];
 // 比较选中的边与其它控件的边/中线
 const tol=4;
 sel.forEach(c=>{
  const xL=c.x, xC=c.x+c.w/2, xR=c.x+c.w, yT=c.y, yC=c.y+c.h/2, yB=c.y+c.h;
  others.forEach(o=>{
   const oL=o.x, oC=o.x+o.w/2, oR=o.x+o.w, oT=o.y, oCy=o.y+o.h/2, oB=o.y+o.h;
   [[xL,oL],[xC,oC],[xR,oR],[xL,oR],[xR,oL]].forEach(([a,b])=>{
    if(Math.abs(a-b)<=tol) tours.push({v:true, pos:b});
   });
   [[yT,oT],[yC,oCy],[yB,oB],[yT,oB],[yB,oT]].forEach(([a,b])=>{
    if(Math.abs(a-b)<=tol) tours.push({v:false, pos:b});
   });
  });
 });
 // 去重并限制数量
 const seen={};
 tours.forEach(t=>{
  const key=(t.v?'v':'h')+Math.round(t.pos);
  if(seen[key]) return; seen[key]=1;
  const g=document.createElement('div');
  g.className='pguide '+(t.v?'v':'h');
  if(t.v){ g.style.left=t.pos+'px'; g.style.top='0'; g.style.bottom='0'; }
  else { g.style.top=t.pos+'px'; g.style.left='0'; g.style.right='0'; }
  stage.appendChild(g);
 });
}
function onDragUp(){
 document.removeEventListener('mousemove', onDragMove);
 document.removeEventListener('mouseup', onDragUp);
 if(_drag && _drag.moved){ clearGuides(); renderStage(); PanelEd.scheduleSave(); }
 _drag=null;
}

function startResize(ev, hd){
 const stage=document.getElementById('panel_stage');
 const el=hd.closest('.pctl');
 if(!el) return;
 const c=findControl(el.dataset.cid);
 if(!c || c.locked) return;
 const pt=stagePoint(ev);
 const handle=hd.dataset.handle;
 const s=snapObj();
 _drag={start:pt, resize:{c:c, handle:handle, x0:c.x, y0:c.y, w0:c.w, h0:c.h}, moved:false, undoPushed:false};
 const onMove=(ev2)=>{
  if(!_drag||!_drag.resize) return;
  const pt2=stagePoint(ev2);
  let dx=pt2.x-pt.x, dy=pt2.y-pt.y;
  if(!_drag.moved && Math.abs(dx)<1 && Math.abs(dy)<1) return;
  if(!_drag.undoPushed){ pushUndo(); _drag.undoPushed=true; }
  _drag.moved=true;
  const r=_drag.resize;
  let x=r.x0, y=r.y0, w=r.w0, h=r.h0;
  if(handle.indexOf('e')>=0) w=r.w0+dx;
  if(handle.indexOf('w')>=0){ w=r.w0-dx; x=r.x0+dx; }
  if(handle.indexOf('s')>=0) h=r.h0+dy;
  if(handle.indexOf('n')>=0){ h=r.h0-dy; y=r.y0+dy; }
  w=Math.max(8,w); h=Math.max(8,h); x=Math.max(0,x); y=Math.max(0,y);
  if(s.on){ w=Math.max(s.grid,Math.round(w/s.grid)*s.grid); h=Math.max(s.grid,Math.round(h/s.grid)*s.grid);
            x=Math.round(x/s.grid)*s.grid; y=Math.round(y/s.grid)*s.grid; }
  c.x=x; c.y=y; c.w=w; c.h=h;
  el.style.left=x+'px'; el.style.top=y+'px'; el.style.width=w+'px'; el.style.height=h+'px';
 };
 const onUp=()=>{
  document.removeEventListener('mousemove', onMove);
  document.removeEventListener('mouseup', onUp);
  if(_drag && _drag.moved){ renderStage(); PanelEd.scheduleSave(); }
  _drag=null;
 };
 document.addEventListener('mousemove', onMove);
 document.addEventListener('mouseup', onUp);
 ev.preventDefault();
}

function startMarquee(ev){
 const stage=document.getElementById('panel_stage');
 const pt=stagePoint(ev);
 const box=document.createElement('div'); box.className='pmarquee';
 stage.appendChild(box);
 let moved=false, last=pt;
 const onMove=(ev2)=>{
  const p=stagePoint(ev2);
  if(!moved && (Math.abs(p.x-pt.x)>2||Math.abs(p.y-pt.y)>2)) moved=true;
  last=p;
  const x=Math.min(pt.x,p.x), y=Math.min(pt.y,p.y), w=Math.abs(p.x-pt.x), h=Math.abs(p.y-pt.y);
  box.style.left=x+'px'; box.style.top=y+'px'; box.style.width=w+'px'; box.style.height=h+'px';
 };
 const onUp=()=>{
  document.removeEventListener('mousemove', onMove);
  document.removeEventListener('mouseup', onUp);
  const x=Math.min(pt.x,last.x), y=Math.min(pt.y,last.y), w=Math.abs(last.x-pt.x), h=Math.abs(last.y-pt.y);
  box.remove();
  if(!moved){ PanelEd.clearSel(); return; }
  // 选中与框选相交的控件
  const hit=curControls().filter(c=>!(c.x+c.w<x||c.x>x+w||c.y+c.h<y||c.y>y+h)).map(c=>c.id);
  if(hit.length){ PanelEd.select(hit[0]); STATE.sel=hit; renderStage(); }
  else PanelEd.clearSel();
 };
 document.addEventListener('mousemove', onMove);
 document.addEventListener('mouseup', onUp);
}

/* ================================================================
   属性面板 + 对象查看器 (PanelProps)
   ================================================================ */
function propRow(label, html, hint){
 return `<div class="pr-row"><span class="prl">${esc(label)}</span>${html}</div>`+(hint?`<div class="pr-hint">${hint}</div>`:'');
}
function inputW(id, val, attrs){ return `<input id="${id}" value="${esc(val==null?'':String(val))}" ${attrs||''} onchange="PanelProps.onProp('${id}', this.value)">`; }

const PanelProps = {
 onProp(id, val){
  const cs=PanelEd.selectedControls(); if(!cs.length) return;
  const c=cs[0];
  const [group, key]=id.split(':');
  const v0 = group==='prop' ? (c.props=c.props||{}) : c;
  if(key==='x'||key==='y'||key==='w'||key==='h'||key==='z'){
   const n=snapV(num(val, group==='prop'?0:0));
   v0[key]=(key==='w'||key==='h')?Math.max(8,n):Math.max(0,key==='z'?intval(val,0):n);
   cs.forEach(x=>{ x[key]=v0[key]; });
  } else if(key==='name'){
   c.name=String(val||'').trim()||c.type;
  } else if(key==='xprops'){
   // 通用: 解析 JSON 文本
   try{ c.props=Object.assign({},c.props, JSON.parse(val)); }catch(e){ toast('属性 JSON 无效','bad'); }
  } else {
   // 属性: 按输入类型推断
   v0[key]=this.coerce(key, val, group);
  }
  markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 coerce(key, val){
  if(['text','title','unit','suffix','onLabel','offLabel','format','color','onColor','offColor','align','shape','fit','src','bg'].indexOf(key)>=0) return String(val==null?'':val);
  if(['onValue','offValue','pressValue','releaseValue','triggerValue','min','max','step','decimals','fontSize','ticks','columns','grid'].indexOf(key)>=0){
   if(key==='min'||key==='max'){ if(val==='') return null; return num(val,null); }
   return num(val,0);
  }
  if(['showValue','vertical','intOnly','scrollable'].indexOf(key)>=0) return boolv(val);
  return val;
 },

 render(){
  const el=document.getElementById('panel_props');
  if(!el) return;
  if(!STATE.doc){ el.innerHTML='<div class="pr-multi">暂无面板</div>'; return; }
  const cs=PanelEd.selectedControls();
  if(!cs.length){
   el.innerHTML='<div class="pr-multi">未选中控件<br>拖入左侧控件或点击画布中的控件进行编辑</div>'+
    this.canvasPropsHtml();
   this.bindCanvasProps();
   return;
  }
  if(cs.length>1){
   el.innerHTML=`<div class="pr-multi">已选中 ${cs.length} 个控件<br>可使用工具栏对齐 / 等距 / 复制 /
    <button class="pr-btn" style="margin-top:6px" onclick="PanelEd.del()">🗑 删除所选 ${cs.length} 个控件</button></div>`;
   return;
  }
  const c=cs[0];
  const meta=CTRL_META[c.type]||{name:c.type};
  const p=c.props||{};
  let h='';
  h+=propRow('类型', `<span style="font-size:12px;color:var(--accent)">${esc(meta.icon||'')} ${esc(meta.name||c.type)}</span>`);
  h+=propRow('名称', `<input id="p:name" value="${esc(c.name||'')}" onchange="PanelProps.onProp('p:name', this.value)">`);
  h+=`<div class="pr-row"><span class="prl">位置</span>
     <input id="p:x" type="number" value="${c.x}" onchange="PanelProps.onProp('p:x', this.value)" title="X">
     <input id="p:y" type="number" value="${c.y}" onchange="PanelProps.onProp('p:y', this.value)" title="Y"></div>`;
  h+=`<div class="pr-row"><span class="prl">大小</span>
     <input id="p:w" type="number" value="${c.w}" onchange="PanelProps.onProp('p:w', this.value)" title="宽">
     <input id="p:h" type="number" value="${c.h}" onchange="PanelProps.onProp('p:h', this.value)" title="高"></div>`;
  h+=propRow('层级', `<input id="p:z" type="number" value="${c.z||0}" onchange="PanelProps.onProp('p:z', this.value)">`);
  h+=`<div class="pr-row"><span class="prl">操作</span><button class="pr-btn" style="flex:none" onclick="PanelEd.deleteControl('${esc(c.id)}')" title="删除该控件 (Delete)">🗑 删除控件</button></div>`;
  // 信号绑定(支持多个 DBC 信号: 一个控件可同时关联并发送多个信号)
  h+=`<div class="pr-sep"></div>`;
  const bs=ctlBindings(c);
  if(!bs.length){
   h+=propRow('信号', `<div class="pr-bind"><span class="bname empty" onclick="PanelPicker.open()">未绑定 — 点击选择信号</span></div>`);
  }else{
   h+=`<div class="pr-hint" style="padding-bottom:2px">信号绑定 (${bs.length} 个, 同一次操作全部写入)</div>`;
   h+=bs.map((b,i)=>{
    const modeOpts=[['r','只读'],['w','只写'],['rw','读写']];
    const btip=esc(b.msg+'.'+b.signal+(b.label?(' · '+b.label):''));
    return `<div class="pr-binding" data-bi="${i}">
      <div class="pr-row">
       <span class="prl" title="${btip}">#${i+1}</span>
       <div class="pr-bind"><span class="bname" title="${btip}" onclick="PanelProps.editBinding(${i})">${esc(b.signal)}</span>
        <select class="pr-bmode" title="该信号方向" onchange="PanelProps.setBindingMode(${i}, this.value)">${modeOpts.map(([v,l])=>`<option value="${v}" ${(b.mode||'rw')===v?'selected':''}>${l}</option>`).join('')}</select>
        <button class="pr-btn" title="移除该绑定" onclick="PanelProps.removeBinding(${i})">✕</button></div>
      </div>
      <div class="pr-row pr-bnoterow">
       <span class="prl" title="信号备注(中文/英文)">备注</span>
       <input class="pr-bnote" data-bnote="${i}" value="${esc(b.label||'')}"
              placeholder="中文/英文名称备注, 如 车外温度 / Ambient Temp"
              title="给该信号起个中文或英文的备注名, 面板/对象查看器/悬浮提示都会显示它"
              onchange="PanelProps.setBindingLabel(${i}, this.value)">
      </div>
      <div class="pr-hint" style="padding:0 0 3px 70px">${esc(b.msg)}${b.label?(' · '+esc(b.label)):''}</div>
     </div>`;
   }).join('');
   h+=`<div class="pr-row"><span class="prl"></span><button class="pr-btn" style="flex:none" onclick="PanelPicker.open()" title="再添加一个信号绑定(可多选)">＋ 添加信号</button></div>`;
   const sd=sigDefaults(bs[0]);
   h+=`<div class="pr-hint">主绑定: ${esc(sd.unit?('单位 '+sd.unit+' · '):'')}${sd.min!=null?('范围 '+sd.min+' ~ '+sd.max):'未定义范围'}${(sd.choices&&sd.choices.length)?(' · 值表 '+sd.choices.length+' 项'):''}</div>`;
  }
  h+=`<div class="pr-sep"></div>`;
  h+=this.typePropsHtml(c, p, meta);
  el.innerHTML=h;
  this.bindInputs();
 },
 bindInputs(){
  // 复选/单选/下拉等直接绑定
  document.querySelectorAll('#panel_props [data-bind]').forEach(inp=>{
   const evt=inp.tagName==='SELECT'?'change':'change';
   inp.addEventListener(evt, ()=>{
    const key=inp.dataset.bind;
    let val=inp.type==='checkbox'?inp.checked:inp.value;
    const cs=PanelEd.selectedControls(); if(!cs.length) return;
    const c=cs[0]; c.props=c.props||{};
    if(key==='choices'||key==='valueMap'||key==='tabs'){ try{ val=JSON.parse(val||'[]'); }catch(e){ toast('JSON 无效','bad'); return; } }
    else if(['onValue','offValue','pressValue','releaseValue','triggerValue','min','max','step','decimals','fontSize','ticks','columns','interval_ms'].indexOf(key)>=0){
     if(key==='min'||key==='max') val= val==='' ? null : num(val,0); else val=num(val,0);
    }
    else if(['showValue','vertical','intOnly','scrollable'].indexOf(key)>=0) val=boolv(val);
    else if(key==='sequence'){ val=parseSeq(val); }
    else val=String(val==null?'':val);
    c.props[key]=val;
    markDirty(); renderStage(); PanelEd.scheduleSave();
   });
  });
 },
 setBindingMode(i, mode){
  const cs=PanelEd.selectedControls(); if(!cs.length) return;
  const bs=ctlBindings(cs[0]);
  if(!bs[i]) return;
  bs[i].mode=(mode==='r'||mode==='w'||mode==='rw')?mode:'rw';
  markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 /* 信号备注: 中文/英文名称说明(可空; 最长60字) */
 setBindingLabel(i, val){
  const cs=PanelEd.selectedControls(); if(!cs.length) return;
  const bs=ctlBindings(cs[0]);
  if(!bs[i]) return;
  const lab=String(val==null?'':val).trim().slice(0,60);
  if(lab) bs[i].label=lab; else delete bs[i].label;
  markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 removeBinding(i){
  const cs=PanelEd.selectedControls(); if(!cs.length) return;
  const bs=ctlBindings(cs[0]);
  if(!bs[i]) return;
  pushUndo(); bs.splice(i,1); markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 editBinding(i){
  // 编辑第 i 个绑定(替换该信号; 带上原备注预填)
  const cs=PanelEd.selectedControls();
  const b=(cs.length&&ctlBindings(cs[0])[i])||null;
  PanelPicker.open({index:i, note:(b&&b.label)||''});
 },
 clearBind(){
  const cs=PanelEd.selectedControls(); if(!cs.length) return;
  pushUndo(); ctlBindings(cs[0]).length=0; markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 canvasPropsHtml(){
  const doc=STATE.doc; const cv=doc.canvas||{};
  return `<div class="pr-sep"></div>`+
   propRow('画布宽', `<input type="number" id="cv:w" value="${cv.w||1200}" onchange="PanelProps.onCanvas('w', this.value)">`)+
   propRow('画布高', `<input type="number" id="cv:h" value="${cv.h||720}" onchange="PanelProps.onCanvas('h', this.value)">`)+
   propRow('网格', `<input type="number" min="2" max="100" id="cv:grid" value="${cv.grid||8}" onchange="PanelProps.onCanvas('grid', this.value)">`)+
   `<div class="pr-row"><span class="prl">吸附</span><label style="font-size:11.5px"><input type="checkbox" style="width:auto" ${cv.snap?'checked':''} onchange="PanelProps.onCanvas('snap', this.checked)"> 拖动时吸附网格</label></div>`;
 },
 bindCanvasProps(){},
 onCanvas(key, val){
  const doc=STATE.doc; if(!doc) return;
  const cv=doc.canvas||(doc.canvas={w:1200,h:720,grid:8,showGrid:true,snap:true});
  if(key==='snap') cv.snap=boolv(val);
  else cv[key]=Math.max(key==='grid'?2:320, num(val, key==='grid'?8:(key==='w'?1200:720)));
  markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 bindHtml(c){
  // 兼容旧调用: 返回第一条绑定的 HTML
  const b=primaryBinding(c);
  if(!b){ return `<div class="pr-bind"><span class="bname empty" onclick="PanelPicker.open()">未绑定 — 点击选择信号</span></div>`; }
  return `<div class="pr-bind"><span class="bname" title="${esc(b.msg+'.'+b.signal)}" onclick="PanelPicker.open()">${esc(b.signal)}</span>`+
   `<button class="pr-btn" title="清除绑定" onclick="PanelProps.clearBind()">✕</button></div>`+
   `<div class="pr-hint" style="width:100%">${esc(b.msg)}</div>`;
 },
 clearBind(){
  const cs=PanelEd.selectedControls(); if(!cs.length) return;
  pushUndo(); ctlBindings(cs[0]).length=0; markDirty(); renderStage(); PanelEd.scheduleSave();
 },
 /* ---- 序列触发(按钮/触发按钮): 点一次按序写多个值, 如 4,5 ---- */
 seqPropsHtml(p){
  const seq=parseSeq(p.sequence);
  const seqTxt=seq.length?seq.join(','):'';
  return `<div class="seq-ed">
   <div class="seq-hd">序列触发(可选) — 点一次按序写入多个值</div>
   <div class="pr-row"><span class="prl">序列值</span>
    <input data-bind="sequence" class="seq-in" value="${esc(seqTxt)}" placeholder="如 4,5  (留空=只写单个触发值)" title="逗号分隔: 点一次按钮会按顺序写入这些值"></div>
   <div class="pr-row"><span class="prl">间隔ms</span>
    <input data-bind="interval_ms" class="seq-in" value="${esc(String(p.interval_ms==null?'':p.interval_ms))}" placeholder="500" title="相邻两个值之间的间隔毫秒"></div>
  </div>`;
 },
 typePropsHtml(c, p, meta){
  const T=c.type;
  const row=(label, key, tag, attrs)=>propRow(label, tag==='textarea'
    ? `<textarea data-bind="${key}" ${attrs||''}>${esc(p[key]==null?'':p[key])}</textarea>`
    : `<input data-bind="${key}" value="${esc(p[key]==null?'':String(p[key]))}" ${attrs||''}>`);
  const chk=(label, key)=>`<div class="pr-row"><span class="prl">${esc(label)}</span><label style="font-size:11.5px"><input type="checkbox" data-bind="${key}" style="width:auto" ${p[key]?'checked':''}> ${esc(label)}</label></div>`;
  let h='';
  switch(T){
   case 'label': h+=row('文本','text','input','')+row('格式','format','input','placeholder="{value}"' )+row('字号','fontSize','input','type="number"')+row('对齐','align','input','')+row('颜色','color','input','placeholder="#xxx 或空"'); break;
   case 'numeric': h+=row('小数位','decimals','input','type="number" min="0" max="6"')+row('单位','unit','input','')+row('字号','fontSize','input','type="number"')+row('颜色','color','input','placeholder="#xxx 或空"'); break;
   case 'led': h+=row('开色','onColor','input','placeholder="#6fd99a"'); break;
   case 'gauge': h+=row('最小','min','input','type="number"')+row('最大','max','input','type="number"')+row('刻度数','ticks','input','type="number" min="2" max="20"')+row('单位','unit','input','')+row('主色','color','input','placeholder="#xxx 或空"'); break;
   case 'progress': h+=row('最小','min','input','type="number"')+row('最大','max','input','type="number"')+row('主色','color','input','placeholder="#xxx 或空"')+chk('显示数值','showValue')+chk('竖直','vertical'); break;
   case 'image': h+=row('图片地址','src','input','placeholder="/api/panel/asset/xxx.png"'); break;
   case 'switch': h+=row('开值','onValue','input','type="number"')+row('关值','offValue','input','type="number"')+row('开文字','onLabel','input','')+row('关文字','offLabel','input',''); break;
   case 'slider': h+=row('最小','min','input','type="number"')+row('最大','max','input','type="number"')+row('步长','step','input','type="number"')+row('小数位','decimals','input','type="number" min="0" max="6"')+row('单位','unit','input',''); break;
   case 'numinput': h+=row('最小','min','input','type="number" placeholder="空=信号默认"')+row('最大','max','input','type="number" placeholder="空=信号默认"')+row('步长','step','input','type="number"')+row('小数位','decimals','input','type="number"')+chk('仅整数','intOnly'); break;
   case 'combo': h+=row('选项 JSON','choices','textarea','placeholder=\'[{"value":0,"label":"关"},{"value":1,"label":"开"}]\''); break;
   case 'button': h+=`<div class="pr-hint">按钮显示文字 = 控件「名称」</div>`+row('按下值','pressValue','input','type="number"')+row('释放值','releaseValue','input','type="number"')+this.seqPropsHtml(p); break;
   case 'trigger': h+=`<div class="pr-hint">按钮显示文字 = 控件「名称」</div>`+row('触发值','triggerValue','input','type="number"')+this.seqPropsHtml(p); break;
   case 'statebtn': h+=`<div class="pr-hint">按钮显示文字 = 控件「名称」</div>`+row('选项 JSON','choices','textarea','placeholder=\'[{"value":0,"label":"A"},{"value":1,"label":"B"}]\''); break;
   case 'radiogroup': h+=row('选项 JSON','choices','textarea','placeholder=\'[{"value":0,"label":"A"},{"value":1,"label":"B"}]\''); break;
   case 'checkbox': h+=row('文字','text','input','')+row('勾选值','onValue','input','type="number"')+row('未选值','offValue','input','type="number"'); break;
   case 'group': h+=row('标题','title','input',''); break;
   case 'tabs': h+=row('页签 JSON','tabs','textarea','placeholder=\'[{"id":"t1","name":"页签1"}]\''); break;
  }
  return h;
 }
};

function focusProps(){
 const el=document.querySelector('#panel_props #p\\:name');
 if(el){ el.focus(); el.select(); }
}

/* 对象查看器 */
function renderObjects(){
 const el=document.getElementById('panel_objects');
 if(!el) return;
 const cs=curControls();
 if(!cs.length){ el.innerHTML='<div class="pr-multi">当前页暂无控件</div>'; return; }
 el.innerHTML=cs.map(c=>{
  const m=CTRL_META[c.type]||{icon:'▢'};
  const bs=ctlBindings(c);
  const noSig=(c.type==='label'||c.type==='group'||c.type==='image'||c.type==='tabs');
  let sigTxt, cls, tip;
  if(!bs.length){ sigTxt=noSig?'-':'未绑定'; cls='none'; tip='未绑定'; }
  else if(bs.length===1){ sigTxt=(bs[0].label||bs[0].signal); cls=''; tip=bs[0].msg+'.'+bs[0].signal+(bs[0].label?(' · '+bs[0].label):''); }
  else { sigTxt=(bs[0].label||bs[0].signal)+' +'+(bs.length-1); cls=''; tip=bs.map(b=>b.msg+'.'+b.signal+(b.label?(' · '+b.label):'')).join('\n'); }
  const sel=STATE.sel.indexOf(c.id)>=0?' sel':'';
  return `<div class="pobj-item${sel}" data-cid="${esc(c.id)}" title="${esc(tip)}" onclick="PanelEd.select('${esc(c.id)}', event.ctrlKey||event.metaKey||event.shiftKey)">
   <span class="ot">${m.icon}</span><span class="on">${esc(c.name||c.type)}</span><span class="os ${cls}">${esc(sigTxt)}</span></div>`;
 }).join('');
}

/* ================================================================
   信号选择器 (PanelPicker) —— 多选: 勾选一个或多个 DBC 信号后一次关联
   ================================================================ */
const PanelPicker = {
 _kw:'',
 _targetIds:null,
 _editIndex:null,          // 指定索引=替换该绑定; null=追加新绑定
 _sel:new Set(),           // 已勾选的信号 "msg|sig"
 _selVals:{},              // 每个信号勾选的值: {"msg|sig": Set([..])} (仅对带 DBC 值表的信号)
 _openVals:null,           // 当前展开值列表的信号 key
 async open(opts){
  const cs=PanelEd.selectedControls();
  if(!cs.length){ toast('请先选择一个控件','warn'); return; }
  await loadCatalog();
  this._targetIds=cs.map(c=>c.id);
  this._editIndex=(opts && opts.index!=null) ? opts.index : ((opts && opts.replace) ? 0 : null);
  this._sel=new Set(); this._selVals={}; this._openVals=null;
  // 替换首个绑定(右键「替换首个信号」): 默认选中当前首个绑定
  if(opts && opts.replace){
   const pb=primaryBinding(cs[0]);
   if(pb) this._sel.add(pb.msg+'|'+pb.signal);
  }
  const m=document.getElementById('signal_picker');
  m.classList.add('on');
  const s=document.getElementById('spk_search');
  if(s){ s.value=''; s.focus(); }
  const nt=document.getElementById('spk_note');
  if(nt) nt.value=(opts && opts.note)||'';
  this._kw='';
  const title=document.getElementById('spk_title');
  if(title){
   title.textContent=(this._editIndex!=null)?('选择信号 — 替换第 '+(this._editIndex+1)+' 个绑定'):'选择信号 — 关联到控件(可多选)';
  }
  const srcEl=document.getElementById('spk_src');
  if(srcEl){
   const src=CATALOG.source==='dbc' ? ((CATALOG.project_name?CATALOG.project_name+' · ':'')+'DBC: '+(CATALOG.dbc_name||'active.dbc')) : (CATALOG.source==='raw'?'矩阵/内置':'');
   srcEl.textContent=src?('['+src+']'):'';
   srcEl.title=src;
  }
  this.render();
 },
 close(){
  document.getElementById('signal_picker').classList.remove('on');
  this._editIndex=null; this._sel=new Set(); this._selVals={}; this._openVals=null;
 },
 onSearch(){
  this._kw=(document.getElementById('spk_search').value||'').trim().toLowerCase();
  this.render();
 },
 render(){
  const list=document.getElementById('spk_list');
  const prev=document.getElementById('spk_preview');
  if(!list) return;
  const kw=this._kw;
  let msgs=CATALOG.messages||[];
  if(kw){
   msgs=msgs.filter(m=>m.msg.toLowerCase().includes(kw) || (m.id||'').toLowerCase().includes(kw) ||
    (m.dbc_name||'').toLowerCase().includes(kw) ||
    (m.signals||[]).some(s=>s.name.toLowerCase().includes(kw)));
  }
  // 限制渲染数量(性能): 最多 60 报文
  const shown=msgs.slice(0,60);
  let h='';
  shown.forEach(m=>{
   const sigs=kw ? (m.signals||[]).filter(s=>s.name.toLowerCase().includes(kw)||m.msg.toLowerCase().includes(kw)||(m.id||'').toLowerCase().includes(kw)||(m.dbc_name||'').toLowerCase().includes(kw)) : (m.signals||[]);
   if(!sigs.length) return;
   h+=`<div class="spk-msg">${esc(m.msg)}${m.dbc_name?(' · '+esc(m.dbc_name)):''}<small>${esc(m.id)} · ${m.cycle_ms}ms</small></div>`;
   sigs.slice(0,80).forEach(s=>{
    const key=m.msg+'|'+s.name;
    const on=this._sel.has(key);
    const hasCh=!!(s.choices && s.choices.length);
    const selVals=this._selVals[key];
    let valBtn='';
    if(hasCh){
     let txt=(s.min!=null)?(String(s.min)+'~'+String(s.max)):('共'+s.choices.length+'项');
     if(selVals && selVals.size) txt='已选 '+selVals.size+' 值';
     const open=(this._openVals===key);
     valBtn=`<span class="spk-valbtn${selVals&&selVals.size?' has':''}${open?' open':''}" data-vkey="${esc(key)}" title="选择该信号的值(DBC 值表)">${esc(txt)} ▾</span>`;
    }
    h+=`<div class="spk-sigwrap">
     <div class="spk-sig${on?' on':''}" data-msg="${esc(m.msg)}" data-sig="${esc(s.name)}" data-key="${esc(key)}">
      <span class="ck"></span>
      <span class="sn">${esc(s.name)}</span>
      <span class="su">${esc(s.unit||'')}</span>
      ${hasCh?valBtn:`<span class="sr">${(s.min!=null)?(esc(String(s.min))+'~'+esc(String(s.max))):''}</span>`}
     </div>`;
    if(hasCh && this._openVals===key){
     h+=`<div class="spk-vals" data-vkey="${esc(key)}">`+
      s.choices.map(ch=>{
       const v=Number(ch.value);
       const chk=(selVals && selVals.has(v));
       return `<label class="spk-valitem"><input type="checkbox" data-vkey="${esc(key)}" data-val="${v}" ${chk?'checked':''}><span class="vv">${v}</span><span class="vl">${esc(ch.label)}</span></label>`;
      }).join('')+
      `<div class="spk-valall"><button class="spk-vmini" data-vall="${esc(key)}">全选</button><button class="spk-vmini" data-vnone="${esc(key)}">清空</button></div></div>`;
    }
    h+=`</div>`;
   });
  });
  if(!h) h='<div class="pr-multi">无匹配信号</div>';
  list.innerHTML=h;
  if(prev) prev.textContent=this._editIndex!=null
   ? ('替换第 '+(this._editIndex+1)+' 个绑定 — 点击信号选择, 点「✓」确认')
   : '点击信号勾选/取消(可多选多个信号), 点「✓ 关联所选信号」确认 — 同类控件运行时会同时发送全部绑定';
  list.querySelectorAll('.spk-sig').forEach(el=>{
   el.onclick=(ev)=>{
    // 点在"值"按钮上 → 展开/收起值列表(不切换信号选中)
    const vb=ev.target.closest && ev.target.closest('.spk-valbtn');
    if(vb){ ev.stopPropagation(); const k=vb.dataset.vkey; this._openVals=(this._openVals===k)?null:k; this.render(); return; }
    this.toggle(el.dataset.key);
   };
   el.onmouseenter=()=>this.preview(el.dataset.msg, el.dataset.sig);
  });
  // 值复选
  list.querySelectorAll('.spk-valitem input[type=checkbox]').forEach(cb=>{
   cb.onclick=(ev)=>ev.stopPropagation();
   cb.onchange=()=>{
    const k=cb.dataset.vkey, v=Number(cb.dataset.val);
    if(!this._selVals[k]) this._selVals[k]=new Set();
    if(cb.checked) this._selVals[k].add(v); else this._selVals[k].delete(v);
    if(!this._selVals[k].size) delete this._selVals[k];
    // 选值会自动勾选该信号(方便)
    if(cb.checked) this._sel.add(k);
    this.render();
   };
  });
  list.querySelectorAll('.spk-vmini').forEach(b=>{
   b.onclick=(ev)=>{
    ev.stopPropagation();
    if(b.dataset.vall){
     const k=b.dataset.vall; const m=sigMeta(k.split('|')[0], k.split('|')[1]);
     this._selVals[k]=new Set((m&&m.choices||[]).map(c=>Number(c.value)));
     this._sel.add(k);
    }else if(b.dataset.vnone){
     const k=b.dataset.vnone; delete this._selVals[k];
    }
    this.render();
   };
  });
  this.updateSelInfo();
 },
 toggle(key){
  if(this._editIndex!=null){
   // 替换模式: 单选
   this._sel.clear(); this._sel.add(key);
  }else{
   if(this._sel.has(key)) this._sel.delete(key); else this._sel.add(key);
  }
  // 局部刷新勾选态
  document.querySelectorAll('#spk_list .spk-sig').forEach(el=>{
   el.classList.toggle('on', this._sel.has(el.dataset.key));
  });
  this.updateSelInfo();
 },
 updateSelInfo(){
  const info=document.getElementById('spk_selinfo');
  const btn=document.getElementById('spk_apply');
  const n=this._sel.size;
  if(info) info.textContent='已选 '+n+' 个信号'+(n?(' — '+Array.from(this._sel).slice(0,3).map(k=>k.split('|')[1]).join(', ')+(n>3?' …':'')):'');
  if(btn) btn.disabled=!n;
 },
 preview(msg, sig){
  const prev=document.getElementById('spk_preview');
  if(!prev) return;
  const m=sigMeta(msg,sig);
  if(!m){ prev.textContent=msg+' · '+sig; return; }
  let t=`${msg} . ${sig}   报文 ${m.id} 周期 ${m.cycle_ms}ms\n`+
        `位: start=${m.start_bit} len=${m.length} ${m.byte_order||'little_endian'}   `+
        `scale=${m.scale} offset=${m.offset}`+
        (m.unit?`   单位 ${m.unit}`:'')+
        (m.min!=null?`   范围 ${m.min} ~ ${m.max}`:'');
  if(m.choices && m.choices.length){
   t+='\n值表: '+m.choices.slice(0,12).map(c=>c.value+'='+c.label).join(', ')+(m.choices.length>12?' …':'');
  }
  prev.textContent=t;
 },
 applySelection(){
  const picked=Array.from(this._sel).map(k=>{ const i=k.indexOf('|'); return {msg:k.slice(0,i), sig:k.slice(i+1)}; });
  if(!picked.length) return;
  const ids=this._targetIds||[];
  if(!ids.length){ this.close(); return; }
  const noteEl=document.getElementById('spk_note');
  const note=String(noteEl?noteEl.value:'').trim().slice(0,60);
  pushUndo();
  const editIdx=this._editIndex;
  const selVals=this._selVals||{};
  ids.forEach(id=>{
   const c=findControl(id); if(!c) return;
   const bs=ctlBindings(c);
   // 信号关联后默认「读写」(之前 LED/图片/仪表盘等显示控件默认只读, 导致点击不发送)
   const defaultMode='rw';
   if(editIdx!=null){
    // 替换指定索引: 取第一个勾选的信号; 备注优先用输入框, 否则保留原来的备注
    const p0=picked[0]; const m=sigMeta(p0.msg,p0.sig)||{};
    const oldLabel=(bs[editIdx]&&bs[editIdx].label)||'';
    const nb={msg:p0.msg, signal:p0.sig, mode:(bs[editIdx]&&bs[editIdx].mode)||defaultMode};
    if(note) nb.label=note; else if(oldLabel) nb.label=oldLabel;
    bs[editIdx]=nb;
    this._initPropsForSignal(c, m, bs.length===1);
   }else{
    // 追加全部勾选信号(已存在同名信号 → 跳过)
    picked.forEach(p=>{
     const nb={msg:p.msg, signal:p.sig, mode:defaultMode};
     if(!bs.some(b=>sameBinding(b,nb))){
      // 单个信号时备注直接用它; 多选共用输入框里的备注(空则无备注, 之后可各自编辑)
      if(note) nb.label=note;
      bs.push(nb);
      const m=sigMeta(p.msg,p.sig)||{};
      this._initPropsForSignal(c, m, bs.length===1);
     }
    });
   }
   // 值选择(值表): 把该信号勾选的值写入 props.valueMap(LED/图片)
   if((c.type==='led' || c.type==='image') && picked.some(p=>selVals[p.msg+'|'+p.sig])){
    this._applyPickedValues(c, picked, selVals);
   }
  });
  markDirty(); renderStage(); PanelEd.scheduleSave(); this.close();
 },
 /* 把信号选择器里勾选的值写入控件 props.valueMap(按信号替换旧行) */
 _applyPickedValues(c, picked, selVals){
  const p=c.props=c.props||{};
  const vm=Array.isArray(p.valueMap)?p.valueMap:[];
  // 需要处理的信号集合
  const sigs=picked.filter(sp=>selVals[sp.msg+'|'+sp.sig]);
  if(!sigs.length) return;
  const sigKeys=new Set(sigs.map(sp=>sp.msg+'|'+sp.sig));
  // 移除这些信号旧的值表行(按行信号匹配: 未指定信号的行归主绑定)
  const pb=primaryBinding(c);
  const keep=vm.filter(e=>{
   const b=vmRowBinding(e, c);
   if(!b) return true;
   return !sigKeys.has(b.msg+'|'+b.signal);
  });
  const added=[];
  sigs.forEach(sp=>{
   const m=sigMeta(sp.msg, sp.sig)||{};
   const ch=(m.choices||[]).filter(x=>selVals[sp.msg+'|'+sp.sig].has(Number(x.value)));
   const isPrimary=pb && pb.msg===sp.msg && pb.signal===sp.sig;
   ch.forEach(x=>{
    const v=Number(x.value);
    if(c.type==='image'){
     const e={value:v, label:x.label, src:''};
     if(!isPrimary){ e.msg=sp.msg; e.signal=sp.sig; }
     added.push(e);
    }else{
     const e={value:v, label:x.label, on:(v!==0), color:''};
     if(!isPrimary){ e.msg=sp.msg; e.signal=sp.sig; }
     added.push(e);
    }
   });
  });
  // 按值排序(同信号内)
  added.sort((a,b)=>(Number(a.value)||0)-(Number(b.value)||0));
  p.valueMap=keep.concat(added);
  // LED: 选了值(值表)说明要用它做点击触发 → 把这些信号的绑定方向改成可写(rw),
  // 否则 LED 默认只读(r), 运行态点击不会发送信号
  if(c.type==='led'){
   const bs=ctlBindings(c);
   bs.forEach(b=>{
    if(sigKeys.has(b.msg+'|'+b.signal) && (b.mode==='r' || !b.mode)) b.mode='rw';
   });
  }
 },
 /* 按信号元信息初始化控件 props 范围/单位/值表(仅首个绑定或替换首个时) */
 _initPropsForSignal(c, m, first){
  if(!first) return;
  const p=c.props=c.props||{};
  if(c.type==='slider'||c.type==='gauge'||c.type==='progress'){
   if(m.min!=null) p.min=m.min; if(m.max!=null) p.max=m.max;
   if(m.unit!==undefined) p.unit=m.unit||p.unit||'';
  }
  if(c.type==='numeric' && m.unit!==undefined) p.unit=p.unit||m.unit||'';
  if(c.type==='led' && (!p.valueMap||!p.valueMap.length) && m.choices && m.choices.length){
   p.valueMap=m.choices.map(ch=>({value:ch.value, label:ch.label, on:(ch.value!==0), color:''}));
  }
  if((c.type==='combo'||c.type==='statebtn'||c.type==='radiogroup') && (!p.choices||!p.choices.length) && m.choices && m.choices.length){
   p.choices=m.choices.map(ch=>({value:ch.value, label:ch.label}));
  }
  if(c.type==='numinput'){ if(m.min!=null && p.min==null) p.min=m.min; if(m.max!=null && p.max==null) p.max=m.max; }
 }
};

/* ================================================================
   运行模式 (PanelRun) —— 与工作台共用同一条 CAN 连接
   ================================================================ */
const PanelRun = {
 _pollTimer:null,
 _canTimer:null,
 _since:0,
 _canConnecting:false,
 /* --- 与工作台共用的 CAN 连接状态 --- */
 async refreshCan(){
  // 读取 /api/state 的 can 字段(CAN 连接由服务端 CanSession 持有, 工作台/面板共用)
  try{
   const r=await api('/api/state?off=0');
   const j=await r.json();
   if(j && j.can) this.applyCan(j.can);
  }catch(e){}
 },
 applyCan(can){
  const el=document.getElementById('panel_can');
  const btn=document.getElementById('panel_canbtn');
  if(!el) return;
  const conn=!!(can && can.connected);
  const connecting=!!(can && can.connecting) || this._canConnecting;
  const iface=(can&&can.interface)||'';
  const label=(typeof ifaceLabel==='function'?ifaceLabel(iface):iface);
  if(connecting){ el.textContent='◌ CAN 连接中…'; el.className='pcan warn'; }
  else if(conn){ el.textContent='● CAN 已连接: '+label+' 通道'+(can.channel||'0'); el.className='pcan ok'; }
  else if(can && can.error){ el.textContent='✗ CAN: '+can.error; el.className='pcan bad'; }
  else { el.textContent='○ CAN 未连接(与工作台共用)'; el.className='pcan off'; }
  el.title='与工作台共用同一条 CAN 连接'+(conn?(' · '+(label||'')+' 通道'+(can.channel||'0')):' · 点击右侧按钮连接');
  if(btn){
   btn.textContent=conn?'⏻ 断开CAN':'🔌 连接CAN';
   btn.classList.toggle('n', conn);
   btn.classList.toggle('s', !conn);
   btn.disabled=connecting;
  }
 },
 async toggleCan(){
  if(this._canConnecting) return;
  const el=document.getElementById('panel_can');
  const conn=el && el.classList.contains('ok');
  if(conn){
   // 断开 CAN: 若面板正在运行 → 先退出运行态(停发/释放租约)
   if(STATE.mode==='run'){ await this.stop(); }
   try{
    await api('/api/can/disconnect',{method:'POST',body:'{}'});
   }catch(e){ toast('断开CAN失败: '+e,'bad'); }
   await this.refreshCan();
   return;
  }
  // 连接 CAN: 沿用工作台的接口/通道/协议/波特率配置(同一份 collectCanCfg)
  let cfg=null;
  try{ if(typeof collectCanCfg==='function') cfg=collectCanCfg(); }catch(e){}
  if(!cfg) cfg={iface:'virtual', ch:'0', bitrate:500000, protocol:'can'};
  this._canConnecting=true;
  this.applyCan({connected:false, connecting:true});
  try{
   const r=await api('/api/can/connect',{method:'POST',body:JSON.stringify(cfg)});
   const j=await r.json();
   this._canConnecting=false;
   if(j && j.ok){
    this.applyCan(j);
    toast('CAN 已连接: '+((j.interface)||'')+' 通道'+(j.channel||'0')+' (与工作台共用)','ok');
   }else{
    const err=(j&&j.error)||('HTTP '+r.status);
    this.applyCan({connected:false, error:err});
    toast('CAN 连接失败: '+err,'bad');
   }
  }catch(e){
   this._canConnecting=false;
   this.applyCan({connected:false, error:String(e)});
   toast('CAN 连接失败: '+e,'bad');
  }
 },
 startCanPolling(){
  this.stopCanPolling();
  this._canTimer=setInterval(()=>{ if(STATE.mode!=='run') this.refreshCan(); }, 2000);
 },
 stopCanPolling(){ if(this._canTimer){ clearInterval(this._canTimer); this._canTimer=null; } },

 async toggle(){
  if(STATE.mode==='run'){ await this.stop(); }
  else { await this.start(); }
 },
 async start(){
  if(!STATE.doc) return;
  if(STATE.dirty) await PanelEd.save(true);
  // 运行前先确认 CAN 已连接: 未连接则按工作台配置自动连接(与工作台共用同一连接)
  try{
   const r=await api('/api/state?off=0');
   const j=await r.json();
   const can=(j&&j.can)||{};
   if(!can.connected){
    toast('CAN 未连接 — 正在按工作台配置连接…','warn');
    await this.toggleCan();
    const r2=await api('/api/state?off=0');
    const j2=await r2.json();
    if(!(j2&&j2.can&&j2.can.connected)){
     toast('无法进入运行模式: CAN 未连接('+((j2&&j2.can&&j2.can.error)||'请检查工作台连接配置')+')','bad');
     return;
    }
   }
  }catch(e){}
  toast('正在进入运行模式…','warn');
  try{
   const r=await api('/api/panel/run/start',{method:'POST',body:JSON.stringify({panel_id:STATE.doc.id})});
   const j=await r.json();
   if(!j || !j.ok){
    toast('无法进入运行模式: '+((j&&j.error)||('HTTP '+r.status)), 'bad');
    return;
   }
  }catch(e){ toast('无法进入运行模式: '+e, 'bad'); return; }
  STATE.mode='run'; STATE.sel=[]; STATE.runState=null; STATE._since=0;
  STATE.runState=await this.fetchState();
  PanelEd.renderAll();
  try{ PanelLog.show(); }catch(e){}
  this.startPolling();
  toast('运行模式: 已进入 — 操作控件即可向CAN写信号','ok');
 },
 async stop(){
  this.stopPolling();
  try{ await api('/api/panel/run/stop',{method:'POST',body:'{}'}); }catch(e){}
  STATE.mode='design'; STATE.runState=null;
  try{ PanelLog.hide(); }catch(e){}
  PanelEd.renderAll();
  this.refreshCan();
  toast('已退出运行模式 (发送的报文已停发)','');
 },
 async fetchState(){
  try{
   const j=await (await api('/api/panel/run/state?since='+STATE._since)).json();
   return (j && j.ok!==false) ? j : null;
  }catch(e){ return null; }
 },
 startPolling(){
  this.stopPolling();
  this._pollTimer=setInterval(()=>this.tick(), 250);
 },
 stopPolling(){
  if(this._pollTimer){ clearInterval(this._pollTimer); this._pollTimer=null; }
 },
 async tick(){
  if(STATE.mode!=='run') return;
  if(document.hidden) return;
  const prev=STATE.runState;
  const st=await this.fetchState();
  if(!st) return;
  // 运行态: 若运行态不属于本客户端 → 切换为只读(不主动停止他人运行态)
  if(st.active===false){
   // 运行态被服务端结束(如工作台断开CAN/切换项目/测试运行占用) → 退出运行模式
   STATE.mode='design'; STATE.runState=null; this.stopPolling(); PanelEd.renderAll();
   toast('面板运行态已结束(工作台断开CAN或运行态被释放)','warn'); return;
  }
  // CAN 被工作台断开/测试占用 → 运行态由服务端暂停/停止; 同步顶栏 CAN 状态
  if(st.can) this.applyCan(st.can);
  STATE.runState=st;
  // 仅重绘发生变化的控件值(避免整画布重建吞掉输入焦点)
  this.applyValues(st);
  this.updateStatus(st, prev);
 },
 updateStatus(st){
  const el=document.getElementById('panel_status');
  if(!el) return;
  const can=st.can||{};
  const parts=[];
  if(st.paused) parts.push('⏸ 测试运行中，面板已暂停');
  else if(!can.connected) parts.push('○ CAN 未连接(请先在工作台连接)');
  else parts.push('● 运行中 · '+(st.owner||'')+' · 发送报文 '+(st.sending||[]).length+' 条');
  if(can.connected) parts.push((can.interface||'')+' 通道'+can.channel);
  if(st.sending && st.sending.length) parts.push('正在发送: '+st.sending.slice(0,6).join(', '));
  if(st.is_owner===false) parts.push('只读(他人在操作)');
  el.textContent=parts.join(' · ');
  el.className='pstatus '+(st.paused?'warn':(can.connected?'ok':''));
 },
 applyValues(st){
  const stage=document.getElementById('panel_stage');
  if(!stage) return;
  const run=STATE.mode==='run';
  curControls().forEach(c=>{
   const bs=ctlBindings(c);
   if(!bs.length) return;
   const el=stage.querySelector('.pctl[data-cid="'+c.id+'"]');
   if(!el) return;
   const pb=primaryBinding(c);
   const valuesMap=st.values||undefined;
   const vv=st.values?st.values[pb.msg+'|'+pb.signal]:null;
   const liveVal=vv?vv.v:undefined;
   // LED: 只切 class(不重建 innerHTML, 否则会吞掉正在进行的点击)
   if(c.type==='led'){
    let on=false, blink=false, col='';
    if(liveVal!==undefined || (valuesMap && c.props && c.props.valueMap && c.props.valueMap.length)){
     const st=ledState(c, liveVal, valuesMap);
     on=st.on; blink=st.on && st.blink; col=st.color||'';
    }
    el.classList.toggle('on', on);
    el.classList.toggle('blink', blink);
    const dot=el.querySelector('.leddot');
    if(dot) dot.style.setProperty('--ledc', col || '');
    el._lastVal=liveVal;
    return;
   }
   // 图片: 值表行可指定不同信号 → 用"组合签名"判断是否需要重建
   if(c.type==='image'){
    let sig='';
    const vm=c.props&&c.props.valueMap||[];
    if(valuesMap && vm.length){
     vm.forEach(e=>{ const b=vmRowBinding(e,c); const x=_valOf(valuesMap,b); sig+=(b?b.msg+'|'+b.signal:'')+'='+x+';'; });
    }else sig=String(liveVal);
    if(el._lastVal===sig && el._sigSet) return;
    if(STATE._pressing) return;
    const inner=controlInner(c, run, liveVal, valuesMap);
    const nm=el.querySelector('.pctl-name');
    el.innerHTML=(nm?nm.outerHTML:'')+inner;
    el._lastVal=sig; el._sigSet=true;
    return;
   }
   // 开关: 只切 class + 改文字, 不重建 innerHTML
   if(c.type==='switch'){
    const p=c.props||{};
    const on=(liveVal!==undefined)?(Number(liveVal)===Number(p.onValue)):false;
    el.classList.toggle('on', on);
    const t=el.querySelector('.sw-txt');
    if(t) t.textContent=on?(p.onLabel||'ON'):(p.offLabel||'OFF');
    el._lastVal=liveVal;
    return;
   }
   // 按钮类(按钮/触发按钮/状态按钮): 显示文字不依赖实时值, 无需重建
   if(c.type==='button'||c.type==='trigger'||c.type==='statebtn'){
    el._lastVal=liveVal;
    return;
   }
   // 值没变 → 不重建(避免每 250ms 无条件重建 DOM 吞掉点击)
   if(el._lastVal===liveVal) return;
   // 鼠标按下期间不重建: 否则 mousedown 与 mouseup 落在不同元素上, 浏览器不派发 click
   if(STATE._pressing) return;
   // 输入框在聚焦编辑时不重建, 避免吞输入
   const ae=document.activeElement;
   if(ae && el.contains(ae) && (ae.tagName==='INPUT'||ae.tagName==='SELECT'||ae.tagName==='TEXTAREA')) return;
   const inner=controlInner(c, run, liveVal);
   const nm=el.querySelector('.pctl-name');
   el.innerHTML=(nm?nm.outerHTML:'')+inner;
   el._lastVal=liveVal;
  });
  // 运行态下新生成的控件可能没有事件绑定 → 重新绑定一次
  bindRunEvents(stage);
 },
 async write(c, value){
  const bs=ctlBindings(c);
  if(!bs.length) return;
  if(!STATE.runState || STATE.runState.is_owner===false){ toast('只读: 面板运行态由他人占用','warn'); return; }
  // 收集该控件所有"可写"绑定的值 → 一次请求同时下发(多个 DBC 信号同时发送)
  const items=bindingValuesFor(c, value);
  if(!items.length){ toast('该控件没有可写绑定(只读显示)', 'warn'); return; }
  try{
   const r=await api('/api/panel/run/write',{method:'POST',body:JSON.stringify({
    panel_id:STATE.doc.id, items:items})});
   const j=await r.json();
   if(!j || !j.ok){
    // 部分写入(如其中某个信号写入失败): 仍回显已写入的
    if(j && Array.isArray(j.written)) applyWrittenValues(j.written);
    toast('写值失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad');
    return;
   }
   applyWrittenValues(j.written || items);
   // 操作记录: 记录本次发送的信号与值(控件名 + 每条 msg.signal = value)
   try{ PanelLog.add(c, j.written || items); }catch(e){}
  }catch(e){ toast('写值失败: '+e, 'bad'); }
 },
 /* 序列触发: 按顺序逐个写入值(间隔 interval_ms), 用于"两个值都触发"的场景 */
 async sendSequence(c, seq, intervalMs){
  if(!seq || !seq.length) return;
  if(!STATE.runState || STATE.runState.is_owner===false){ toast('只读: 面板运行态由他人占用','warn'); return; }
  const gap=Math.max(50, intval(intervalMs, 500));
  for(let i=0;i<seq.length;i++){
   await this.write(c, seq[i]);
   if(i<seq.length-1) await new Promise(r=>setTimeout(r, gap));
  }
 },
 /* 直接发送指定 items([{msg,signal,value}], 用于 LED 点击按值表各信号选中的值) */
 async writeItems(c, items){
  if(!items || !items.length) return;
  if(!STATE.runState || STATE.runState.is_owner===false){ toast('只读: 面板运行态由他人占用','warn'); return; }
  try{
   const r=await api('/api/panel/run/write',{method:'POST',body:JSON.stringify({
    panel_id:STATE.doc.id, items:items})});
   const j=await r.json();
   if(!j || !j.ok){
    if(j && Array.isArray(j.written)) applyWrittenValues(j.written);
    toast('写值失败: '+((j&&j.error)||('HTTP '+r.status)), 'bad');
    return;
   }
   applyWrittenValues(j.written || items);
   try{ PanelLog.add(c, j.written || items); }catch(e){}
  }catch(e){ toast('写值失败: '+e, 'bad'); }
 }
};
function applyWrittenValues(written){
 if(!STATE.runState) return;
 if(!STATE.runState.values) STATE.runState.values={};
 (written||[]).forEach(w=>{
  if(w && w.msg && w.signal!==undefined){
   STATE.runState.values[w.msg+'|'+w.signal]={v:w.value, t_ms:0, src:'tx'};
  }
 });
 PanelRun.applyValues(STATE.runState);
}

/* ================================================================
   操作记录 (PanelLog): 运行态操作控件时发出的信号与值
   ================================================================ */
const PanelLog = {
 MAX:100,
 _items:[],           // [{t, cid, ctl, msg, signal, value}]  (cid=控件id, 用于"只显示当前控件")
 _min:false,          // 浮窗是否收起
 _shown:false,        // 浮窗是否显示(仅运行态)
 _curCid:'',          // 当前操作的控件id (浮窗只显示该控件的记录)
 add(c, items){
  const now=new Date();
  const t=[now.getHours(),now.getMinutes(),now.getSeconds()].map(x=>String(x).padStart(2,'0')).join(':')
    +'.'+String(now.getMilliseconds()).padStart(3,'0').slice(0,1);
  const ctl=(c && (c.name || (CTRL_META[c.type]||{}).name || c.type))||'';
  const cid=(c && c.id)||'';
  if(cid) this._curCid=cid;
  (items||[]).forEach(w=>{
   if(!w || !w.msg || !w.signal) return;
   this._items.push({t:t, cid:cid, ctl:ctl, msg:w.msg, signal:w.signal, value:w.value});
  });
  if(this._items.length>this.MAX) this._items=this._items.slice(-this.MAX);
  this.render();
 },
 clear(){
  this._items=[]; this.render();
 },
 toggle(){
  const el=document.getElementById('panel_log');
  if(!el) return;
  const col=el.classList.toggle('collapsed');
  const btn=document.getElementById('plog_toggle');
  if(btn) btn.textContent=col?'展开':'收起';
 },
 /* ---- 运行态浮动窗口 ---- */
 show(){
  this._shown=true;
  const el=document.getElementById('plog_float');
  if(el) el.classList.add('on');
  this.render();
 },
 hide(){
  this._shown=false;
  const el=document.getElementById('plog_float');
  if(el) el.classList.remove('on');
 },
 minimize(){
  this._min=!this._min;
  const el=document.getElementById('plog_float');
  if(el) el.classList.toggle('min', this._min);
  const b=document.getElementById('plogf_min');
  if(b) b.textContent=this._min?'▢':'—';
 },
 dragStart(ev){
  if(ev.target && ev.target.closest && ev.target.closest('button')) return;
  const el=document.getElementById('plog_float');
  if(!el) return;
  const r=el.getBoundingClientRect();
  const dx=ev.clientX-r.left, dy=ev.clientY-r.top;
  el.style.right='auto'; el.style.bottom='auto';
  el.style.left=r.left+'px'; el.style.top=r.top+'px';
  const move=(e)=>{
   let x=Math.min(Math.max(0,e.clientX-dx), window.innerWidth-120);
   let y=Math.min(Math.max(0,e.clientY-dy), window.innerHeight-30);
   el.style.left=x+'px'; el.style.top=y+'px';
  };
  const up=()=>{ document.removeEventListener('mousemove',move); document.removeEventListener('mouseup',up); };
  document.addEventListener('mousemove',move);
  document.addEventListener('mouseup',up);
  ev.preventDefault();
 },
 /* 浮窗四边+四角拖动调整大小(拉大/拉小) */
 resizeStart(ev){
  const el=document.getElementById('plog_float');
  if(!el) return;
  const dir=(ev.target && ev.target.dataset && ev.target.dataset.rz) || 'se';
  const r=el.getBoundingClientRect();
  const sx=ev.clientX, sy=ev.clientY;
  const x0=r.left, y0=r.top, w0=r.width, h0=r.height;
  const MINW=200, MINH=56;
  el.style.right='auto'; el.style.bottom='auto';
  el.style.left=x0+'px'; el.style.top=y0+'px';
  el.style.maxWidth='none';
  const body=document.getElementById('plogf_body');
  if(body) body.style.maxHeight='none';
  const move=(e)=>{
   let x=x0, y=y0, w=w0, h=h0;
   const dx=e.clientX-sx, dy=e.clientY-sy;
   if(dir.indexOf('e')>=0) w=w0+dx;
   if(dir.indexOf('w')>=0){ w=w0-dx; x=x0+dx; }
   if(dir.indexOf('s')>=0) h=h0+dy;
   if(dir.indexOf('n')>=0){ h=h0-dy; y=y0+dy; }
   // 最小尺寸钳位(向对应方向回推, 保持对侧边不动)
   if(w<MINW){ if(dir.indexOf('w')>=0) x=x0+(w0-MINW); w=MINW; }
   if(h<MINH){ if(dir.indexOf('n')>=0) y=y0+(h0-MINH); h=MINH; }
   // 不超出视口
   if(x<0){ if(dir.indexOf('w')>=0) w+=x; x=0; }
   if(y<0){ if(dir.indexOf('n')>=0) h+=y; y=0; }
   if(x+w>window.innerWidth-2){ if(dir.indexOf('e')>=0) w=window.innerWidth-2-x; }
   if(y+h>window.innerHeight-2){ if(dir.indexOf('s')>=0) h=window.innerHeight-2-y; }
   el.style.left=Math.round(x)+'px'; el.style.top=Math.round(y)+'px';
   el.style.width=Math.round(w)+'px'; el.style.height=Math.round(h)+'px';
  };
  const up=()=>{ document.removeEventListener('mousemove',move); document.removeEventListener('mouseup',up); };
  document.addEventListener('mousemove',move);
  document.addEventListener('mouseup',up);
  ev.preventDefault(); ev.stopPropagation();
 },
 _rowHtml(it){
  const label=valueLabel(sigMeta(it.msg,it.signal), it.value);
  return `<div class="plog-row">
     <span class="plog-t">${esc(it.t)}</span>
     <span class="plog-ctl" title="${esc(it.ctl)}">${esc(it.ctl)}</span>
     <span class="plog-sig" title="${esc(it.msg+'.'+it.signal)}">${esc(it.signal)}</span>
     <span class="plog-eq">=</span>
     <span class="plog-val">${esc(fmtVal(it.value,3))}</span>
     ${label?`<span class="plog-lab">${esc(label)}</span>`:''}
    </div>`;
 },
 render(){
  const body=document.getElementById('plog_body');
  const cnt=document.getElementById('plog_cnt');
  const fbody=document.getElementById('plogf_body');
  const fcnt=document.getElementById('plogf_cnt');
  const fctl=document.getElementById('plogf_ctl');
  // 画布下方记录区: 全部记录
  const rowsHtml=this._items.length ? this._items.slice().reverse().map(it=>this._rowHtml(it)).join('') : '';
  const cntTxt=this._items.length?('('+this._items.length+')'):'';
  if(cnt) cnt.textContent=cntTxt;
  if(body){
   body.innerHTML=rowsHtml||'<div class="plog-empty">运行模式下操作控件（按钮/开关/滑动条…）时，这里显示发出的信号与值</div>';
   body.scrollTop=0;
  }
  // 浮动窗口: 只显示"当前操作控件"的记录
  const curCid=this._curCid;
  const curItems=curCid ? this._items.filter(it=>it.cid===curCid) : this._items;
  const curRows=curItems.length ? curItems.slice().reverse().map(it=>this._rowHtml(it)).join('') : '';
  if(fcnt) fcnt.textContent=curItems.length?('('+curItems.length+')'):'';
  if(fctl){
   const ctlName=(curItems.length && curItems[curItems.length-1].ctl)||'';
   fctl.textContent=ctlName||'';
   fctl.title=ctlName||'';
  }
  if(fbody){
   fbody.innerHTML=curRows||'<div class="plogf-empty">操作控件后，这里显示该控件关联信号发出的值</div>';
   fbody.scrollTop=0;
  }
 }
};

/* ================================================================
   初始化
   ================================================================ */
window.addEventListener('DOMContentLoaded', ()=>{
  // 工具按钮禁用态
  initCanvasEvents();
  document.addEventListener('keydown', ev=>{ PanelEd.onKey(ev); });
  // 信号选择器: 点击遮罩关闭 / ESC 关闭
  const spk=document.getElementById('signal_picker');
  if(spk) spk.addEventListener('mousedown', ev=>{ if(ev.target===spk) PanelPicker.close(); });
  document.addEventListener('keydown', ev=>{ if(ev.key==='Escape'){ const s=document.getElementById('signal_picker'); if(s&&s.classList.contains('on')){ PanelPicker.close(); } } });
  // 另存为对话框: 点击遮罩关闭
  const sa=document.getElementById('panel_saveas');
  if(sa) sa.addEventListener('mousedown', ev=>{ if(ev.target===sa) PanelSaveAs.close(); });
});

/* 暴露给 HTML 内联 onclick */
window.PanelMgr=PanelMgr;
window.PanelEd=PanelEd;
window.PanelProps=PanelProps;
window.PanelPicker=PanelPicker;
window.PanelRun=PanelRun;
window.PanelSaveAs=PanelSaveAs;
window.PanelOpen=PanelOpen;
window.PanelLog=PanelLog;

// app.js 在 panel.js 之前执行: 首次 showView(location.hash) 时 PanelMgr 还未定义,
// 这里补一次初始化(直接以 #panel 打开时加载面板/工具箱)
try{
 window.addEventListener('load', ()=>{
  if(location.hash==='#panel' && !STATE.doc){ PanelMgr.onShow('panel'); }
 });
}catch(e){}
})();
