import {state as s,send,on,emit} from '../core/store'
import {csv} from '../core/exportCsv'
import {btn,bind,q,icon,esc,options,modal,input,tipAttr} from './ModalToast'
import {brandLogo} from './BrandLogo'
import {openSaveWorkspaceModal,openWorkspaceManager,initWorkspaceExport} from './WorkspaceModal'
import {openHelpModal} from './HelpModal'
import {THEMES,applyTheme,getThemeId,syncNativeChromeTheme,type ThemeId} from '../core/theme'

export function titleBar(){
 const h=q('header')
 h.innerHTML=`
  <div id="brand">
   <span class="brand-mark">${brandLogo(22,'tb-logo')}</span>
   <span class="brand-name">CortexScope Studio</span>
   <small>v3.4.10</small>
  </div>
  <button id="conn" class="tb-chip"${tipAttr('点击展开调试器连接与高速数据流设置。')}></button>
  <i></i>
  <div class="run-widget"${tipAttr('SWD 轮询采样率：下拉选择请求速率，右侧显示实际测量速率。')}>
   <select aria-label="SWD 请求采样率">${options([20,50,100,200,500],50)}</select>
   <span id="rateActual" class="rate-readout muted">Hz</span>
   <button data-id="play" class="run-btn" title="开始采样"></button>
  </div>
  <button class="tb-chip" id="stream"${tipAttr('SEGGER RTT 高速数据流状态；点击打开连接配置。')}></button>
  <button class="tb-chip" id="serialChip"${tipAttr('独立串口 COM 状态；点击打开连接配置。')}></button>
  <b class="sep"></b>
  ${btn('tile','LayoutGrid','','平铺','','按最优网格自动平铺当前所有已展开的插件窗口')}
  ${btn('clearPlugins','Trash2','','','','一键清空工作区中所有已打开及折叠的插件窗口')}
  ${btn('recBtn','CircleDot','','录制','','持续将采样流直接写入分块二进制 .csrec 文件（独立于前端显示，支持断电 CRC32 恢复）')}
  ${btn('recMgr','Disc3','','','','录制与回放管理：查看、回放或删除已保存的 .csrec 录制文件')}
  ${btn('csv','Download','','CSV','','导出采样记录为带 UTF-8 BOM 的 CSV 文件')}
  ${btn('save','Save','','','','保存当前变量监视表、插件布局与连接参数为工作区')}
  ${btn('load','FolderOpen','','','','工作区管理：加载、重命名、导入、导出或删除已保存的工作区')}
  ${btn('helpBtn','BookOpen','','文档','','打开内置离线使用文档、20 kHz RTT 接入教程与 MIT SEGGER_RTT.c/.h 源码')}
  ${btn('themeBtn','Palette','','','','切换界面主题：JetBrains Dark / Light / Classic Darcula / Arctic Nord')}
  <div id="win" hidden>
   ${btn('min','Minus','最小化')}
   ${btn('max','Maximize2','最大化')}
   ${btn('close','X','关闭')}
  </div>`

 const rate=input('select',h)
 const rateActual=q('#rateActual',h)
 const play=q('[data-id=play]',h)

 function updateStreamChip(){
  const stream=q('#stream',h)
  if(s.stream){
   const chCount=s.streams.length
   const chTxt=chCount?`${chCount}ch`:'检测中…'
   const isDemoStream=s.replay.running&&s.replay.demo&&s.stream.startsWith('Replay:')
   const prefix=isDemoStream?'DEMO':'RTT'
   const rateTxt=s.streamReqFs>0?`${Math.round(s.streamReqFs)}/${s.actualStreamHz} Hz`:`${s.actualStreamHz} Hz`
   stream.textContent=`${prefix} · ${chTxt} · ${rateTxt}`
   const lagging=!isDemoStream&&s.streamReqFs>0&&s.actualStreamHz>0&&s.actualStreamHz<s.streamReqFs*0.85
   const hasDrop=!isDemoStream&&(s.streamStats.dropped_seq>0||s.streamStats.mismatch_count>0||s.streamStats.dropped_queue>0)
   stream.classList.toggle('amber',isDemoStream||lagging||hasDrop)
   stream.classList.toggle('live',!isDemoStream&&!(lagging||hasDrop))
   const rxBps=s.rawStats.rtt_stream?.rxBps||0
   let bwTxt=''
   if(!isDemoStream&&rxBps>0){
    bwTxt=`${(rxBps/1024).toFixed(1)} KiB/s（实测）`
   }else if(s.streamProtocol==='firewater'||s.streamProtocol==='raw_text'){
    bwTxt='可变（文本协议）'
   }else{
    const frameBytes=s.streamProtocol==='cortex_seq'?chCount*4+7:s.streamProtocol==='custom_bin'?chCount*4+3:chCount*4+4
    bwTxt=`约 ${(s.actualStreamHz*frameBytes/1024).toFixed(1)} KiB/s（${s.streamProtocol} 估算）`
   }
   const lines=[`来源：${s.stream}`,`协议：${s.streamProtocol}`,`通道：${chTxt}`,`样本率：${s.actualStreamHz} Hz`,`带宽：${bwTxt}`]
   if(isDemoStream)lines.unshift('内置无硬件循环演示（STM32F411CE 4ch 20 kHz FOC）')
   if(!isDemoStream&&s.streamStats.dropped_seq>0)lines.push(`丢帧：${s.streamStats.dropped_seq}`)
   if(!isDemoStream&&s.streamStats.mismatch_count>0)lines.push(`帧错：${s.streamStats.mismatch_count}`)
   if(!isDemoStream&&s.streamStats.dropped_queue>0)lines.push(`队列溢出：${s.streamStats.dropped_queue}`)
   stream.dataset.tip=lines.join('\n')
  }else{
   stream.textContent='RTT'
   stream.classList.remove('live','amber')
   stream.dataset.tip='SEGGER RTT 高速数据流状态；点击打开连接配置。'
  }
  const ser=q('#serialChip',h)
  if(s.serial){
   ser.textContent=s.serialStreams.length?`${s.serial} · ${s.serialStreams.length}ch · ${s.actualSerialHz} Hz`:`${s.serial} · ${s.serialBaud}`
   ser.classList.add('live')
   ser.dataset.tip=`串口：${s.serial} @ ${s.serialBaud} bps\n协议：${s.serialProtocol}\n速率：${s.actualSerialHz} Hz`
  }else{
   ser.textContent='COM'
   ser.classList.remove('live')
   ser.dataset.tip='独立串口 COM 状态；点击打开连接配置。'
  }
 }

 function updateRate(){
  if(s.sampling){
   rateActual.textContent=`/${s.actualWatchHz} Hz`
   const lagging=s.actualWatchHz>0&&s.actualWatchHz<s.rate*0.85
   rateActual.classList.toggle('amber',lagging)
   rateActual.classList.toggle('live',!lagging)
   rateActual.classList.remove('muted')
  }else{
   rateActual.textContent='Hz'
   rateActual.classList.remove('amber','live')
   rateActual.classList.add('muted')
  }
  updateStreamChip()
 }

 function status(){
  rate.value=String(s.rate)
  const conn=q('#conn')
  conn.textContent=s.driver?(s.targetState?`${s.driver} · ${s.targetState}`:s.driver):(s.online?'未连接':'离线')
  conn.title=s.driver?s.mode:'连接与流'
  conn.classList.toggle('live',!!s.driver)
  conn.classList.toggle('halted',s.targetState==='halted')
  play.innerHTML=icon(s.sampling?'Square':'Play',13)
  play.title=s.sampling?'停止采样':'开始采样'
  play.classList.toggle('running',s.sampling)
  updateRate()
 }

 q('#conn').onclick=q('#stream').onclick=q('#serialChip').onclick=()=>emit('connect')
 rate.onchange=()=>{s.rate=parseInt(rate.value);if(s.sampling)send({cmd:'start_sampling',rate:s.rate});updateRate()}
 function fmtBytes(n:number){
  if(n>=1024*1024*1024)return (n/(1024*1024*1024)).toFixed(2)+' GB'
  if(n>=1024*1024)return (n/(1024*1024)).toFixed(1)+' MB'
  if(n>=1024)return (n/1024).toFixed(0)+' KB'
  return n+' B'
 }
 function updateRecBtn(){
  const rb=q<HTMLButtonElement>('[data-id=recBtn]',h)
  if(s.recording.running){
   rb.classList.add('rec-active')
   rb.classList.remove('demo-active')
   rb.innerHTML=icon('Square',12)+`<span>${fmtBytes(s.recording.bytes_written)}</span>`
   rb.dataset.tip=`正在录制：${s.recording.filename}\n已写入 ${s.recording.samples_written} 点（${fmtBytes(s.recording.bytes_written)}）\n丢弃样本：${s.recording.dropped_samples}`
  }else if(s.replay.running&&s.replay.demo){
   rb.classList.remove('rec-active')
   rb.classList.add('demo-active')
   rb.innerHTML=icon('Square',11)+`<span>DEMO · 停止</span>`
   rb.dataset.tip=`正在循环播放内置无硬件 Demo：${s.replay.filename}\n点击停止演示并恢复工作区`
  }else if(s.replay.running){
   rb.classList.remove('rec-active')
   rb.classList.add('demo-active')
   rb.innerHTML=icon('Square',11)+`<span>${Math.round(s.replay.progress*100)}%</span>`
   rb.dataset.tip=`正在回放：${s.replay.filename}（${s.replay.samples_sent}/${s.replay.total_samples}）\n点击停止回放`
  }else{
   rb.classList.remove('rec-active','demo-active')
   rb.innerHTML=icon('CircleDot',13)+'<span>录制</span>'
   rb.dataset.tip='持续将采样流直接写入分块二进制 .csrec 文件（独立于前端显示，支持断电 CRC32 恢复）'
  }
 }
 let recDialog:HTMLDialogElement|null=null
 function renderRecList(){
  if(!recDialog)return
  const box=q('.rec-list',recDialog)
  const stopRep=q<HTMLButtonElement>('[data-stop-replay]',recDialog)
  stopRep.hidden=!s.replay.running
  if(!s.recordings.length){
   box.innerHTML='<div class="ext-plugin-empty">暂无录制文件<br>点击顶部「录制」开始持续录盘</div>'
   return
  }
  box.innerHTML=s.recordings.map(it=>`<div class="rec-row">
   <div class="rec-meta">
    <strong>${esc(it.filename)}${it.truncated_tail?' <span class="badge amber">尾部截断已恢复</span>':''}</strong>
    <small>${fmtBytes(it.size)} · ${it.total_samples} 点 · ${it.duration_s.toFixed(2)}s${it.gap_events?` · 缺口 ${it.gap_events}`:''}</small>
   </div>
   <div class="rec-acts">
    <button type="button" data-play1="${esc(it.filename)}">回放</button>
    <button type="button" data-play0="${esc(it.filename)}">极速</button>
    <button type="button" data-delrec="${esc(it.filename)}" class="danger-btn">${icon('Trash2',12)}</button>
   </div>
  </div>`).join('')
  box.querySelectorAll<HTMLButtonElement>('[data-play1]').forEach(b=>b.onclick=()=>send({cmd:'start_replay',filename:b.dataset.play1,speed:1}))
  box.querySelectorAll<HTMLButtonElement>('[data-play0]').forEach(b=>b.onclick=()=>send({cmd:'start_replay',filename:b.dataset.play0,speed:0}))
  box.querySelectorAll<HTMLButtonElement>('[data-delrec]').forEach(b=>b.onclick=()=>send({cmd:'delete_recording',filename:b.dataset.delrec!}))
 }
 function openRecManager(){
  send({cmd:'list_recordings'})
  const d=document.createElement('dialog')
  d.className='ws-dialog'
  d.innerHTML=`<form><h3>录制与回放管理 <span class="badge">.csrec</span></h3><p class="sdk-dir-hint">录制目录：${esc(s.recordingsDir||'~/.cortexscope/recordings')}</p><div class="rec-list"></div><div class="row end"><button type="button" data-start-demo class="primary">▶ 体验内置 FOC Demo</button><button type="button" data-stop-replay class="danger-btn" hidden>停止回放</button><button type="button" data-open-dir>打开目录</button><button type="button" data-refresh>刷新</button><button type="button" data-close>关闭</button></div></form>`
  document.body.append(d)
  recDialog=d
  d.onclose=()=>{recDialog=null;d.remove()}
  q('[data-close]',d).onclick=()=>d.close()
  q('[data-refresh]',d).onclick=()=>send({cmd:'list_recordings'})
  q('[data-open-dir]',d).onclick=()=>send({cmd:'open_recordings_dir'})
  q('[data-stop-replay]',d).onclick=()=>send({cmd:'stop_replay'})
  q('[data-start-demo]',d).onclick=()=>{d.close();emit('start-demo')}
  renderRecList()
  d.showModal()
 }
 bind(h,{
  play:()=>{if(!s.driver)throw Error('请先连接调试器');send(s.sampling?{cmd:'stop_sampling'}:{cmd:'start_sampling',rate:s.rate})},
  tile:()=>emit('tile'),
  clearPlugins:()=>emit('clear-plugins'),
  recBtn:()=>{if(s.replay.running){send({cmd:'stop_replay'});return}send(s.recording.running?{cmd:'stop_recording'}:{cmd:'start_recording',source:'all'})},
  recMgr:()=>openRecManager(),
  csv:()=>modal('导出 CSV',`<select name="type"${tipAttr('导出前会自动冻结当前环形缓冲区快照，防止采样线程覆盖正在写入的行。')}><option value="watch">Watch · SWD</option><option value="stream">RTT 高速流</option><option value="serial">串口 COM</option></select>`,d=>csv(d.type as 'watch'|'stream'|'serial'),'导出'),
  save:()=>openSaveWorkspaceModal(),
  load:()=>openWorkspaceManager(),
  helpBtn:()=>openHelpModal('start'),
  themeBtn:()=>toggleThemeMenu(),
 })

 let themeMenu:HTMLElement|null=null
 function closeThemeMenu(){
  if(themeMenu){themeMenu.remove();themeMenu=null}
  document.removeEventListener('pointerdown',onDocPointerDown,true)
  document.removeEventListener('keydown',onDocKeyDown)
 }
 function onDocPointerDown(e:PointerEvent){
  if(!themeMenu)return
  const tb=q('[data-id="themeBtn"]',h)
  if(themeMenu.contains(e.target as Node)||tb.contains(e.target as Node))return
  closeThemeMenu()
 }
 function onDocKeyDown(e:KeyboardEvent){
  if(e.key==='Escape')closeThemeMenu()
 }
 function toggleThemeMenu(){
  if(themeMenu){closeThemeMenu();return}
  const cur=getThemeId()
  const tb=q('[data-id="themeBtn"]',h)
  const rect=tb.getBoundingClientRect()
  const m=document.createElement('div')
  m.className='theme-menu'
  m.innerHTML=THEMES.map(t=>`<button type="button" class="theme-item${t.id===cur?' active':''}" data-theme-id="${t.id}"><span class="theme-swatches">${t.swatches.map(c=>`<i style="background:${c}"></i>`).join('')}</span><span class="theme-meta"><strong>${t.label}</strong><small>${t.desc}</small></span><span class="theme-check">${t.id===cur?icon('Check',13):''}</span></button>`).join('')
  m.style.top=Math.round(rect.bottom+6)+'px'
  m.style.right=Math.max(8,Math.round(window.innerWidth-rect.right))+'px'
  document.body.append(m)
  m.querySelectorAll<HTMLButtonElement>('[data-theme-id]').forEach(b=>{
   b.onclick=()=>{
    applyTheme(b.dataset.themeId as ThemeId)
    closeThemeMenu()
   }
  })
  themeMenu=m
  document.addEventListener('pointerdown',onDocPointerDown,true)
  document.addEventListener('keydown',onDocKeyDown)
 }

 // Subtle Easter Egg: clicking the brand mark 5 times within 2.5s opens secret credits
 let easterClicks=0
 let easterTimer=0
 function openEasterCredits(){
  const d=document.createElement('dialog')
  d.className='about-easter-dialog'
  d.innerHTML=`<form>
   <div class="easter-logo">${brandLogo(48,'hero-logo')}</div>
   <h3>CortexScope Studio <span class="badge">v3.4.10</span></h3>
   <p class="easter-tagline">20 kHz Zero-Drop · Forged across sleepless SWD nights</p>
   <div class="easter-credits">
    <div><span>Crafted by</span><strong>CrowieHuang &amp; Antigravity</strong></div>
    <div><span>Contact</span><a href="mailto:qiezibufu@gmail.com">qiezibufu@gmail.com</a></div>
    <div><span>License</span><span>Apache-2.0 · SDK/Snippets MIT</span></div>
   </div>
   <div class="row end"><button type="button" data-close class="primary">继续调试</button></div>
  </form>`
  document.body.append(d)
  d.onclose=()=>d.remove()
  q('[data-close]',d).onclick=()=>d.close()
  d.showModal()
 }
 q('#brand',h).addEventListener('click',()=>{
  easterClicks++
  if(easterTimer)window.clearTimeout(easterTimer)
  if(easterClicks>=5){
   easterClicks=0
   openEasterCredits()
   return
  }
  easterTimer=window.setTimeout(()=>{easterClicks=0;easterTimer=0},2500)
 })

 initWorkspaceExport()

 on('status',status)
 on('rate',updateRate)
 on('recording',()=>{updateRecBtn();renderRecList()})
 status()
 updateRecBtn()

 function desktop(){
  const api=window.pywebview!.api
  const isWinChrome=new URLSearchParams(location.search).get('chrome')==='win'
  const applyMaxState=(isMax:boolean)=>{
   document.body.classList.toggle('maximized',isMax)
  }
  document.body.classList.add('desktop')
  if(isWinChrome)document.body.classList.add('win-chrome')
  q('#win').hidden=true
  window.__onWindowState=applyMaxState
  api.is_maximized().then(applyMaxState)
  syncNativeChromeTheme()
 }

 if(window.pywebview)desktop()
 else window.addEventListener('pywebviewready',desktop)
}
