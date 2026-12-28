import type {PluginManifest,StreamChannel} from '../core/types'
import {find,channels} from '../core/store'
import {themeColors} from '../core/theme'
import {Trigger} from '../core/trigger'
import {snapshot} from '../core/exportCsv'
import {btn,bind,q,drag,fmt,esc,icon} from '../components/ModalToast'
import {chart,line,grid,text} from './common'

const SPANS=['500us','1ms','2ms','5ms','20ms','50ms','200ms','1s','5s','10s','30s','60s']
function parseSpan(s:string){
 const v=parseFloat(s)
 if(s.endsWith('us'))return v*1e-6
 if(s.endsWith('ms'))return v*1e-3
 return v
}
function formatSpan(next:number){
 return next<0.001?`${Math.round(next*1e6)}us`:next<1?`${+(next*1e3).toFixed(2)}ms`:`${+next.toFixed(2)}s`
}
function chKey(c:StreamChannel){return c.uid||c.chId}

export const scope:PluginManifest={
 kind:'scope',
 title:'Oscilloscope · 示波器',
 description:'多通道波形、实时跟随、分栏 Y 轴、边沿触发与双游标',
 create(root,p){
  const {tools,canvas,life,pick,field,select}=chart(root,p),tr=new Trigger()
  canvas.classList.add('scope-canvas')
  p.edge??='Rising';p.level??='0';p.hyst??='0';p.pre??='30';p.holdoff??='0';p.ymode??='Shared'
  let traces:StreamChannel[]=[],frozen:StreamChannel[]|undefined,singleLocked=false,windowStart=0,span=.05,range=1,mid=0,lastActMid=0,hold=false,statusEl:HTMLElement|null=null
  let playheadT:number|undefined=undefined,lastRawLast=-Infinity,lastAdvanceWall=0,lastFrameWall=0,burstPeriodS=.02
  let lastStripLeft='',lastStripWidth='',lastStatusKey='',chipScrollLeft=0,suppressClickUntil=0,cleanupChipDrag:()=>void=()=>{}
  function setStrip(lPct:string,wPct:string){
   if(lPct!==lastStripLeft){lastStripLeft=lPct;strip.style.left=lPct}
   if(wPct!==lastStripWidth){lastStripWidth=wPct;strip.style.width=wPct}
  }
  function setStatus(txt:string,clickable:boolean,amber:boolean,tip:string){
   const key=`${txt}|${clickable?1:0}|${amber?1:0}|${tip}`
   if(!statusEl||key===lastStatusKey)return
   lastStatusKey=key
   statusEl.textContent=txt
   statusEl.classList.toggle('clickable',clickable)
   statusEl.classList.toggle('amber',amber)
   statusEl.title=tip
  }
  const cursors=[.25,.7,.35,.75],timeline=document.createElement('div')
  timeline.className='timeline';timeline.title='拖拽查看历史 · 拖回最右端或双击恢复实时跟随';timeline.innerHTML='<div><b></b><b></b><b></b></div>';root.append(timeline)
  const strip=q('div',timeline)
  const trigBuf=()=>find(p.src)?.buf||traces[0]?.buf
  function boundsOf(list:StreamChannel[]|undefined):{first:number;last:number}|null{
   if(!list?.length)return null
   let first=Infinity,last=-Infinity
   for(const a of list){
    if(a.buf.count){
     first=Math.min(first,a.buf.time(a.buf.first))
     last=Math.max(last,a.buf.time())
    }
   }
   return first===Infinity?null:{first,last}
  }
  const activeTimeBounds=()=>boundsOf(traces)
  const frozenTimeBounds=()=>boundsOf(frozen)

  function freezeWindow(ws:number,en:number){
   frozen=traces.map(a=>({...a,buf:a.buf.snapshot(ws,en)}))
  }
  function syncFollowBtn(){
   const el=tools.querySelector<HTMLButtonElement>('[data-id="hold"]')
   if(!el)return
   const paused=hold||!!frozen
   el.className=paused?'follow-btn paused':'follow-btn live'
   el.title=paused?'波形已暂停，点击恢复实时跟随':'正在实时跟随最新波形（点击暂停/冻结）'
   el.innerHTML=paused?(icon('Play')+'恢复跟随'):(icon('Radio')+'跟随中')
  }
  function reset(){
   tr.rearm(trigBuf())
   hold=false
   frozen=undefined
   singleLocked=false
   playheadT=undefined
   lastRawLast=-Infinity
   lastAdvanceWall=0
   lastFrameWall=0
   syncFollowBtn()
  }
  function syncSpanSelect(){
   const sel=tools.querySelector<HTMLSelectElement>('select[name="span"]')
   if(!sel)return
   let opt=Array.from(sel.options).find(o=>o.value===p.span)
   if(!opt){
    opt=document.createElement('option')
    opt.value=p.span;opt.textContent=p.span
    sel.append(opt)
   }
   sel.value=p.span
  }
  function maybeAutoMode(nextSpanS:number){
   if(p.modeLocked==='1'||(p.mode!=='Roll'&&p.mode!=='Auto'))return
   const desired=nextSpanS<=0.1?'Auto':'Roll'
   if(desired!==p.mode){
    p.mode=desired
    const sel=tools.querySelector<HTMLSelectElement>('select[name="mode"]')
    if(sel)sel.value=desired
    tr.rearm(trigBuf())
   }
  }
  function ensureTrigSrc(preferActive=false){
   if(!traces.length)return
   const cur=find(p.src)
   const needAlign=!cur||(p.srcLocked!=='1'&&!traces.includes(cur))||(preferActive&&(!cur.buf.count||!traces.includes(cur)))
   if(needAlign){
    const next=traces.find(a=>a.buf.count>0)||traces[0]
    p.src=next.chId
   }
  }
  function switchToAutoLock(){
   delete p.modeLocked
   p.mode='Auto'
   ensureTrigSrc(true)
   if(Number.isFinite(lastActMid))p.level=String(Number(lastActMid.toFixed(4)))
   reset()
   setup()
  }
  function setup(){
   cleanupChipDrag();cleanupChipDrag=()=>{}
   const prevStrip=tools.querySelector<HTMLElement>('.chip-strip')
   if(prevStrip)chipScrollLeft=prevStrip.scrollLeft
   const all=channels()
   if(p.src?.startsWith('ST')&&!find(p.src))delete p.src
   if(p.span===undefined){
    p.span=all.some(c=>c.chId.startsWith('ST'))?'50ms':'5s'
   }
   if(p.mode===undefined){
    p.mode=parseSpan(p.span)<=0.1?'Auto':'Roll'
   }
   if(p.traces===undefined&&all.length)p.traces=all.slice(0,3).map(chKey).join(',')
   const selected=new Set((p.traces||'').split(',').filter(Boolean))
   traces=all.filter(c=>selected.has(chKey(c))||selected.has(c.chId))
   ensureTrigSrc(false)
   const spanChoices=SPANS.includes(p.span)?SPANS:[...SPANS,p.span]
   const paused=hold||!!frozen
   tools.innerHTML=`<div class="row scope-ch-row"><div class="chip-strip">${all.map(c=>`<button class="chip ${traces.includes(c)?'lit':''}" style="--ch:${c.color}" title="${c.chId} · ${esc(c.name)}" data-ch="${esc(chKey(c))}">${c.chId} ${esc(c.name.replace(/^foc\./,''))}</button>`).join('')}</div><div class="scope-acts">${select('span',spanChoices)}${select('ymode',['Shared','Stacked'])}${btn('hold',paused?'Play':'Radio',paused?'波形已暂停，点击恢复实时跟随':'正在实时跟随最新波形（点击暂停/冻结）',paused?'恢复跟随':'跟随中',paused?'follow-btn paused':'follow-btn live')}${btn('auto','Expand','自动 Y 轴并居中触发电平','AutoSet')}${btn('cursor','Crosshair','A/B 游标','',p.cursor==='1'?'active':'')}${btn('snap','Camera','导出 PNG')}</div></div><div class="row trig-row"><small>MODE</small>${select('mode',['Roll','Auto','Normal','Single'])}${select('edge',['Rising','Falling'])}${pick('src')}${field('level','电平',0)}${field('hyst','迟滞',0)}${field('pre','前置%',30)}${field('holdoff','Holdoff ms',0)}${btn('arm','RefreshCw','重置触发并返回实时跟随','Rearm')}<small class="status"></small></div>`
   const chipStrip=tools.querySelector<HTMLElement>('.chip-strip')
   if(chipStrip){
    chipStrip.scrollLeft=chipScrollLeft
    chipStrip.addEventListener('scroll',()=>{chipScrollLeft=chipStrip.scrollLeft},{passive:true})
    chipStrip.addEventListener('wheel',e=>{
     if(chipStrip.scrollWidth<=chipStrip.clientWidth)return
     const unit=e.deltaMode===1?28:e.deltaMode===2?chipStrip.clientWidth:1
     const delta=(Math.abs(e.deltaY)>=Math.abs(e.deltaX)?e.deltaY:e.deltaX)*unit
     if(delta!==0){
      e.preventDefault()
      chipStrip.scrollLeft+=delta
      chipScrollLeft=chipStrip.scrollLeft
     }
    },{passive:false})
    chipStrip.addEventListener('contextmenu',e=>{
     e.preventDefault()
    })
    chipStrip.addEventListener('click',e=>{
     if(performance.now()<suppressClickUntil){
      e.preventDefault()
      e.stopPropagation()
      suppressClickUntil=0
     }
    },true)
    chipStrip.addEventListener('mousedown',e=>{
     if(e.button!==0&&e.button!==2)return
     if(chipStrip.scrollWidth<=chipStrip.clientWidth)return
     cleanupChipDrag()
     const startX=e.clientX,startScroll=chipStrip.scrollLeft,dragBtn=e.button
     let moved=false
     if(dragBtn===2)e.preventDefault()
     const onMove=(ev:MouseEvent)=>{
      const dx=ev.clientX-startX
      if(!moved&&Math.abs(dx)>=4){
       moved=true
       chipStrip.classList.add('dragging')
      }
      if(moved){
       ev.preventDefault()
       chipStrip.scrollLeft=startScroll-dx
       chipScrollLeft=chipStrip.scrollLeft
      }
     }
     const finish=()=>{
      window.removeEventListener('mousemove',onMove)
      window.removeEventListener('mouseup',finish)
      window.removeEventListener('blur',finish)
      chipStrip.classList.remove('dragging')
      if(moved&&dragBtn===0){
       suppressClickUntil=performance.now()+250
      }
      cleanupChipDrag=()=>{}
     }
     cleanupChipDrag=()=>{
      window.removeEventListener('mousemove',onMove)
      window.removeEventListener('mouseup',finish)
      window.removeEventListener('blur',finish)
      chipStrip.classList.remove('dragging')
     }
     window.addEventListener('mousemove',onMove)
     window.addEventListener('mouseup',finish)
     window.addEventListener('blur',finish)
    })
   }
   statusEl=q('.status',tools)
   lastStatusKey=''
   statusEl.onclick=()=>{if(statusEl!.classList.contains('clickable'))switchToAutoLock()}
   const spanSel=tools.querySelector<HTMLSelectElement>('select[name="span"]')
   if(spanSel)spanSel.addEventListener('change',()=>maybeAutoMode(parseSpan(spanSel.value)))
   const modeSel=tools.querySelector<HTMLSelectElement>('select[name="mode"]')
   if(modeSel)modeSel.addEventListener('change',()=>{
    p.mode=modeSel.value
    p.modeLocked='1'
    if(p.mode!=='Roll')ensureTrigSrc(true)
    reset();setup()
   })
   const srcSel=tools.querySelector<HTMLSelectElement>('select[name="src"]')
   if(srcSel)srcSel.addEventListener('change',()=>{
    p.src=srcSel.value
    p.srcLocked='1'
    tr.rearm(trigBuf())
   })
   tools.querySelectorAll<HTMLButtonElement>('[data-ch]').forEach(b=>b.onclick=()=>{
    const id=b.dataset.ch!,set=new Set((p.traces||'').split(',').filter(Boolean))
    if(set.has(id))set.delete(id);else set.add(id)
    p.traces=[...set].join(',');reset();setup()
   })
   bind(tools,{
    auto:()=>{
     delete p.range;delete p.mid
     if(p.mode!=='Roll'){
      const prev=p.src
      ensureTrigSrc(true)
      const sEl=tools.querySelector<HTMLSelectElement>('select[name="src"]')
      if(sEl&&p.src!==prev)sEl.value=p.src
     }
     let autoMid=lastActMid
     const tb=find(p.src)?.buf
     if(tb?.count){
      const endT=tb.time()
      const st=tb.rangeStats(endT-Math.max(span*2,0.1),endT)
      if(Number.isFinite(st.min)&&Number.isFinite(st.max))autoMid=(st.min+st.max)/2
     }
     if(Number.isFinite(autoMid))p.level=String(Number(autoMid.toFixed(4)))
     const lvEl=tools.querySelector<HTMLInputElement>('input[name="level"]')
     if(lvEl)lvEl.value=p.level
     if(parseSpan(p.span)<=0.1&&p.mode==='Roll'){switchToAutoLock();return}
     tr.rearm(trigBuf())
    },
    cursor:()=>{p.cursor=p.cursor==='1'?'0':'1';setup()},
    snap:()=>snapshot(canvas),
    arm:()=>{reset();setup()},
    hold:()=>{
     if(hold||frozen){reset()}
     else{hold=true;freezeWindow(windowStart,windowStart+span);syncFollowBtn()}
    },
   })
  }
  canvas.onwheel=e=>{
   e.preventDefault()
   if(e.ctrlKey||e.shiftKey){
    const cur=parseSpan(p.span)
    const next=Math.max(1e-4,Math.min(60,cur*(e.deltaY>0?1.25:.8)))
    if(hold||frozen){
     const frac=Math.max(0,Math.min(1,e.offsetX/Math.max(1,canvas.clientWidth)))
     const anchorT=windowStart+frac*cur
     windowStart=anchorT-frac*next
     const bounds=singleLocked?frozenTimeBounds():activeTimeBounds()
     if(bounds){
      const minStart=Math.min(bounds.first,bounds.last-next)
      const maxStart=bounds.last-next
      windowStart=Math.max(minStart,Math.min(maxStart,windowStart))
     }
    }
    span=next
    p.span=formatSpan(next)
    syncSpanSelect()
    maybeAutoMode(next)
    if(!singleLocked&&(hold||frozen)){
     const liveBounds=activeTimeBounds()
     if(liveBounds&&windowStart>=liveBounds.first&&windowStart+span<=liveBounds.last){
      freezeWindow(windowStart,windowStart+span)
     }
    }
   }else{
    p.range=String(Math.max(1e-12,range*(e.deltaY>0?1.18:.85)))
    p.mid=String(mid)
   }
  }
  canvas.ondblclick=()=>{if(hold||frozen)reset()}
  canvas.onpointerdown=e=>{
   const w=canvas.clientWidth,h=canvas.clientHeight
   const idx=cursors.findIndex((a,i)=>Math.abs(a*(i<2?w:h)-(i<2?e.offsetX:e.offsetY))<9)
   if(p.cursor==='1'&&idx>=0){
    const old=cursors[idx]
    drag(e,(x,y)=>{cursors[idx]=Math.max(0,Math.min(1,old+(idx<2?x/w:y/h)))})
    return
   }
   const startWin=windowStart,startSpan=span,startMid=mid,startRange=range,wasHold=hold||!!frozen
   let panX=false,panY=false
   canvas.classList.add('grabbing')
   drag(e,(x,y)=>{
    if(!panX&&Math.abs(x)>=3)panX=true
    if(!panY&&Math.abs(y)>=3)panY=true
    if(panX){
     const bounds=singleLocked?frozenTimeBounds():activeTimeBounds()
     if(bounds){
      const minStart=Math.min(bounds.first,bounds.last-startSpan)
      const maxStart=bounds.last-startSpan
      windowStart=Math.max(minStart,Math.min(maxStart,startWin-(x/Math.max(1,w))*startSpan))
      if(!singleLocked){
       const snapTol=Math.min(startSpan*.02,0.05)
       if(windowStart>=maxStart-snapTol&&(!wasHold||x<-3)){
        hold=false;frozen=undefined;playheadT=undefined
       }else{
        hold=true;frozen=undefined
       }
      }
      syncFollowBtn()
     }
    }
    if(panY&&p.ymode!=='Stacked'){
     p.range=String(startRange)
     p.mid=String(startMid+y*2*startRange/Math.max(1,h))
    }
   },()=>{
    canvas.classList.remove('grabbing')
    if(!singleLocked&&panX&&hold)freezeWindow(windowStart,windowStart+span)
   })
  }
  timeline.ondblclick=()=>reset()
  timeline.onpointerdown=e=>{
   const bounds=singleLocked?frozenTimeBounds():activeTimeBounds();if(!bounds)return
   const {first,last}=bounds,duration=Math.max(1e-9,last-first),a=windowStart,end=a+span
   const part=Array.from(strip.children).indexOf(e.target as Element)
   drag(e,dx=>{
    const delta=dx*duration/Math.max(1,timeline.clientWidth)
    if(part===0){
     windowStart=Math.max(first,Math.min(end-.0001,a+delta))
     span=end-windowStart
     p.span=formatSpan(span);syncSpanSelect()
     if(!singleLocked){hold=true;freezeWindow(windowStart,windowStart+span)}
    }else if(part===2){
     span=Math.max(.0001,Math.min(last,end+delta)-a)
     p.span=formatSpan(span);syncSpanSelect()
     if(!singleLocked){hold=true;freezeWindow(windowStart,windowStart+span)}
    }else{
     windowStart=Math.max(first,Math.min(Math.max(first,last-span),a+delta))
     if(!singleLocked){
      const atRightEdge=windowStart+span>=last-Math.min(span*.025,0.05)
      if(atRightEdge){
       hold=false;frozen=undefined
      }else{
       hold=true;freezeWindow(windowStart,windowStart+span)
      }
     }
    }
    syncFollowBtn()
   })
  }
  const inst=life(()=>setup(),(c,w,h)=>{
   grid(c,w,h)
   const status=statusEl
   const activeTraces=traces.filter(a=>a.buf.count>0)
   if(!traces.length||!activeTraces.length){
    setStrip('0%','0%')
    setStatus('',false,false,'')
    text(c,'选择通道 · 等待采样',w/2,h/2,undefined,'center')
    return
   }
   let first=activeTraces[0].buf.time(activeTraces[0].buf.first),last=activeTraces[0].buf.time()
   for(const a of activeTraces){
    first=Math.min(first,a.buf.time(a.buf.first))
    last=Math.max(last,a.buf.time())
   }
   const duration=Math.max(1e-9,last-first)
   if(!hold&&!frozen){
    span=parseSpan(p.span)
    if(p.mode==='Roll'){
     const nowS=performance.now()*0.001
     const dtFrame=lastFrameWall>0?Math.min(0.1,Math.max(0,nowS-lastFrameWall)):0
     lastFrameWall=nowS
     if(last>lastRawLast){
      if(lastAdvanceWall>0){
       const est=Math.min(0.2,Math.max(0.004,nowS-lastAdvanceWall))
       burstPeriodS=burstPeriodS*0.8+est*0.2
      }
      lastRawLast=last
      lastAdvanceWall=nowS
     }
     if(nowS-lastAdvanceWall<0.35){
      const targetLag=Math.min(0.06,span*0.25,Math.max(0,burstPeriodS*0.85))
      const targetT=Math.max(first,last-targetLag)
      if(playheadT===undefined||Math.abs(targetT-playheadT)>span*0.5){
       playheadT=targetT
      }else{
       playheadT+=dtFrame
       playheadT+=(targetT-playheadT)*Math.min(1,dtFrame*6)
      }
      if(playheadT>last)playheadT=last
      windowStart=playheadT-span
     }else{
      playheadT=last
      windowStart=last-span
     }
    }else{
     const tb=find(p.src)?.buf
     const pre=Math.max(0,Math.min(1,+p.pre/100))
     const ho=Math.max(0,(+p.holdoff||0)*0.001)
     const tbValid=!!tb&&tb.count>0&&tb.time()>=last-Math.max(span*4,1.5)
     let hit:number|undefined
     if(tbValid){
      hit=tr.scan(tb!,p.mode,p.edge,+p.level,Math.abs(+p.hyst),span*(1-pre),ho)
     }else{
      tr.state=p.mode==='Auto'?'AUTO':'ARMED'
     }
     if(hit===undefined&&p.mode!=='Auto'){
      setStatus(tbValid?tr.state:'等待触发源数据',false,false,'')
      return
     }
     windowStart=hit===undefined?last-span:hit-span*pre
     if(hit!==undefined&&p.mode==='Single'){
      singleLocked=true
      freezeWindow(windowStart,windowStart+span)
      syncFollowBtn()
     }
    }
   }
   const data=frozen||traces,end=windowStart+span
   const left=Math.max(0,(windowStart-first)/duration)
   setStrip((left*100).toFixed(1)+'%',(Math.max(0,Math.min(1,(end-first)/duration)-left)*100).toFixed(1)+'%')
   if(status){
    if(!hold&&!frozen&&p.mode==='Roll'&&span<=0.1){
     setStatus('Roll 过快 · 切 Auto',true,true,'点击切换为 Auto 触发锁定波形，消除高速滚动模糊')
    }else{
     setStatus(hold?'HOLD':frozen?'SINGLE':(p.mode==='Roll'?'LIVE':tr.state),false,false,'')
    }
   }

   const active=data.find(a=>a.chId===p.src||chKey(a)===p.src)||data[0]
   const statsByTrace=data.map(a=>a.buf.rangeStats(windowStart,end))
   let min=Infinity,max=-Infinity
   for(const st of statsByTrace){if(st.min<min)min=st.min;if(st.max>max)max=st.max}
   if(min===Infinity){text(c,'当前窗口无数据 · 点击恢复跟随',10,22);return}

   const activeIdx=Math.max(0,data.indexOf(active))
   const actSt=statsByTrace[activeIdx]
   if(Number.isFinite(actSt.min)&&Number.isFinite(actSt.max))lastActMid=(actSt.min+actSt.max)/2
   const stacked=p.ymode==='Stacked'&&data.length>1
   const amber=themeColors.orange

   if(stacked){
    const laneH=h/data.length
    data.forEach((a,idx)=>{
     const st=statsByTrace[idx],top=idx*laneH
     if(idx>0)line(c,themeColors.border,0,top+.5,w,top+.5)
     const lRange=Math.max((st.max-st.min)*.65,1e-6),lMid=(st.max+st.min)/2
     const y=(v:number)=>top+laneH/2-(v-lMid)*(laneH-6)/(2*lRange)
     c.save();c.beginPath();c.rect(0,top,w,laneH);c.clip()
     c.beginPath();c.lineWidth=1.5;c.strokeStyle=a.color;let pen=false
     a.buf.columns(windowStart,end,w,(x,v)=>{if(!Number.isFinite(v)){pen=false;return}if(pen)c.lineTo(x,y(v));else c.moveTo(x,y(v));pen=true})
     c.stroke();c.restore()
     text(c,`${a.chId} ${fmt(st.max,2)}`,6,top+12,a.color)
     text(c,fmt(st.min,2),6,top+laneH-4,a.color)
    })
    range=Math.max((actSt.max-actSt.min)*.65,1e-6);mid=(actSt.max+actSt.min)/2
   }else{
    range=p.range?+p.range:Math.max((max-min)*.65,1e-6)
    mid=p.mid?+p.mid:(max+min)/2
    const y=(v:number)=>h/2-(v-mid)*h/(2*range)
    for(const a of data){
     c.beginPath();c.lineWidth=1.6;c.strokeStyle=a.color;let pen=false
     a.buf.columns(windowStart,end,w,(x,v)=>{if(!Number.isFinite(v)){pen=false;return}if(pen)c.lineTo(x,y(v));else c.moveTo(x,y(v));pen=true})
     c.stroke()
    }
    if(p.mode!=='Roll'){
     const level=y(+p.level)
     c.fillStyle=amber;c.beginPath();c.moveTo(0,level-6);c.lineTo(10,level);c.lineTo(0,level+6);c.fill()
    }
    for(let i=1;i<8;i+=2)text(c,fmt(mid+range*(1-i/4),2),13,h*i/8+3)
   }

   const divText=span<0.01?fmt(span*1e5,2)+' us/div':fmt(span*100,3)+' ms/div'
   text(c,divText,w-7,h-6,undefined,'right')
   const rms=actSt.n?Math.sqrt(actSt.sq/actSt.n):NaN
   const mean=actSt.n?actSt.sum/actSt.n:NaN
   const hud1=`${active.chId}  Vpp ${fmt(actSt.max-actSt.min)}  RMS ${fmt(rms)}  Mean ${fmt(mean)}`
   let hud2=''
   if(p.cursor==='1'){
    c.setLineDash([5,4])
    cursors.forEach((a,i)=>{const col=i%2?amber:themeColors.cyan;if(i<2){line(c,col,a*w,0,a*w,h);text(c,i?'B':'A',a*w+3,h-6,col)}else line(c,col,0,a*h,w,a*h)})
    c.setLineDash([])
    const dt=Math.abs(cursors[0]-cursors[1])*span
    const vScale=stacked?(2*range*data.length):2*range
    hud2=`Δt ${fmt(dt*1000)}ms  ${fmt(dt>0?1/dt:NaN)} Hz  ΔV ${fmt(Math.abs(cursors[2]-cursors[3])*vScale)}`
   }
   c.font='11px "JetBrains Mono", Consolas, monospace'
   const singleLine=hud2?hud1+'   '+hud2:hud1
   const singleW=c.measureText(singleLine).width
   if(singleW+16<=w-10){
    const bw=singleW+14,bx=Math.max(4,w-bw-4)
    c.fillStyle=themeColors.hudBg;c.fillRect(bx,3,bw,18);c.strokeStyle=themeColors.borderStrong;c.lineWidth=1;c.strokeRect(bx+.5,3.5,bw-1,17)
    text(c,singleLine,bx+bw-7,16,active.color,'right')
   }else{
    const lines=hud2?[hud1,hud2]:[hud1]
    const maxW=Math.max(...lines.map(l=>c.measureText(l).width))+14,bx=Math.max(4,w-maxW-4)
    c.fillStyle=themeColors.hudBg;c.fillRect(bx,3,maxW,lines.length*15+6);c.strokeStyle=themeColors.borderStrong;c.lineWidth=1;c.strokeRect(bx+.5,3.5,maxW-1,lines.length*15+5)
    lines.forEach((l,i)=>text(c,l,bx+maxW-7,16+i*15,i?amber:active.color,'right'))
   }
  },()=>reset())
  const baseDestroy=inst.onDestroy
  inst.onDestroy=()=>{cleanupChipDrag();cleanupChipDrag=()=>{};baseDestroy?.()}
  return inst
 }
}
