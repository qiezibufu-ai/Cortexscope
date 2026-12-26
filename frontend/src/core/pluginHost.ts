import {state as s,on,emit} from './store'
import {btn,bind,q,icon,drag} from '../components/ModalToast'
import type {Layout,PluginManifest,Instance,Config} from './types'
import {scope} from '../plugins/oscilloscope'
import {vector} from '../plugins/focVector'
import {xy} from '../plugins/xyPhasePlot'
import {fft} from '../plugins/fftSpectrum'
import {tuner} from '../plugins/liveTuner'
import {gauge} from '../plugins/gaugeMeter'

export const registry:PluginManifest[]=[scope,vector,xy,fft,tuner,gauge]
const stage=q('#stage'),dock=q('#dock')
const mounted=new Map<Layout,{instance:Instance;box:HTMLElement;destroy:()=>void}>()
let z=1
let dirty=true
let lastRenderedVer=-1
let lastGaugeTick=0

export function markDirty(){dirty=true}

function place(l:Layout){
 const box=mounted.get(l)!.box
 box.hidden=l.fold
 const {x,y,w,h}=l.max?{x:0,y:0,w:100,h:100}:l
 Object.assign(box.style,{left:x+'%',top:y+'%',width:w+'%',height:h+'%'})
 dirty=true
}
function tile(){
 const list=s.layout.filter(l=>!l.fold),n=list.length,cols=Math.ceil(Math.sqrt(n)),rows=Math.ceil(n/cols)
 list.forEach((l,i)=>{
  const special=n===3
  Object.assign(l,special?i===2?{x:68,y:0,w:32,h:100}:{x:0,y:i*52,w:68,h:i?48:52}:{x:i%cols*100/cols,y:Math.floor(i/cols)*100/rows,w:100/cols,h:100/rows},{max:false})
  place(l)
 })
 dirty=true
}
function mount(l:Layout){
 const m=registry.find(m=>m.kind===l.kind)!,box=document.createElement('section'),tab=document.createElement('button')
 box.className='window'
 box.innerHTML=`<div class="frame"><div class="bar">${icon(l.kind)}<strong>${m.title}</strong><i></i>${btn('fold','PanelRightClose','折叠至右侧')}${btn('max','Expand','最大化 / 还原')}${btn('remove','X','关闭插件')}</div><div class="content"></div><div class="resize"></div></div>`
 stage.append(box);tab.innerHTML=icon(l.kind);tab.title=m.title;dock.append(tab)
 const instance=m.create(q('.content',box),l.cfg)
 const observer=new ResizeObserver(()=>{instance.onResize();dirty=true})
 function destroy(){observer.disconnect();instance.onDestroy();box.remove();tab.remove();mounted.delete(l);dirty=true}
 mounted.set(l,{instance,box,destroy});instance.onInit();instance.onChannelsChanged();observer.observe(box)
 const front=()=>box.style.zIndex=String(++z)
 function fold(){tab.hidden=!l.fold;place(l);front()}
 function max(){l.max=!l.max;place(l);front()}
 tab.onclick=()=>{l.fold=false;fold()}
 bind(box,{fold:()=>{l.fold=true;fold()},max,remove:()=>{destroy();s.layout.splice(s.layout.indexOf(l),1);empty()}})
 const bar=q('.bar',box)
 box.addEventListener('pointerdown',front,true)
 bar.ondblclick=max
 function move(e:PointerEvent,resize:boolean){
  if(l.max||(e.target as Element).closest('button'))return
  const {x,y,w,h}=l
  drag(e,(dx,dy)=>{
   dx*=100/stage.clientWidth;dy*=100/stage.clientHeight
   if(resize){l.w=Math.min(100-x,Math.max(18,w+dx));l.h=Math.min(100-y,Math.max(17,h+dy))}
   else{l.x=Math.min(100-w,Math.max(0,x+dx));l.y=Math.min(100-h,Math.max(0,y+dy))}
   place(l)
  })
 }
 bar.onpointerdown=e=>move(e,false);q('.resize',box).onpointerdown=e=>move(e,true);fold()
 dirty=true
}
function empty(){q('#welcome').hidden=!!mounted.size;dirty=true}
export function openPlugin(kind:string,cfg:Config={}){
 const l={kind,cfg,x:0,y:0,w:100,h:100,max:false,fold:false};s.layout.push(l);mount(l);tile();empty()
}
export function host(){
 stage.innerHTML=`<div id="welcome"><div class="hero">${icon('Activity',34)}</div><small>CORTEXSCOPE　/　STUDIO v2.3</small><h2>开始调试</h2><p>连接 STM32 (DAPLink / OpenOCD) 并导入 ELF / SVD 开始实时调试</p>${btn('connect','PlugZap','连接 OpenOCD (DAPLink)','连接 OpenOCD (DAPLink)','primary')}<div class="row">${btn('elf','FileCode2','导入 ELF 镜像','导入 ELF 镜像')}${btn('scope','Plus','添加示波器','添加示波器')}</div></div>`
 bind(stage,{connect:()=>emit('connect'),elf:()=>emit('open-elf'),scope:()=>openPlugin('scope')})
 on('tile',tile)
 on('channels',()=>{mounted.forEach(x=>x.instance.onChannelsChanged());dirty=true})
 on('restore',()=>{mounted.forEach(x=>x.destroy());s.layout.forEach(mount);empty()})
 on('status',()=>{dirty=true})
 stage.addEventListener('pointerdown',()=>{dirty=true},true)
 stage.addEventListener('pointermove',e=>{if(e.buttons)dirty=true},true)
 stage.addEventListener('wheel',()=>{dirty=true},true)
 stage.addEventListener('change',()=>{dirty=true},true)
 stage.addEventListener('click',()=>{dirty=true},true)
 window.addEventListener('resize',()=>{dirty=true})
 function frame(){
  requestAnimationFrame(frame)
  const now=performance.now()
  const ver=s.dataVersion
  if(!dirty&&ver===lastRenderedVer){
   // Gauge needle damping finishes gracefully at low rate while data is idle
   let hasGauge=false
   mounted.forEach((_,l)=>{if(!l.fold&&l.kind==='gauge')hasGauge=true})
   if(!hasGauge||now-lastGaugeTick<60)return
   lastGaugeTick=now
  }
  dirty=false
  lastRenderedVer=ver
  mounted.forEach(({instance},l)=>{if(!l.fold)instance.onRender()})
 }
 frame()
}
