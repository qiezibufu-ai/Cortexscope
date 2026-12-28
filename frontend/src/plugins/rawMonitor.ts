import type {PluginManifest,RawChunk,RawSource} from '../core/types'
import {state as s,on,send,clearRawFeed} from '../core/store'
import {q,esc,toast,icon} from '../components/ModalToast'

const MAX_RENDER_CHUNKS=60
const MAX_RENDER_BYTES=12*1024
const MAX_CHUNK_PREVIEW_BYTES=512
const REDRAW_INTERVAL_MS=150
const formatCache=new WeakMap<RawChunk,Record<string,string>>()

function fmtBytes(n:number):string{
 if(n<1024)return n+' B'
 if(n<1024*1024)return (n/1024).toFixed(1)+' KB'
 return (n/1024/1024).toFixed(2)+' MB'
}

function fmtBps(n:number):string{
 if(n<1024)return n+' B/s'
 if(n<1024*1024)return (n/1024).toFixed(1)+' KB/s'
 return (n/1024/1024).toFixed(2)+' MB/s'
}

function toHex(bytes:Uint8Array):string{
 const parts:string[]=[]
 for(let i=0;i<bytes.length;i++)parts.push(bytes[i].toString(16).toUpperCase().padStart(2,'0'))
 return parts.join(' ')
}

function toHexDump(bytes:Uint8Array):string{
 const lines:string[]=[]
 for(let off=0;off<bytes.length;off+=16){
  const slice=bytes.subarray(off,Math.min(bytes.length,off+16))
  const hexParts:string[]=[]
  let ascii=''
  for(let i=0;i<16;i++){
   if(i<slice.length){
    const b=slice[i]
    hexParts.push(b.toString(16).toUpperCase().padStart(2,'0'))
    ascii+=b>=0x20&&b<=0x7e?String.fromCharCode(b):'.'
   }else{
    hexParts.push('  ')
    ascii+=' '
   }
  }
  const left=hexParts.slice(0,8).join(' ')
  const right=hexParts.slice(8).join(' ')
  lines.push(`${off.toString(16).toUpperCase().padStart(4,'0')}  ${left}  ${right}  |${ascii}|`)
 }
 return lines.join('\n')
}

function sourceTag(src:RawSource,dir:'rx'|'tx'):{label:string;cls:string}{
 if(dir==='tx')return {label:'TX',cls:'tx'}
 if(src==='rtt_console')return {label:'RTT-0',cls:'rtt0'}
 if(src==='rtt_stream')return {label:'RTT-S',cls:'rtts'}
 return {label:'COM',cls:'com'}
}

function formatChunkBody(c:RawChunk,mode:string,limit=0):string{
 const key=`${mode}:${limit}`
 let entry=formatCache.get(c)
 if(entry&&entry[key]!==undefined)return entry[key]
 const clipped=limit>0&&c.bytes.length>limit
 const bytes=clipped?c.bytes.subarray(0,limit):c.bytes
 let out:string
 if(mode==='hex'){
  out=toHex(bytes)
 }else if(mode==='hexdump'){
  out=toHexDump(bytes)
 }else{
  const rawText=clipped?new TextDecoder('utf-8',{fatal:false}).decode(bytes):c.text
  out=rawText.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g,ch=>'\\x'+ch.charCodeAt(0).toString(16).toUpperCase().padStart(2,'0'))
 }
 if(clipped)out+=` … (+${c.bytes.length-limit} B，导出查看完整数据)`
 if(!entry){entry={};formatCache.set(c,entry)}
 entry[key]=out
 return out
}

function formatChunkTime(wallTs:number):string{
 const d=new Date(wallTs)
 return (
  String(d.getHours()).padStart(2,'0')+':'+
  String(d.getMinutes()).padStart(2,'0')+':'+
  String(d.getSeconds()).padStart(2,'0')+'.'+
  String(d.getMilliseconds()).padStart(3,'0')
 )
}

export const monitor:PluginManifest={
 kind:'monitor',
 title:'Raw Monitor · 原始数据看板',
 description:'RTT 终端 / RTT 流 / 串口 COM 原始数据、HEX 视图与收发交互',
 create(root,p,api){
  let srcFilter:(RawSource|'all')=(p.src as RawSource|'all')||'all'
  let mode:string=p.mode||'text'
  let showTs=p.ts!=='0'
  let autoScroll=p.scroll!=='0'
  let paused=false
  let filterText=p.filter||''
  let dirty=true
  let lastRawVer=-1
  let lastRenderTs=0
  let pausedSnapshot:RawChunk[]|null=null
  let redrawTimer=0
  const scheduleRedraw=()=>{
   if(paused)return
   dirty=true
   const wait=Math.max(0,REDRAW_INTERVAL_MS-(performance.now()-lastRenderTs))
   if(wait===0){
    if(redrawTimer){clearTimeout(redrawTimer);redrawTimer=0}
    api?.markDirty()
   }else if(!redrawTimer){
    redrawTimer=window.setTimeout(()=>{
     redrawTimer=0
     if(!paused)api?.markDirty()
    },wait)
   }
  }
  let txHist:string[]=[]
  let txHistIdx=-1

  root.innerHTML=`
   <div class="rm-wrap">
    <div class="rm-kpis">
     <button type="button" class="rm-kpi" data-kpi="rtt_console">
      <div class="rm-kpi-top"><span class="rm-dot"></span><strong>RTT 终端</strong><span class="rm-rate">0 B/s</span></div>
      <div class="rm-kpi-sub"><span>RX 0 B</span><span>TX 0 B</span></div>
     </button>
     <button type="button" class="rm-kpi" data-kpi="rtt_stream">
      <div class="rm-kpi-top"><span class="rm-dot"></span><strong>RTT 流</strong><span class="rm-rate">0 B/s</span></div>
      <div class="rm-kpi-sub"><span>RX 0 B</span><span>TX 0 B</span></div>
     </button>
     <button type="button" class="rm-kpi" data-kpi="serial">
      <div class="rm-kpi-top"><span class="rm-dot"></span><strong>串口 COM</strong><span class="rm-rate">0 B/s</span></div>
      <div class="rm-kpi-sub"><span>RX 0 B</span><span>TX 0 B</span></div>
     </button>
    </div>
    <div class="rm-tools">
     <select data-el="src" title="数据源过滤">
      <option value="all">全部数据源</option>
      <option value="rtt_console">RTT 终端</option>
      <option value="rtt_stream">RTT 流</option>
      <option value="serial">串口 COM</option>
     </select>
     <select data-el="mode" title="显示格式">
      <option value="text">UTF-8 文本</option>
      <option value="hex">HEX 十六进制</option>
      <option value="hexdump">HEX + ASCII</option>
     </select>
     <input data-el="filter" type="text" placeholder="过滤关键词…" value="${esc(filterText)}" />
     <label><input data-el="ts" type="checkbox" ${showTs?'checked':''}/>时间戳</label>
     <label><input data-el="scroll" type="checkbox" ${autoScroll?'checked':''}/>滚动</label>
     <button type="button" data-act="pause" title="暂停 / 继续刷新">${icon('Square',12)}暂停</button>
     <button type="button" data-act="clear" title="清空当前视图缓存">${icon('Trash2',12)}清屏</button>
     <button type="button" data-act="copy" title="复制当前显示内容">复制</button>
     <button type="button" data-act="export" title="导出原始数据为 .txt">${icon('Download',12)}</button>
    </div>
    <div class="rm-throttle-note" data-el="throttleNote" hidden>高速流原始预览已自动限流（10 Hz / 512 B）以保障 60+ FPS 流畅，波形采集与录盘均为全速无损。</div>
    <div class="rm-view" data-el="view"></div>
    <form class="rm-send" data-el="sendForm">
     <select data-el="txTarget" title="发送目标">
      <option value="serial">串口 COM</option>
      <option value="rtt_console">RTT 终端</option>
      <option value="rtt_stream">RTT 流</option>
     </select>
     <input data-el="txInput" type="text" placeholder="输入发送内容..." data-tip="支持 UTF-8 文本或 HEX 字节发送（例如 AA 55 01）；&#10;按 Enter 发送，按 ↑ / ↓ 浏览最近 50 条历史记录。" autocomplete="off" spellcheck="false" />
     <label><input data-el="txHex" type="checkbox" ${p.txHex==='1'?'checked':''}/>HEX</label>
     <label><input data-el="txCrlf" type="checkbox" ${p.txCrlf==='0'?'':'checked'}/>\\r\\n</label>
     <button type="submit" class="primary">发送</button>
    </form>
   </div>`

  const srcSel=q<HTMLSelectElement>('[data-el="src"]',root)
  const modeSel=q<HTMLSelectElement>('[data-el="mode"]',root)
  const filterInput=q<HTMLInputElement>('[data-el="filter"]',root)
  const tsChk=q<HTMLInputElement>('[data-el="ts"]',root)
  const scrollChk=q<HTMLInputElement>('[data-el="scroll"]',root)
  const pauseBtn=q<HTMLButtonElement>('[data-act="pause"]',root)
  const throttleNote=q<HTMLDivElement>('[data-el="throttleNote"]',root)
  const view=q<HTMLDivElement>('[data-el="view"]',root)
  const txTarget=q<HTMLSelectElement>('[data-el="txTarget"]',root)
  const txInput=q<HTMLInputElement>('[data-el="txInput"]',root)
  const txHex=q<HTMLInputElement>('[data-el="txHex"]',root)
  const txCrlf=q<HTMLInputElement>('[data-el="txCrlf"]',root)
  const sendForm=q<HTMLFormElement>('[data-el="sendForm"]',root)

  srcSel.value=srcFilter
  modeSel.value=mode
  if(p.txTarget)txTarget.value=p.txTarget

  const kpiEls={
   rtt_console:q<HTMLButtonElement>('[data-kpi="rtt_console"]',root),
   rtt_stream:q<HTMLButtonElement>('[data-kpi="rtt_stream"]',root),
   serial:q<HTMLButtonElement>('[data-kpi="serial"]',root),
  }

  function filteredChunks(forExport=false):RawChunk[]{
   if(paused&&pausedSnapshot)return pausedSnapshot
   const low=filterText.trim().toLowerCase()
   const out:RawChunk[]=[]
   let totalBytes=0
   const maxItems=forExport?400:MAX_RENDER_CHUNKS
   for(let i=s.rawFeed.length-1;i>=0&&out.length<maxItems;i--){
    const c=s.rawFeed[i]
    if(srcFilter!=='all'&&c.source!==srcFilter)continue
    const sz=forExport?c.bytes.length:Math.min(c.bytes.length,MAX_CHUNK_PREVIEW_BYTES)
    if(!forExport&&out.length>0&&totalBytes+sz>MAX_RENDER_BYTES)break
    if(low){
     const body=formatChunkBody(c,mode,forExport?0:MAX_CHUNK_PREVIEW_BYTES)
     if(!body.toLowerCase().includes(low))continue
    }
    out.push(c)
    totalBytes+=sz
   }
   out.reverse()
   return out
  }

  function exportText():string{
   const chunks=filteredChunks(true)
   return chunks.map(c=>{
    const tg=sourceTag(c.source,c.dir)
    const tsPart=showTs?`[${formatChunkTime(c.wallTs)}] `:''
    return `${tsPart}[${tg.label}] ${formatChunkBody(c,mode,0)}`
   }).join('\n')
  }

  function updateKpis(){
   const activeMap:Record<RawSource,boolean>={
    rtt_console:s.rttConsole.running,
    rtt_stream:!!s.stream,
    serial:!!s.serial,
   }
   for(const key of ['rtt_console','rtt_stream','serial'] as RawSource[]){
    const el=kpiEls[key]
    const st=s.rawStats[key]
    el.classList.toggle('active',srcFilter===key)
    el.classList.toggle('live',activeMap[key])
    q('.rm-rate',el).textContent=fmtBps(st.rxBps)
    const sub=q('.rm-kpi-sub',el)
    const dropNote=st.droppedPreview>0?` · 限流 ${fmtBytes(st.droppedPreview)}`:''
    sub.innerHTML=`<span>RX ${fmtBytes(st.rxBytes)}${dropNote}</span><span>TX ${fmtBytes(st.txBytes)}</span>`
   }
   throttleNote.hidden=!(s.rawStats.rtt_stream.droppedPreview>0||s.rawStats.serial.droppedPreview>0)
  }

  function renderView(){
   dirty=false
   lastRawVer=s.rawVersion
   lastRenderTs=performance.now()
   updateKpis()
   const chunks=filteredChunks(false)
   if(!chunks.length){
    view.innerHTML=`<div class="rm-empty">暂无原始数据<br><small>连接 RTT 终端 / RTT 高速流 / 串口 COM 后将在此实时显示</small></div>`
    return
   }
   const nearBottom=view.scrollHeight-view.scrollTop-view.clientHeight<40
   const html=chunks.map(c=>{
    const tg=sourceTag(c.source,c.dir)
    const body=formatChunkBody(c,mode,MAX_CHUNK_PREVIEW_BYTES)
    const tsHtml=showTs?`<span class="rm-ts">${formatChunkTime(c.wallTs)}</span>`:''
    return `<div class="rm-row ${c.dir==='tx'?'is-tx':''}">${tsHtml}<span class="rm-tag ${tg.cls}">${tg.label}</span><pre>${esc(body)}</pre></div>`
   }).join('')
   view.innerHTML=html
   if(autoScroll&&(nearBottom||chunks.length<=4)){
    view.scrollTop=view.scrollHeight
   }
  }

  Object.entries(kpiEls).forEach(([key,el])=>{
   el.onclick=()=>{
    const k=key as RawSource
    srcFilter=srcFilter===k?'all':k
    p.src=srcFilter
    srcSel.value=srcFilter
    pausedSnapshot=null
    dirty=true;renderView()
   }
  })

  srcSel.onchange=()=>{srcFilter=srcSel.value as RawSource|'all';p.src=srcFilter;pausedSnapshot=null;dirty=true;renderView()}
  modeSel.onchange=()=>{mode=modeSel.value;p.mode=mode;pausedSnapshot=null;dirty=true;renderView()}
  filterInput.oninput=()=>{filterText=filterInput.value;p.filter=filterText;pausedSnapshot=null;dirty=true;renderView()}
  tsChk.onchange=()=>{showTs=tsChk.checked;p.ts=showTs?'1':'0';dirty=true;renderView()}
  scrollChk.onchange=()=>{autoScroll=scrollChk.checked;p.scroll=autoScroll?'1':'0';if(autoScroll)view.scrollTop=view.scrollHeight}
  txTarget.onchange=()=>{p.txTarget=txTarget.value}
  txHex.onchange=()=>{p.txHex=txHex.checked?'1':'0'}
  txCrlf.onchange=()=>{p.txCrlf=txCrlf.checked?'1':'0'}

  pauseBtn.onclick=()=>{
   paused=!paused
   if(paused){
    pausedSnapshot=null
    pausedSnapshot=filteredChunks().slice()
   }else{
    pausedSnapshot=null
   }
   pauseBtn.innerHTML=paused?`${icon('Play',12)}继续`:`${icon('Square',12)}暂停`
   pauseBtn.classList.toggle('amber',paused)
   if(!paused){dirty=true;renderView()}
  }

  q('[data-act="clear"]',root).onclick=()=>{
   clearRawFeed(srcFilter)
   pausedSnapshot=null
   dirty=true;renderView()
  }

  q('[data-act="copy"]',root).onclick=async()=>{
   const text=exportText()
   if(!text){toast('当前没有可复制的数据');return}
   try{
    await navigator.clipboard.writeText(text)
    toast('已复制原始数据')
   }catch{
    toast('复制失败',true)
   }
  }

  q('[data-act="export"]',root).onclick=()=>{
   const text=exportText()
   if(!text){toast('当前没有可导出的数据');return}
   const fname=`cortexscope_raw_${srcFilter}_${Date.now()}.txt`
   if(window.pywebview?.api?.save_text_file){
    void window.pywebview.api.save_text_file(fname,text,'Text Files (*.txt)')
    return
   }
   const a=document.createElement('a')
   a.href=URL.createObjectURL(new Blob([text],{type:'text/plain;charset=utf-8'}))
   a.download=fname
   a.click()
   setTimeout(()=>URL.revokeObjectURL(a.href),1000)
  }

  txInput.onkeydown=e=>{
   if(e.key==='ArrowUp'&&txHist.length){
    e.preventDefault()
    txHistIdx=Math.min(txHist.length-1,txHistIdx+1)
    txInput.value=txHist[txHist.length-1-txHistIdx]
   }else if(e.key==='ArrowDown'){
    e.preventDefault()
    txHistIdx=Math.max(-1,txHistIdx-1)
    txInput.value=txHistIdx>=0?txHist[txHist.length-1-txHistIdx]:''
   }
  }

  sendForm.onsubmit=e=>{
   e.preventDefault()
   const val=txInput.value
   if(!val.trim()&&!txCrlf.checked)return
   const target=txTarget.value as RawSource
   send({cmd:'send_raw',target,data:val,is_hex:txHex.checked,append_crlf:!txHex.checked&&txCrlf.checked})
   if(val&&(txHist[txHist.length-1]!==val)){
    txHist.push(val)
    if(txHist.length>50)txHist.shift()
   }
   txHistIdx=-1
   txInput.value=''
  }

  const offRaw=on('raw-data',scheduleRedraw)
  const offRate=on('rate',()=>{updateKpis()})
  const offStatus=on('status',()=>{updateKpis()})
  const offRtt=on('rtt',()=>{updateKpis()})

  return {
   onInit(){renderView()},
   onChannelsChanged(){updateKpis()},
   onRender(){
    if(paused)return
    if((dirty||lastRawVer!==s.rawVersion)&&performance.now()-lastRenderTs>=REDRAW_INTERVAL_MS){
     renderView()
    }
   },
   onResize(){},
   onDestroy(){
    if(redrawTimer){clearTimeout(redrawTimer);redrawTimer=0}
    offRaw();offRate();offStatus();offRtt()
    root.replaceChildren()
   },
  }
 },
}
