import type {PluginManifest} from '../core/types'
import {find} from '../core/store'
import {themeColors} from '../core/theme'
import {markDirty} from '../core/pluginHost'
import {chart,tau,grid,line,text} from './common'
import {fmt} from '../components/ModalToast'

interface FftCache{n:number;win:Float64Array;rev:Uint32Array;re:Float64Array;im:Float64Array}
const cacheMap=new Map<number,FftCache>()
function getCache(n:number):FftCache{
 let c=cacheMap.get(n)
 if(c)return c
 const win=new Float64Array(n)
 const rev=new Uint32Array(n)
 const bits=Math.round(Math.log2(n))
 for(let i=0;i<n;i++){
  win[i]=.5-.5*Math.cos(tau*i/(n-1))
  let r=0,x=i
  for(let b=0;b<bits;b++){r=(r<<1)|(x&1);x>>=1}
  rev[i]=r
 }
 c={n,win,rev,re:new Float64Array(n),im:new Float64Array(n)}
 cacheMap.set(n,c)
 return c
}

export function spectrum(input:Float64Array){
 const n=input.length,cache=getCache(n),{win,rev,re,im}=cache
 for(let i=0;i<n;i++){re[rev[i]]=input[i]*win[i];im[i]=0}
 for(let len=2;len<=n;len*=2){
  const co=Math.cos(-tau/len),si=Math.sin(-tau/len)
  for(let i=0;i<n;i+=len){
   let x=1,y=0
   for(let j=i;j<i+len/2;j++){
    const k=j+len/2,a=x*re[k]-y*im[k],b=x*im[k]+y*re[k]
    re[k]=re[j]-a;im[k]=im[j]-b;re[j]+=a;im[j]+=b
    const tx=x*co-y*si;y=x*si+y*co;x=tx
   }
  }
 }
 const out=new Float64Array(n/2)
 for(let i=0;i<n/2;i++)out[i]=Math.hypot(re[i],im[i])*(i?4:2)/(n-1)
 return out
}

export const fft:PluginManifest={
 kind:'fft',
 title:'FFT · 频谱分析',
 description:'Hann 窗、dBc 谐波、极对数电频率标注',
 create(root,p){
  const {tools,life,pick,select,field}=chart(root,p)
  p.size??='1024';p.scale??='dB';p.pp??='7'
  let lastCompute=0
  let lastDataVer=-1
  let lastCfgKey=''
  let deferTimer=0
  let cachedMag:Float64Array|null=null
  let cachedRate=0,cachedPeakFreq=0,cachedTop=0,cachedK=0,cachedBad=''

  return life(
   ()=>tools.innerHTML=pick('src')+select('size',[256,512,1024,2048,4096,8192])+select('scale',['dB','Linear'])+field('pp','极对数',7)+pick('rpm',-1,'RPM',true)+'<small>HANN</small>',
   (c,w,h)=>{
    grid(c,w,h)
    const ch=find(p.src),b=ch?.buf,n=+p.size
    if(!b||b.count<n){text(c,'等待 '+n+' 个样本',10,20);return}
    const cfgKey=`${p.src}|${n}|${p.scale}`
    const cfgChanged=cfgKey!==lastCfgKey
    const now=performance.now()
    const elapsed=now-lastCompute
    const needCompute=cfgChanged||!cachedMag||cachedMag.length!==n/2||(b.version!==lastDataVer&&elapsed>=80)
    if(!needCompute&&b.version!==lastDataVer&&!deferTimer){
     // Ensure final paused/stopped batch computes after throttle expires
     deferTimer=window.setTimeout(()=>{deferTimer=0;markDirty()},Math.max(10,85-elapsed))
    }
    if(needCompute){
     lastCfgKey=cfgKey
     lastCompute=now;lastDataVer=b.version
     if(deferTimer){clearTimeout(deferTimer);deferTimer=0}
     const dt=b.time()-b.time(b.count-n)
     if(dt<=0){cachedBad='时间戳异常，等待有效采样';cachedMag=null}
     else{
      let sum=0,hasNaN=false,hasGap=false
      const buf=new Float64Array(n)
      const avgStep=dt/(n-1)
      let prevT=b.time(b.count-n)
      for(let i=0;i<n;i++){
       const idx=b.count-n+i
       const v=b.at(idx)
       const t=b.time(idx)
       if(!Number.isFinite(v)){hasNaN=true;break}
       if(i>0&&avgStep>0&&(t-prevT)>avgStep*3.5){hasGap=true;break}
       prevT=t
       buf[i]=v;sum+=v
      }
      if(hasNaN){cachedBad='窗口含无效或断流样本，已跳过 FFT';cachedMag=null}
      else if(hasGap){cachedBad='检测到采样时间缺口，已跳过 FFT';cachedMag=null}
      else{
       cachedBad=''
       const mean=sum/n
       for(let i=0;i<n;i++)buf[i]-=mean
       cachedMag=spectrum(buf)
       cachedRate=(n-1)/dt
       let peak=0,k=0
       for(let i=1;i<cachedMag.length;i++){if(cachedMag[i]>peak){peak=cachedMag[i];k=i}}
       cachedK=k
       // Parabolic interpolation around peak bin
       let delta=0
       if(k>0&&k<cachedMag.length-1){
        const a=cachedMag[k-1],m=cachedMag[k],r=cachedMag[k+1]
        const denom=(a-2*m+r)
        if(Math.abs(denom)>1e-18)delta=0.5*(a-r)/denom
       }
       cachedPeakFreq=(k+delta)*cachedRate/n
       const db=p.scale!=='Linear'
       cachedTop=db?20*Math.log10(Math.max(peak,1e-10)):peak
      }
     }
    }
    if(cachedBad||!cachedMag){text(c,cachedBad||'等待数据',10,20,themeColors.orange);return}
    const m=cachedMag,rate=cachedRate,hz=rate/n,k=cachedK
    const db=p.scale!=='Linear'
    const amp=(a:number)=>db?20*Math.log10(Math.max(a,1e-10)):a
    const top=db?20*Math.log10(Math.max(m[k],1e-10)):m[k]
    const bottom=db?top-100:0

    // Optional electrical frequency markers: fe = RPM * pp / 60
    const rpmBuf=p.rpm?find(p.rpm)?.buf:undefined
    const pp=Math.max(1,+(p.pp||7))
    if(rpmBuf?.count&&Number.isFinite(rpmBuf.at())){
     const fe=Math.abs(rpmBuf.at())*pp/60
     if(fe>0){
      c.save();c.setLineDash([4,4])
      for(const mult of [1,6,12]){
       const fx=fe*mult
       if(fx<rate/2){
        const x=w*(fx/(rate/2))
        line(c,mult===1?themeColors.greenSoft:themeColors.orangeSoft,x,42,x,h-18)
        text(c,`${mult}×fe`,x+2,52,mult===1?themeColors.green:themeColors.orange)
       }
      }
      c.restore()
     }
    }

    c.beginPath();c.moveTo(0,h)
    for(let i=0;i<m.length;i++){
     c.lineTo(w*i/m.length,h-(h-47)*Math.max(0,(amp(m[i])-bottom)/(top-bottom||1)))
    }
    c.lineTo(w,h);c.strokeStyle=themeColors.blue;c.lineWidth=1.6;c.stroke();c.fillStyle=themeColors.blueFill;c.fill()
    text(c,`Peak ${fmt(cachedPeakFreq,2)} Hz  ${fmt(cachedTop,2)} ${db?'dB':''}   Δf ${fmt(hz,2)} Hz   Fs ${fmt(rate,1)} Hz`,9,17,themeColors.palette[0],'left',12)
    const hText=[2,3,4,5,6,7,8].filter(i=>k&&k*i<m.length).sort((a,b)=>m[k*b]-m[k*a]).slice(0,3)
     .map(i=>`H${i} ${fmt(i*k*hz,1)}Hz (${db?fmt(amp(m[k*i])-top,1)+' dBc':fmt(m[k*i],3)})`).join('   ')
    text(c,hText,9,35)
    for(let i=1;i<5;i++)text(c,fmt(i*rate/10,1)+' Hz',i*w/5,h-7,undefined,'center')
   },
   ()=>{lastCfgKey='';lastDataVer=-1}
  )
 }
}
