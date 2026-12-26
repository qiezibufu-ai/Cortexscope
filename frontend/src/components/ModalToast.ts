import {createElement,Activity,Boxes,Cpu,Cable,PanelsTopLeft,Play,Square,Save,FolderOpen,Download,Upload,Pencil,Check,LayoutGrid,Minus,Maximize2,X,Plus,Trash2,RefreshCw,RotateCcw,ChevronDown,ChevronRight,Terminal,Camera,Crosshair,SlidersHorizontal,ChartNoAxesColumn,Orbit,Gauge,AudioWaveform,PanelRightClose,Settings2,Search,Radio,PlugZap,Expand,FileCode2,Unplug,ArrowUpRight,PackageOpen} from 'lucide'
const glyphs={Activity,Boxes,Cpu,Cable,PanelsTopLeft,Play,Square,Save,FolderOpen,Download,Upload,Pencil,Check,LayoutGrid,Minus,Maximize2,X,Plus,Trash2,RefreshCw,RotateCcw,ChevronDown,ChevronRight,Terminal,Camera,Crosshair,SlidersHorizontal,fft:ChartNoAxesColumn,vector:Orbit,gauge:Gauge,scope:AudioWaveform,tuner:SlidersHorizontal,xy:Crosshair,PanelRightClose,Settings2,Search,Radio,PlugZap,Expand,FileCode2,Unplug,ArrowUpRight,PackageOpen}
export const icon=(name:string,size=15)=>{const el=createElement(glyphs[name as keyof typeof glyphs]);el.setAttribute('width',String(size));el.setAttribute('height',String(size));return el.outerHTML}
export const q=<T extends HTMLElement=HTMLElement>(s:string,r:ParentNode=document)=>r.querySelector<T>(s)!
export const input=(s:string,r?:ParentNode)=>q<HTMLInputElement>(s,r)
export const esc=(v:unknown)=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
export const btn=(id:string,g:string,title:string,label='',cl='')=>`<button data-id="${id}" title="${esc(title)}" class="${cl}">${icon(g)}${label}</button>`
export function bind(r:HTMLElement,actions:Record<string,()=>void>){for(const [key,fn] of Object.entries(actions))q(`[data-id="${key}"]`,r).onclick=fn}
export const options=(items:(number|string)[],selected:unknown='')=>items.map(i=>`<option ${String(i)===String(selected)?'selected':''}>${esc(i)}</option>`).join('')
export function toast(message:string,error=false){const el=document.createElement('div');el.className=error?'error':'';el.textContent=message;q('#alerts').append(el);setTimeout(()=>el.remove(),4200)}
export function modal(title:string,html:string,submit:(data:Record<string,string>)=>void,ok='确定'){
 const d=document.createElement('dialog');d.innerHTML=`<form><h3>${title}</h3>${html}<div class="row end"><button type="button">取消</button><button class="primary">${ok}</button></div></form>`
 document.body.append(d);d.onclose=()=>d.remove();q('button',d).onclick=()=>d.close()
 q<HTMLFormElement>('form',d).onsubmit=e=>{e.preventDefault();submit(Object.fromEntries(new FormData(e.currentTarget as HTMLFormElement)) as Record<string,string>);d.close()};d.showModal()
}
export const fmt=(n:number,d=3)=>Number.isFinite(n)?String(+n.toFixed(d)):'—'
export function drag(e:PointerEvent,move:(dx:number,dy:number)=>void,end?:()=>void){
 const el=e.currentTarget as HTMLElement;el.setPointerCapture(e.pointerId);el.onpointermove=a=>move(a.clientX-e.clientX,a.clientY-e.clientY);el.onlostpointercapture=()=>{el.onpointermove=null;end?.()}
}