import {createElement,Activity,BookOpen,Boxes,Copy,Cpu,Cable,PanelsTopLeft,Play,Square,Save,FolderOpen,Download,Upload,Pencil,Check,LayoutGrid,Minus,Maximize2,X,Plus,Trash2,RefreshCw,RotateCcw,ChevronDown,ChevronRight,Terminal,Camera,Crosshair,SlidersHorizontal,ChartNoAxesColumn,Orbit,Gauge,AudioWaveform,PanelRightClose,Settings2,Search,Radio,PlugZap,Expand,FileCode2,Unplug,ArrowUpRight,PackageOpen,Palette} from 'lucide'
const glyphs={Activity,BookOpen,Boxes,Copy,Cpu,Cable,PanelsTopLeft,Play,Square,Save,FolderOpen,Download,Upload,Pencil,Check,LayoutGrid,Minus,Maximize2,X,Plus,Trash2,RefreshCw,RotateCcw,ChevronDown,ChevronRight,Terminal,Camera,Crosshair,SlidersHorizontal,monitor:Terminal,fft:ChartNoAxesColumn,vector:Orbit,gauge:Gauge,scope:AudioWaveform,tuner:SlidersHorizontal,xy:Crosshair,PanelRightClose,Settings2,Search,Radio,PlugZap,Expand,FileCode2,Unplug,ArrowUpRight,PackageOpen,Palette}
export const icon=(name:string,size=15)=>{const g=glyphs[name as keyof typeof glyphs]||Boxes;const el=createElement(g);el.setAttribute('width',String(size));el.setAttribute('height',String(size));return el.outerHTML}
export function sanitizeIconSvg(raw:string|undefined,size=15):string{
 if(!raw||typeof raw!=='string')return ''
 const trimmed=raw.trim()
 if(!trimmed.startsWith('<svg')||!trimmed.includes('</svg>'))return ''
 try{
  const doc=new DOMParser().parseFromString(trimmed,'image/svg+xml')
  const svg=doc.documentElement
  if(!svg||svg.tagName.toLowerCase()!=='svg'||doc.querySelector('parsererror'))return ''
  for(const bad of Array.from(svg.querySelectorAll('script,foreignObject,iframe,object,embed,style,link')))bad.remove()
  for(const el of [svg,...Array.from(svg.querySelectorAll('*'))]){
   for(const attr of Array.from(el.attributes)){
    const n=attr.name.toLowerCase()
    const v=attr.value.trim().toLowerCase()
    if(n.startsWith('on')||((n==='href'||n==='xlink:href')&&v.startsWith('javascript:')))el.removeAttribute(attr.name)
   }
  }
  svg.setAttribute('width',String(size))
  svg.setAttribute('height',String(size))
  return svg.outerHTML
 }catch{
  return ''
 }
}
export const pluginIcon=(m:{kind:string;iconSvg?:string},size=15)=>sanitizeIconSvg(m.iconSvg,size)||icon(m.kind,size)
export const q=<T extends HTMLElement=HTMLElement>(s:string,r:ParentNode=document)=>r.querySelector<T>(s)!
export const input=(s:string,r?:ParentNode)=>q<HTMLInputElement>(s,r)
export const esc=(v:unknown)=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
export const btn=(id:string,g:string,title:string,label='',cl='',tip='')=>`<button data-id="${id}"${tip?` data-tip="${esc(tip)}"`:title?` title="${esc(title)}"`:''} class="${cl}">${icon(g)}${label}</button>`
export const tipAttr=(text:string)=>text?` data-tip="${esc(text)}"`:''
export function initTooltips(){
 if(document.getElementById('jb-tip'))return
 const el=document.createElement('div')
 el.id='jb-tip'
 el.className='jb-tip'
 el.setAttribute('role','tooltip')
 const supportsPopover=typeof (el as HTMLElement&{showPopover?:()=>void}).showPopover==='function'
 if(supportsPopover)el.setAttribute('popover','manual')
 else el.hidden=true
 document.body.append(el)
 let timer=0
 let active:HTMLElement|null=null
 const hide=()=>{
  clearTimeout(timer);timer=0
  active=null
  el.classList.remove('show')
  if(supportsPopover){
   try{if(el.matches(':popover-open'))(el as HTMLElement&{hidePopover:()=>void}).hidePopover()}catch{}
  }else{
   el.hidden=true
  }
 }
 const position=(target:HTMLElement)=>{
  const r=target.getBoundingClientRect()
  const vw=window.innerWidth,vh=window.innerHeight
  const tw=el.offsetWidth,th=el.offsetHeight
  let left=r.left
  let top=r.bottom+7
  if(left+tw>vw-8)left=Math.max(8,vw-tw-8)
  if(left<8)left=8
  if(top+th>vh-8)top=r.top-th-7
  if(top<8)top=Math.max(8,Math.min(vh-th-8,r.bottom+7))
  el.style.left=Math.round(left)+'px'
  el.style.top=Math.round(top)+'px'
 }
 const show=(target:HTMLElement)=>{
  const text=target.dataset.tip?.trim()
  if(!text||!target.isConnected)return
  el.textContent=text
  if(supportsPopover){
   try{if(!el.matches(':popover-open'))(el as HTMLElement&{showPopover:()=>void}).showPopover()}catch{}
  }else{
   el.hidden=false
  }
  position(target)
  requestAnimationFrame(()=>{if(active===target)el.classList.add('show')})
 }
 const schedule=(target:HTMLElement)=>{
  if(active===target)return
  hide()
  if(!target.dataset.tip?.trim())return
  active=target
  timer=window.setTimeout(()=>{if(active===target)show(target)},200)
 }
 document.addEventListener('pointerover',e=>{
  const t=(e.target as Element|null)?.closest?.<HTMLElement>('[data-tip]')
  if(t)schedule(t)
 })
 document.addEventListener('pointerout',e=>{
  if(!active)return
  const rel=e.relatedTarget as Node|null
  if(rel&&active.contains(rel))return
  const from=(e.target as Element|null)?.closest?.<HTMLElement>('[data-tip]')
  if(from===active)hide()
 })
 document.addEventListener('focusin',e=>{
  const t=(e.target as Element|null)?.closest?.<HTMLElement>('[data-tip]')
  if(t&&t.matches(':focus-visible'))schedule(t)
 })
 document.addEventListener('focusout',()=>hide())
 document.addEventListener('pointerdown',()=>hide(),true)
 document.addEventListener('scroll',()=>hide(),true)
 window.addEventListener('resize',hide)
}
export function bind(r:HTMLElement,actions:Record<string,()=>void>){for(const [key,fn] of Object.entries(actions))q(`[data-id="${key}"]`,r).onclick=fn}
export const options=(items:(number|string)[],selected:unknown='')=>items.map(i=>`<option ${String(i)===String(selected)?'selected':''}>${esc(i)}</option>`).join('')
const toastTimers=new WeakMap<HTMLElement,number>()
export function toast(message:string,error=false){
 const box=q('#alerts')
 const key=(error?'E:':'I:')+message
 const existing=Array.from(box.children).find(n=>(n as HTMLElement).dataset.toastKey===key) as HTMLElement|undefined
 if(existing){
  const nextCount=Number(existing.dataset.count||'1')+1
  existing.dataset.count=String(nextCount)
  existing.textContent=`${message} (×${nextCount})`
  const prevTimer=toastTimers.get(existing)
  if(prevTimer)clearTimeout(prevTimer)
  toastTimers.set(existing,window.setTimeout(()=>existing.remove(),4200))
  return
 }
 while(box.children.length>=5){
  const oldest=box.firstElementChild as HTMLElement|null
  if(!oldest)break
  const oldTimer=toastTimers.get(oldest)
  if(oldTimer)clearTimeout(oldTimer)
  oldest.remove()
 }
 const el=document.createElement('div')
 el.className=error?'error':''
 el.dataset.toastKey=key
 el.dataset.count='1'
 el.textContent=message
 box.append(el)
 toastTimers.set(el,window.setTimeout(()=>el.remove(),4200))
}
export function modal(title:string,html:string,submit:(data:Record<string,string>)=>void,ok='确定'){
 const d=document.createElement('dialog');d.innerHTML=`<form><h3>${title}</h3>${html}<div class="row end"><button type="button">取消</button><button class="primary">${ok}</button></div></form>`
 document.body.append(d);d.onclose=()=>d.remove();q('button',d).onclick=()=>d.close()
 q<HTMLFormElement>('form',d).onsubmit=e=>{e.preventDefault();submit(Object.fromEntries(new FormData(e.currentTarget as HTMLFormElement)) as Record<string,string>);d.close()};d.showModal()
}
export const fmt=(n:number,d=3)=>Number.isFinite(n)?String(+n.toFixed(d)):'—'
export function drag(e:PointerEvent,move:(dx:number,dy:number)=>void,end?:()=>void){
 const el=e.currentTarget as HTMLElement;el.setPointerCapture(e.pointerId);el.onpointermove=a=>move(a.clientX-e.clientX,a.clientY-e.clientY);el.onlostpointercapture=()=>{el.onpointermove=null;end?.()}
}