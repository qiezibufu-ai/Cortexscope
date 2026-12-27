import {state as s,send,on,emit} from '../core/store'
import {csv} from '../core/exportCsv'
import {btn,bind,q,icon,options,modal,input} from './ModalToast'
import {brandLogo} from './BrandLogo'
import {openSaveWorkspaceModal,openWorkspaceManager,initWorkspaceExport} from './WorkspaceModal'

export function titleBar(){
 const h=q('header')
 h.innerHTML=`
  <div id="brand">
   <span class="brand-mark">${brandLogo(22,'tb-logo')}</span>
   <span class="brand-name">CortexScope Studio</span>
   <small>v2.9.1</small>
  </div>
  <button id="conn" class="tb-chip" title="连接与流"></button>
  <i></i>
  <div class="run-widget" title="SWD 请求 / 实际采样率">
   <select aria-label="SWD 请求采样率">${options([20,50,100,200,500],50)}</select>
   <span id="rateActual" class="rate-readout muted">Hz</span>
   <button data-id="play" class="run-btn" title="开始采样"></button>
  </div>
  <button class="tb-chip" id="stream" title="RTT 高速数据流"></button>
  <button class="tb-chip" id="serialChip" title="独立串口 (COM)"></button>
  <b class="sep"></b>
  ${btn('tile','LayoutGrid','自动平铺','平铺')}
  ${btn('csv','Download','导出 CSV','CSV')}
  ${btn('save','Save','保存工作区')}
  ${btn('load','FolderOpen','工作区管理（加载 / 导入 / 导出 / 删除）')}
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
   const chTxt=s.streams.length?`${s.streams.length}ch`:'检测中…'
   const rateTxt=s.streamReqFs>0?`${Math.round(s.streamReqFs)}/${s.actualStreamHz} Hz`:`${s.actualStreamHz} Hz`
   stream.textContent=`RTT · ${chTxt} · ${rateTxt}`
   const lagging=s.streamReqFs>0&&s.actualStreamHz>0&&s.actualStreamHz<s.streamReqFs*0.85
   stream.classList.toggle('amber',lagging)
   stream.classList.toggle('live',!lagging)
  }else{
   stream.textContent='RTT'
   stream.classList.remove('live','amber')
  }
  const ser=q('#serialChip',h)
  if(s.serial){
   ser.textContent=s.serialStreams.length?`${s.serial} · ${s.serialStreams.length}ch · ${s.actualSerialHz} Hz`:`${s.serial} · ${s.serialBaud}`
   ser.classList.add('live')
  }else{
   ser.textContent='COM'
   ser.classList.remove('live')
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
 bind(h,{
  play:()=>{if(!s.driver)throw Error('请先连接调试器');send(s.sampling?{cmd:'stop_sampling'}:{cmd:'start_sampling',rate:s.rate})},
  tile:()=>emit('tile'),
  csv:()=>modal('导出 CSV','<select name="type"><option value="watch">Watch (SWD)</option><option value="stream">Stream (RTT)</option><option value="serial">Serial (COM)</option></select>',d=>csv(d.type as 'watch'|'stream'|'serial'),'导出'),
  save:()=>openSaveWorkspaceModal(),
  load:()=>openWorkspaceManager(),
 })

 initWorkspaceExport()

 on('status',status)
 on('rate',updateRate)
 status()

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
 }

 if(window.pywebview)desktop()
 else window.addEventListener('pywebviewready',desktop)
}
