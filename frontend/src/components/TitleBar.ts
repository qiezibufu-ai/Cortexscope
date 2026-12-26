import {state as s,send,on,emit,specs} from '../core/store'
import {csv} from '../core/exportCsv'
import {btn,bind,q,icon,options,modal,input} from './ModalToast'

export function titleBar(){
 const h=q('header')
 h.innerHTML=`
  <div id="brand">
   <span class="brand-mark">${icon('Cpu',15)}</span>
   <span class="brand-name">CortexScope Studio</span>
   <small>v2.4</small>
  </div>
  <button id="conn" class="tb-chip" title="连接与流"></button>
  <i></i>
  <div class="run-widget" title="SWD 请求 / 实际采样率">
   <select aria-label="SWD 请求采样率">${options([20,50,100,200,500],50)}</select>
   <span id="rateActual" class="rate-readout muted">Hz</span>
   <button data-id="play" class="run-btn" title="开始采样"></button>
  </div>
  <button class="tb-chip" id="stream" title="高速数据流"></button>
  <b class="sep"></b>
  ${btn('tile','LayoutGrid','自动平铺','平铺')}
  ${btn('csv','Download','导出 CSV','CSV')}
  ${btn('save','Save','保存工作区')}
  ${btn('load','FolderOpen','加载工作区')}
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
   const tag=s.stream.startsWith('OpenOCD RTT')?'RTT':'Serial'
   const chTxt=s.streams.length?`${s.streams.length}ch`:'检测中…'
   const rateTxt=s.streamReqFs>0?`${Math.round(s.streamReqFs)}/${s.actualStreamHz} Hz`:`${s.actualStreamHz} Hz`
   stream.textContent=`${tag} · ${chTxt} · ${rateTxt}`
   const lagging=s.streamReqFs>0&&s.actualStreamHz>0&&s.actualStreamHz<s.streamReqFs*0.85
   stream.classList.toggle('amber',lagging)
   stream.classList.toggle('live',!lagging)
  }else{
   stream.textContent='Stream'
   stream.classList.remove('live','amber')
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

 q('#conn').onclick=q('#stream').onclick=()=>emit('connect')
 rate.onchange=()=>{s.rate=parseInt(rate.value);if(s.sampling)send({cmd:'start_sampling',rate:s.rate});updateRate()}
 bind(h,{
  play:()=>{if(!s.driver)throw Error('请先连接调试器');send(s.sampling?{cmd:'stop_sampling'}:{cmd:'start_sampling',rate:s.rate})},
  tile:()=>emit('tile'),
  csv:()=>modal('导出 CSV','<select name="type"><option>Watch</option><option>Stream</option></select>',d=>csv(d.type==='Stream'),'导出'),
  save:()=>workspace(true),
  load:()=>workspace(false),
 })

 function workspace(save:boolean){
  if(save){
   modal(
    '保存工作区',
    '<label>工作区名称<input required name="name" value="default"></label>',
    ({name})=>send({
     cmd:'save_workspace',
     name,
     payload:{
      schemaVersion:2,
      elfPath:s.elfPath||undefined,
      svdPath:s.svdPath||undefined,
      layout:s.layout,
      vars:specs(),
      height:q('#watch').offsetHeight,
      rate:s.rate,
      settings:s.settings,
     },
    }),
   )
  }else{
   send({cmd:'list_workspaces'})
   const listHtml=s.workspaces.length
    ?`<label>已存工作区<select name="name">${options(s.workspaces,s.workspaces[0])}</select></label>`
    :`<label>工作区名称<input required name="name" value="default"></label>`
   modal('加载工作区',listHtml,({name})=>send({cmd:'load_workspace',name}))
  }
 }

 on('status',status)
 on('rate',updateRate)
 status()

 function desktop(){
  const api=window.pywebview!.api
  const applyMaxState=(isMax:boolean)=>{
   document.body.classList.toggle('maximized',isMax)
  }
  document.body.classList.add('desktop')
  q('#win').hidden=true
  window.__onWindowState=applyMaxState
  api.is_maximized().then(applyMaxState)
 }

 if(window.pywebview)desktop()
 else window.addEventListener('pywebviewready',desktop)
}
