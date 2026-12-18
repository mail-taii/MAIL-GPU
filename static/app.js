'use strict'
const $ = id => document.getElementById(id)
const esc = s => String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const paths={
 server:'M3 4H21V10H3ZM3 14H21V20H3ZM7 7h1M7 17h1',
 gpu:'M5 5h14v14H5ZM9 9h6v6H9ZM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
 task:'M2 12h5l3-8 4 16 3-8h5',
 memory:'M2 6H22V17H2ZM6 10v3m4-3v3m4-3v3m4-3v3M6 17v2m4-2v2m4-2v2m4-2v2',
 search:'M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0ZM16 16l6 6',
 refresh:'M20 9a8 8 0 0 0-14-3L3 9m0-6v6h6m-5 6a8 8 0 0 0 14 3l3-3m0 6v-6h-6',
 close:'M5 5l14 14M19 5 5 19'
}
const icon = name => `<svg width="17" height="17" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`
const clock = t=>new Date(t).toLocaleTimeString('zh-CN',{hour12:false})
const gib = mb=>mb==null?'—':+(mb/1024).toFixed(1)
function age(t){
 if(t==null)return '—'
 return (t>=86400?Math.floor(t/86400)+' 天 ':'')+[Math.floor(t/3600)%24,Math.floor(t/60)%60,t%60].map(n=>String(n).padStart(2,'0')).join(':')
}
let directSudo=false, hosts=[], rows=[], tab=0, busy=false, refreshPending=false, timer, tipTimer, stale=false
const dlg=$('dialog')
function clearSecret(){
 const field=$('sudoPassword')
 if(field)field.value=''
}
dlg.addEventListener('close',clearSecret)
window.addEventListener('pagehide',clearSecret)
function toast(msg){
 $('toast').textContent=msg
 $('toast').hidden=false
 clearTimeout(tipTimer)
 tipTimer=setTimeout(()=>$('toast').hidden=true,4200)
}
async function api(url,body){
 const r=await fetch('/api/'+url,{method:body?'POST':'GET',redirect:'error',headers:{'Content-Type':'application/json','X-Mail-GPU':'1'},body:body?JSON.stringify(body):undefined})
 if(!r.ok){
   const err=await r.json().catch(()=>({}))
   throw Error(typeof err.detail==='string'?err.detail:'服务请求失败，请刷新')
 }
 return r.json()
}
function stat(label,symbol,n,small,info,ratio){
 return `<div class="stat"><div class="label">${icon(symbol)}${label}</div><div class="metric"><strong>${n}<small>${small}</small></strong><span class="sub">${info}</span></div>${ratio==null?'':`<div class="ring" style="--arc:${ratio}%"><b>${ratio}%</b></div>`}</div>`
}
function idle(c){return !c.procs.length&&c.util===0&&c.used!=null&&c.used<512}
function hasMemory(c){
 return Number.isFinite(c.used)&&c.used>=0&&Number.isFinite(c.total)&&c.total>0
}
function meter(kind,label,value,text){
 const width=Math.max(0,Math.min(100,value||0))
 return `<span class="meter ${kind}"><span>${label}</span><span class="track"><i style="width:${width}%"></i></span><strong>${esc(text)}</strong></span>`
}
function vram(c){
 const valid=hasMemory(c)
 const ratio=valid?Math.min(100,100*c.used/c.total):null
 const percent=ratio===null?'—':ratio>0&&ratio<0.1?'<0.1%':ratio<100&&ratio>99.9?'>99.9%':+ratio.toFixed(1)+'%'
 const size=mb=>mb==null?'—':mb>0&&mb<1024?mb+' MiB':gib(mb)+' GiB'
 const capacity=valid?(c.used>0&&c.used<1024?size(c.used):gib(c.used))+' / '+size(c.total):'数据不可用'
 const free=valid?size(Math.max(0,c.total-c.used)):'—'
 return {ratio,percent,capacity,free}
}
function draw(){
 const cards=hosts.flatMap(h=>h.cards)
 const valid=cards.filter(hasMemory)
 const used=valid.reduce((s,c)=>s+c.used,0), total=valid.reduce((s,c)=>s+c.total,0)
 const online=hosts.filter(h=>!h.error).length
 const uniq=new Set(rows.map(p=>JSON.stringify([p.host,p.pid]))).size
 $('stats').innerHTML=stat('在线服务器','server',online,'/ '+hosts.length,!hosts.length?'尚未开启':online===hosts.length?'全部在线':(hosts.length-online)+' 台离线')+
 stat('可见 GPU','gpu',cards.length,'张',cards.filter(idle).length+' 张空闲')+
 stat('运行进程','task',uniq,'个',new Set(rows.map(p=>p.user)).size+' 位用户')+
 stat('显存占用'+(valid.length!==cards.length?' · 已知':''),'memory',total?Math.round(used/1024):'—',total?'/ '+Math.round(total/1024)+' GiB':'','',total?Math.round(100*used/total):null)
 $('machines').innerHTML=hosts.map((h,k)=>{
   const models=[...new Set(h.cards.map(c=>c.model.replace(/^NVIDIA (GeForce )?/,'')))]
   return `<div class="host"><button class="hostName" data-host="${k}" title="${esc(h.name)} · 点击筛选服务器"><b><i class="status ${h.error?'down':''}"></i><span class="ell">${esc(h.name)}</span></b><span class="sub">${h.error?'连接失败':esc(models.length===1?models[0]+' × '+h.cards.length:'混合型号 · '+h.cards.length+' 张')}</span></button>
   ${h.error?`<div class="warn">${esc(h.error)}</div>`:`<div class="grid">${h.cards.map(c=>{
      const active=h.name===$('server').value && String(c.index)===$('gpu').value
      const who=[...new Set(c.procs.map(p=>p.user))]
      const text=who.length?who[0]+(who.length>1?' +'+(who.length-1):''):idle(c)?'空闲':'无可见进程'
      const tone=idle(c)?'#758698':c.util>=90?'#d8881c':'#07967a'
      const mem=vram(c)
      const title=`${h.name} · GPU ${c.index} · ${c.model} · ${c.temp??'—'} °C · ${who.join(', ')||text}\n显存已用 ${mem.capacity}，剩余 ${mem.free}\n点击筛选进程`
      return `<button data-host="${k}" data-card="${c.index}" class="card ${active?'selected':''}" aria-pressed="${active}" title="${esc(title)}" style="--tone:${tone}">
      <span class="top"><b>GPU ${c.index}</b><span class="ell owner">${esc(text)}</span></span>
      ${meter('compute','利用率',c.util,c.util==null?'—':c.util+'%')}
      ${meter('vram','显存',mem.ratio,mem.percent)}
      <span class="capacity"><span>已用</span><span>${esc(mem.capacity)}</span></span></button>`
   }).join('')}</div>`}</div>`
 }).join('')||'<div class="empty">当前没有开启监控的服务器。<button id="startPick" class="flat">选择服务器</button></div>'
 table()
}
function setOptions(id,all,values){
 const el=$(id), prev=el.value
 el.replaceChildren(new Option(all,''),...values.map(([label,val])=>new Option(label,val)))
 el.value=values.some(x=>String(x[1])===prev)?prev:''
}
function gpuOptions(){
 const cards=hosts.filter(h=>!$('server').value||h.name===$('server').value).flatMap(h=>h.cards)
 setOptions('gpu','全部 GPU',[...new Set(cards.map(c=>c.index))].sort((a,b)=>a-b).map(i=>['GPU '+i,i]))
}
function grid(cols,items,empty){
 return items.length?`<table><thead><tr>${cols.map(c=>`<th>${c}</th>`).join('')}</tr></thead><tbody>${items.join('')}</tbody></table>`:`<div class="empty">${empty}</div>`
}
function can(p){return (p.allowed||p.sudoRequired)&&!stale}
function percent(value){
 return Number.isFinite(value)&&value>=0?value+'%':'—'
}
function table(){
 const s=$('server').value,g=$('gpu').value,q=$('query').value.trim().toLowerCase()
 const visible=rows.filter(p=>(!s||p.host===s)&&(!g||String(p.gpu)===g)&&[p.user,p.pid,p.cmd,p.host].join(' ').toLowerCase().includes(q))
 $('count').textContent=visible.length
 $('clear').hidden=!(s||g||q)
 $('table').innerHTML=grid(['服务器 / GPU','用户','PID','启动命令','占用显存','GPU利用率','CPU利用率','运行时长','操作'],visible.map(p=>`<tr>
 <td>${esc(p.host)}<span class="gpuTag">GPU ${p.gpu}</span></td>
 <td><div class="user"><span class="avatar" style="filter:hue-rotate(${p.user.charCodeAt(0)*37}deg)">${esc(p.user[0]?.toUpperCase())}</span>${esc(p.user)}</div></td>
 <td class="mono">${p.pid}</td><td><button class="cmd ell flat" data-key="${p.key}" title="${esc(p.cmd)}"><code>${esc(p.cmd)}</code></button></td>
 <td>${gib(p.mem)} GiB</td>
 <td class="process-util" data-label="GPU" title="该进程在 GPU ${p.gpu} 上的 SM 利用率">${percent(p.gpuUtil)}</td>
 <td class="process-util" data-label="CPU" title="整个进程的 CPU 利用率，单核为 100%">${percent(p.cpuUtil)}</td>
 <td class="mono">${age(p.age)}</td>
 <td><button class="flat stop" data-key="${p.key}" data-stop ${can(p)?'':'disabled title="数据过期或节点权限不足"'}>${can(p)?(p.sudoRequired?'sudo 终止':'终止'):'只读'}</button></td></tr>`),
 s&&hosts.find(h=>h.name===s)?.error?'该服务器暂时不可用':s||g||q?'没有匹配的进程':'当前没有可见的 GPU 进程')
}
function displayHosts(data){
 hosts=data
 rows=hosts.flatMap(h=>h.cards.flatMap(c=>c.procs.map(p=>({...p,host:h.name,gpu:c.index}))))
 setOptions('server','全部服务器',hosts.map(h=>[h.name,h.name]))
 gpuOptions()
 draw()
}
async function poll(){
 if(busy)return
 busy=true
 $('refresh').disabled=true
 try{
   if(tab===2){
     const events=await api('events')
     $('events').innerHTML=grid(['时间','操作来源','服务器','GPU','用户','PID','信号','结果'],events.map(e=>`<tr>${[new Date(e.time).toLocaleString('zh-CN'),e.actor,e.host,e.gpu,e.user,e.pid,e.sig,e.result].map(x=>`<td>${esc(x)}</td>`).join('')}</tr>`),'暂无操作记录')
     $('updated').textContent='更新于 '+clock(Date.now())
   }else{
     const data=await api('state')
     stale=false
     displayHosts(data.hosts)
     $('updated').textContent='更新于 '+clock(data.time)
   }
   $('error').hidden=true
 }catch(e){
   stale=true
   $('error').textContent='更新失败，已有数据可能过期。'+e.message
   $('error').hidden=false
   table()
 }finally{
   busy=false
   $('refresh').disabled=false
   if(refreshPending){
     refreshPending=false
     poll()
   }
 }
}
function page(i){
 tab=i
 $('heading').textContent=['集群总览','进程管理','操作记录'][i]
 $('overview').hidden=i!==0
 $('processes').hidden=i===2
 $('events').hidden=i!==2
 $('note').textContent=(i===2?'仅显示最近 200 条记录':'GPU 按卡统计，CPU 按进程统计（单核 100%）。— 表示暂无数据。点击启动命令可查看详情。')
 Array.from($('nav').children).forEach((b,j)=>b.classList.toggle('active',i===j))
 if(busy)refreshPending=true
 else poll()
}
function details(p,stop){
 if(stop&&!can(p))return
 const extra=p.sudoRequired&&stop
 if(extra&&!directSudo){
   dlg.close()
   toast('当前是旧版服务，请双击新版启动文件，在新页面进行 sudo 终止。')
   return
 }
 const siblings=rows.filter(x=>x.host===p.host&&x.pid===p.pid).map(x=>'GPU '+x.gpu)
 dlg.innerHTML=`<div class="modalHead"><h2>${stop?'终止进程':'进程详情'}</h2><button class="flat" id="close" aria-label="关闭">${icon('close')}</button></div>
 <dl>${[['服务器',p.host],['占用显卡',siblings.join('、')],['进程用户',p.user],['PID',p.pid],['GPU '+p.gpu+' 利用率',percent(p.gpuUtil)],['CPU利用率',percent(p.cpuUtil)],['运行时长',age(p.age)],['启动命令',p.cmd]].map(([k,v])=>`<dt>${k}</dt><dd><code>${esc(v)}</code></dd>`).join('')}</dl>
 ${stop?`<div class="warn">此操作可能导致未保存的训练进度丢失。${siblings.length>1?'该进程占用多张显卡，终止将影响所列全部显卡。':''}仅向此 PID 发送信号。</div>
 <label>终止方式<select id="signal"><option value="TERM">正常终止 · SIGTERM</option><option value="KILL">强制终止 · SIGKILL（无法清理或保存）</option></select></label>
 ${extra?`<div class="sudoBox">
 <b>sudo 单次授权 · ${esc(p.login)}@${esc(p.alias)}</b>
 <p>请输入当前 SSH 登录账号的 sudo 密码，仅用于本次终止。请核对上方进程信息。</p>
 <label>sudo 密码<input id="sudoPassword" type="password" spellcheck="false" autocomplete="off" autocapitalize="off" placeholder="本次操作的 sudo 密码" maxlength="512"></label>
 </div>`:`<label>输入 PID <b>${p.pid}</b> 确认<input id="verify" inputmode="numeric" autocomplete="off" placeholder="请输入进程号"></label>`}`:''}
 <div class="buttons"><button id="cancel">${stop?'取消':'关闭'}</button>${can(p)?`<button id="go" class="danger" ${stop?'disabled':''}>${stop?'确认终止':'终止进程'}</button>`:''}</div>`
 $('cancel').onclick=$('close').onclick=()=>dlg.close()
 if(!dlg.open)dlg.showModal()
 if(!can(p))return
 if(!stop){$('go').onclick=()=>details(p,true);return}
 const field=$('sudoPassword')
 const verify=$('verify')
 const ready=()=>extra?field.value.length>0:verify.value===String(p.pid)
 const validate=()=>{$('go').disabled=!ready()}
 if(field)field.oninput=validate
 if(verify)verify.oninput=validate
 const focusFirst=()=>{(field||verify).focus()}
 focusFirst()
 $('signal').onchange=()=>{clearSecret();if(verify)verify.value='';validate();focusFirst()}
 $('go').onclick=async()=>{
   if(!ready())return
   const sig=$('signal').value
   dlg.querySelectorAll('button,input,select').forEach(el=>el.disabled=true)
   dlg.oncancel=e=>e.preventDefault()
   $('go').textContent='正在核验…'
   try{
     const body={key:p.key,pid:p.pid,sig}
     if(extra){
       body.password=field.value
       clearSecret()
     }
     const pending=api('stop',body)
     delete body.password
     const res=await pending
     toast(res.message)
   }catch(e){toast(e.message)}
   finally{dlg.oncancel=null;dlg.close();await poll()}
 }
}
function schedule(){
 clearInterval(timer)
 if(+$('auto').value)timer=setInterval(()=>{if(!document.hidden&&!dlg.open&&!$('picker').open)poll()},+$('auto').value*1000)
}
$('search').insertAdjacentHTML('afterbegin',icon('search'))
$('refresh').insertAdjacentHTML('afterbegin',icon('refresh'))
$('refresh').onclick=poll
$('auto').onchange=schedule
$('nav').onclick=e=>{if(e.target.dataset.tab!=null)page(+e.target.dataset.tab)}
$('server').onchange=()=>{$('gpu').value='';gpuOptions();draw()}
$('gpu').onchange=draw
$('query').oninput=table
$('clear').onclick=()=>{$('server').value=$('gpu').value=$('query').value='';gpuOptions();draw()}
$('machines').onclick=e=>{
 if(e.target.id==='startPick')return openPicker()
 const b=e.target.closest('[data-host]')
 if(!b)return
 const name=hosts[+b.dataset.host].name,g=b.dataset.card??''
 const reset=$('server').value===name&&$('gpu').value===g
 $('server').value=reset?'':name
 gpuOptions()
 $('gpu').value=reset?'':g
 $('query').value=''
 draw()
 if(!reset)$('processes').scrollIntoView({behavior:'smooth',block:'nearest'})
}
$('table').onclick=e=>{
 const b=e.target.closest('[data-key]')
 if(!b)return
 const p=rows.find(p=>p.key===b.dataset.key)
 if(p)details(p,b.hasAttribute('data-stop'))
}
let options=[], chosen=new Set(), saving=false
function renderList(){
 const q=$('findHost').value.trim().toLowerCase()
 const filtered=options.filter(x=>(x.name+' '+x.alias).toLowerCase().includes(q))
 const selected=chosen.size
 $('chosenCount').textContent=`已选 ${selected} / ${options.length} 台`
 $('pickList').innerHTML=filtered.map(x=>{
    const enabled=chosen.has(x.id)
    const host=hosts.find(h=>h.name===x.name)
    const extra=x.alias&&x.alias!==x.name?` · ${esc(x.alias)}`:''
    const status=host?(host.error?'连接失败':host.cards.length+' 张 GPU'):'待连接'
    return `<button class="pick" role="switch" aria-checked="${enabled}" data-id="${esc(x.id)}" aria-label="${esc(x.name)}">
    <span class="serverIcon">${icon('server')}</span>
    <span class="pickText"><b class="ell">${esc(x.name)}</b><span class="sub ell">${esc(x.source)}${extra}</span></span>
    <span class="sub">${enabled?status:'未开启'}</span><span class="slider"></span></button>`
 }).join('')||`<div class="empty">${q?'没有匹配的主机':'未发现主机，请在管理端 ~/.ssh/config 中添加 Host 别名。'}</div>`
 $('saveHosts').disabled=saving||options.every(x=>x.enabled===chosen.has(x.id))
 $('none').disabled=!selected
}
async function readList(keep=false){
 const seq=++readList.seq
 $('rescan').disabled=true
 $('pickError').hidden=true
 $('saveHosts').disabled=true
 try{
   const data=await api('servers')
   if(seq!==readList.seq||!$('picker').open)return
   const existing=new Set(options.map(x=>x.id))
   chosen=new Set(data.items.filter(x=>keep&&existing.has(x.id)?chosen.has(x.id):x.enabled).map(x=>x.id))
   options=data.items
   $('pickError').textContent=data.note
   $('pickError').hidden=!data.note
   renderList()
 }catch(e){
   $('pickError').textContent=e.message
   $('pickError').hidden=false
   $('pickList').textContent=''
 }finally{if(seq===readList.seq)$('rescan').disabled=false}
}
readList.seq=0
function openPicker(){
 options=[]
 chosen.clear()
 $('findHost').value=''
 $('pickList').textContent='正在读取服务器列表…'
 $('chosenCount').textContent=''
 $('picker').showModal()
 readList()
}
$('addHost').onclick=openPicker
$('dismiss').onclick=$('cancelPick').onclick=()=>$('picker').close()
$('rescan').onclick=()=>readList(true)
$('findHost').oninput=renderList
$('none').onclick=()=>{chosen.clear();renderList()}
$('pickList').onclick=e=>{
 const el=e.target.closest('[data-id]')
 if(!el||saving)return
 const id=el.dataset.id
 if(chosen.has(id))chosen.delete(id)
 else chosen.add(id)
 renderList()
 Array.from($('pickList').children).find(b=>b.dataset.id===id)?.focus({preventScroll:true})
}
$('saveHosts').onclick=async()=>{
 if(saving)return
 saving=true
 $('picker').oncancel=e=>e.preventDefault()
 $('picker').querySelectorAll('input,button').forEach(b=>b.disabled=true)
 try{
   const {count}=await api('servers',{ids:[...chosen]})
   $('picker').close()
   toast(count?'已开启 '+count+' 台服务器':'已关闭所有服务器的监控')
   $('server').value=$('gpu').value=$('query').value=''
   const enabled=new Set(options.filter(o=>chosen.has(o.id)).map(o=>o.name))
   displayHosts(hosts.filter(h=>enabled.has(h.name)))
   page(0)
 }catch(e){
   $('pickError').textContent=e.message
   $('pickError').hidden=false
 }finally{
   saving=false
   $('picker').oncancel=null
   $('picker').querySelectorAll('input,button').forEach(b=>b.disabled=false)
   renderList()
 }
}
api('mode').then(x=>{
 directSudo=x.sudoMode==='direct'
 $('nav').hidden=$('app').hidden=false
 page(0)
 schedule()
}).catch(e=>toast(e.message))
