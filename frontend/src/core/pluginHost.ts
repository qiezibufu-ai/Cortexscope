import {state as s,send,on,emit,log,syncRawPreview} from './store'
import {btn,bind,q,icon,pluginIcon,esc,toast} from '../components/ModalToast'
import {brandLogo} from '../components/BrandLogo'
import {openHelpModal} from '../components/HelpModal'
import {createPluginApi} from './pluginSdk'
import type {Layout,PluginManifest,Instance,Config,ExternalPluginError,UserPluginFile} from './types'
import {
 MIN_H,
 MIN_W,
 SNAP_PRESETS,
 applySeamResize,
 applySingleResize,
 detectEdgeSnap,
 findSeams,
 type EdgeSnapResult,
 type Rect,
 type ResizeDir,
 type Seam,
} from './windowSnap'
import {monitor} from '../plugins/rawMonitor'
import {scope} from '../plugins/oscilloscope'
import {vector} from '../plugins/focVector'
import {xy} from '../plugins/xyPhasePlot'
import {fft} from '../plugins/fftSpectrum'
import {tuner} from '../plugins/liveTuner'
import {gauge} from '../plugins/gaugeMeter'

export const registry:PluginManifest[]=[
 {...monitor,builtin:true},
 {...scope,builtin:true},
 {...vector,builtin:true},
 {...xy,builtin:true},
 {...fft,builtin:true},
 {...tuner,builtin:true},
 {...gauge,builtin:true,continuousRender:true},
]
export const builtinRegistry=registry
export let externalRegistry:PluginManifest[]=[]
export let externalErrors:ExternalPluginError[]=[]
export const allPlugins=():PluginManifest[]=>[...builtinRegistry,...externalRegistry]
export const getPlugin=(kind:string)=>allPlugins().find(m=>m.kind===kind)
const KIND_RE=/^[a-zA-Z0-9_-]{2,48}$/
let pluginApi=createPluginApi(()=>markDirty())
let syncSeq=0
const stage=q('#stage'),dock=q('#dock')
const mounted=new Map<Layout,{instance:Instance;box:HTMLElement;tab:HTMLButtonElement;destroy:()=>void}>()
const restoreRect=new WeakMap<Layout,Rect>()
const snapped=new WeakSet<Layout>()
const DEFAULT_FLOAT_W=58
const DEFAULT_FLOAT_H=62
const DIRS:ResizeDir[]=['n','s','e','w','ne','nw','se','sw']
const DRAG_THRESHOLD=5

let z=1
let dirty=true
let lastRenderedVer=-1
let lastGaugeTick=0

let seamsEl:HTMLElement
let previewEl:HTMLElement
let snapBarEl:HTMLElement
let flyoutEl:HTMLElement
let assistEl:HTMLElement

let activeSeams:Seam<Layout>[]=[]
let assistCleanup:(()=>void)|null=null
let flyoutOwner:Layout|null=null
let flyoutOpenTimer=0
let flyoutCloseTimer=0
let snapBarOpen=false
let snapBarRectCache:DOMRect|null=null
let snapBarRefreshTimer=0
let snapZoneCache:{el:HTMLElement;rect:DOMRect;presetId:string;slotIndex:number}[]=[]

function updateRawPreview(){
 let visible=false
 mounted.forEach((_,l)=>{if(l.kind==='monitor'&&!l.fold)visible=true})
 syncRawPreview(visible)
}

function refreshSnapBarCache(){
 if(!snapBarEl)return
 snapBarRectCache=snapBarEl.getBoundingClientRect()
 snapZoneCache=[]
 snapBarEl.querySelectorAll<HTMLElement>('.snap-zone').forEach(zEl=>{
  snapZoneCache.push({
   el:zEl,
   rect:zEl.getBoundingClientRect(),
   presetId:zEl.dataset.preset!,
   slotIndex:Number(zEl.dataset.slot),
  })
 })
}

export function markDirty(){dirty=true}

function rectCopy(r:Rect):Rect{
 return {x:r.x,y:r.y,w:r.w,h:r.h}
}

function clamp(v:number,min:number,max:number):number{
 return Math.max(min,Math.min(max,v))
}

function isFullStage(r:Rect):boolean{
 return r.w>=98&&r.h>=98
}

function isEdgeSnappedLayout(l:Layout):boolean{
 if(l.max||isFullStage(l))return true
 const eps=0.5
 const touchL=l.x<=eps
 const touchT=l.y<=eps
 const touchR=l.x+l.w>=100-eps
 const touchB=l.y+l.h>=100-eps
 return (touchT&&touchB&&(touchL||touchR))||(touchL&&touchR&&(touchT||touchB))
}

function saveRestoreRect(l:Layout,override?:Rect){
 const src=override??l
 if(!override&&(l.max||snapped.has(l)||isFullStage(l)))return
 const r={
  x:clamp(src.x,0,Math.max(0,100-src.w)),
  y:clamp(src.y,0,Math.max(0,100-src.h)),
  w:clamp(src.w,MIN_W,100),
  h:clamp(src.h,MIN_H,100),
 }
 if(r.w>=99.5&&r.h>=99.5)return
 restoreRect.set(l,r)
 l.restore=rectCopy(r)
}

function setSnapped(l:Layout,val:boolean){
 if(val){snapped.add(l);l.snapped=true}
 else{snapped.delete(l);l.snapped=false}
}

function getRestoreSize(l:Layout):{w:number;h:number}{
 const prev=restoreRect.get(l)||l.restore
 if(prev&&prev.w>=MIN_W&&prev.w<=100&&prev.h>=MIN_H&&prev.h<=100&&!(prev.w>=99.5&&prev.h>=99.5)){
  return {w:prev.w,h:prev.h}
 }
 return {w:DEFAULT_FLOAT_W,h:DEFAULT_FLOAT_H}
}

function getRestoreRect(l:Layout):Rect{
 const prev=restoreRect.get(l)||l.restore
 if(prev&&prev.w>=MIN_W&&prev.w<=100&&prev.h>=MIN_H&&prev.h<=100&&!(prev.w>=99.5&&prev.h>=99.5)){
  return {
   x:clamp(prev.x,0,Math.max(0,100-prev.w)),
   y:clamp(prev.y,0,Math.max(0,100-prev.h)),
   w:prev.w,
   h:prev.h,
  }
 }
 return {
  x:(100-DEFAULT_FLOAT_W)/2,
  y:(100-DEFAULT_FLOAT_H)/2,
  w:DEFAULT_FLOAT_W,
  h:DEFAULT_FLOAT_H,
 }
}

function place(l:Layout){
 const entry=mounted.get(l)
 if(!entry)return
 const {box}=entry
 box.hidden=l.fold
 box.classList.toggle('max',l.max)
 const {x,y,w,h}=l.max?{x:0,y:0,w:100,h:100}:l
 Object.assign(box.style,{left:x+'%',top:y+'%',width:w+'%',height:h+'%'})
 dirty=true
}

function animateSnap(l:Layout,fn:()=>void){
 const entry=mounted.get(l)
 if(!entry){fn();return}
 const {box}=entry
 box.classList.add('snapping')
 fn()
 place(l)
 window.setTimeout(()=>box.classList.remove('snapping'),190)
}

function showPreview(rect:Rect|null){
 if(!rect){
  previewEl.hidden=true
  return
 }
 previewEl.hidden=false
 Object.assign(previewEl.style,{
  left:rect.x+'%',
  top:rect.y+'%',
  width:rect.w+'%',
  height:rect.h+'%',
 })
}

function clearPresetHover(root:HTMLElement){
 root.querySelectorAll('.snap-zone.hovered').forEach(el=>el.classList.remove('hovered'))
}

function renderPresetGrid(container:HTMLElement,forBar:boolean){
 container.innerHTML=''
 for(const preset of SNAP_PRESETS){
  const card=document.createElement('div')
  card.className='snap-preset'
  card.title=preset.label
  card.dataset.preset=preset.id
  preset.slots.forEach((slot,idx)=>{
   const zone=document.createElement('div')
   zone.className='snap-zone'
   zone.dataset.preset=preset.id
   zone.dataset.slot=String(idx)
   Object.assign(zone.style,{
    left:slot.x+'%',
    top:slot.y+'%',
    width:slot.w+'%',
    height:slot.h+'%',
   })
   if(!forBar){
    zone.onpointerenter=()=>{
     clearPresetHover(flyoutEl)
     zone.classList.add('hovered')
     showPreview(slot)
    }
    zone.onpointerleave=()=>{
     zone.classList.remove('hovered')
     showPreview(null)
    }
    zone.onclick=e=>{
     e.stopPropagation()
     const owner=flyoutOwner
     closeFlyout(true)
     if(!owner)return
     applySnapToLayout(owner,slot,preset.id,idx,false)
    }
   }
   card.append(zone)
  })
  container.append(card)
 }
}

function setSnapBarVisible(visible:boolean){
 if(visible===snapBarOpen)return
 snapBarOpen=visible
 snapBarEl.classList.toggle('visible',visible)
 clearTimeout(snapBarRefreshTimer)
 if(visible){
  refreshSnapBarCache()
  // Refresh once after the 180ms slide-in transition finishes so cached rects match final coordinates
  snapBarRefreshTimer=window.setTimeout(()=>{if(snapBarOpen)refreshSnapBarCache()},210)
 }else{
  clearPresetHover(snapBarEl)
  snapBarRectCache=null
  snapZoneCache=[]
 }
}

function hitTestSnapBar(clientX:number,clientY:number):EdgeSnapResult|null{
 if(!snapZoneCache.length)refreshSnapBarCache()
 let hit:EdgeSnapResult|null=null
 for(const item of snapZoneCache){
  const r=item.rect
  const inside=clientX>=r.left&&clientX<=r.right&&clientY>=r.top&&clientY<=r.bottom
  item.el.classList.toggle('hovered',inside)
  if(inside&&!hit){
   const preset=SNAP_PRESETS.find(p=>p.id===item.presetId)
   if(preset&&preset.slots[item.slotIndex]){
    hit={rect:preset.slots[item.slotIndex],presetId:item.presetId,slotIndex:item.slotIndex}
   }
  }
 }
 return hit
}

function closeFlyout(immediate=false){
 clearTimeout(flyoutOpenTimer)
 clearTimeout(flyoutCloseTimer)
 flyoutOpenTimer=0
 const hide=()=>{
  flyoutEl.hidden=true
  flyoutOwner=null
  clearPresetHover(flyoutEl)
  showPreview(null)
 }
 if(immediate)hide()
 else flyoutCloseTimer=window.setTimeout(hide,200)
}

function openFlyout(l:Layout,anchor:HTMLElement){
 clearTimeout(flyoutCloseTimer)
 flyoutOwner=l
 flyoutEl.hidden=false
 const stageRect=stage.getBoundingClientRect()
 const btnRect=anchor.getBoundingClientRect()
 const fw=flyoutEl.offsetWidth||286
 const left=Math.max(8,Math.min(stageRect.width-fw-8,btnRect.right-stageRect.left-fw))
 const top=Math.max(8,btnRect.bottom-stageRect.top+6)
 Object.assign(flyoutEl.style,{left:left+'px',top:top+'px'})
}

function dismissAssist(){
 if(assistCleanup){
  assistCleanup()
  assistCleanup=null
 }
 assistEl.hidden=true
 assistEl.innerHTML=''
}

function summarizeWindow(l:Layout):string{
 if(l.fold)return '已折叠'
 const entry=mounted.get(l)
 if(!entry)return ''
 const lit=Array.from(entry.box.querySelectorAll('.chip.lit'))
  .slice(0,4)
  .map(el=>el.textContent?.trim()||'')
  .filter(Boolean)
 return lit.length?lit.join(' · '):'未选通道'
}

function bringFront(l:Layout){
 const entry=mounted.get(l)
 if(!entry)return
 if(z>7500){
  z=1
  const ordered=Array.from(mounted.values()).sort((a,b)=>(Number(a.box.style.zIndex)||0)-(Number(b.box.style.zIndex)||0))
  ordered.forEach(item=>{item.box.style.zIndex=String(++z)})
 }
 entry.box.style.zIndex=String(++z)
}

function applySnapToLayout(l:Layout,rect:Rect,presetId?:string,slotIndex?:number,maximize=false,restoreOverride?:Rect){
 dismissAssist()
 if(restoreOverride)saveRestoreRect(l,restoreOverride)
 else saveRestoreRect(l)
 const entry=mounted.get(l)
 if(maximize){
  setSnapped(l,false)
  animateSnap(l,()=>{
   l.fold=false
   l.max=true
  })
  if(entry)entry.tab.hidden=true
  bringFront(l)
  rebuildSeams()
  return
 }
 setSnapped(l,true)
 animateSnap(l,()=>{
  l.fold=false
  l.max=false
  Object.assign(l,rect)
 })
 if(entry)entry.tab.hidden=true
 bringFront(l)
 rebuildSeams()
 if(presetId!==undefined&&slotIndex!==undefined){
  startSnapAssist(presetId,slotIndex,l)
 }
}

function startSnapAssist(presetId:string,filledSlotIndex:number,placedLayout:Layout){
 dismissAssist()
 const preset=SNAP_PRESETS.find(p=>p.id===presetId)
 if(!preset)return
 const remainingSlots=preset.slots.filter((_,i)=>i!==filledSlotIndex)
 const placed=new Set<Layout>([placedLayout])

 const showNext=()=>{
  const slot=remainingSlots[0]
  if(!slot){dismissAssist();return}
  const candidates=s.layout.filter(w=>!placed.has(w))
  if(!candidates.length){dismissAssist();return}

  assistEl.hidden=false
  Object.assign(assistEl.style,{
   left:slot.x+'%',
   top:slot.y+'%',
   width:slot.w+'%',
   height:slot.h+'%',
  })
  assistEl.innerHTML=`
   <div class="sa-panel">
    <div class="sa-head">
     <strong>选择窗口填充此区域</strong>
     <button type="button" class="sa-new" title="在此区域新建示波器">${icon('Plus',13)}新建示波器</button>
     <button type="button" class="sa-close" title="关闭分屏助手">${icon('X',13)}</button>
    </div>
    <div class="sa-grid"></div>
   </div>`

  const grid=q('.sa-grid',assistEl)
  q('.sa-close',assistEl).onclick=()=>dismissAssist()
  q('.sa-new',assistEl).onclick=()=>{
   const created=openPluginInRect('scope',slot)
   placed.add(created)
   remainingSlots.shift()
   showNext()
  }

  for(const cand of candidates){
   const manifest=getPlugin(cand.kind)
   const card=document.createElement('button')
   card.type='button'
   card.className='sa-card'
   const sub=summarizeWindow(cand)
   card.innerHTML=`<span class="sa-ico">${manifest?pluginIcon(manifest,18):icon('Boxes',18)}</span><span class="sa-meta"><strong>${esc(manifest?.title||cand.kind)}</strong><small>${esc(sub)}</small></span>`
   card.onclick=()=>{
    saveRestoreRect(cand)
    setSnapped(cand,true)
    cand.fold=false
    cand.max=false
    const entry=mounted.get(cand)
    if(entry)entry.tab.hidden=true
    animateSnap(cand,()=>Object.assign(cand,slot))
    bringFront(cand)
    rebuildSeams()
    placed.add(cand)
    remainingSlots.shift()
    showNext()
   }
   grid.append(card)
  }
 }

 const onKey=(e:KeyboardEvent)=>{if(e.key==='Escape')dismissAssist()}
 const onDocDown=(e:PointerEvent)=>{
  if(!assistEl.contains(e.target as Node))dismissAssist()
 }
 window.addEventListener('keydown',onKey)
 document.addEventListener('pointerdown',onDocDown,true)
 assistCleanup=()=>{
  window.removeEventListener('keydown',onKey)
  document.removeEventListener('pointerdown',onDocDown,true)
 }
 showNext()
}

function rebuildSeams(){
 seamsEl.innerHTML=''
 activeSeams=findSeams(s.layout)
 for(const seam of activeSeams){
  const el=document.createElement('div')
  el.className=`stage-seam ${seam.axis}`
  el.innerHTML='<span class="seam-pill"></span>'
  if(seam.axis==='v'){
   Object.assign(el.style,{
    left:seam.pos+'%',
    top:`calc(${seam.start}% + 8px)`,
    height:`calc(${seam.end-seam.start}% - 16px)`,
   })
  }else{
   Object.assign(el.style,{
    top:seam.pos+'%',
    left:`calc(${seam.start}% + 8px)`,
    width:`calc(${seam.end-seam.start}% - 16px)`,
   })
  }

  el.onpointerdown=e=>{
   if(e.button!==0)return
   e.preventDefault()
   e.stopPropagation()
   dismissAssist()
   closeFlyout(true)

   const stageRect=stage.getBoundingClientRect()
   const affected=[...seam.before,...seam.after]
   const siblings=Array.from(seamsEl.children) as HTMLElement[]
   siblings.forEach(sib=>{if(sib!==el)sib.hidden=true})
   el.classList.add('active')
   affected.forEach(w=>mounted.get(w)?.box.classList.add('seam-resizing'))

   el.setPointerCapture(e.pointerId)
   el.onpointermove=ev=>{
    const pct=seam.axis==='v'
     ?(ev.clientX-stageRect.left)*100/stageRect.width
     :(ev.clientY-stageRect.top)*100/stageRect.height
    const nextPos=applySeamResize(seam,pct,activeSeams,!ev.altKey)
    if(seam.axis==='v')el.style.left=nextPos+'%'
    else el.style.top=nextPos+'%'
    affected.forEach(place)
   }
   const finish=()=>{
    el.onpointermove=null
    el.onpointerup=null
    el.onpointercancel=null
    el.onlostpointercapture=null
    el.classList.remove('active')
    affected.forEach(w=>mounted.get(w)?.box.classList.remove('seam-resizing'))
    rebuildSeams()
   }
   el.onpointerup=finish
   el.onpointercancel=finish
   el.onlostpointercapture=finish
  }

  seamsEl.append(el)
 }
}

function tile(){
 dismissAssist()
 closeFlyout(true)
 const list=s.layout.filter(l=>!l.fold),n=list.length,cols=Math.ceil(Math.sqrt(n)),rows=Math.ceil(n/cols)
 list.forEach((l,i)=>{
  const special=n===3
  saveRestoreRect(l)
  setSnapped(l,true)
  animateSnap(l,()=>{
   Object.assign(
    l,
    special
     ?i===2?{x:68,y:0,w:32,h:100}:{x:0,y:i*52,w:68,h:i?48:52}
     :{x:(i%cols)*100/cols,y:Math.floor(i/cols)*100/rows,w:100/cols,h:100/rows},
    {max:false},
   )
  })
 })
 rebuildSeams()
 dirty=true
}

function safeWrapInstance(kind:string,contentEl:HTMLElement,factory:()=>Partial<Instance>|Instance):Instance{
 let inner:Partial<Instance>|null=null
 let broken=false
 let logged=false
 const fail=(stageName:string,err:unknown)=>{
  broken=true
  const msg=err instanceof Error?(err.message||String(err)):String(err)
  if(!logged){logged=true;log(`[Plugin ${kind}] ${stageName} error: ${msg}`,0)}
  contentEl.innerHTML=`<div class="plugin-error"><strong>插件运行异常 · ${esc(kind)}</strong><small>${esc(stageName)}: ${esc(msg)}</small><button type="button" data-retry>重试</button></div>`
  const retryBtn=contentEl.querySelector<HTMLButtonElement>('[data-retry]')
  if(retryBtn){
   retryBtn.onclick=()=>{
    const prev=inner as Partial<Instance>|null
    try{prev?.onDestroy?.()}catch(e){log(`[Plugin ${kind}] onDestroy error: ${String(e)}`,0)}
    broken=false;logged=false;inner=null
    contentEl.replaceChildren()
    init()
    const inst=inner as Partial<Instance>|null
    try{inst?.onChannelsChanged?.()}catch(e){fail('onChannelsChanged',e)}
    dirty=true
   }
  }
 }
 const init=()=>{
  if(broken)return
  try{
   inner=factory()||{}
   inner.onInit?.()
  }catch(e){fail('onInit',e)}
 }
 return {
  onInit:init,
  onChannelsChanged(){
   if(broken||!inner)return
   try{inner.onChannelsChanged?.()}catch(e){fail('onChannelsChanged',e)}
  },
  onRender(){
   if(broken||!inner)return
   try{inner.onRender?.()}catch(e){fail('onRender',e)}
  },
  onResize(){
   if(broken||!inner)return
   try{inner.onResize?.()}catch(e){fail('onResize',e)}
  },
  onDestroy(){
   try{inner?.onDestroy?.()}catch(e){log(`[Plugin ${kind}] onDestroy error: ${String(e)}`,0)}
   inner=null
  },
 }
}

function missingInstance(kind:string,contentEl:HTMLElement):Instance{
 const render=()=>{
  contentEl.innerHTML=`<div class="plugin-missing">${icon('Boxes',24)}<strong>插件未安装：${esc(kind)}</strong><small>将对应 .js 文件放入 ~/.cortexscope/plugins/ 或在侧边栏「工作区插件」导入后点击重载。</small></div>`
 }
 return {onInit:render,onChannelsChanged(){},onRender(){},onResize(){},onDestroy(){contentEl.replaceChildren()}}
}

function mount(l:Layout){
 const m=getPlugin(l.kind)
 const box=document.createElement('section'),tab=document.createElement('button')
 box.className='window'
 const titleTxt=m?m.title:`缺失插件 · ${l.kind}`
 const icoHtml=m?pluginIcon(m,15):icon('Boxes',15)
 const handles=DIRS.map(d=>`<div class="rh rh-${d}" data-dir="${d}"></div>`).join('')
 box.innerHTML=`<div class="frame"><div class="bar">${icoHtml}<strong>${esc(titleTxt)}</strong><i></i>${btn('fold','PanelRightClose','折叠至右侧')}${btn('max','Expand','最大化 / 还原')}${btn('remove','X','关闭插件')}</div><div class="content"></div></div>${handles}`
 stage.append(box);tab.innerHTML=icoHtml;tab.title=titleTxt;dock.append(tab)
 const contentEl=q('.content',box)
 const instance=m
  ?(m.builtin?m.create(contentEl,l.cfg,pluginApi) as Instance:safeWrapInstance(l.kind,contentEl,()=>m.create(contentEl,l.cfg,pluginApi)))
  :missingInstance(l.kind,contentEl)
 let resizeRaf=0
 const observer=new ResizeObserver(()=>{
  if(resizeRaf)return
  resizeRaf=requestAnimationFrame(()=>{
   resizeRaf=0
   instance.onResize()
   dirty=true
  })
 })
 function destroy(){
  if(resizeRaf){cancelAnimationFrame(resizeRaf);resizeRaf=0}
  observer.disconnect()
  instance.onDestroy()
  box.remove()
  tab.remove()
  mounted.delete(l)
  updateRawPreview()
  dirty=true
 }
 mounted.set(l,{instance,box,tab,destroy})
 instance.onInit()
 instance.onChannelsChanged()
 observer.observe(box)
 updateRawPreview()

 const front=()=>bringFront(l)
 function fold(){
  dismissAssist()
  closeFlyout(true)
  tab.hidden=!l.fold
  place(l)
  front()
  rebuildSeams()
  updateRawPreview()
 }
 function max(){
  dismissAssist()
  closeFlyout(true)
  if(l.max||isFullStage(l)){
   const prev=getRestoreRect(l)
   setSnapped(l,false)
   animateSnap(l,()=>{
    l.max=false
    Object.assign(l,prev)
   })
  }else{
   saveRestoreRect(l)
   setSnapped(l,false)
   animateSnap(l,()=>{l.max=true})
  }
  front()
  rebuildSeams()
 }
 tab.onclick=()=>{l.fold=false;fold()}
 bind(box,{
  fold:()=>{l.fold=true;fold()},
  max,
  remove:()=>{
   dismissAssist()
   closeFlyout(true)
   destroy()
   const idx=s.layout.indexOf(l)
   if(idx!==-1)s.layout.splice(idx,1)
   empty()
   if(s.layout.some(w=>!w.fold))tile()
   else rebuildSeams()
  },
 })

 const maxBtn=q('[data-id="max"]',box)
 maxBtn.onpointerenter=()=>{
  clearTimeout(flyoutCloseTimer)
  clearTimeout(flyoutOpenTimer)
  flyoutOpenTimer=window.setTimeout(()=>openFlyout(l,maxBtn),300)
 }
 maxBtn.onpointerleave=()=>closeFlyout(false)

 const bar=q('.bar',box)
 box.addEventListener('pointerdown',front,true)
 bar.ondblclick=e=>{
  if((e.target as Element).closest('button'))return
  max()
 }

 bar.onpointerdown=e=>{
  if(e.button!==0||(e.target as Element).closest('button'))return
  dismissAssist()
  closeFlyout(true)
  const startClientX=e.clientX
  const startClientY=e.clientY
  const stageRect=stage.getBoundingClientRect()
  if(stageRect.width<=0||stageRect.height<=0)return
  const boxRect=box.getBoundingClientRect()
  const shouldTearOff=l.max||snapped.has(l)||isFullStage(l)||l.w>=98||l.h>=98
  const dragStartFloating=(!shouldTearOff&&!(l.w>=99.5&&l.h>=99.5))?rectCopy(l):undefined
  let dragging=false
  let startX=l.x
  let startY=l.y
  let originX=l.x
  let originY=l.y
  let lastClientX=startClientX
  let lastClientY=startClientY
  let dragRaf=0
  let snapTarget:EdgeSnapResult|null=null

  const applyDragFrame=()=>{
   dragRaf=0
   const dxPx=lastClientX-startClientX
   const dyPx=lastClientY-startClientY
   if(!dragging){
    if(Math.hypot(dxPx,dyPx)<DRAG_THRESHOLD)return
    dragging=true
    box.classList.add('dragging')
    if(shouldTearOff){
     const {w,h}=getRestoreSize(l)
     const grabRatioX=clamp((startClientX-boxRect.left)/Math.max(1,boxRect.width),0.12,0.88)
     const grabOffsetYPct=clamp((startClientY-boxRect.top)*100/stageRect.height,0.5,5)
     l.max=false
     setSnapped(l,false)
     l.w=w
     l.h=h
     startX=clamp((startClientX-stageRect.left)*100/stageRect.width-w*grabRatioX,0,100-w)
     startY=clamp((startClientY-stageRect.top)*100/stageRect.height-grabOffsetYPct,0,100-h)
     l.x=startX
     l.y=startY
     place(l)
    }
    originX=l.x
    originY=l.y
   }

   const dxPct=dxPx*100/stageRect.width
   const dyPct=dyPx*100/stageRect.height
   const relX=lastClientX-stageRect.left
   const relY=lastClientY-stageRect.top
   const nextX=clamp(startX+dxPct,-l.w+15,85)
   const nextY=clamp(startY+dyPct,0,94)
   l.x=nextX
   l.y=nextY
   // Move via GPU-composited translate3d to avoid per-frame layout/canvas reflow
   const tx=(nextX-originX)*stageRect.width/100
   const ty=(nextY-originY)*stageRect.height/100
   box.style.transform=`translate3d(${tx}px,${ty}px,0)`

   const inCenterX=relX>=stageRect.width*0.2&&relX<=stageRect.width*0.8
   const inCenterTrigger=relY<=44&&inCenterX
   const barRect=snapBarRectCache
   const keepBarOpen=snapBarOpen&&relY<=108&&(!barRect||(lastClientX>=barRect.left-36&&lastClientX<=barRect.right+36))
   setSnapBarVisible(inCenterTrigger||keepBarOpen)

   if(relY<=14){
    clearPresetHover(snapBarEl)
    snapTarget=detectEdgeSnap(relX,relY,stageRect.width,stageRect.height,false)
   }else{
    snapTarget=snapBarOpen?hitTestSnapBar(lastClientX,lastClientY):null
    if(!snapTarget){
     const curBar=snapBarRectCache
     const pointerInsideSnapBar=snapBarOpen&&!!curBar&&lastClientX>=curBar.left&&lastClientX<=curBar.right&&lastClientY>=curBar.top&&lastClientY<=curBar.bottom
     snapTarget=detectEdgeSnap(relX,relY,stageRect.width,stageRect.height,pointerInsideSnapBar)
    }
   }

   showPreview(snapTarget?snapTarget.rect:null)
   box.classList.toggle('snap-ready',!!snapTarget)
  }

  bar.setPointerCapture(e.pointerId)
  bar.onpointermove=ev=>{
   lastClientX=ev.clientX
   lastClientY=ev.clientY
   if(!dragRaf)dragRaf=requestAnimationFrame(applyDragFrame)
  }

  const finish=(commit:boolean)=>{
   if(dragRaf){cancelAnimationFrame(dragRaf);dragRaf=0}
   bar.onpointermove=null
   bar.onpointerup=null
   bar.onpointercancel=null
   bar.onlostpointercapture=null
   box.style.transform=''
   box.classList.remove('dragging','snap-ready')
   setSnapBarVisible(false)
   showPreview(null)
   if(dragging){
    if(commit&&snapTarget){
     applySnapToLayout(l,snapTarget.rect,snapTarget.presetId,snapTarget.slotIndex,!!snapTarget.maximize,dragStartFloating)
    }else{
     l.x=clamp(l.x,0,Math.max(0,100-l.w))
     l.y=clamp(l.y,0,Math.max(0,100-l.h))
     place(l)
     setSnapped(l,false)
     saveRestoreRect(l)
     rebuildSeams()
    }
   }
  }
  bar.onpointerup=()=>finish(true)
  bar.onpointercancel=()=>finish(false)
  bar.onlostpointercapture=()=>finish(false)
 }

 box.querySelectorAll<HTMLElement>('.rh').forEach(rh=>{
  const dir=rh.dataset.dir as ResizeDir
  rh.onpointerdown=e=>{
   if(e.button!==0||l.max)return
   e.preventDefault()
   e.stopPropagation()
   dismissAssist()
   closeFlyout(true)
   const stageRect=stage.getBoundingClientRect()
   const startClientX=e.clientX
   const startClientY=e.clientY
   const startRect=rectCopy(l)
   const peers=s.layout.filter(w=>w!==l&&!w.fold&&!w.max).map(rectCopy)

   rh.setPointerCapture(e.pointerId)
   rh.onpointermove=ev=>{
    const dxPct=(ev.clientX-startClientX)*100/stageRect.width
    const dyPct=(ev.clientY-startClientY)*100/stageRect.height
    const next=applySingleResize(startRect,dir,dxPct,dyPct,peers,!ev.altKey)
    Object.assign(l,next)
    place(l)
   }
   const finish=()=>{
    rh.onpointermove=null
    rh.onpointerup=null
    rh.onpointercancel=null
    rh.onlostpointercapture=null
    if(!(l.w>=99.5&&l.h>=99.5)){
     setSnapped(l,false)
     saveRestoreRect(l)
    }
    rebuildSeams()
   }
   rh.onpointerup=finish
   rh.onpointercancel=finish
   rh.onlostpointercapture=finish
  }
 })

 tab.hidden=!l.fold
 place(l)
 front()
 dirty=true
}

function empty(){q('#welcome').hidden=!!mounted.size;dirty=true}

function openPluginInRect(kind:string,rect:Rect,cfg:Config={}):Layout{
 const l:Layout={kind,cfg,...rect,max:false,fold:false,snapped:true}
 setSnapped(l,true)
 s.layout.push(l)
 mount(l)
 empty()
 rebuildSeams()
 return l
}

export function openPlugin(kind:string,cfg:Config={}){
 dismissAssist()
 closeFlyout(true)
 const l:Layout={kind,cfg,x:0,y:0,w:100,h:100,max:false,fold:false}
 s.layout.push(l)
 mount(l)
 tile()
 empty()
}

export async function syncExternalPlugins(items:UserPluginFile[]){
 const mySeq=++syncSeq
 const builtinKinds=new Set(builtinRegistry.map(m=>m.kind))
 const prevByKind=new Map(externalRegistry.map(m=>[m.kind,m]))
 const nextList:PluginManifest[]=[]
 const nextErrors:ExternalPluginError[]=[]
 const seenKinds=new Set<string>()

 for(const item of items){
  try{
   const mod=await import(/* @vite-ignore */ item.url)
   const raw=mod?.default
   if(!raw||typeof raw!=='object')throw new Error('缺少 export default 插件清单对象')
   const kind=String(raw.kind||'').trim()
   if(!KIND_RE.test(kind))throw new Error(`kind 无效 (${kind||'空'})，需匹配 /^[a-zA-Z0-9_-]{2,48}$/`)
   if(builtinKinds.has(kind))throw new Error(`kind "${kind}" 与内置插件冲突`)
   if(seenKinds.has(kind))throw new Error(`kind "${kind}" 与其他外部插件重复`)
   const title=String(raw.title||'').trim()
   if(!title)throw new Error('缺少插件标题 title')
   if(typeof raw.create!=='function')throw new Error('缺少 create(root, cfg, api) 函数')
   seenKinds.add(kind)
   nextList.push({
    kind,
    title,
    description:String(raw.description||'外部插件'),
    version:raw.version?String(raw.version):undefined,
    author:raw.author?String(raw.author):undefined,
    iconSvg:typeof raw.iconSvg==='string'?raw.iconSvg:undefined,
    continuousRender:!!raw.continuousRender,
    builtin:false,
    sourceFile:item.filename,
    sourceUrl:item.url,
    create:raw.create.bind(raw),
   })
  }catch(e){
   const msg=e instanceof Error?(e.message||String(e)):String(e)
   nextErrors.push({filename:item.filename,error:msg})
   log(`[Plugin Load] ${item.filename}: ${msg}`,0)
  }
 }

 if(mySeq!==syncSeq)return
 externalRegistry=nextList
 externalErrors=nextErrors
 const nextByKind=new Map(externalRegistry.map(m=>[m.kind,m]))

 // Hot-remount updated external plugins, upgrade placeholders, downgrade deleted plugins
 for(const l of [...s.layout]){
  if(builtinKinds.has(l.kind))continue
  const prev=prevByKind.get(l.kind)
  const next=nextByKind.get(l.kind)
  if(prev?.sourceUrl!==next?.sourceUrl){
   const old=mounted.get(l)
   if(old)old.destroy()
   mount(l)
  }
 }
 dirty=true
 emit('plugins-registry')
}

function clearPlugins(){
 dismissAssist()
 closeFlyout(true)
 const count=s.layout.length
 if(!count)return
 mounted.forEach(x=>x.destroy())
 s.layout.length=0
 empty()
 rebuildSeams()
 toast(`已清空 ${count} 个工作区插件`)
}

function startDemoPreset(){
 dismissAssist()
 closeFlyout(true)
 if(!s.layout.length){
  openPluginInRect('scope',{x:0,y:0,w:58,h:100},{span:'50ms',mode:'Auto',src:'ST1',level:'0',traces:'ST1,ST2,ST3'})
  openPluginInRect('vector',{x:58,y:0,w:42,h:55},{u:'ST1',v:'ST2',w:'ST3',theta:'ST4',thetaUnit:'deg',scaleMode:'Fixed',base:'5',smooth:'1',trailMs:'15'})
  openPluginInRect('fft',{x:58,y:55,w:42,h:45},{src:'ST1',size:'4096',scale:'dB',pp:'7'})
 }
 send({cmd:'start_replay',demo:true,speed:1,loop:true})
}

export function host(){
 pluginApi=createPluginApi(markDirty)
 stage.innerHTML=`
  <div id="welcome"><div class="hero">${brandLogo(60,'hero-logo')}</div><small>CORTEXSCOPE　/　STUDIO v3.4.10</small><h2>开始调试</h2><p>用你手边的调试器，免 OpenOCD 把 STM32 内部变量与 20 kHz 高速 RTT 数据变成可分析波形</p><div class="welcome-grid">${btn('demo','Play','','无硬件体验 Demo','primary','一键循环回放内置 STM32F411 4 通道 20 kHz FOC + 200 Hz Watch 示例数据，无需连接任何硬件')}${btn('connect','PlugZap','','连接调试器','','支持 CMSIS-DAP v2 原生直驱（免 OpenOCD，20 kHz+ RTT）、ST-Link / OpenOCD、J-Link 原生 DLL 与高速串口')}${btn('elf','FileCode2','','导入 ELF 镜像','','解析 ELF / AXF 符号表与 DWARF 结构体类型')}${btn('scope','Plus','','添加示波器','','在工作区新增一个多通道实时示波器窗口')}</div><button type="button" data-id="welcomeDocs" class="welcome-doc-link">查看内置使用文档与 RTT 接入源码 →</button></div>
  <div class="stage-seams"></div>
  <div class="snap-preview" hidden></div>
  <div class="snap-bar"></div>
  <div class="snap-flyout" hidden></div>
  <div class="snap-assist" hidden></div>`

 seamsEl=q('.stage-seams',stage)
 previewEl=q('.snap-preview',stage)
 snapBarEl=q('.snap-bar',stage)
 flyoutEl=q('.snap-flyout',stage)
 assistEl=q('.snap-assist',stage)

 renderPresetGrid(snapBarEl,true)
 renderPresetGrid(flyoutEl,false)

 flyoutEl.onpointerenter=()=>clearTimeout(flyoutCloseTimer)
 flyoutEl.onpointerleave=()=>closeFlyout(false)

 bind(stage,{demo:startDemoPreset,connect:()=>emit('connect'),elf:()=>emit('open-elf'),scope:()=>openPlugin('scope'),welcomeDocs:()=>openHelpModal('rtt')})
 on('start-demo',startDemoPreset)
 on('tile',tile)
 on('clear-plugins',clearPlugins)
 on('sync-raw-preview',updateRawPreview)
 on('channels',()=>{mounted.forEach(x=>x.instance.onChannelsChanged());dirty=true})
 on('plugins-files',()=>{void syncExternalPlugins(s.userPlugins)})
 on('restore',()=>{
  dismissAssist()
  closeFlyout(true)
  mounted.forEach(x=>x.destroy())
  s.layout.forEach(l=>{
   if(l.restore){
    restoreRect.set(l,rectCopy(l.restore))
   }
   const isSnap=l.snapped!==undefined?l.snapped:(!l.max&&isEdgeSnappedLayout(l))
   if(isSnap){
    setSnapped(l,true)
   }else{
    setSnapped(l,false)
    if(!l.max&&!isFullStage(l))saveRestoreRect(l)
   }
   mount(l)
  })
  empty()
  rebuildSeams()
  updateRawPreview()
 })
 on('status',()=>{dirty=true})
 on('theme',()=>{dirty=true})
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
   let hasLiveAnim=false,hasCont=false
   mounted.forEach((_,l)=>{
    if(l.fold)return
    if(l.kind==='scope'||l.kind==='vector')hasLiveAnim=true
    else if(getPlugin(l.kind)?.continuousRender)hasCont=true
   })
   const liveAnim=hasLiveAnim&&(s.sampling||!!s.stream||!!s.serial)
   if(!liveAnim){
    // Plugins with continuousRender (e.g. damped gauge) animate smoothly at low rate while idle
    if(!hasCont||now-lastGaugeTick<60)return
    lastGaugeTick=now
   }
  }
  dirty=false
  lastRenderedVer=ver
  mounted.forEach(({instance},l)=>{if(!l.fold)instance.onRender()})
 }
 frame()
}
