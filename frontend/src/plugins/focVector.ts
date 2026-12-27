import type {PluginManifest} from '../core/types'
import {channels,find,palette} from '../core/store'
import {themeColors} from '../core/theme'
import type {RingBuffer} from '../core/ringBuffer'
import {fmt,tipAttr} from '../components/ModalToast'
import {chart,tau,text,line,trail} from './common'

function srcGroup(id:string):string{
 if(id.startsWith('ST'))return 'ST'
 if(id.startsWith('COM'))return 'COM'
 if(id.startsWith('CH'))return 'CH'
 return ''
}

const SMOOTH_TIP='平滑：不修改采样真实值，仅增加约 1 个传输周期（~15–25 ms）的显示缓冲，按显示器刷新率顺序播放缓冲区内真实采样点，消除批量突发卡顿。\n直通：0 ms 附加缓冲，直接显示最新一帧原始值。'
const TRAIL_TIP='拖影渐变时长：按时间窗绘制方向性彗尾，不同采样率下旋转视觉比例保持一致。'

export const vector:PluginManifest={
 kind:'vector',
 title:'FOC Vector · 空间矢量',
 description:'三相电流、α-β/d-q 旋转轴与零序残差',
 create(root,p){
  const {tools,life,pick,field,select}=chart(root,p)
  p.scaleMode??='Fixed';p.base??='5';p.thetaUnit??='rad';p.smooth??='1';p.trailMs??='15'
  let playheadT:number|undefined
  let lastFrameWall=0
  let lastRawLast=-Infinity
  let lastAdvanceWall=0
  let burstPeriodS=0.02

  function resetPlayhead(){
   playheadT=undefined
   lastRawLast=-Infinity
   lastAdvanceWall=0
  }

  return life(
   ()=>{
    const all=channels()
    const uId=p.u||all[0]?.chId||''
    if(p.theta===undefined){
     const ug=srcGroup(uId)
     const thCh=all.find(ch=>srcGroup(ch.chId)===ug&&/theta|elec|angle/i.test(ch.name))
     p.theta=thCh?thCh.chId:''
    }
    const smoothSel=`<select name="smooth"${tipAttr(SMOOTH_TIP)}><option value="1" ${p.smooth!=='0'?'selected':''}>平滑</option><option value="0" ${p.smooth==='0'?'selected':''}>直通</option></select>`
    const trailSel=`<select name="trailMs"${tipAttr(TRAIL_TIP)}>${['10','15','25','50'].map(ms=>`<option value="${ms}" ${String(p.trailMs)===ms?'selected':''}>${ms}ms</option>`).join('')}</select>`
    tools.innerHTML=pick('u',0,'Ia/U')+pick('v',1,'Ib/V')+pick('w',2,'Ic/W')+pick('theta',-1,'θe',true)+select('thetaUnit',['rad','deg'])+select('scaleMode',['Fixed','Auto'])+field('base','量程',5)+smoothSel+trailSel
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
    const activeChs=[chU,chV,chW,chT].filter((ch):ch is NonNullable<typeof ch>=>!!ch)
    const mixedSrc=new Set(activeChs.map(ch=>srcGroup(ch.chId)).filter(Boolean)).size>1
    if(mixedSrc)text(c,'⚠ 混用不同采样源，时间轴未对齐',0,h/2-8,themeColors.orange,'center',10)

    const ug=srcGroup(chU!.chId)
    const sameV=srcGroup(chV!.chId)===ug
    const sameZ=srcGroup(chW!.chId)===ug
    const sameT=!!chT&&srcGroup(chT.chId)===ug

    let endIdx=u.count-1
    let curT=u.time(endIdx)
    if(p.smooth!=='0'&&u.count>2){
     const first=u.time(u.first)
     const last=u.time()
     const nowS=performance.now()*0.001
     const dtFrame=lastFrameWall>0?Math.min(0.1,Math.max(0,nowS-lastFrameWall)):0
     lastFrameWall=nowS
     if(last>lastRawLast){
      if(lastAdvanceWall>0){
       burstPeriodS=burstPeriodS*0.8+Math.min(0.08,Math.max(0.004,nowS-lastAdvanceWall))*0.2
      }
      lastRawLast=last
      lastAdvanceWall=nowS
     }
     if(nowS-lastAdvanceWall<0.35){
      const targetLag=Math.min(0.045,Math.max(0.008,burstPeriodS*1.05))
      const targetT=Math.max(first,last-targetLag)
      if(playheadT===undefined||Math.abs(targetT-playheadT)>0.25){
       playheadT=targetT
      }else{
       playheadT+=dtFrame
       playheadT+=(targetT-playheadT)*Math.min(1,dtFrame*6)
      }
      playheadT=Math.max(first,Math.min(last,playheadT))
     }else{
      playheadT=last
     }
     endIdx=Math.min(u.count-1,Math.max(u.first,u.lower(playheadT)))
     curT=u.time(endIdx)
    }

    const tailBack=(u.count-1)-endIdx
    const alignedIdx=(buf:RingBuffer,sameSrc:boolean,refIdx:number,refT:number)=>{
     if(sameSrc){
      const back=(u.count-1)-refIdx
      return Math.min(buf.count-1,Math.max(buf.first,buf.count-1-back))
     }
     return Math.min(buf.count-1,Math.max(buf.first,buf.lower(refT)))
    }

    const trailSec=Math.max(0.002,(+p.trailMs||15)*0.001)
    let startIdx=Math.max(u.first,u.lower(curT-trailSec))
    if(endIdx-startIdx<12)startIdx=Math.max(u.first,endIdx-16)
    const spanPts=endIdx-startIdx
    const step=Math.max(1,Math.floor(spanPts/240))

    const samples:number[][]=[]
    let peakMag=1e-6
    const pushPoint=(idx:number)=>{
     const ti=u.time(idx)
     const a=u.at(idx)
     const b=v.at(alignedIdx(v,sameV,idx,ti))
     const g=z.at(alignedIdx(z,sameZ,idx,ti))
     const alpha=(2*a-b-g)/3,beta=(b-g)/Math.sqrt(3)
     if(Number.isFinite(alpha+beta)){
      samples.push([alpha,beta])
      peakMag=Math.max(peakMag,Math.hypot(alpha,beta))
     }
    }
    for(let i=startIdx;i<endIdx;i+=step)pushPoint(i)
    pushPoint(endIdx)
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

    const ia=u.at(endIdx)
    const ib=v.at(sameV?Math.min(v.count-1,Math.max(v.first,v.count-1-tailBack)):alignedIdx(v,false,endIdx,curT))
    const ic=z.at(sameZ?Math.min(z.count-1,Math.max(z.first,z.count-1-tailBack)):alignedIdx(z,false,endIdx,curT))
    const latestValid=Number.isFinite(ia+ib+ic)
    const rawTheta=t?.count?t.at(alignedIdx(t,sameT,endIdx,curT)):NaN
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
    text(c,`ΣI ${fmt(residual,3)}`,10-w/2,18-h/2+54,Math.abs(residual)>baseVal*.1?themeColors.orange:themeColors.textMuted,'left',11)

    arrow(ix*scale,-iy*scale,themeColors.text)
    const vecDeg=(((Math.atan2(iy,ix)*360/tau)%360)+360)%360
    const dispDeg=hasTheta?(((thetaRad*360/tau)%360)+360)%360:vecDeg
    text(c,(hasTheta?'θe ':'∠Is ')+fmt(dispDeg,1)+'°',w/2-12,18-h/2,themeColors.text,'right',12)
    text(c,`|Is| ${fmt(mag,2)} (${fmt(mag*100/baseVal,0)}%)`,w/2-12,36-h/2,themeColors.blueSoft,'right',12)
    text(c,p.scaleMode==='Auto'?'AUTO':'±'+fmt(baseVal,1),w/2-12,54-h/2,themeColors.textMuted,'right',11)
   },
   key=>{
    if(key==='u'||key==='v'||key==='w'||key==='smooth')resetPlayhead()
   }
  )
 }
}
