import type {PluginManifest} from '../core/types'
import {find} from '../core/store'
import {themeColors} from '../core/theme'
import {chart,line,text} from './common'
import {fmt} from '../components/ModalToast'
export const gauge:PluginManifest={kind:'gauge',title:'Gauge · 仪表盘',description:'阻尼指针与警戒阈值',create(root,p){
 const {tools,pick,life,field}=chart(root,p);let value=NaN
 return life(()=>tools.innerHTML=pick('src')+field('min','Min',0)+field('max','Max',100)+field('warn','Warn',80)+field('unit','单位',''),(c,w,h)=>{
 const lo=+(p.min??0),hi=+(p.max??100),warn=+(p.warn??80),v=find(p.src)?.buf.at()
 if(hi<=lo){text(c,'Max 必须大于 Min',10,20);return}
 const r=Math.min(w*.4,h*.43),angle=(a:number)=>Math.PI*(.75+1.5*Math.max(0,Math.min(1,(a-lo)/(hi-lo))))
 c.translate(w/2,h*.55)
 for(const [a,b,color] of [[lo,warn,themeColors.blue],[warn,hi,themeColors.red]] as const){
 c.beginPath();c.arc(0,0,r,angle(a),angle(b));c.strokeStyle=color;c.lineWidth=6;c.stroke()}
 for(let i=0;i<=40;i++){
 const t=lo+(hi-lo)*i/40,a=angle(t),x=r*Math.cos(a),y=r*Math.sin(a)
 line(c,themeColors.borderStrong,x*.94,y*.94,x*(i%5?.9:.84),y*(i%5?.9:.84))
 if(!(i%5))text(c,fmt(t,1),x*.72,y*.72+4,themeColors.textMuted,'center')
 }
 if(v===undefined||!Number.isFinite(v))return
 value=Number.isFinite(value)?value+.14*(v-value):v
 line(c,themeColors.text,0,0,r*.8*Math.cos(angle(value)),r*.8*Math.sin(angle(value)),3)
 c.beginPath();c.arc(0,0,6,0,Math.PI*2);c.fillStyle=themeColors.blueSoft;c.fill()
 text(c,fmt(v)+' '+(p.unit||''),0,r*.53,v>=warn?themeColors.red:themeColors.text,'center',Math.min(25,r*.22))
 })
}}