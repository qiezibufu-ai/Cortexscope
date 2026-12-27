import {channels,find} from '../core/store'
import {themeColors} from '../core/theme'
import type {Config,Instance} from '../core/types'
import {q,esc,options} from '../components/ModalToast'
export const tau=Math.PI*2
export type Ctx=CanvasRenderingContext2D
export function line(c:Ctx,color:string,x:number,y:number,X:number,Y:number,width=1){
 c.beginPath();c.strokeStyle=color;c.lineWidth=width;c.moveTo(x,y);c.lineTo(X,Y);c.stroke()
}
export function text(c:Ctx,t:string,x:number,y:number,color=themeColors.textMuted,align:CanvasTextAlign='left',size=11){
 c.fillStyle=color;c.textAlign=align;c.font=size+'px "JetBrains Mono", Consolas, monospace';c.fillText(t,x,y)
}
export function grid(c:Ctx,w:number,h:number){
 c.beginPath();c.strokeStyle=themeColors.grid;c.lineWidth=1
 for(let i=1;i<10;i++){const x=Math.round(w*i/10)+.5;c.moveTo(x,0);c.lineTo(x,h)}
 for(let i=1;i<8;i++){if(i===4)continue;const y=Math.round(h*i/8)+.5;c.moveTo(0,y);c.lineTo(w,y)}
 c.stroke()
 line(c,themeColors.gridMid,0,Math.round(h/2)+.5,w,Math.round(h/2)+.5)
}
const IS_LINUX_WEBKIT=typeof navigator!=='undefined'&&/Linux/.test(navigator.userAgent)&&/AppleWebKit/.test(navigator.userAgent)&&!/Chrome|Chromium|Edg/.test(navigator.userAgent)
const targetDpr=()=>IS_LINUX_WEBKIT?1:Math.min(devicePixelRatio||1,2)
export function chart(root:HTMLElement,cfg:Config){
 root.innerHTML='<div class="tools"></div><canvas></canvas>'
 const tools=q('.tools',root),canvas=q<HTMLCanvasElement>('canvas',root),c=(canvas.getContext('2d',{alpha:false})||canvas.getContext('2d'))!
 let w=0,h=0,ratio=0
 function resize(){w=canvas.clientWidth;h=canvas.clientHeight;ratio=targetDpr();canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);c.setTransform(ratio,0,0,ratio,0,0)}
 function pick(key:string,index=0,label='',optional=false){
 const all=channels()
 if(!cfg[key]&&(!optional||cfg[key]===undefined)&&all[index])cfg[key]=all[index].chId
 return `<label>${label}<select title="${label||'通道'}" name="${key}">${optional?'<option value="">—</option>':''}${!find(cfg[key])&&cfg[key]?`<option selected disabled>${esc(cfg[key])} · 等待</option>`:''}${all.map(a=>`<option value="${a.chId}" ${cfg[key]===a.chId?'selected':''}>${a.chId} · ${esc(a.name)}</option>`).join('')}</select></label>`
 }
 const select=(k:string,values:(number|string)[])=>`<select name="${k}" title="${k}">${options(values,cfg[k])}</select>`
 const field=(key:string,label:string,value:number|string)=>`<label>${label}<input title="${label}" name="${key}" type="${typeof value==='number'?'number':'text'}" step="any" value="${esc(cfg[key]??value)}"></label>`
 function life(setup:()=>void,draw:(c:Ctx,w:number,h:number)=>void,change:(key:string)=>void=()=>{}):Instance{
 tools.onchange=e=>{const a=e.target as HTMLInputElement;if(a.name){cfg[a.name]=a.value;change(a.name)}}
 return {onInit:resize,onChannelsChanged:setup,onResize:resize,onRender(){if(ratio!==targetDpr())resize();if(!w||!h)return
 c.fillStyle=themeColors.bg;c.fillRect(0,0,w,h);c.save();draw(c,w,h);c.restore()
 },onDestroy(){root.replaceChildren()}}
 }
 return {tools,canvas,pick,field,select,life}
}
export function trail(c:Ctx,points:number[][],color:string){
 for(let j=0;j<16;j++){c.globalAlpha=(j+1)/16;c.beginPath();c.strokeStyle=color;c.lineWidth=1.7
 for(let i=Math.floor(j*points.length/16);i<points.length&&i<=Math.floor((j+1)*points.length/16);i++)c.lineTo(points[i][0],points[i][1])
 c.stroke()}c.globalAlpha=1
}