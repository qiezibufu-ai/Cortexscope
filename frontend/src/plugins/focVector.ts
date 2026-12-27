import type {PluginManifest} from '../core/types'
import {channels,find,palette} from '../core/store'
import {themeColors} from '../core/theme'
import {fmt} from '../components/ModalToast'
import {chart,tau,text,line,trail} from './common'

export const vector:PluginManifest={
 kind:'vector',
 title:'FOC Vector · 空间矢量',
 description:'三相电流、α-β/d-q 旋转轴与零序残差',
 create(root,p){
  const {tools,life,pick,field,select}=chart(root,p)
  p.scaleMode??='Fixed';p.base??='5';p.thetaUnit??='rad'
  return life(
   ()=>{
    if(p.theta===undefined){
     const thCh=channels().find(ch=>/theta|elec|angle/i.test(ch.name))
     if(thCh)p.theta=thCh.chId
    }
    tools.innerHTML=pick('u',0,'Ia/U')+pick('v',1,'Ib/V')+pick('w',2,'Ic/W')+pick('theta',5,'θe',true)+select('thetaUnit',['rad','deg'])+select('scaleMode',['Fixed','Auto'])+field('base','量程',5)
   },
   (c,w,h)=>{
    const r=Math.min(w*.33,h*.4),d=tau/6
    c.translate(w/2,h/2)
    c.strokeStyle=themeColors.gridMid;c.beginPath();c.arc(0,0,r*Math.cos(d/2),0,tau);c.stroke()
    for(let i=0;i<6;i++){
     const a=-i*d,x=r*Math.cos(a),y=r*Math.sin(a)
     line(c,themeColors.border,0,0,x,y);line(c,themeColors.borderStrong,x,y,r*Math.cos(a-d),r*Math.sin(a-d))
     text(c,['I','II','III','IV','V','VI'][i],r*1.09*Math.cos(a-d/2),r*1.09*Math.sin(a-d/2)+4,themeColors.textMuted,'center')
    }
    const chU=find(p.u),chV=find(p.v),chW=find(p.w),chT=find(p.theta)
    const [u,v,z,t]=[chU?.buf,chV?.buf,chW?.buf,chT?.buf]
    if(!u?.count||!v?.count||!z?.count){
     text(c,'等待 Ia / Ib / Ic',0,0,themeColors.textMuted,'center')
     return
    }
    const mixedSrc=[chU,chV,chW].some(ch=>ch?.chId.startsWith('ST'))&&[chU,chV,chW].some(ch=>ch?.chId.startsWith('CH'))
    if(mixedSrc)text(c,'⚠ 混用不同采样源，时间轴未对齐',0,h/2-8,themeColors.orange,'center',10)

    const samples:number[][]=[]
    let peakMag=1e-6
    const n=Math.min(200,u.count,v.count,z.count)
    for(let j=n-1;j>=0;j--){
     const a=u.at(u.count-j-1),b=v.at(v.count-j-1),g=z.at(z.count-j-1)
     const alpha=(2*a-b-g)/3,beta=(b-g)/Math.sqrt(3)
     if(Number.isFinite(alpha+beta)){
      samples.push([alpha,beta])
      peakMag=Math.max(peakMag,Math.hypot(alpha,beta))
     }
    }
    if(!samples.length)return
    const baseVal=Math.max(1e-6,+(p.base||5))
    const denom=p.scaleMode==='Auto'?peakMag:baseVal
    const scale=r*.82/denom
    const [ix,iy]=samples.at(-1)!
    const mag=Math.hypot(ix,iy)

    trail(c,samples.map(([a,b])=>[a*scale,-b*scale]),themeColors.palette[0])
    function arrow(a:number,b:number,color:string){
     line(c,color,0,0,a,b,2)
     const th=Math.atan2(b,a)
     if(Math.hypot(a,b)>7)for(const sign of [-1,1])line(c,color,a,b,a-7*Math.cos(th+.45*sign),b-7*Math.sin(th+.45*sign),2)
    }

    const ia=u.at(),ib=v.at(),ic=z.at()
    const latestValid=Number.isFinite(ia+ib+ic)
    const rawTheta=t?.count?t.at():NaN
    const hasTheta=Number.isFinite(rawTheta)
    const thetaRad=hasTheta?(p.thetaUnit==='deg'?rawTheta*Math.PI/180:rawTheta):NaN
    if(hasTheta&&latestValid){
     const cos=Math.cos(thetaRad),sin=Math.sin(thetaRad)
     // Synchronous rotating d-q axes
     c.save();c.setLineDash([4,4])
     line(c,themeColors.greenSoft,0,0,cos*r*.9,-sin*r*.9,1.2)
     line(c,themeColors.orangeSoft,0,0,-sin*r*.9,-cos*r*.9,1.2)
     c.restore()
     text(c,'d',cos*r*.98,-sin*r*.98+3,themeColors.green,'center',11)
     text(c,'q',-sin*r*.98,-cos*r*.98+3,themeColors.orange,'center',11)
     const curAlpha=(2*ia-ib-ic)/3,curBeta=(ib-ic)/Math.sqrt(3)
     const id=curAlpha*cos+curBeta*sin,iq=-curAlpha*sin+curBeta*cos
     text(c,`Id ${fmt(id,2)}  Iq ${fmt(iq,2)}`,w/2-12,72-h/2,themeColors.green,'right',11)
    }

    ;[ia,ib,ic].forEach((val,i)=>{
     arrow(scale*val*Math.cos(i*2*d),-scale*val*Math.sin(i*2*d),palette[i])
     text(c,'UVW'[i]+'  '+fmt(val),10-w/2,18-h/2+17*i,palette[i])
    })
    const residual=ia+ib+ic
    text(c,`ΣI ${fmt(residual,3)}`,10-w/2,18-h/2+54,Math.abs(residual)>baseVal*.1?themeColors.orange:themeColors.textMuted, 'left', 11)

    arrow(ix*scale,-iy*scale,themeColors.text)
    const vecDeg=(((Math.atan2(iy,ix)*360/tau)%360)+360)%360
    const dispDeg=hasTheta?(((thetaRad*360/tau)%360)+360)%360:vecDeg
    text(c,(hasTheta?'θe ':'∠Is ')+fmt(dispDeg,1)+'°',w/2-12,18-h/2,themeColors.text,'right',12)
    text(c,`|Is| ${fmt(mag,2)} (${fmt(mag*100/baseVal,0)}%)`,w/2-12,36-h/2,themeColors.blueSoft,'right',12)
    text(c,p.scaleMode==='Auto'?'AUTO':'±'+fmt(baseVal,1),w/2-12,54-h/2,themeColors.textMuted,'right',11)
   }
  )
 }
}
