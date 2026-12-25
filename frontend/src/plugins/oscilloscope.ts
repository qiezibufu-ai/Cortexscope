import type {PluginManifest,StreamChannel} from '../core/types'
import {find,channels} from '../core/store'
import {Trigger} from '../core/trigger'
import {RingBuffer} from '../core/ringBuffer'
import {snapshot} from '../core/exportCsv'
import {btn,bind,q,drag,fmt,esc} from '../components/ModalToast'
import {chart,line,grid,text} from './common'
export const scope:PluginManifest={kind:'scope',title:'Oscilloscope · 示波器',description:'多通道波形、边沿触发与双游标',create(root,p){
 const {tools,canvas,life,pick,field,select}=chart(root,p),tr=new Trigger()
 p.span??='50ms';p.mode??='Auto';p.edge??='Rising';p.level??='0';p.hyst??='0';p.pre??='30'
 let traces:StreamChannel[]=[],frozen:StreamChannel[]|undefined,windowStart=0,span=.05,range=1,mid=0,hold=false,statusEl:HTMLElement|null=null
 const cursors=[.25,.7,.35,.75],timeline=document.createElement('div')
 timeline.className='timeline';timeline.innerHTML='<div><b></b><b></b><b></b></div>';root.append(timeline)
 const strip=q('div',timeline)
 const base=()=>find(p.src)?.buf
 function reset(){tr.rearm(base());hold=false;frozen=undefined}
 function setup(){
 const all=channels()
 if(p.traces===undefined&&all.length)p.traces=all.slice(0,3).map(c=>c.chId).join(',')
 const selected=new Set((p.traces||'').split(',').filter(Boolean))
 traces=all.filter(c=>selected.has(c.chId))
 tools.innerHTML=`<div class="row scope-ch-row"><div class="chip-strip">${all.map(c=>`<button class="chip ${traces.includes(c)?'lit':''}" style="--ch:${c.color}" title="${c.chId} · ${esc(c.name)}" data-ch="${c.chId}">${c.chId} ${esc(c.name.replace(/^foc\./,''))}</button>`).join('')}</div><div class="scope-acts">${select('span',['5ms','20ms','50ms','200ms','1s','5s','30s'])}${btn('auto','Expand','恢复自动 Y 轴','AutoSet')}${btn('cursor','Crosshair','A/B 游标','',p.cursor==='1'?'active':'')}${btn('snap','Camera','导出 PNG')}</div></div><div class="row trig-row"><small>TRIG</small>${select('mode',['Auto','Normal','Single'])}${select('edge',['Rising','Falling'])}${pick('src')}${field('level','电平',0)}${field('hyst','迟滞',0)}${field('pre','前置%',30)}${btn('arm','RefreshCw','重置触发并返回实时窗口','Rearm')}<small class="status"></small></div>`
 statusEl=q('.status',tools)
 tools.querySelectorAll<HTMLButtonElement>('[data-ch]').forEach(b=>b.onclick=()=>{const id=b.dataset.ch!,set=new Set((p.traces||'').split(',').filter(Boolean));if(set.has(id))set.delete(id);else set.add(id);p.traces=[...set].join(',');reset();setup()})
 bind(tools,{auto:()=>{delete p.range;delete p.mid},cursor:()=>{p.cursor=p.cursor==='1'?'0':'1';setup()},snap:()=>snapshot(canvas),arm:reset})
 }
 canvas.onwheel=e=>{e.preventDefault();p.range=String(Math.max(1e-12,range*(e.deltaY>0?1.18:.85)));p.mid=String(mid)}
 canvas.onpointerdown=e=>{
 const w=canvas.clientWidth,h=canvas.clientHeight,m=mid,idx=cursors.findIndex((a,i)=>Math.abs(a*(i<2?w:h)-(i<2?e.offsetX:e.offsetY))<9),old=cursors[idx]
 drag(e,(x,y)=>{if(p.cursor==='1'&&idx>=0)cursors[idx]=Math.max(0,Math.min(1,old+(idx<2?x/w:y/h)));else{p.range=String(range);p.mid=String(m+y*2*range/h)}})
 }
 timeline.onpointerdown=e=>{
 const b=base();if(!b?.count)return
 const first=b.time(b.first),last=b.time(),duration=last-first,a=windowStart,end=a+span,part=Array.from(strip.children).indexOf(e.target as Element)
 hold=true;frozen=undefined
 drag(e,dx=>{const delta=dx*duration/timeline.clientWidth
 if(part===0){windowStart=Math.max(first,Math.min(end-.0001,a+delta));span=end-windowStart}
 else if(part===2)span=Math.max(.0001,Math.min(last,end+delta)-a)
 else windowStart=Math.max(first,Math.min(last-span,a+delta))})
 }
 return life(()=>{reset();setup()},(c,w,h)=>{
 grid(c,w,h)
 const b=base(),status=statusEl!
 if(!b?.count||!traces.length){text(c,'选择通道 · 等待采样',w/2,h/2,undefined,'center');return}
 const first=b.time(b.first),last=b.time(),duration=Math.max(1e-9,last-first)
 if(!hold&&!frozen){
 span=parseFloat(p.span)*(p.span.endsWith('ms')?.001:1)
 const pre=Math.max(0,Math.min(1,+p.pre/100)),hit=tr.scan(b,p.mode,p.edge,+p.level,Math.abs(+p.hyst),span*(1-pre))
 if(hit===undefined&&p.mode!=='Auto'){status.textContent='ARMED';return}
 windowStart=hit===undefined?last-span:hit-span*pre
 if(hit!==undefined&&p.mode==='Single')frozen=traces.map(a=>{const buf=new RingBuffer();for(let i=a.buf.lower(windowStart);i<a.buf.count&&a.buf.time(i)<=windowStart+span;i++)buf.push(a.buf.time(i),a.buf.at(i));return {...a,buf}})
 }
 const data=frozen||traces,end=windowStart+span
 const left=Math.max(0,(windowStart-first)/duration)
 strip.style.left=left*100+'%';strip.style.width=Math.max(0,Math.min(1,(end-first)/duration)-left)*100+'%'
 status.textContent=hold||frozen?'HOLD':tr.hit===undefined?'AUTO':'TRIG'
 let min=Infinity,max=-Infinity,n=0,sum=0,sq=0,lo=Infinity,hi=-Infinity
 const active=data.find(a=>a.chId===p.src)||data[0]
 for(const a of data){const r=a.buf;for(let i=r.lower(windowStart);i<r.count&&r.time(i)<=end;i++){
 const v=r.at(i);if(!Number.isFinite(v))continue
 min=Math.min(min,v);max=Math.max(max,v);if(a===active){n++;sum+=v;sq+=v*v;lo=Math.min(lo,v);hi=Math.max(hi,v)}
 }}
 if(min===Infinity){text(c,'当前窗口无数据 · Rearm 返回实时',10,22);return}
 range=p.range?+p.range:Math.max((max-min)*.65,.000001);mid=p.mid?+p.mid:(max+min)/2
 const y=(v:number)=>h/2-(v-mid)*h/(2*range)
 for(const a of data){
 c.beginPath();c.lineWidth=1.6;c.strokeStyle=a.color;let pen=false
 a.buf.columns(windowStart,end,w,(x,v)=>{if(!Number.isFinite(v)){pen=false;return}if(pen)c.lineTo(x,y(v));else c.moveTo(x,y(v));pen=true});c.stroke()
 }
 const amber='#e09953',level=y(+p.level)
 c.fillStyle=amber;c.beginPath();c.moveTo(0,level-6);c.lineTo(10,level);c.lineTo(0,level+6);c.fill()
 for(let i=1;i<8;i+=2)text(c,fmt(mid+range*(1-i/4),2),13,h*i/8+3)
 text(c,fmt(span*100,3)+' ms/div',w-7,h-6,undefined,'right')
 const hud1=active.chId+'  Vpp '+fmt(hi-lo)+'  RMS '+fmt(Math.sqrt(sq/n))+'  Mean '+fmt(sum/n)
 let hud2=''
 if(p.cursor==='1'){
 c.setLineDash([5,4]);cursors.forEach((a,i)=>{const col=i%2?amber:'#46a2b8';if(i<2){line(c,col,a*w,0,a*w,h);text(c,i?'B':'A',a*w+3,h-6,col)}else line(c,col,0,a*h,w,a*h)})
 c.setLineDash([])
 const dt=Math.abs(cursors[0]-cursors[1])*span;hud2='Δt '+fmt(dt*1000)+'ms  '+fmt(1/dt)+' Hz  ΔV '+fmt(Math.abs(cursors[2]-cursors[3])*2*range)
 }
 c.font='11px "JetBrains Mono", Consolas, monospace'
 const singleLine=hud2?hud1+'   '+hud2:hud1
 if(c.measureText(singleLine).width+16<=w-10){
  const bw=c.measureText(singleLine).width+14,bx=Math.max(4,w-bw-4)
  c.fillStyle='#2b2d30f0';c.fillRect(bx,3,bw,18);c.strokeStyle='#4e5157';c.lineWidth=1;c.strokeRect(bx+.5,3.5,bw-1,17);text(c,singleLine,bx+bw-7,16,active.color,'right')
 }else{
  const lines=hud2?[hud1,hud2]:[hud1]
  const maxW=Math.max(...lines.map(l=>c.measureText(l).width))+14,bx=Math.max(4,w-maxW-4)
  c.fillStyle='#2b2d30f0';c.fillRect(bx,3,maxW,lines.length*15+6);c.strokeStyle='#4e5157';c.lineWidth=1;c.strokeRect(bx+.5,3.5,maxW-1,lines.length*15+5)
  lines.forEach((l,i)=>text(c,l,bx+maxW-7,16+i*15,i?amber:active.color,'right'))
 }
 },()=>reset())
}}