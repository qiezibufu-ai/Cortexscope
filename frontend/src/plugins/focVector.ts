import type {PluginManifest} from '../core/types'
import {find,palette} from '../core/store'
import {fmt} from '../components/ModalToast'
import {chart,tau,text,line,trail} from './common'
export const vector:PluginManifest={kind:'vector',title:'FOC Vector · 空间矢量',description:'三相电流与 α-β 旋转轨迹',create(root,p){
 const {tools,life,pick,field}=chart(root,p)
 return life(()=>tools.innerHTML=pick('u',0,'Ia/U')+pick('v',1,'Ib/V')+pick('w',2,'Ic/W')+pick('theta',5,'θe',true)+field('base','基准',5),(c,w,h)=>{
 const r=Math.min(w*.33,h*.4),d=tau/6
 c.translate(w/2,h/2)
 c.strokeStyle='#3c3f41';c.beginPath();c.arc(0,0,r*Math.cos(d/2),0,tau);c.stroke()
 for(let i=0;i<6;i++){
 const a=-i*d,x=r*Math.cos(a),y=r*Math.sin(a)
 line(c,'#393b40',0,0,x,y);line(c,'#4e5157',x,y,r*Math.cos(a-d),r*Math.sin(a-d))
 text(c,['I','II','III','IV','V','VI'][i],r*1.09*Math.cos(a-d/2),r*1.09*Math.sin(a-d/2)+4,'#868a91','center')
 }
 const [u,v,z,t]=[p.u,p.v,p.w,p.theta].map(k=>find(k)?.buf)
 if(!u?.count||!v?.count||!z?.count)return
 const samples:number[][]=[];let mag=.001
 for(let j=Math.min(200,u.count,v.count,z.count)-1;j>=0;j--){
 const a=u.at(u.count-j-1),b=v.at(v.count-j-1),g=z.at(z.count-j-1),x=(2*a-b-g)/3,y=(b-g)/Math.sqrt(3)
 samples.push([x,y]);mag=Math.max(mag,Math.hypot(x,y))}
 const scale=r*.8/mag,[x,y]=samples.at(-1)!
 trail(c,samples.map(([a,b])=>[a*scale,-b*scale]),'#56a8f5')
 function arrow(a:number,b:number,color:string){
 line(c,color,0,0,a,b,2);const theta=Math.atan2(b,a)
 if(Math.hypot(a,b)>7)for(const sign of [-1,1])line(c,color,a,b,a-7*Math.cos(theta+.45*sign),b-7*Math.sin(theta+.45*sign),2)
 }
 ;[u,v,z].forEach((b,i)=>{const val=b.at();arrow(scale*val*Math.cos(i*2*d),-scale*val*Math.sin(i*2*d),palette[i]);text(c,'UVW'[i]+'  '+fmt(val),10-w/2,18-h/2+17*i,palette[i])})
 arrow(x*scale,-y*scale,'#dfe1e5')
 const theta=t?.count?t.at():Math.atan2(y,x)
 text(c,'θe  '+fmt((theta*360/tau+360)%360,1)+'°',w/2-12,18-h/2,'#dfe1e5','right',13)
 text(c,'M  '+fmt(Math.hypot(x,y)*100/+pBase(),1)+'%',w/2-12,37-h/2,'#548af7','right',13)
 function pBase(){return p.base??5}
 })
}}