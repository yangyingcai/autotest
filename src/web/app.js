function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}

/* ---------------- 主题: 深色(默认) / 浅色 ---------------- */
function applyTheme(t){
 const th=(t==='light')?'light':'dark';
 document.documentElement.setAttribute('data-theme',th);
 try{localStorage.setItem('ic_theme',th);}catch(e){}
 const b=document.getElementById('themebtn');
 if(b){ b.textContent = th==='light' ? '☀ 浅色' : '🌙 深色';
        b.title = th==='light' ? '当前浅色主题，点击切换为深色' : '当前深色主题，点击切换为浅色'; }
}
function toggleTheme(){
 const cur=document.documentElement.getAttribute('data-theme')==='light'?'light':'dark';
 applyTheme(cur==='light'?'dark':'light');
}
applyTheme((()=>{try{return localStorage.getItem('ic_theme')||'dark';}catch(e){return 'dark';}})());

/* ---------------- 客户端身份(多人共享台架: 运行归属) ---------------- */
const CLIENT_ID=(()=>{let v=localStorage.getItem('ic_client_id');if(!v){v='c'+Math.random().toString(36).slice(2,10)+Date.now().toString(36);localStorage.setItem('ic_client_id',v);}return v;})();
let CLIENT_NAME=localStorage.getItem('ic_client_name')||('测试员-'+CLIENT_ID.slice(-4));
function api(url,opts){
 opts=opts||{};
 opts.headers=Object.assign({'X-Client-Id':CLIENT_ID,'X-Client-Name':encodeURIComponent(CLIENT_NAME)},opts.headers||{});
 return fetch(url,opts);
}

let curMod=null, curModData=null, shownGroups=[];
let CASE_VERDICTS={};   // 用例最近一次运行结果 {case_id:'P'|'F'} (卡片边框上色)
let off=0, CUR_PROJECT_ID='', CUR_BUSY=false, IS_OWNER=false;
let ALERT_KEY='', ALERT_DISMISSED=false;   // 错误横幅: 忽略后同一错误不再弹出, 新错误自动恢复
const IFACE_LABELS={zlg:'USBCANFD-200U', zlg_2eu:'USBCAN-2E-U', zlg_usbcan2:'USBCAN2', virtual:'virtual'};
function ifaceLabel(v){ return IFACE_LABELS[v]||v||''; }

/* ---------------- CAN/CANFD 运行配置(协议/标准/加速/采样点/自定义) ---------------- */
const CANFD_IFACES=['zlg','zlg_usbcanfd','zlg_usbcanfd_100u','zlg_usbcanfd_mini'];
function isFdIface(v){ return CANFD_IFACES.indexOf(v)>=0; }
function isZlgIface(v){ return String(v||'').indexOf('zlg')===0; }
function _num(id,fb){
 const el=document.getElementById(id); if(!el) return fb;
 const v=parseInt(el.value,10); return isFinite(v)?v:fb;
}
function _fnum(id,fb){               // 采样点: 允许小数(如 87.5%)
 const el=document.getElementById(id); if(!el) return fb;
 const v=parseFloat(el.value); return isFinite(v)?v:fb;
}
function _selBps(selId,customId,fbKbps){
 const sel=document.getElementById(selId);
 if(!sel) return fbKbps*1000;
 const v=sel.value;
 if(v==='custom'){ return Math.max(1,_num(customId,fbKbps))*1000; }
 const n=parseInt(v,10); return isFinite(n)?n:fbKbps*1000;
}
function collectCanCfg(){
 const protocol=document.getElementById('protocol').value;
 const bitrate=_selBps('bitrate','abit_custom',500);
 const dbit=_selBps('dbitrate','dbit_custom',2000);
 const brs=(document.getElementById('brs').value==='1');
 const di=document.getElementById('dev_index');
 return {iface:document.getElementById('iface').value,
  ch:document.getElementById('ch').value,
  device_index:(di?di.value:'0'),
  protocol:protocol,
  bitrate:String(bitrate),
  dbitrate:(protocol==='canfd'?String(dbit):''),
  canfd_standard:document.getElementById('canfd_std').value,
  brs:(protocol==='canfd'?brs:false),
  abit_sample:_fnum('abit_sample',80),
  dbit_sample:(protocol==='canfd'?(_fnum('dbit_sample',80)):null)};
}
function onCanfdFieldChange(){
 // 选择了 CANFD 专属参数 → 协议自动切换为 CAN FD(免去先切协议)
 const iface=document.getElementById('iface');
 const proto=document.getElementById('protocol');
 if(isFdIface(iface.value) && proto.value!=='canfd'){ proto.value='canfd'; }
 syncCanUi();
}
function validateCanUi(cfg){
 if(!(cfg.abit_sample>=1 && cfg.abit_sample<=100)){
   alert('仲裁域采样点必须在 1~100 之间'); return false;
 }
 if(cfg.protocol!=='canfd' || !cfg.brs){
   return true;                               // 经典CAN / 加速=否: 数据域=仲裁域
 }
 if(!parseInt(cfg.dbitrate,10)){
   alert('CAN FD 加速开启时必须选择数据域波特率'); return false;
 }
 if(!(cfg.dbit_sample>=1 && cfg.dbit_sample<=100)){
   alert('数据域采样点必须在 1~100 之间'); return false;
 }
 return true;
}
function fmtBps(v){
 const n=Number(v)||0;
 if(n>=1000000){ const m=n/1000000; return (m%1===0?m:m.toFixed(2))+'Mbps'; }
 const k=n/1000;
 return (k%1===0?k:k.toFixed(2))+'kbps';
}
function canSummaryText(c){
 const fd=!!(c.fd || c.protocol==='canfd' || c.dbitrate);
 const abit=fmtBps(c.bitrate)+(c.abit_sample?'@'+c.abit_sample+'%':'');
 if(!fd) return '经典CAN · 仲裁 '+abit;
 const std=(c.canfd_standard===1||c.canfd_standard==='noniso')?'非ISO':'ISO';
 const brs=(c.brs===undefined||c.brs===null)?true:!!c.brs;
 let t='CAN FD · '+std+' · 仲裁 '+abit;
 if(brs){
  t+=' · 数据 '+(fmtBps(c.dbitrate)+(c.dbit_sample?'@'+c.dbit_sample+'%':''));
 }else{
  t+=' · 数据=仲裁（BRS 关）';
 }
 return t;
}
let _lastCanProto='';   // 上一次协议值: 用于检测 切到CAN FD 时自动展开高级参数
function syncCanUi(){
 const iface=document.getElementById('iface');
 const proto=document.getElementById('protocol');
 const brs=document.getElementById('brs');
 const fdDev=isFdIface(iface.value);
 const dib=document.getElementById('dev_index_box');
 if(dib) dib.style.display=isZlgIface(iface.value)?'':'none';
 if(!fdDev){ proto.value='can'; }
 proto.disabled=!fdDev;
 const isFd=proto.value==='canfd';
 // 选择 CANFD 协议时自动展开"高级参数"折叠区; 切回 CAN 时折叠
 const advEl=document.getElementById('canadv');
 if(advEl){
  if(isFd && _lastCanProto!=='canfd'){ advEl.open=true; }
  else if(!isFd && _lastCanProto==='canfd'){ advEl.open=false; }
 }
 _lastCanProto=isFd?'canfd':'can';
 const brsOn=brs.value==='1';
 const setDis=(id,d)=>{const e=document.getElementById(id); if(e) e.disabled=d;};
 // CANFD 参数对FD设备始终可选(不再要求先切协议): 修改时由 onCanfdFieldChange 自动切到 CAN FD
 ['canfd_std','brs'].forEach(id=>setDis(id,!fdDev));
 const dataOn=fdDev&&brsOn;
 ['dbitrate','dbit_custom','dbit_sample'].forEach(id=>setDis(id,!dataOn));
 document.getElementById('abit_custom_wrap').style.display=
   (document.getElementById('bitrate').value==='custom')?'':'none';
 document.getElementById('dbit_custom_wrap').style.display=
   (dataOn && document.getElementById('dbitrate').value==='custom')?'':'none';
 const c=collectCanCfg();
 const sum=document.getElementById('cansummary');
 if(sum){
   const tail=!fdDev?'（经典设备不支持CANFD）'
     :(isFd?'':'（经典CAN模式；设置上方CANFD参数将自动切换为CAN FD）');
   sum.textContent=canSummaryText({fd:c.protocol==='canfd',
     bitrate:c.bitrate, dbitrate:c.dbitrate,
     canfd_standard:c.canfd_standard, brs:c.brs,
     abit_sample:c.abit_sample, dbit_sample:c.dbit_sample})+tail;
 }
 const adv=document.getElementById('canadvsum');
 if(adv && fdDev){ adv.textContent=
   (document.getElementById('canfd_std').value==='noniso'?'非ISO':'ISO')+
   ' · '+(brsOn?'加速 是':'加速 否'); }
}

async function openMod(name){
 curMod=name;
 document.getElementById('modview').style.display='block';
 document.body.style.overflow='hidden';
 document.getElementById('mvsearch').style.display='';
 document.getElementById('mvrunall').style.display='';
 document.getElementById('mvtitle').textContent=name+' 加载中...';
 document.getElementById('mvbody').innerHTML='<div class="mv-empty">加载中...</div>';
 document.getElementById('mvsearch').value='';
 try{
  const j=await(await api('/api/module-detail?module='+encodeURIComponent(name))).json();
  if(!j.ok){document.getElementById('mvbody').innerHTML='<div class="mv-empty bad">'+esc(j.error||'加载失败')+'</div>';return;}
  curModData=j; CASE_VERDICTS=j.case_verdicts||{}; renderMod();
 }catch(e){
  document.getElementById('mvbody').innerHTML='<div class="mv-empty bad">加载失败: '+esc(e)+'</div>';
 }
}
function closeMod(){
 document.getElementById('modview').style.display='none';
 document.body.style.overflow='';
 const svg=document.getElementById('connsvg'); if(svg){ svg.style.display='none'; svg.innerHTML=''; }
}
async function openModList(){
 curMod=null; curModData=null;
 document.getElementById('modview').style.display='block';
 document.body.style.overflow='hidden';
 document.getElementById('mvsearch').style.display='none';
 document.getElementById('mvrunall').style.display='none';
 document.getElementById('mvtitle').textContent='📋 全部模块 / 仪表功能';
 const el=document.getElementById('mvbody');
 el.innerHTML='<div class="mv-empty">加载中...</div>';
 try{
  const j=await(await api('/api/modules')).json();
  if(!j.length){el.innerHTML='<div class="mv-empty">暂无用例, 请先在「资源准备」导入xlsx用例</div>';return;}
  el.innerHTML='<div class="mlist">'+j.map(m=>
   `<a class="mlink-card" href="javascript:void(0)" onclick="openMod(this.dataset.mod)" data-mod="${esc(m.module)}">
     <span>${esc(m.module)}</span><span class="badge">${m.funcs||m.count}个功能 / ${m.count}条</span></a>`).join('')+'</div>';
 }catch(e){el.innerHTML='<div class="mv-empty bad">加载失败: '+esc(e)+'</div>';}
}
function openLog(){
 document.getElementById('logview').style.display='block';
 document.body.style.overflow='hidden';
 loadReports();
}
function closeLog(){
 document.getElementById('logview').style.display='none';
 document.body.style.overflow='';
}

/* ---------------- 视图切换(侧栏: 工作台 / 资源准备 / 功能模块 / 报告中心) ---------------- */
const VIEW_META={
 home:{title:'工作台', sub:'项目概览 · 设备连接'},
 res:{title:'资源准备', sub:'上传信号基准与测试用例'},
 mod:{title:'功能模块', sub:'点击模块进入用例列表'},
 panel:{title:'面板工程', sub:'图形面板 · 控件绑定信号 · 运行模式读写CAN'},
 report:{title:'报告中心', sub:'当前项目测试报告 · 在线阅读'}
};
function showView(v){
 v=String(v||'').replace(/^#/,'');
 if(!VIEW_META[v]) v='home';
 document.querySelectorAll('.view').forEach(el=>el.classList.toggle('on', el.id==='view-'+v));
 document.querySelectorAll('.snav[data-view]').forEach(a=>a.classList.toggle('act', a.dataset.view===v));
 const t=document.getElementById('pgtitle'), s=document.getElementById('pgsub');
 if(t) t.textContent=VIEW_META[v].title;
 if(s) s.textContent=VIEW_META[v].sub;
 try{ history.replaceState(null,'', v==='home' ? (location.pathname+location.search) : ('#'+v)); }catch(e){}
 if(v==='report') loadReports();
 if(typeof PanelMgr!=='undefined' && PanelMgr.onShow) PanelMgr.onShow(v);
}
window.addEventListener('hashchange',()=>showView(location.hash));

/* ---------------- 报告中心: 列表 + 内嵌阅读(列表同 /api/reports, 报告文件走 /reports/) ---------------- */
const RC_MODES={manual:'半自动', simulator:'全自动-模拟闭环', ocr:'全自动-OCR真机'};
let RC_DATA=[], RC_SEL='';
function rcFmtTime(t){
 const m=/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})$/.exec(String(t||''));
 return m ? (m[1]+'-'+m[2]+'-'+m[3]+' '+m[4]+':'+m[5]+':'+m[6]) : String(t||'');
}
function rcModeLabel(m){ return RC_MODES[m]||m||'-'; }
function rcRender(jr){
 RC_DATA=Array.isArray(jr)?jr:[];
 const list=document.getElementById('rclist');
 if(!list) return;
 const cnt=document.getElementById('rccount');
 if(cnt) cnt.textContent=RC_DATA.length?('最近 '+RC_DATA.length+' 份'):'';
 if(!RC_DATA.length){
  RC_SEL='';
  list.innerHTML='<div class="rc-none">📭 当前项目暂无测试报告<br><span>在「功能模块」中运行用例后, 报告会自动生成并出现在这里</span></div>';
  rcShow('');
  return;
 }
 if(!RC_SEL || !RC_DATA.some(r=>r.file===RC_SEL)) RC_SEL=RC_DATA[0].file;
 list.innerHTML=RC_DATA.map(r=>{
  const pct=r.cases?Math.round(r.passed*100/r.cases):0;
  const cls=(r.cases && r.passed===r.cases)?'ok':(r.passed?'warn':'bad');
  return '<div class="rc-item'+(r.file===RC_SEL?' sel':'')+'" data-file="'+esc(r.file)+'" onclick="rcSelect(this.dataset.file)">'+
   '<div class="rc-item-top"><span class="rc-time">'+esc(rcFmtTime(r.time))+'</span>'+
   '<span class="rc-badge '+cls+'">'+r.passed+'/'+r.cases+' 通过</span></div>'+
   '<div class="rc-item-meta"><span>'+esc(rcModeLabel(r.mode))+'</span><span>·</span><span>'+esc(ifaceLabel(r.iface))+'</span>'+
   '<span class="rc-rate">通过率 '+pct+'%</span></div>'+
  '</div>';
 }).join('');
 rcShow(RC_SEL);
}
function rcSelect(file){
 RC_SEL=file;
 document.querySelectorAll('#rclist .rc-item').forEach(el=>el.classList.toggle('sel', el.dataset.file===file));
 rcShow(file);
}
function rcShow(file){
 const r=RC_DATA.find(x=>x.file===file);
 const fr=document.getElementById('rcframe'), emp=document.getElementById('rcempty');
 const op=document.getElementById('rcopen'), xl=document.getElementById('rcxlsx'), tt=document.getElementById('rctitle');
 if(!fr) return;
 if(!r){
  fr.style.display='none'; fr.setAttribute('data-src',''); fr.src='about:blank';
  if(emp) emp.style.display='flex';
  if(tt) tt.textContent='暂无可阅读的报告';
  if(op) op.style.visibility='hidden';
  if(xl) xl.style.visibility='hidden';
  return;
 }
 const md=r.file.replace(/\.json$/,'.html');
 if(emp) emp.style.display='none';
 fr.style.display='block';
 if(fr.getAttribute('data-src')!==md){ fr.src='/reports/'+encodeURIComponent(md); fr.setAttribute('data-src',md); }
 if(tt) tt.innerHTML=esc(rcFmtTime(r.time))+' · '+esc(rcModeLabel(r.mode))+' · '+esc(ifaceLabel(r.iface))+
   ' <span class="rc-tt-res">'+r.passed+'/'+r.cases+' 通过</span>';
 if(op){ op.href='/reports/'+encodeURIComponent(md); op.style.visibility='visible'; }
 if(xl){
  if(r.xlsx){ xl.href='/reports/'+encodeURIComponent(r.xlsx); xl.style.visibility='visible'; }
  else { xl.style.visibility='hidden'; }
 }
}
let searchTimer=null;
function onSearch(){clearTimeout(searchTimer);searchTimer=setTimeout(renderMod,200);}
function renderMod(){
 if(!curModData) return;
 const j=curModData;
 const kw=(document.getElementById('mvsearch').value||'').trim().toLowerCase();
 shownGroups=j.groups.filter(g=>{
  if(!kw) return true;
  const hay=(g.name+' '+g.cases.map(c=>c.case_id+' '+c.name+' '+c.signals.join(' ')+' '+c.popups.join(' ')).join(' ')).toLowerCase();
  return hay.includes(kw);
 });
 document.getElementById('mvtitle').innerHTML=esc(j.module)+' — <span class="ok">'+shownGroups.length+
  '</span> 个功能 / '+j.total+' 条用例';
 const el=document.getElementById('mvbody');
 if(!shownGroups.length){el.innerHTML='<div class="mv-empty">'+(kw?'无匹配结果':'该模块下暂无用例, 请先导入xlsx')+'</div>';return;}
 // 每条用例单独一张卡片(不再把同一分组的多条用例合并在一个卡片里)
 const cards=[];
 shownGroups.forEach((g,gi)=>{
  g.cases.forEach((c,ci)=>{
   let meta='';
   if(c.pre) meta+='<div class="meta">前提: '+esc(c.pre)+'</div>';
   if(c.signals.length) meta+='<div class="meta">信号: '+esc(c.signals.join(', '))+'</div>';
   if(c.bg_msgs&&c.bg_msgs.length) meta+='<div class="meta">伴随持续发送: '+esc(c.bg_msgs.join(', '))+'</div>';
   if(c.popups.length) meta+='<div class="meta">弹窗: “'+esc(c.popups.join('”、“'))+'”</div>';
   if(c.manual_points) meta+='<div class="meta warn">含 '+c.manual_points+' 个人工验证点</div>';
   const ov=c.overridden?' <span class="badge badge-ov">已修改</span>':'';
   const stepsHtml=(c.steps||[]).map(st=>{
    const act=esc((st.action||st.op||'').replace(/^\d+\.\s*/,''));
    const exp=esc((st.expect||'').replace(/^\d+\.\s*/,''));
    return `<div class="cstep"><span class="cno">${st.index}.</span><span class="cact">${act}</span><span class="cexp">${exp||''}</span></div>`;
   }).join('');
   const vd=CASE_VERDICTS[c.case_id]||'';
   const vcls=vd==='P'?' result-pass':(vd==='F'?' result-fail':'');
   cards.push(`<div class="card case-card${vcls}" data-case-id="${esc(c.case_id)}">
    <h4>
     <span class="gname">${esc(g.name)}${c.variant?' <span class="var">['+esc(c.variant)+']</span>':''}</span>
     ${ci===0?`<button class="btn-c y grp-run" title="运行分组『${esc(g.name)}』全部 ${g.count||g.cases.length} 条用例" onclick="runGroup(${gi})">▶ 运行本组(${g.count||g.cases.length})</button>`:''}
    </h4>
    <div class="case-item" data-gi="${gi}" data-ci="${ci}">
     <div class="case-row">
      <span style="flex:1"><span class="cid">${esc(c.case_id)}</span>
       <span class="badge">${esc(c.level)}</span><span class="badge">${esc(c.type)}</span>
       <span class="badge">${c.step_count||0}步</span>${ov}${meta}</span>
      <button title="运行本条用例" onclick="runCaseIds(['${esc(c.case_id).replace(/'/g,"\\'")}'],true)">▶</button>
      <button class="editbtn" title="修改步骤/期望/模拟信号" onclick="toggleEdit(this,${gi},${ci})">✎</button>
     </div>
     ${stepsHtml?'<div class="case-steps">'+stepsHtml+'</div>':''}
     <div class="step-ed" style="display:none"></div>
    </div>
   </div>`);
  });
 });
 el.innerHTML='<div class="cards">'+cards.join('')+'</div>';
}
function applyVerdictClasses(){
 document.querySelectorAll('.case-card[data-case-id]').forEach(el=>{
  const vd=CASE_VERDICTS[el.dataset.caseId]||'';
  el.classList.toggle('result-pass', vd==='P');
  el.classList.toggle('result-fail', vd==='F');
 });
}
function toggleEdit(btn, gi, ci){
 const item=btn.closest('.case-item');
 const ed=item.querySelector('.step-ed');
 if(ed.style.display==='none' || !ed.innerHTML){
  const c=shownGroups[gi].cases[ci];
  ed.dataset.caseId=c.case_id;
  ed.dataset.gi=gi; ed.dataset.ci=ci;
  ed.innerHTML=buildEditor(c);
  ed.style.display='block';
 } else {
  ed.style.display='none';
 }
}
function buildEditor(c){
 const steps=c.steps||[];
 const rows=steps.map(st=>`<tr data-idx="${st.index}">
   <td>${st.index}</td>
   <td><textarea class="ed-action" rows="2" placeholder="测试步骤">${esc(st.action||'')}</textarea></td>
   <td><textarea class="ed-expect" rows="2" placeholder="期望结果">${esc(st.expect||'')}</textarea></td>
   <td><input class="ed-msg" value="${esc(st.msg||'')}" placeholder="MSG_..."></td>
   <td><input class="ed-sig" value="${esc(st.signal||'')}" placeholder="信号名"></td>
   <td><input class="ed-val" value="${esc(st.value!==undefined&&st.value!==null?st.value:'')}" placeholder="物理值/0x"></td>
  </tr>`).join('');
 return `<table><thead><tr><th>#</th><th>测试步骤(可编辑)</th><th>期望结果(可编辑)</th><th>报文(msg)</th><th>信号(signal)</th><th>值(物理值)</th></tr></thead><tbody>${rows}</tbody></table>
  <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
   <button class="btn-c y" style="padding:4px 12px;font-size:12px;flex:none" onclick="saveOverride(this)">保存修改</button>
   <button class="btn-c" style="padding:4px 12px;font-size:12px;flex:none" onclick="resetOverride(this)">恢复默认</button>
   <span class="ed-hint">步骤/期望可直接编辑; 如需改模拟信号, 报文/信号/值需同时填写(物理值如 -40/85, 或 0x 原始值); "恢复默认"清除该用例全部修改</span>
  </div>`;
}
async function saveOverride(btn){
 const ed=btn.closest('.step-ed');
 const caseId=ed.dataset.caseId;
 const gi=parseInt(ed.dataset.gi,10), ci=parseInt(ed.dataset.ci,10);
 const origSteps=((shownGroups[gi]||{cases:[]}).cases[ci]||{}).steps||[];
 const steps=[]; let err='';
 ed.querySelectorAll('tbody tr').forEach(tr=>{
  const idx=parseInt(tr.dataset.idx,10);
  const act=tr.querySelector('.ed-action').value.trim();
  const exp=tr.querySelector('.ed-expect').value.trim();
  const msg=tr.querySelector('.ed-msg').value.trim();
  const sig=tr.querySelector('.ed-sig').value.trim();
  const val=tr.querySelector('.ed-val').value.trim();
  const orig=origSteps[idx-1]||{};
  const oAct=String(orig.action||'').trim(), oExp=String(orig.expect||'').trim();
  const oMsg=String(orig.msg||'').trim(), oSig=String(orig.signal||'').trim();
  const oVal=String(orig.value!==undefined&&orig.value!==null?orig.value:'').trim();
  const entry={index:idx}; let changed=false;
  if(act!==oAct){ entry.action=act; changed=true; }
  if(exp!==oExp){ entry.expect=exp; changed=true; }
  // 仅在信号字段被改过时才校验/覆盖(e.stop_tx 等步骤原有 msg 无 signal/value,
  // 未修改时不应误报"需同时填写 报文/信号/值")
  if(msg!==oMsg||sig!==oSig||val!==oVal){
   if(sig||val){                        // 改了信号/值 → 报文/信号/值 必须齐全
    if(!(msg&&sig&&val)){ err='步骤'+idx+' 信号覆盖需同时填写 报文/信号/值'; return; }
    entry.msg=msg; entry.signal=sig; entry.value=val; changed=true;
   } else if(msg){                      // 仅改报文(如 stop_tx 步骤改报文): 允许单独覆盖
    entry.msg=msg; changed=true;
   }
  }
  if(changed) steps.push(entry);
 });
 if(err){ alert(err); return; }
 if(!steps.length){ alert('没有修改内容'); return; }
 try{
  const r=await api('/api/override',{method:'POST',body:JSON.stringify({case_id:caseId, steps:steps})});
  const j=await r.json();
  if(!j.ok){ alert('保存失败: '+(j.error||'服务端拒绝')); return; }
  if(curMod) openMod(curMod); else openModList();
 }catch(e){ alert('保存失败: '+e); }
}
async function resetOverride(btn){
 const ed=btn.closest('.step-ed');
 const caseId=ed.dataset.caseId;
 try{
  const r=await api('/api/override',{method:'POST',body:JSON.stringify({case_id:caseId, clear:true})});
  const j=await r.json();
  if(!j.ok){ alert('恢复失败: '+(j.error||'服务端拒绝')); return; }
  if(curMod) openMod(curMod); else openModList();
 }catch(e){ alert('恢复失败: '+e); }
}
function runGroup(gi){
 const g=shownGroups[gi]; if(!g) return;
 runCaseIds(g.cases.map(c=>c.case_id), true);
}
function runModAll(){
 if(!curModData||!curModData.groups.length){alert('该模块下无用例');return;}
 runCaseIds(curModData.groups.flatMap(g=>g.cases.map(c=>c.case_id)), false);
}
async function postRun(url, payload){
 let j;
 try{
  const r=await api(url,{method:'POST',body:JSON.stringify(payload)});
  j=await r.json();
 }catch(e){
  alert('启动失败: 无法连接测试平台服务 ('+e+')，请确认服务已启动并刷新页面');
  return false;
 }
 if(j.ok){
  if(j.status==='queued'){
   alert('已排队第 '+j.position+' 位（当前由 '+(j.owner_label||'他人')+' 运行中，结束后自动开始）');
   return false;
  }
  return true;
 }
 if(j.status==='busy'||j.code==='BUSY'||j.code==='QUEUE_FULL'){
  alert('当前由 '+(j.owner_label||'他人')+' 运行中，无法立即运行'+(j.error?('\n'+j.error):''));
  return false;
 }
 alert('启动失败: '+(j.error||'没有可运行的用例，或测试服务异常'));
 return false;
}
async function runCaseIds(ids, autoNext){
 if(!ids||!ids.length){alert('没有可运行的用例');return;}
 if(CUR_BUSY && IS_OWNER){
  alert('当前有测试正在运行/等待判定，请先完成或停止后再运行新的用例');
  return;
 }
 const cc=collectCanCfg();
 if(!validateCanUi(cc)) return;
 const ac=document.getElementById('auto_confirm');
 const ok=await postRun('/api/run-cases',Object.assign({
  case_ids:ids, auto_next:!!autoNext,
  auto_confirm:!!(ac&&ac.checked),
  mode:document.getElementById('mode').value}, cc));
 if(!ok) return;
 document.getElementById('log').innerHTML='';
}
/* 自动确认(取消"是否符合"人工验证弹窗): 勾选状态持久化 + 切换时隐藏待判定弹窗 */
function syncAutoConfirm(){
 const ac=document.getElementById('auto_confirm');
 if(!ac) return;
 try{ localStorage.setItem('ic_auto_confirm', ac.checked?'1':'0'); }catch(e){}
 if(ac.checked){ const c=document.getElementById('confirm'); if(c) c.style.display='none'; }
}
function initAutoConfirm(){
 const ac=document.getElementById('auto_confirm');
 if(!ac) return;
 let v='0';
 try{ v=localStorage.getItem('ic_auto_confirm')||'0'; }catch(e){}
 ac.checked=(v==='1');
}
async function poll(){
 if(document.hidden) return;
 try{
  const r=await api('/api/state?off='+off);
  const j=await r.json();
  const wasBusy=CUR_BUSY;
  CUR_BUSY=!!(j.running||(j.queue&&j.queue.length));
  IS_OWNER=!!j.is_owner;
  // 用例执行结果 → 模块视图卡片边框(通过浅绿/不通过浅红)
  if(j.case_verdicts && typeof j.case_verdicts==='object'){
   let changed=false;
   for(const k in j.case_verdicts){
    if(CASE_VERDICTS[k]!==j.case_verdicts[k]){ CASE_VERDICTS[k]=j.case_verdicts[k]; changed=true; }
   }
   if(changed) applyVerdictClasses();
  }
  if(wasBusy && !CUR_BUSY && curMod && curModData){
   // 运行结束: 重新拉取模块详情(含最新报告里的用例结果)
   const keepScroll=(document.getElementById('mvbody')||{}).scrollTop||0;
   openMod(curMod).then(()=>{const b=document.getElementById('mvbody'); if(b) b.scrollTop=keepScroll;});
  }
  const errTxt=j.last_error?(' | ⚠ '+(j.running?'重试中: ':'')+j.last_error.slice(0,90)):'';
  const stTxt=(j.running? ('● 运行中 '+j.started_at+' · '+(j.owner_label||'')+(j.stopping?' (停止中…)':'')) : '○ 空闲') +
    (j.result_line? ' | '+j.result_line : '') +
    (j.queue&&j.queue.length? ' | 排队 '+j.queue.length : '') + errTxt;
  document.getElementById('state').textContent = stTxt;
  const mvs=document.getElementById('mvstate');
  if(mvs) mvs.textContent = stTxt;
  // 错误横幅: 页面顶部(header下方, 不遮挡按钮) + 模块视图内各一份, 均为文档流内显示
  // 点"✕ 忽略"关闭本次错误; 新错误(或下次运行产生的新错误)会自动重新显示
  const errKey = j.last_error || '';
  if(errKey !== ALERT_KEY){ ALERT_KEY = errKey; ALERT_DISMISSED = false; }
  const alHtml = (errKey && !ALERT_DISMISSED)
   ? ('⚠ '+esc(j.last_error)+
      (j.retrying?'（正在重试…可点停止取消）':(j.running?'（重试/运行中…）':''))+
      ((j.can_retry&&!j.running)?' <a onclick="retryLast()">⟳ 重试上次运行</a>':'')+
      ' <a onclick="openLog()">查看运行日志</a>'+
      ' <a onclick="dismissAlert()" title="忽略本次错误提示">✕ 忽略</a>')
   : '';
  ['alert','mvalert'].forEach(id=>{
   const el=document.getElementById(id);
   if(!el) return;
   if(alHtml){ el.style.display='block'; el.innerHTML=alHtml; }
   else el.style.display='none';
  });
  if(j.project){
   if(!CUR_PROJECT_ID){ CUR_PROJECT_ID=j.project.id; }
   else if(CUR_PROJECT_ID!==j.project.id){ location.reload(); return; }
   const si=document.getElementById('srcinfo');
   if(si){
    const d=j.project.dbc_info||{}, m=j.project.matrix_info||{};
    si.textContent='当前项目: '+j.project.name+
      ' | DBC: '+(d.name?(d.name+' ('+d.messages+'报文/'+d.signals+'信号)'):'未上传')+
      ' | 矩阵: '+(m.name?(m.name+' ('+m.messages+'报文/'+m.signals+'信号)'):'内置/未上传');
   }
   const rp=document.getElementById('rcproj');
   if(rp) rp.textContent='当前项目: '+j.project.name;
  }
  updateProjectSel(j.projects, j.project&&j.project.id, j.pinned, CUR_BUSY);
  const el=document.getElementById('log');
  if(j.log_reset){ el.innerHTML=''; }
  if(j.log_new && j.log_new.length){
   for(const l of j.log_new){
    const cls=/失败|ERROR|❌/.test(l)?'bad':/通过|✅|PASS/.test(l)?'ok':/警告|人工|确认|导入/.test(l)?'warn':'';
    el.innerHTML+=`<div class="${cls}">${l.replace(/</g,'&lt;')}</div>`;
   }
   el.scrollTop=el.scrollHeight;
  }
  if(typeof j.log_next==='number') off=j.log_next;
  renderQueue(j.queue||[]);
  const c=document.getElementById('confirm');
  const ac=document.getElementById('auto_confirm');
  const autoConfirm=!!(ac&&ac.checked);
  const showConfirm=!!(j.confirm_prompt && IS_OWNER && !autoConfirm);
  c.style.display=showConfirm?'block':'none';
  if(showConfirm) document.getElementById('q').textContent=j.confirm_prompt;
  const isCase=j.confirm_kind==='case';
  const isUds=j.confirm_kind==='uds';
  document.getElementById('ctag').textContent=isUds?'【配置字下发】':(isCase?'【用例级判定】':'【步骤级判定】');
  document.getElementById('btns-step').style.display=(isCase||isUds)?'none':'flex';
  document.getElementById('btns-case').style.display=(isCase&&!isUds)?'flex':'none';
  const bu=document.getElementById('btns-uds');
  if(bu) bu.style.display=isUds?'flex':'none';
  // 判定弹窗 → 对应用例卡片的连接线(高亮并画箭头)
  drawConfirmConnector(showConfirm ? j.confirm_prompt : '', showConfirm ? isCase : null);
  // CAN设备连接状态区(连接/已连接 + 断开)
  const can=j.can||{};
  const conn=!!can.connected;
  const cc=document.getElementById('canconn');
  if(cc){
   cc.textContent = conn ? '✔ 已连接' : (can.connecting ? '连接中…' : '🔌 连接');
   cc.disabled = conn || !!can.connecting || j.running;
   cc.title = conn ? ('已连接: '+ifaceLabel(can.interface)+' 通道'+can.channel+' · '+canSummaryText(can))
                   : '连接CAN设备(按当前接口/通道/协议/波特率)';
  }
  const cd=document.getElementById('candisc');
  if(cd){
   cd.disabled = !(conn || j.running) || (j.running && !IS_OWNER);
   cd.title = j.running ? '停止测试并断开CAN设备' : '断开CAN设备连接';
  }
  // IGN 串口继电器连接状态: 已连接 → 按钮显示"✔ 已连接"并禁用
  const ig=j.ign||{};
  const ic=document.getElementById('ignconn');
  if(ic){
   ic.textContent = ig.connected ? '✔ 已连接' : '🔌 连接';
   ic.disabled = !!ig.connected || !!j.running;
   ic.title = ig.connected ? ('已连接: '+(ig.port||'')+' (串口继电器)')
                           : '打开串口继电器(按上方串口/波特率)';
  }
  const idb=document.getElementById('igndisc');
  if(idb){ idb.disabled = !ig.connected; }
  const cs=document.getElementById('canstate');
  if(cs){
   let t, cls='canstate';
   if(j.running){ t='● 测试运行中 — CAN设备由测试进程使用'; cls+=' warn'; }
   else if(can.connecting){ t='◌ CAN 连接中…'; cls+=' warn'; }
   else if(conn){ t='● CAN 已连接: '+ifaceLabel(can.interface)
     +(isZlgIface(can.interface)?(' 设备'+(can.device_index||'0')):'')
     +' 通道'+can.channel+' · '+canSummaryText(can); cls+=' ok'; }
   else if(can.error){ t='✗ CAN 连接失败: '+can.error; cls+=' bad'; }
   else { t='○ CAN 未连接'; }
   cs.textContent=t; cs.className=cls;
  }
 }catch(e){}
}
/* ---------------- 判定弹窗 → 对应用例 连接线 ---------------- */
let _lastConfirmKey='';
function _extractConfirmCaseId(prompt){
 if(!prompt) return '';
 // 用例级: "用例 IC常亮-017 名称 — ..."; 步骤级: "用例 IC常亮-017 名称 — 步骤1: ..."
 const m=String(prompt).match(/用例\s+(\S+)\s/);
 return m ? m[1] : '';
}
function drawConfirmConnector(prompt, isCase){
 const svg=document.getElementById('connsvg');
 const modal=document.getElementById('confirm');
 if(!svg || !modal) return;
 const key=prompt||'';
 if(!prompt){ _lastConfirmKey=''; svg.style.display='none'; svg.innerHTML='';
  document.querySelectorAll('.case-card.conn-hl').forEach(e=>e.classList.remove('conn-hl'));
  return; }
 const cid=_extractConfirmCaseId(prompt);
 const mv=document.getElementById('modview');
 const inMod=mv && mv.style.display==='block';
 const card=inMod && cid ? document.querySelector(`.card.case-card[data-case-id="${CSS.escape(cid)}"]`) : null;
 if(!card || !inMod){ svg.style.display='none'; return; }
 // 若卡片不在可视区, 或位于弹窗背后, 滚动到弹窗下方可见位置
 const mvRect=mv.getBoundingClientRect();
 const mRect=modal.getBoundingClientRect();
 let cRect=card.getBoundingClientRect();
 if(_lastConfirmKey!==key){
  _lastConfirmKey=key;
  if(cRect.top < mvRect.top+60 || cRect.bottom > mvRect.bottom-10
     || (cRect.top < mRect.bottom+10 && cRect.bottom > mRect.top)){
   card.scrollIntoView({block:'center', behavior:'auto'});
   cRect=card.getBoundingClientRect();
  }
  if(cRect.top < mRect.bottom+12 && cRect.bottom > mRect.top){
   mv.scrollTop += (cRect.top - (mRect.bottom+12));
  }
 }
 if(!card.classList.contains('conn-hl')){
  document.querySelectorAll('.case-card.conn-hl').forEach(e=>e.classList.remove('conn-hl'));
  card.classList.add('conn-hl');
 }
 requestAnimationFrame(()=>_paintConnector(modal, card, svg, cid, isCase));
}
function _paintConnector(modal, card, svg, cid, isCase){
 const mv=document.getElementById('modview');
 if(!mv || mv.style.display!=='block'){ svg.style.display='none'; return; }
 const mRect=modal.getBoundingClientRect();
 const cRect=card.getBoundingClientRect();
 const color=isCase?'#9ad2ff':'#7fc8f8';
 const cX=cRect.left+cRect.width/2;
 const below=cRect.top >= mRect.bottom-2;
 const above=cRect.bottom <= mRect.top+2;
 // 起点: 弹窗底边(卡片在下)或顶边(卡片在上)上最靠近卡片中心的位置, 避免压到弹窗
 const sx=Math.max(mRect.left+28, Math.min(mRect.right-28, cX));
 const tx=Math.max(cRect.left+30, Math.min(cRect.right-30, sx));
 let sy, ty, path;
 if(below){
  sy=mRect.bottom+2; ty=cRect.top+2;
  const midY=sy+Math.max(18, Math.min(70, (ty-sy)/2));
  // 垂直→水平→垂直 折线(圆角), 全程在弹窗下方走线, 不覆盖弹窗
  path=`M ${sx} ${sy} L ${sx} ${midY} Q ${sx} ${midY+12} ${sx+(tx>sx?12:-12)} ${midY+12} L ${tx-(tx>sx?12:-12)} ${midY+12} Q ${tx} ${midY+12} ${tx} ${midY+24} L ${tx} ${ty}`;
 }else if(above){
  sy=mRect.top-2; ty=cRect.bottom-2;
  const midY=sy-Math.max(18, Math.min(70, (sy-ty)/2));
  path=`M ${sx} ${sy} L ${sx} ${midY} Q ${sx} ${midY-12} ${sx+(tx>sx?12:-12)} ${midY-12} L ${tx-(tx>sx?12:-12)} ${midY-12} Q ${tx} ${midY-12} ${tx} ${midY-24} L ${tx} ${ty}`;
 }else{
  // 卡片与弹窗水平错开: 从弹窗侧边(左/右)最近处引出
  const left=cX < mRect.left+mRect.width/2;
  sx=left?mRect.left-2:mRect.right+2;
  sy=Math.max(mRect.top+24, Math.min(mRect.bottom-24, cRect.top+Math.min(cRect.height/2, 60)));
  ty=Math.max(cRect.top+8, Math.min(cRect.bottom-8, sy));
  const tx2=left?cRect.right+2:cRect.left-2;
  const midX=left?sx-Math.min(60,(sx-tx2)/2):sx+Math.min(60,(tx2-sx)/2);
  path=`M ${sx} ${sy} L ${midX} ${sy} Q ${midX+(left?-12:12)} ${sy} ${midX+(left?-12:12)} ${sy+(ty>sy?12:-12)} L ${midX+(left?-12:12)} ${ty-(ty>sy?12:-12)} Q ${midX+(left?-12:12)} ${ty} ${midX+(left?-24:24)} ${ty} L ${tx2} ${ty}`;
 }
 svg.style.display='block';
 svg.innerHTML=
  `<defs><marker id="arrhead" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="${color}"/></marker></defs>`+
  `<path d="${path}" fill="none" stroke="${color}" stroke-width="2.5" stroke-dasharray="6 5" marker-end="url(#arrhead)" opacity="0.95"/>`+
  `<circle cx="${sx}" cy="${sy}" r="4" fill="${color}"/>`+
  `<text x="${(sx+tx)/2}" y="${below?sy+26:(above?sy-34:sy-8)}" fill="${color}" font-size="12" text-anchor="middle" font-weight="bold">当前判定用例: ${esc(cid)}</text>`;
}
function renderQueue(q){
 const el=document.getElementById('queue');
 if(!q.length){ if(el.innerHTML){el.innerHTML='';el.dataset.sig='';} return; }
 const sig=JSON.stringify(q);
 if(el.dataset.sig===sig) return;
 el.dataset.sig=sig;
 el.innerHTML='排队中: '+q.map((it,i)=>{
  const can=it.mine;
  return `<div class="qitem"><span>${i+1}. ${esc(it.owner_label)} — ${esc(it.label)}</span>`+
   (can?`<button onclick="cancelQueued('${esc(it.run_id)}')">取消</button>`:'')+`</div>`;
 }).join('');
}
function updateProjectSel(projects, activeId, pinned, busy){
 const sel=document.getElementById('projectsel');
 if(!projects) return;
 const sig=projects.map(p=>p.id+':'+p.name).join('|')+'#'+activeId+'#'+pinned+'#'+busy;
 if(sel.dataset.sig===sig) return;
 sel.dataset.sig=sig;
 sel.innerHTML=projects.map(p=>`<option value="${esc(p.id)}" ${p.id===activeId?'selected':''}>${esc(p.name)}</option>`).join('')+
  '<option value="__new__">＋ 新建项目…</option>';
 sel.disabled=!!(busy||pinned);
 sel.title=pinned?'该实例已固定项目(--project)':(busy?'运行/排队中不可切换项目':'切换当前项目 / 新建项目');
}
async function switchProject(pid){
 if(!pid) return;
 if(pid==='__new__'){
  const sel=document.getElementById('projectsel');
  if(CUR_PROJECT_ID) sel.value=CUR_PROJECT_ID;
  createProject();
  return;
 }
 try{
  const r=await api('/api/project/switch',{method:'POST',body:JSON.stringify({id:pid})});
  const j=await r.json();
  if(!j.ok){ alert(j.error||'切换失败'); location.reload(); return; }
  location.reload();
 }catch(e){ alert('切换失败: '+e); location.reload(); }
}
async function createProject(){
 const id=prompt('新项目ID (字母/数字/下划线/短横线):');
 if(!id) return;
 const name=prompt('项目名称:', id.trim())||id.trim();
 try{
  const r=await api('/api/project/create',{method:'POST',body:JSON.stringify({id:id.trim(),name:name.trim()})});
  const j=await r.json();
  if(!j.ok){ alert(j.error||'创建失败'); return; }
  if(confirm('项目已创建: '+j.project.name+'\n是否立即切换到该项目?')){
   const r2=await api('/api/project/switch',{method:'POST',body:JSON.stringify({id:j.project.id})});
   const j2=await r2.json();
   if(!j2.ok) alert(j2.error||'切换失败');
  }
  location.reload();
 }catch(e){ alert('创建失败: '+e); }
}
async function cancelQueued(runId){
 try{
  const r=await api('/api/queue/cancel',{method:'POST',body:JSON.stringify({run_id:runId})});
  const j=await r.json();
  if(!j.ok) alert(j.error||'取消失败');
 }catch(e){ alert('取消失败: '+e); }
}
async function loadReports(force){
 try{
  const jr=await(await api('/api/reports')).json();
  document.querySelector('#reports tbody').innerHTML=jr.map(r=>{
   const md=r.file.replace('.json','.html');
   const x=r.xlsx?`<a href="javascript:void(0)" onclick="event.stopPropagation();window.open('/reports/${esc(r.xlsx)}')" title="下载填充了测试结果的测试用例xlsx">📊 下载</a>`:'—';
   return `<tr onclick="window.open('/reports/${md}')">
    <td>${r.time.slice(9)}</td><td>${r.passed}/${r.cases}</td>
    <td>${r.mode}</td><td>${r.iface}</td><td>${x}</td></tr>`}).join('');
  if(force){ const fr=document.getElementById('rcframe'); if(fr) fr.removeAttribute('data-src'); }
  rcRender(jr);
 }catch(e){}
}
async function doConnect(){
 const cc=document.getElementById('canconn');
 if(cc){ cc.disabled=true; cc.textContent='连接中…'; }
 const cfg=collectCanCfg();
 if(!validateCanUi(cfg)){ poll(); return; }
 try{
  const r=await api('/api/can/connect',{method:'POST',body:JSON.stringify(cfg)});
  const j=await r.json();
  // 失败时不弹阻塞对话框: 在下方状态行显示原因(红字), 顶部错误横幅同步提示
  if(!j.ok){
   const cs=document.getElementById('canstate');
   if(cs){ cs.textContent='✗ CAN 连接失败: '+(j.error||'未知错误'); cs.className='canstate bad'; }
  }
 }catch(e){
  const cs=document.getElementById('canstate');
  if(cs){ cs.textContent='✗ CAN 连接失败: '+e; cs.className='canstate bad'; }
 }
 poll();
}
async function doDisconnect(){
 try{
  if(CUR_BUSY){                    // 测试运行中 → 停止测试(会释放CAN设备)
   const r=await api('/api/stop',{method:'POST'});
   const j=await r.json();
   if(!j.ok) alert(j.error||'停止失败');
   return;
  }
  const r=await api('/api/can/disconnect',{method:'POST'});
  const j=await r.json();
  if(!j.ok) alert(j.error||'断开失败');
  poll();
 }catch(e){ alert('断开失败: '+e); }
}
async function retryLast(){
 try{
  const r=await api('/api/retry-last',{method:'POST'});
  const j=await r.json();
  if(j.ok){
   if(j.status==='queued') alert('已排队第 '+j.position+' 位');
   document.getElementById('log').innerHTML='';
  }else{
   alert(j.error||'重试失败');
  }
 }catch(e){ alert('重试失败: '+e); }
}
function dismissAlert(){
 ALERT_DISMISSED=true;
 ['alert','mvalert'].forEach(id=>{
  const el=document.getElementById(id);
  if(el) el.style.display='none';
 });
}
async function doAns(a){
 try{
  const r=await api('/api/answer',{method:'POST',body:JSON.stringify({ans:a})});
  const j=await r.json();
  if(!j.ok) alert(j.error||'判定失败');
 }catch(e){ alert('判定失败: '+e); }
}
async function doDbc(){
 const f=document.getElementById('dbc').files[0];
 if(!f){alert('请先选择DBC文件');return;}
 const msg=document.getElementById('dbcmsg');
 msg.textContent='解析中...';
 const fd=new FormData(); fd.append('file',f);
 try{
  const r=await api('/api/import-dbc',{method:'POST',body:fd});
  const j=await r.json();
  msg.textContent = j.ok ?
   `✅ DBC解析成功: ${j.messages}报文 / ${j.signals}信号 — 已保存到当前项目, 导入xlsx时自动做信号比对` :
   '❌ '+(j.error||'失败');
 }catch(e){msg.textContent='❌ '+e;}
}
async function doMatrix(){
 const f=document.getElementById('matrix').files[0];
 if(!f){alert('请先选择矩阵文件(.json/.xlsx)');return;}
 const msg=document.getElementById('matrixmsg');
 msg.textContent='解析中...';
 const fd=new FormData(); fd.append('file',f);
 try{
  const r=await api('/api/import-matrix',{method:'POST',body:fd});
  const j=await r.json();
  msg.textContent = j.ok ?
   `✅ 矩阵导入成功: ${j.messages}报文 / ${j.signals}信号 (${j.name})` :
   '❌ '+(j.error||'失败');
 }catch(e){msg.textContent='❌ '+e;}
}
const REASON_NAMES={manual_point:'人工验证点',signal_not_found:'信号未注册',signal_ambiguous:'信号不唯一',
 degraded_tx:'报文/信号未定义(降级)',threshold_unrepresentable:'阈值不可表示',unit_mismatch:'单位不匹配',no_signal_meta:'信号未定义'};
function renderPrecheck(pc){
 const el=document.getElementById('precheck');
 if(!pc){el.innerHTML='';return;}
 const br=pc.by_reason||{};
 const parts=Object.keys(br).map(k=>`${REASON_NAMES[k]||k} <b>${br[k]}</b>`);
 let html=`<div>🔎 转换预检: 共 <b>${pc.total_items||0}</b> 项`+(parts.length?'（'+parts.join(' / ')+'）':'')+`</div>`;
 if(br.signal_not_found){
  html+=`<div class="warn" style="margin-top:2px">提示：信号未注册 ${br.signal_not_found} 项 — 若导入的是其它项目用例，请确认已切到对应项目并上传该项目的 DBC / CAN矩阵 后再导入（否则会大量匹配不到信号）。</div>`;
 }
 const items=pc.items||[];
 if(items.length){
  html+=`<details><summary style="cursor:pointer;color:var(--text-muted)">查看明细 (${items.length}${pc.total_items>items.length?'/'+pc.total_items:''})</summary>`+
   items.map(it=>`<div class="pc-item">[${esc(it.module)}] ${esc(it.case_id)} 步骤${it.step}: <span class="pc-reason">${esc(REASON_NAMES[it.reason]||it.reason)}</span> — ${esc((it.action||'').slice(0,60))} ${it.detail?('('+esc(it.detail)+')'):''}</div>`).join('')+
   '</details>';
 }
 el.innerHTML=html;
}
async function doImport(){
 const f=document.getElementById('xlsx').files[0];
 if(!f){alert('请先选择xlsx文件');return;}
 const msg=document.getElementById('impmsg');
 msg.textContent='导入中... 大文件约需10-30秒, 请勿重复点击或关闭页面';
 const btn=document.getElementById('impbtn');
 if(btn) btn.disabled=true;
 const fd=new FormData(); fd.append('file',f);
 try{
  const r=await api('/api/import',{method:'POST',body:fd});
  const j=await r.json();
  if(j.ok){
   const mods=Object.entries(j.modules||{}).map(([k,v])=>k+'('+v+')');
   const modList=mods.slice(0,6).join('、');
   msg.innerHTML=`✅ 导入${j.imported}条 (跳过${j.skipped.length}`+
    (j.auto_no_converted?`, 自动化=否 ${j.auto_no_converted}条也已转换`:'')+`) |`+
    ` 自动操作<b>${j.total_auto_ops}</b> / 人工点<b>${j.total_manual_points}</b>`+
    (j.archived&&j.archived.length?` | 归档旧快照${j.archived.length}份`:'')+`<br>`+
    ` 已解析<b>${mods.length}</b>个模块: ${modList} ...→ 点击左侧「功能模块」查看并运行`;
   if(j.hidden_modules && j.hidden_modules.length){
    msg.innerHTML += `<div class="warn" style="margin-top:6px">⚠ 当前项目「${esc(j.project?j.project.name:'')}」的模块白名单不包含: <b>${esc(j.hidden_modules.join(', '))}</b>，左侧「功能模块」不会显示这些模块。<br>如导入的是其它项目用例：请点顶部 <b>＋</b> 新建该项目 → 先"上传DBC"和"上传CAN矩阵" → 再导入xlsx用例。</div>`;
   }
   renderPrecheck(j.precheck);
   loadReports(); loadModules();
  }else{
   msg.innerHTML='❌ '+(j.error||'导入失败');
  }
 }catch(e){
  msg.innerHTML='❌ 导入请求失败: '+e+
   '<br>若提示Failed to fetch: GUI服务可能已停止, 请重新运行 <b>python src/gui_server.py</b> 并刷新页面';
 }finally{
  if(btn) btn.disabled=false;
 }
}
let modSig='';
async function loadModules(){
 if(document.hidden) return;
 try{
  const j=await(await api('/api/modules')).json();
  const el=document.getElementById('nmod');
  if(el) el.textContent=j.length?('('+j.length+')'):'';
  const fn=document.getElementById('funcnav');
  if(!fn) return;
  const sig=j.map(m=>m.module+':'+m.count+':'+m.funcs).join('|');
  if(sig===modSig) return;
  modSig=sig;
  if(!j.length){fn.innerHTML='<span class="lbl">功能模块: 暂无用例, 请先在「资源准备」导入xlsx用例</span>';return;}
  fn.innerHTML='<span class="lbl">仪表功能:</span>'+j.map(m=>
   `<a class="nav-btn" href="javascript:void(0)" title="${esc(m.module)} — ${m.funcs}个功能 / ${m.count}条用例"
      onclick="openMod(this.dataset.mod)" data-mod="${esc(m.module)}">${esc(m.module)} <span class="modcnt">(${m.funcs})</span></a>`).join('');
 }catch(e){}
}
syncCanUi();
setInterval(poll,1000);setInterval(loadReports,15000);setInterval(loadModules,15000);
window.addEventListener('resize',()=>{const c=document.getElementById('confirm'); const p=document.getElementById('q'); if(c&&c.style.display==='block') drawConfirmConnector(p.textContent, c.querySelector('#ctag').textContent.includes('用例级'));});
document.addEventListener('scroll',()=>{const c=document.getElementById('confirm'); const p=document.getElementById('q'); if(c&&c.style.display==='block'){const mv=document.getElementById('modview'); if(mv&&mv.style.display==='block'){const cid=_extractConfirmCaseId(p.textContent); const card=document.querySelector(`.card.case-card[data-case-id="${CSS.escape(cid)}"]`); if(card){const svg=document.getElementById('connsvg'); if(svg) _paintConnector(c, card, svg, cid, c.querySelector('#ctag').textContent.includes('用例级'));}}}}, true);
document.addEventListener('visibilitychange',()=>{if(!document.hidden){poll();loadModules();}});
poll();loadReports();loadModules();showView(location.hash);
/* ---------------- 关闭平台(停止服务, 等同关闭控制台窗口) ---------------- */
async function shutdownPlatform(){
 if(CUR_BUSY && !confirm('当前有测试正在运行/等待判定。\n关闭平台将停止测试并释放CAN设备，确定关闭吗?')) return;
 if(!CUR_BUSY && !confirm('确定关闭测试平台服务吗?\n(关闭后需重新双击 启动测试平台.bat 启动)')) return;
 try{ await fetch('/api/shutdown',{cache:'no-store'}); }catch(e){}
 document.body.innerHTML='<div style="padding:48px;text-align:center;font-size:16px;color:#9fd49f">✅ 测试平台服务已停止，可以关闭本页面了。</div>';
}
/* ---------------- IGN 电源 (KL15) 串口继电器 ---------------- */
function _ignSetState(txt, cls){
 const el=document.getElementById('ignstate');
 if(el){ el.textContent=txt; el.className='canstate'+(cls?(' '+cls):''); }
}
function _ignVal(id){ return (document.getElementById(id)||{}).value||''; }
function ignParams(){
 return {
  port: _ignVal('ign_port'),
  baudrate: parseInt(_ignVal('ign_baud')||'9600',10)||9600,
  channel: parseInt(_ignVal('ign_ch')||'1',10)||1,
  ch_cmds: {
   '1': {on_cmd: _ignVal('ign_c1_on'), off_cmd: _ignVal('ign_c1_off')},
   '2': {on_cmd: _ignVal('ign_c2_on'), off_cmd: _ignVal('ign_c2_off')}
  },
  protocol: 'ascii', enabled: true, type: 'relay'
 };
}
function onIgnFieldChange(){ _ignSetState('○ IGN 继电器未检测'); }
async function loadIgnCfg(){
 try{
  const j=await (await api('/api/ign/status')).json();
  const r=((j.ign||{}).relay)||{};
  const chs=((r.ascii||{}).channels)||{};
  const d={'1':{on:'A11T',off:'A10T'},'2':{on:'A21T',off:'A20T'}};
  for(const k of ['1','2']){
   const v=chs[k]||{};
   const on=document.getElementById('ign_c'+k+'_on');
   const off=document.getElementById('ign_c'+k+'_off');
   if(on && !on.value) on.value=v.on_cmd||d[k].on;
   if(off && !off.value) off.value=v.off_cmd||d[k].off;
  }
  if(j.connected) _ignSetState('● 已连接: '+(j.port||''), 'ok');
 }catch(e){}
}
async function ignRelay(ch, on){
 _ignSetState('◌ 继电器'+ch+(on?' 开':' 关')+'…','warn');
 try{
  const p=ignParams(); p.channel=ch; p.on=!!on;
  const r=await api('/api/ign/relay',{method:'POST',body:JSON.stringify(p)});
  const j=await r.json();
  if(j.ok) _ignSetState('● 继电器'+ch+(on?' 开':' 关')+': '+(j.detail||'完成'),'ok');
  else _ignSetState('✗ 继电器'+ch+(on?' 开':' 关')+' 失败: '+(j.error||j.detail||'未知错误'),'bad');
 }catch(e){ _ignSetState('✗ 请求失败: '+e,'bad'); }
}
async function refreshIgnPorts(){
 try{
  const j=await (await api('/api/ign/ports')).json();
  const sel=document.getElementById('ign_port');
  if(!sel) return;
  const cur=sel.value||'auto';
  const ports=j.ports||[];
  sel.innerHTML='<option value="auto">自动探测 (auto)</option>'+ports.map(p=>{
   const nm=p.device+' — '+(p.description||'')+(p.in_use?' [占用中]':'');
   return `<option value="${esc(p.device)}">${esc(nm)}</option>`;
  }).join('');
  if(cur==='auto' || ports.some(p=>p.device===cur)) sel.value=cur;
  else sel.value='auto';
 }catch(e){ _ignSetState('✗ 枚举串口失败: '+e,'bad'); }
}
async function ignProbe(){
 _ignSetState('◌ 检测中…','warn');
 try{
  const r=await api('/api/ign/probe',{method:'POST',body:JSON.stringify(ignParams())});
  const j=await r.json();
  if(j.ok){
   _ignSetState(`● 上电检测通过: ${j.port} 通道${j.channel} IG OFF→1s→IG ON 开=${j.on_cmd} 关=${j.off_cmd} 关应答=${j.reply_off} 开应答=${j.reply_on} (${j.elapsed_ms}ms)`,'ok');
  }else{
   _ignSetState('✗ 检测失败: '+(j.error||'未知错误'),'bad');
  }
 }catch(e){ _ignSetState('✗ 检测请求失败: '+e,'bad'); }
}
async function ignSet(on){
 _ignSetState(on?'◌ IG ON 发送中…':'◌ IG OFF 发送中…','warn');
 try{
  const r=await api(on?'/api/ign/on':'/api/ign/off',{method:'POST',body:JSON.stringify(ignParams())});
  const j=await r.json();
  if(j.ok) _ignSetState((on?'● IG ON: ':'● IG OFF: ')+(j.detail||'完成'),'ok');
  else _ignSetState('✗ '+(on?'IG ON':'IG OFF')+' 失败: '+(j.error||j.detail||'未知错误'),'bad');
 }catch(e){ _ignSetState('✗ 请求失败: '+e,'bad'); }
}
async function ignConnect(){
 _ignSetState('◌ 连接串口继电器…','warn');
 try{
  const r=await api('/api/ign/connect',{method:'POST',body:JSON.stringify(ignParams())});
  const j=await r.json();
  if(j.ok) _ignSetState('● 已连接: '+(j.port||'')+(j.detail||''), 'ok');
  else _ignSetState('✗ 连接失败: '+(j.error||'未知错误'),'bad');
 }catch(e){ _ignSetState('✗ 连接请求失败: '+e,'bad'); }
}
async function ignDisconnect(){
 try{
  await api('/api/ign/disconnect',{method:'POST',body:'{}'});
  _ignSetState('○ 已断开', '');
 }catch(e){ _ignSetState('✗ 断开请求失败: '+e,'bad'); }
}
async function saveIgnCfg(){
 try{
  const r=await api('/api/ign/config',{method:'POST',body:JSON.stringify(ignParams())});
  const j=await r.json();
  if(j.ok) _ignSetState('● IGN 配置已保存 (config/can_config.yaml)','ok');
  else _ignSetState('✗ 保存失败: '+(j.error||''),'bad');
 }catch(e){ _ignSetState('✗ 保存请求失败: '+e,'bad'); }
}
/* ---------------- UDS 配置字下发 ---------------- */
let UDS_CFG=null;
function _udsSetState(t, cls){
 const el=document.getElementById('udsstate');
 if(el){ el.textContent=t; el.className='canstate'+(cls?(' '+cls):''); }
}
function _udsFmtHex(v, bytes){
 try{ return '0x'+(Number(v)>>>0).toString(16).toUpperCase().padStart((bytes||1)*2,'0'); }
 catch(e){ return String(v||''); }
}
function _udsFmtId(v){
 try{ return '0x'+(Number(v)>>>0).toString(16).toUpperCase().padStart(8,'0'); }
 catch(e){ return String(v||''); }
}
async function loadUdsCfg(){
 try{
  const r=await api('/api/uds');
  const j=await r.json();
  if(j && j.ok!==false){ UDS_CFG=j; renderUds(); }
 }catch(e){}
}
function renderUds(){
 const msg=document.getElementById('udsmsg');
 const list=document.getElementById('udslist');
 if(!msg||!list) return;
 const words=(UDS_CFG&&UDS_CFG.words)||[];
 const can=(UDS_CFG&&UDS_CFG.can)||{};
 if(!words.length){
  msg.textContent='尚未加载配置字: 请上传诊断调查表(.xlsx)或导入.zuds文件';
  list.innerHTML='';
  return;
 }
 const enabled=words.filter(w=>w.enabled!==false).length;
 const src=(UDS_CFG.source||UDS_CFG.zuds_file||'-');
 msg.textContent='配置字 '+enabled+'/'+words.length+' 个启用 · 来源: '+src+
  ' · 诊断ID '+_udsFmtId(can.request_id)+'→'+_udsFmtId(can.response_id);
 list.innerHTML=words.map((w,i)=>{
  const sz=(w.size||1);
  let opts=(w.options||[]).map(o=>{
   const raw=Number(o.raw);
   return `<option value="${raw}" ${raw===Number(w.selected)?'selected':''}>`+
    _udsFmtHex(raw, sz)+(o.label?(' '+esc(o.label)):'')+`</option>`;
  }).join('');
  if(!opts){ opts=`<option value="${Number(w.selected)||0}" selected>`+
   _udsFmtHex(w.selected||0, sz)+`</option>`; }
  const desc=w.desc?` <small>${esc(w.desc)}</small>`:'';
  return `<div class="uds-row" data-did="${esc(w.did)}" data-i="${i}">
   <input type="checkbox" class="uds-en" title="启用下发" ${w.enabled!==false?'checked':''}>
   <span class="uds-did" title="${esc(w.name||'')}">${esc(w.did_hex||_udsFmtHex(w.did,2))}</span>
   <span class="uds-name" title="${esc(w.name||'')}${esc(w.desc||'')}">${esc(w.name||'')}${desc}</span>
   <select class="uds-val" title="配置字值">${opts}</select>
  </div>`;
 }).join('');
}
function collectUdsWords(){
 const out=[];
 document.querySelectorAll('#udslist .uds-row').forEach(div=>{
  const did=parseInt(div.dataset.did,10);
  if(!isFinite(did)) return;
  const en=div.querySelector('.uds-en');
  const sel=div.querySelector('.uds-val');
  let val=parseInt(sel?sel.value:'0',10);
  out.push({did:did, enabled:!!(en&&en.checked), selected:isFinite(val)?val:0});
 });
 return out;
}
async function doUdsSurvey(){
 const f=document.getElementById('uds_survey').files[0];
 if(!f){alert('请先选择诊断调查表(.xlsx)');return;}
 const fd=new FormData(); fd.append('file',f);
 const msg=document.getElementById('udsmsg');
 if(msg) msg.textContent='解析诊断调查表并生成配置字DID…';
 try{
  const r=await api('/api/uds/survey',{method:'POST',body:fd});
  const j=await r.json();
  if(!j.ok){ if(msg) msg.textContent='✗ 解析失败: '+(j.error||''); return; }
  UDS_CFG=j; renderUds();
  _udsSetState('○ 配置字已生成, 点击「下发配置字」通过已连接的CAN下发','');
 }catch(e){ if(msg) msg.textContent='✗ 上传失败: '+e; }
}
async function doUdsImport(){
 const f=document.getElementById('uds_file').files[0];
 if(!f){alert('请先选择 .zuds 配置字文件');return;}
 const fd=new FormData(); fd.append('file',f);
 const msg=document.getElementById('udsmsg');
 if(msg) msg.textContent='读取 .zuds 配置字文件…';
 try{
  const r=await api('/api/uds/import',{method:'POST',body:fd});
  const j=await r.json();
  if(!j.ok){ if(msg) msg.textContent='✗ 导入失败: '+(j.error||''); return; }
  UDS_CFG=j; renderUds();
  _udsSetState('○ 已导入配置字文件','');
 }catch(e){ if(msg) msg.textContent='✗ 导入失败: '+e; }
}
function doUdsExport(){
 window.location.href='/api/uds/export';
}
async function doUdsSend(){
 if(!UDS_CFG || !((UDS_CFG.words||[]).length)){ alert('请先上传诊断调查表或导入.zuds'); return; }
 if(CUR_BUSY){ alert('测试运行中，CAN设备由测试进程占用，请先停止测试'); return; }
 _udsSetState('◌ 正在下发配置字…','warn');
 try{
  let r=null,r2=null;
  try{ r=await api('/api/uds/save',{method:'POST',body:JSON.stringify({words:collectUdsWords()})}); }
  catch(e){ _udsSetState('✗ 保存选择请求失败: 无法连接服务('+e+') — 请确认平台服务在运行并刷新页面','bad'); return; }
  if(!r.ok){ _udsSetState('✗ 保存选择失败: HTTP '+r.status,'bad'); return; }
  const j=await r.json();
  if(j.ok) UDS_CFG=j;
  if(!j.ok){ _udsSetState('✗ 保存选择失败: '+(j.error||''),'bad'); return; }
  try{ r2=await api('/api/uds/send',{method:'POST',body:'{}'}); }
  catch(e){ _udsSetState('✗ 下发请求失败: 无法连接服务('+e+') — 请确认平台服务在运行并刷新页面','bad'); return; }
  if(!r2.ok){ _udsSetState('✗ 配置字下发失败: HTTP '+r2.status,'bad'); return; }
  const j2=await r2.json();
  if(j2.ok){
   _udsSetState('● 配置字下发成功 ('+(j2.results||[]).length+' 项)','ok');
  }else{
   _udsSetState('✗ 配置字下发失败: '+(j2.error||'未知错误'),'bad');
  }
 }catch(e){ _udsSetState('✗ 下发请求失败: '+e,'bad'); }
}
refreshIgnPorts();loadIgnCfg();loadUdsCfg();initAutoConfirm();
