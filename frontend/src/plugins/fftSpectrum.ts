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

export function interpHann(mag:Float64Array,k:number):{bin:number;amp:number}{
 if(k<=0||k>=mag.length-1||mag[k]<=0)return{bin:k,amp:mag[k]||0}
 const ml=mag[k-1],mc=mag[k],mr=mag[k+1]
 const s=mr>=ml?1:-1
 const r=(s>0?mr:ml)/mc
 const delta=Math.max(-0.5,Math.min(0.5,s*(2*r-1)/(r+1)))
 const gain=Math.abs(delta)<1e-6?1:(Math.PI*delta/Math.sin(Math.PI*delta))*(1-delta*delta)
 return{bin:k+delta,amp:mc*gain}
}

function localNoiseFloor(mag:Float64Array,kh:number,f0Bin:number):number{
 const vals:number[]=[]
 for(let j=kh-6;j<=kh+6;j++){
  if(j<1||j>=mag.length-1)continue
  if(Math.abs(j-kh)<3)continue
  if(Math.abs(j-f0Bin)<2)continue
  vals.push(mag[j])
 }
 if(!vals.length)return 0
 vals.sort((a,b)=>a-b)
 return vals[vals.length>>1]
}

function findLocalPeak(mag:Float64Array,center:number,halfW:number,excludeBin=-1):number{
 const lo=Math.max(1,Math.round(center)-halfW)
 const hi=Math.min(mag.length-2,Math.round(center)+halfW)
 let best=-1,bestVal=-1
 for(let i=lo;i<=hi;i++){
  if(excludeBin>=0&&Math.abs(i-excludeBin)<2)continue
  if(mag[i]>=mag[i-1]&&mag[i]>=mag[i+1]&&mag[i]>bestVal){
   bestVal=mag[i];best=i
  }
 }
 return best
}

export interface HarmonicInfo{order:number;freq:number;amp:number;dbc:number}
export interface SpectrumAnalysis{
 peakBin:number;peakFreq:number;peakAmp:number
 f0Bin:number;f0Freq:number;f0Amp:number
 lowRes:boolean;harmonics:HarmonicInfo[]
}

export function analyzeSpectrum(
 mag:Float64Array,
 rate:number,
 opts:{manualF0?:number;rpmFe?:number}={},
):SpectrumAnalysis{
 const n=mag.length*2,df=rate/n
 let k=1,peakRaw=mag[1]||0
 for(let i=2;i<mag.length-1;i++){
  if(mag[i]>peakRaw){peakRaw=mag[i];k=i}
 }
 const pk=interpHann(mag,k)
 const peakFreq=pk.bin*df

 let f0Bin=pk.bin,f0Amp=pk.amp
 const manualF0=opts.manualF0||0
 const rpmFe=opts.rpmFe||0
 if(manualF0>0&&manualF0<rate/2){
  const target=manualF0/df
  const local=findLocalPeak(mag,target,Math.min(2,Math.max(1,Math.floor(0.35*target))))
  if(local>0){
   const fi=interpHann(mag,local)
   f0Bin=fi.bin;f0Amp=fi.amp
  }else{
   f0Bin=target;f0Amp=mag[Math.max(1,Math.min(mag.length-2,Math.round(target)))]||pk.amp
  }
 }else if(rpmFe>df*1.5&&rpmFe<rate/2){
  const target=rpmFe/df
  const local=findLocalPeak(mag,target,Math.min(2,Math.max(1,Math.floor(0.35*target))))
  if(local>0){
   const fi=interpHann(mag,local)
   const nf=localNoiseFloor(mag,local,-1)
   if(fi.amp>=pk.amp*0.05&&fi.amp>=nf*3.5){
    f0Bin=fi.bin;f0Amp=fi.amp
   }
  }
 }

 const f0Freq=f0Bin*df
 if(f0Bin<2.2||f0Amp<=0){
  return{peakBin:pk.bin,peakFreq,peakAmp:pk.amp,f0Bin,f0Freq,f0Amp,lowRes:true,harmonics:[]}
 }

 const halfW=Math.min(2,Math.max(1,Math.floor(0.35*f0Bin)))
 const harmonics:HarmonicInfo[]=[]
 for(let h=2;h<=8;h++){
  const target=h*f0Bin
  if(target>=mag.length-2)break
  const kh=findLocalPeak(mag,target,halfW,f0Bin)
  if(kh<0)continue
  const hi=interpHann(mag,kh)
  if(Math.abs(hi.bin-target)>Math.max(0.75,halfW*0.75))continue
  const nf=localNoiseFloor(mag,kh,f0Bin)
  if(hi.amp<nf*3.5)continue
  const dbc=20*Math.log10(Math.max(hi.amp,1e-12)/Math.max(f0Amp,1e-12))
  if(dbc<=-85)continue
  harmonics.push({order:h,freq:hi.bin*df,amp:hi.amp,dbc})
 }
 harmonics.sort((a,b)=>b.amp-a.amp)
 return{peakBin:pk.bin,peakFreq,peakAmp:pk.amp,f0Bin,f0Freq,f0Amp,lowRes:false,harmonics}
}

export const fft:PluginManifest={
 kind:'fft',
 title:'FFT · 频谱分析',
 description:'Hann 窗、精确插值谐波分析、极对数电频率标注',
 create(root,p){
  const {tools,life,pick,select,field}=chart(root,p)
  p.size??='1024';p.scale??='dB';p.pp??='7';p.f0??=''
  let lastCompute=0
  let lastDataVer=-1
  let lastCfgKey=''
  let deferTimer=0
  let cachedMag:Float64Array|null=null
  let cachedRate=0,cachedBad=''

  return life(
   ()=>tools.innerHTML=pick('src')+select('size',[256,512,1024,2048,4096,8192])+select('scale',['dB','Linear'])+field('pp','极对数',7)+field('f0','基频','')+pick('rpm',-1,'RPM',true)+'<small>HANN</small>',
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
       if(i>0&&avgStep>0&&(t-prevT)>avgStep*1.85){hasGap=true;break}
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
      }
     }
    }
    if(cachedBad||!cachedMag){text(c,cachedBad||'等待数据',10,20,themeColors.orange);return}
    const m=cachedMag,rate=cachedRate,hz=rate/n
    const rpmBuf=p.rpm?find(p.rpm)?.buf:undefined
    const pp=Math.max(1,+(p.pp||7))
    const rpmFe=rpmBuf?.count&&Number.isFinite(rpmBuf.at())?Math.abs(rpmBuf.at())*pp/60:0
    const manualF0=p.f0?+(p.f0):0
    const analysis=analyzeSpectrum(m,rate,{manualF0,rpmFe})

    const db=p.scale!=='Linear'
    const amp=(a:number)=>db?20*Math.log10(Math.max(a,1e-10)):a
    const top=db?20*Math.log10(Math.max(analysis.peakAmp,1e-10)):analysis.peakAmp
    const bottom=db?top-100:0

    if(rpmFe>0){
     c.save();c.setLineDash([4,4])
     for(const mult of [1,6,12]){
      const fx=rpmFe*mult
      if(fx<rate/2){
       const x=w*(fx/(rate/2))
       line(c,mult===1?themeColors.greenSoft:themeColors.orangeSoft,x,42,x,h-18)
       text(c,`${mult}×fe`,x+2,52,mult===1?themeColors.green:themeColors.orange)
      }
     }
     c.restore()
    }

    c.beginPath();c.moveTo(0,h)
    for(let i=0;i<m.length;i++){
     c.lineTo(w*i/m.length,h-(h-47)*Math.max(0,(amp(m[i])-bottom)/(top-bottom||1)))
    }
    c.lineTo(w,h);c.strokeStyle=themeColors.blue;c.lineWidth=1.6;c.stroke();c.fillStyle=themeColors.blueFill;c.fill()
    text(c,`Peak ${fmt(analysis.peakFreq,2)} Hz  ${fmt(top,2)} ${db?'dB':''}   Δf ${fmt(hz,2)} Hz   Fs ${fmt(rate,1)} Hz`,9,17,themeColors.palette[0],'left',12)
    let hText=''
    if(analysis.lowRes)hText='分辨率不足（请增大 FFT 点数或指定基频）'
    else if(analysis.harmonics.length){
     hText=analysis.harmonics.slice(0,3)
      .map(item=>`H${item.order} ${fmt(item.freq,1)}Hz (${db?fmt(item.dbc,1)+' dBc':fmt(item.amp,3)})`).join('   ')
    }else hText='无显著谐波'
    text(c,hText,9,35)
    for(let i=1;i<5;i++)text(c,fmt(i*rate/10,1)+' Hz',i*w/5,h-7,undefined,'center')
   },
   ()=>{lastCfgKey='';lastDataVer=-1}
  )
 }
}
