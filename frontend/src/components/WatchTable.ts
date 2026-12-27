import {q,esc,btn,bind,modal,options,fmt,drag,icon,tipAttr} from './ModalToast'
import {state as s,on,add,specs,watch,write,clearMinMax,resetChannelMinMax,setStreamFormula,knownExprVars} from '../core/store'
import {compile,EXPR_PRESETS} from '../core/mathExpr'
import {cpu} from './CpuRegPanel'
import type {StreamChannel,WatchVar} from '../core/types'

function manual(){
 modal('手动添加地址',`<label>变量名<input name="name" placeholder="可选"></label><label>物理地址<input name="address" required pattern="0[xX][0-9a-fA-F]{1,8}" value="0x20000000"></label><label>数据类型<select name="type">${options('uint32 float double uint8 int8 uint16 int16 int32 uint64 int64 bool'.split(' '))}</select></label>`,({name,address,type})=>add({name:name||address,address,type,size:type==='double'?8:type==='float'?4:type==='bool'?1:Number(type.match(/\d+/)![0])/8}))
}

function insertAtCursor(el:HTMLInputElement,text:string){
 const start=el.selectionStart??el.value.length
 const end=el.selectionEnd??el.value.length
 el.value=el.value.slice(0,start)+text+el.value.slice(end)
 el.focus()
 el.setSelectionRange(start+text.length,start+text.length)
 el.dispatchEvent(new Event('input'))
}

function safeRefToken(name:string,chId:string,counts:Map<string,number>){
 if(/^[A-Za-z_]\w*(?:(?:\.|->)\w+|\[\d+\])*$/.test(name)&&(counts.get(name)||0)===1)return name
 return chId
}

function isWatchVar(c:WatchVar|StreamChannel):c is WatchVar{
 return 'spec' in c
}

function dataProcModal(c:WatchVar|StreamChannel){
 const allVars:(WatchVar|StreamChannel)[]=[...s.watch,...s.streams,...s.serialStreams]
 const nameCounts=new Map<string,number>()
 for(const v of allVars)nameCounts.set(v.name,(nameCounts.get(v.name)||0)+1)
 const selfId=isWatchVar(c)?c.uid:c.chId

 const d=document.createElement('dialog')
 d.className='expr-modal'
 const varChips=`<button type="button" class="expr-chip self" data-ins="x"${tipAttr('当前变量或通道未经滤波与换算的原始采样值。')}>x</button>`+
  allVars.map(v=>{
   const tok=safeRefToken(v.name,v.chId,nameCounts)
   const vid=isWatchVar(v)?v.uid:v.chId
   const active=vid===selfId?' self':''
   return `<button type="button" class="expr-chip${active}" data-ins="${esc(tok)}" title="${esc(v.chId+' · '+v.name)}">${esc(v.chId)} ${esc(v.name)}</button>`
  }).join('')

 const presetChips=EXPR_PRESETS.map((pr,idx)=>
  `<button type="button" class="preset-chip" data-preset="${idx}" title="${esc(pr.desc)}">${esc(pr.label)}</button>`
 ).join('')

 d.innerHTML=`<form>
  <h3>数据处理 · ${esc(c.chId)} ${esc(c.name)}</h3>
  <label class="expr-input-row">表达式<input name="formula" class="expr-input" value="${esc(c.formula||'x')}" required autocomplete="off" spellcheck="false"></label>
  <small class="expr-hint">支持：<code>lpf(v,α)</code> <code>lpf_hz(v,fc)</code> <code>hpf(v,α)</code> <code>ma(v,n)</code> <code>median(v,n)</code> <code>diff(v)</code> <code>integ(v)</code> <code>rms(v,n)</code> <code>clamp</code> <code>deadband</code> <code>adc12</code> <code>if(c,a,b)</code></small>
  <small class="expr-err" hidden></small>
  <div class="expr-section"><small${tipAttr('点击快捷插入常用滤波与物理换算模板；滤波类预设会自动将当前表达式包裹为输入参数。')}>预置处理</small><div class="chip-wrap">${presetChips}</div></div>
  <div class="expr-section"><small>引用已监视变量 / 通道</small><div class="chip-wrap">${varChips}</div></div>
  <label>显示单位<input name="unit" value="${esc(c.unit||'')}" placeholder="例如 V / A / bar / L/min"></label>
  <div class="row end"><button type="button" data-id="cancel">取消</button><button class="primary">应用</button></div>
 </form>`
 document.body.append(d)
 d.onclose=()=>d.remove()
 q('[data-id="cancel"]',d).onclick=()=>d.close()

 const fInput=q<HTMLInputElement>('input[name="formula"]',d)
 const errEl=q('.expr-err',d)
 const known=knownExprVars()
 function validate(){
  try{
   compile(fInput.value,known)
   errEl.hidden=true;errEl.textContent=''
   return true
  }catch(e){
   errEl.hidden=false;errEl.textContent=e instanceof Error?e.message:String(e)
   return false
  }
 }
 fInput.oninput=validate
 d.querySelectorAll<HTMLButtonElement>('[data-ins]').forEach(b=>b.onclick=()=>insertAtCursor(fInput,b.dataset.ins!))
 d.querySelectorAll<HTMLButtonElement>('[data-preset]').forEach(b=>b.onclick=()=>{
  const pr=EXPR_PRESETS[Number(b.dataset.preset)]
  const cur=fInput.value.trim()
  if(pr.expr==='x'){
   fInput.value='x'
  }else if(pr.wrap&&cur&&cur!=='x'){
   fInput.value=pr.expr.replace(/\bx\b/,cur)
  }else{
   fInput.value=pr.expr
  }
  fInput.focus()
  validate()
 })
 q<HTMLFormElement>('form',d).onsubmit=e=>{
  e.preventDefault()
  if(!validate())return
  const data=Object.fromEntries(new FormData(e.currentTarget as HTMLFormElement)) as Record<string,string>
  if(isWatchVar(c)){
   watch(specs().map(v=>v.uid===c.uid?{...v,formula:data.formula.trim(),unit:data.unit.trim()}:v))
  }else{
   setStreamFormula(c.chId,data.formula.trim(),data.unit.trim())
  }
  d.close()
 }
 d.showModal()
 fInput.focus()
 fInput.select()
}

function float32Hex(v:number|undefined):string{
 if(v===undefined||!Number.isFinite(v))return '—'
 const buf=new ArrayBuffer(4)
 const dv=new DataView(buf)
 dv.setFloat32(0,v,true)
 return '0x'+dv.getUint32(0,true).toString(16).toUpperCase().padStart(8,'0')
}

function raw(c:WatchVar){
 if(c.spec.stale)return 'STALE'
 const b=c.rawBits,sp=c.spec,n=sp.bitSize||sp.size*8
 if(b===undefined)return c.value!==undefined&&Number.isNaN(c.value)?'ERR':'—'
 switch(sp.format){
 case 'BIN':return '0b'+b.toString(2).padStart(n,'0')
 case 'DEC':return (sp.type.startsWith('int')?BigInt.asIntN(n,b):b).toString()
 case 'FLOAT':{const d=new DataView(new ArrayBuffer(8));d.setBigUint64(0,b,true);return String(n===64?d.getFloat64(0,true):d.getFloat32(0,true))}
 default:return '0x'+b.toString(16).toUpperCase().padStart(Math.ceil(n/4),'0')
 }
}

export function watchTable(){
 const r=q('#watch')
 r.innerHTML=`<div class="bar">${icon('Boxes')}<strong>变量监视</strong><span id="count" class="badge"></span><small id="blocks"${tipAttr('显示当前监视项合包为多少个连续 RAM 块与 MMIO 块。\n只写或含读副作用的外设寄存器会自动跳过轮询以保护硬件状态。')}></small><i></i>${btn('clr','RefreshCw','','清零极值','','清零全部通道 Min/Max 并重置滤波器内部状态')}${btn('cpu','Cpu','','内核寄存器','','展开或收起 CPU 内核寄存器栏')}${btn('add','Plus','','手动地址','','手动输入物理地址与数据类型添加监视')}${btn('fold','ChevronDown','','','','折叠或展开变量监视表')}</div><div id="cpu"></div><div class="scroll"><table><thead><tr>${'CH 变量名 物理地址 类型 格式值 十进制/计算值 数据处理 Min/Max 操作'.split(' ').map(t=>'<th>'+t+'</th>').join('')}</tr></thead><tbody></tbody></table></div>`
 const toggleCpu=cpu()
 bind(r,{clr:clearMinMax,cpu:toggleCpu,add:manual,fold:()=>r.classList.toggle('collapsed')})
 on('toggle-cpu',toggleCpu)
 q('#split').onpointerdown=e=>{const h=r.offsetHeight;r.classList.remove('collapsed');r.classList.add('resizing');drag(e,(_,y)=>r.style.height=Math.max(36,h+y)+'px',()=>r.classList.remove('resizing'))}
 let clean:(()=>void)[]=[],updates:(()=>void)[]=[]
 function render(){
  clean.forEach(f=>f());clean=[];updates=[]
  const total=s.watch.length+s.streams.length+s.serialStreams.length
  q('#count').textContent=String(total)
  const body=q('tbody')
  body.innerHTML=total?'':`<tr><td colspan="9" class="emptyrow">${icon('Plus')} 从 ELF 符号或 SVD 外设添加变量，或 <button>手动输入地址</button></td></tr>`
  if(!total)q('button',body).onclick=manual

  // 1) Writable/polled SWD Watch variables (CH*)
  s.watch.forEach((c,i)=>{
   const a=c.spec,row=document.createElement('tr')
   if(a.stale)row.classList.add('stale-row')
   const hasFormula=c.formula&&c.formula.trim()!=='x'
   const ro=a.access==='read-only'||a.stale
   const tip=a.stale?'ELF 更新后失效，已置为只读保护':(a.access==='read-only'?'只读变量，不支持写入':(hasFormula?'单击写入未经过数据处理的 RAW 原始值':'单击写入目标变量值'))
   const flags=(a.readAction?` · ${a.readAction}`:'')+(a.modifiedWriteValues?` · ${a.modifiedWriteValues}`:'')
   row.innerHTML=`<td><span class="ch-badge" style="background:${c.color}">${c.chId}</span></td><td class="sym-name" title="${esc(c.name+flags)}">${esc(c.name)}${a.stale?' <small class="error">STALE</small>':''}</td><td class="addr-cell">${esc(a.address)}</td><td><span class="type-tag">${esc(a.type)}${a.bitSize?':'+esc(a.bitSize):''}</span></td><td class="hex-cell"><select>${options(a.size>=4?['HEX','BIN','DEC','FLOAT']:['HEX','BIN','DEC'],a.format)}</select> <span></span></td><td class="${ro?'dec-cell':'edit dec-cell'}" title="${esc(tip)}"></td><td><button class="formula-tag" title="点击配置滤波、换算与跨变量表达式">ƒx ${esc(c.formula||'x')}</button></td><td class="minmax-cell"></td><td><div class="row-acts">${btn('rst','RotateCcw','重置此变量极值与滤波器')}${btn('del','Trash2','删除')}</div></td>`
   body.append(row)
   const cell=row.cells[5],sel=q<HTMLSelectElement>('select',row)
   sel.onchange=()=>a.format=sel.value
   bind(row,{
    rst:()=>resetChannelMinMax(c.uid),
    del:()=>watch(specs().filter((_,j)=>i!==j)),
   })
   q('.formula-tag',row).onclick=()=>dataProcModal(c)
   const bits=q('.hex-cell span',row)
   let lastBits='',lastDec='',lastMM=''
   cell.onclick=()=>{
    if(cell.firstChild instanceof HTMLInputElement)return
    if(!s.live||a.access==='read-only'||a.stale)throw Error('当前变量不可写')
    const field=document.createElement('input')
    field.value=c.value!==undefined&&Number.isFinite(c.value)?String(c.value):''
    field.placeholder=hasFormula?'RAW 值':''
    cell.replaceChildren(field);field.focus();field.select()
    field.onblur=()=>{cell.replaceChildren();lastDec=''}
    field.onkeydown=e=>{if(e.key==='Escape')field.blur();if(e.key==='Enter'&&field.value.trim()){write(c,Number(field.value));field.blur()}}
   }
   clean.push(on('flash:'+c.uid,()=>{
    const st=c.ackStatus
    const col=st==='verified'?'#15834c':st==='unverified'?'#b57c2d':'#db5c5c'
    cell.animate([{backgroundColor:col},{backgroundColor:'transparent'}],850)
   }))
   updates.push(()=>{
    const bStr=raw(c)
    if(bStr!==lastBits){
     lastBits=bStr;bits.textContent=bStr
     bits.className=bStr==='ERR'||bStr==='STALE'?'error':''
    }
    if(!cell.children.length){
     let dStr='—'
     if(c.spec.stale)dStr='STALE'
     else if(c.value!==undefined){
      if(Number.isNaN(c.value))dStr=c.rawBits!==undefined?'NaN':'ERR'
      else{
       const ev=a.enums?.[String(Math.round(c.value))]
       const shown=c.lastCalc!==undefined?c.lastCalc:c.value
       dStr=(ev?`${ev} (`:'')+fmt(shown,6)+(ev?')':'')+(c.unit?' '+c.unit:'')
      }
     }
     if(dStr!==lastDec){
      lastDec=dStr;cell.textContent=dStr
      cell.classList.toggle('error',dStr==='ERR'||dStr==='STALE')
     }
    }
    const mmStr=fmt(c.min)+' / '+fmt(c.max)
    if(mmStr!==lastMM){lastMM=mmStr;row.cells[7].textContent=mmStr}
   })
  })

  // 2) Read-only high-speed RTT & Serial COM stream channels (ST* / COM*) with DSP processing & per-row reset
  const appendReadonlyRows=(list:StreamChannel[],tag:string,labelDesc:string,badgeCls:string)=>{
   list.forEach(st=>{
    const row=document.createElement('tr')
    row.innerHTML=`<td><span class="ch-badge${badgeCls}" style="background:${st.color}">${st.chId}</span></td><td class="sym-name"${tipAttr(`${st.name} · ${labelDesc}只读通道`)}>${esc(st.name)}<small class="stream-tag">${tag}</small></td><td class="addr-cell">${labelDesc}</td><td><span class="type-tag">float32</span></td><td class="hex-cell stream-ro-val"><span>—</span></td><td class="dec-cell"${tipAttr(`${labelDesc}仅支持只读显示与数据处理，不支持直接写入。`)}></td><td><button class="formula-tag"${tipAttr('点击配置低通/滑动平均滤波、物理换算与跨变量表达式。')}>ƒx ${esc(st.formula||'x')}</button></td><td class="minmax-cell"></td><td><div class="row-acts">${btn('rst','RotateCcw','','','','重置此通道极值与滤波器')}</div></td>`
    body.append(row)
    bind(row,{rst:()=>resetChannelMinMax(st.chId)})
    q('.formula-tag',row).onclick=()=>dataProcModal(st)
    const hexSpan=q('.hex-cell span',row)
    const decCell=row.cells[5]
    let lastHex='',lastDec='',lastMM=''
    updates.push(()=>{
     const hStr=float32Hex(st.value)
     if(hStr!==lastHex){lastHex=hStr;hexSpan.textContent=hStr}
     const shown=st.lastCalc!==undefined?st.lastCalc:st.value
     const dStr=shown===undefined?'—':(Number.isNaN(shown)?'ERR':fmt(shown,6)+(st.unit?' '+st.unit:''))
     if(dStr!==lastDec){
      lastDec=dStr;decCell.textContent=dStr
      decCell.classList.toggle('error',dStr==='ERR')
     }
     const mmStr=fmt(st.min)+' / '+fmt(st.max)
     if(mmStr!==lastMM){lastMM=mmStr;row.cells[7].textContent=mmStr}
    })
   })
  }
  appendReadonlyRows(s.streams,s.stream.startsWith('OpenOCD RTT')?'RTT':'流','高速数据流','')
  appendReadonlyRows(s.serialStreams,'COM','串口数据流',' com-badge')
 }
 on('channels',render)
 on('status',()=>q('#blocks').textContent=s.summary)
 render()
 setInterval(()=>{if(!r.classList.contains('collapsed'))updates.forEach(f=>f())},90)
}
