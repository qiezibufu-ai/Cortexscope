import {state as s,send,on,emit,specs} from '../core/store'
import {csv} from '../core/exportCsv'
import {btn,bind,q,icon,options,modal,input} from './ModalToast'

export function titleBar(){
 const h=q('header')
 h.innerHTML=`
  <div id="brand">
   <span class="brand-mark">${icon('Cpu',15)}</span>
   <span class="brand-name">CortexScope Studio</span>
   <small>v2</small>
  </div>
  <button id="conn" class="tb-chip" title="连接与流"></button>
  <i></i>
  <div class="run-widget">
   <select title="SWD 采样率">${options([20,50,100,200,500].map(n=>n+' Hz'),'50 Hz')}</select>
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
 const play=q('[data-id=play]',h)

 function status(){
  rate.value=s.rate+' Hz'
  const conn=q('#conn')
  const stream=q('#stream')
  conn.textContent=s.driver?(s.targetState?`${s.driver} · ${s.targetState}`:s.driver):(s.online?'未连接':'离线')
  conn.title=s.driver?s.mode:'连接与流'
  conn.classList.toggle('live',!!s.driver)
  conn.classList.toggle('halted',s.targetState==='halted')
  stream.textContent=s.stream?'Stream · '+s.streams.length:'Stream'
  stream.classList.toggle('live',!!s.stream)
  play.innerHTML=icon(s.sampling?'Square':'Play',13)
  play.title=s.sampling?'停止采样':'开始采样'
  play.classList.toggle('running',s.sampling)
 }

 q('#conn').onclick=q('#stream').onclick=()=>emit('connect')
 rate.onchange=()=>{s.rate=parseInt(rate.value);if(s.sampling)send({cmd:'start_sampling',rate:s.rate})}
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
