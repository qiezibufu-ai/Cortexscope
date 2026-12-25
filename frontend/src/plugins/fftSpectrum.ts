import type {PluginManifest} from '../core/types'
import {find} from '../core/store'
import {chart,tau,grid,text} from './common'
import {fmt} from '../components/ModalToast'
export function spectrum(re:Float64Array){
 const n=re.length,im=new Float64Array(n)
 for(let i=0,j=0;i<n;i++){
 re[i]*=.5-.5*Math.cos(tau*i/(n-1))
 }
 for(let i=1,j=0;i<n;i++){
 let b=n>>1
 while(j&b){j^=b;b>>=1}j^=b
 if(i<j)[re[i],re[j]]=[re[j],re[i]]
 }
 for(let len=2;len<=n;len*=2){
 const co=Math.cos(-tau/len),si=Math.sin(-tau/len)
 for(let i=0;i<n;i+=len){
 let x=1,y=0
 for(let j=i;j<i+len/2;j++){
 const k=j+len/2,a=x*re[k]-y*im[k],b=x*im[k]+y*re[k]
 re[k]=re[j]-a;im[k]=im[j]-b;re[j]+=a;im[j]+=b
 const tx=x*co-y*si;y=x*si+y*co;x=tx
 }}}
 return re.slice(0,n/2).map((v,i)=>Math.hypot(v,im[i])*(i?4:2)/(n-1))
}
export const fft:PluginManifest={kind:'fft',title:'FFT · 频谱分析',description:'Hann 窗、峰值频率与谐波',create(root,p){
 const {tools,life,pick,select}=chart(root,p);p.size??='1024'
 return life(()=>tools.innerHTML=pick('src')+select('size',[256,512,1024,2048])+select('scale',['dB','Linear'])+'<small>HANN</small>',(c,w,h)=>{
 grid(c,w,h)
 const b=find(p.src)?.buf,n=+p.size
 if(!b||b.count<n){text(c,'等待 '+n+' 个样本',10,20);return}
 const dt=b.time()-b.time(b.count-n)
 if(dt<=0){text(c,'时间戳异常，等待有效采样',10,20);return}
 const rate=(n-1)/dt,hz=rate/n
 const values=Float64Array.from({length:n},(_,i)=>b.at(b.count-n+i)),mean=values.reduce((a,v)=>a+v,0)/n
 const m=spectrum(values.map(v=>v-mean)),peak=Math.max(...m),k=m.indexOf(peak)
 const db=p.scale!=='Linear',amp=(a:number)=>db?20*Math.log10(Math.max(a,1e-10)):a,top=amp(peak),bottom=db?top-100:0
 c.beginPath();c.moveTo(0,h)
 m.forEach((a,i)=>c.lineTo(w*i/m.length,h-(h-47)*Math.max(0,(amp(a)-bottom)/(top-bottom||1))))
 c.lineTo(w,h);c.strokeStyle='#3574f0';c.lineWidth=1.6;c.stroke();c.fillStyle='#3574f02b';c.fill()
 text(c,`Peak  ${fmt(k*hz,2)} Hz   ${fmt(top,2)} ${db?'dB':''}     Fs ${fmt(rate,1)} Hz`,9,17,'#56a8f5','left',13)
 text(c,[2,3,4,5,6,7,8].filter(i=>k&&k*i<m.length).sort((a,b)=>m[k*b]-m[k*a]).slice(0,3).map(i=>'H'+i+' '+fmt(i*k*hz,1)+' Hz · '+fmt(amp(m[k*i]),2)).join('    '),9,35)
 for(let i=1;i<5;i++)text(c,fmt(i*rate/10,1)+' Hz',i*w/5,h-7,undefined,'center')
 })
}}