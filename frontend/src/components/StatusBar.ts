import {state as s,on} from '../core/store'
import {q,icon} from './ModalToast'

export function statusBar(){
 const el=q('#statusbar')
 el.innerHTML=`
  <div class="sb-group">
   <span class="sb-item" id="sbConn"><span class="sb-dot"></span><span id="sbConnText">未连接</span></span>
   <span class="sb-item sb-state" id="sbTarget" hidden></span>
   <span class="sb-item sb-state" id="sbOwner" hidden></span>
   <span class="sb-item" id="sbElf" hidden>${icon('FileCode2',12)}<span></span></span>
   <span class="sb-item" id="sbSvd" hidden>${icon('Cpu',12)}<span></span></span>
   <span class="sb-item sb-muted" id="sbBlocks"></span>
  </div>
  <div class="sb-group">
   <span class="sb-item sb-warn" id="sbDiag" hidden></span>
   <span class="sb-item sb-stream" id="sbStream" hidden>${icon('Radio',12)}<span></span></span>
   <span class="sb-item sb-stream" id="sbSerial" hidden>${icon('Cable',12)}<span></span></span>
   <span class="sb-item sb-mono" id="sbPerf">0 FPS | 0 点/s</span>
   <span class="sb-item sb-brand" title="CortexScope Studio v3.4.10 · Crafted by CrowieHuang &amp; Antigravity &lt;qiezibufu@gmail.com&gt;">CortexScope Studio v3.4.10</span>
  </div>`

 let frames=0
 let lastSamples=0
 let lastTime=performance.now()

 function update(){
  const dot=q('.sb-dot',el)
  dot.classList.toggle('online',!!s.driver)
  q('#sbConnText',el).textContent=s.driver?(s.mode||s.driver):(s.online?'调试器未连接':'本地服务离线')

  const tgt=q('#sbTarget',el)
  tgt.hidden=!s.driver||!s.targetState
  tgt.textContent=s.targetState.toUpperCase()
  tgt.classList.toggle('error',s.targetState==='halted')
  tgt.classList.toggle('live',s.targetState==='running')

  const owner=q('#sbOwner',el)
  const showOwner=s.ownershipMode==='external'||s.ownershipMode==='stream_only'
  owner.hidden=!showOwner
  owner.textContent=s.ownershipMode==='external'?'EXT':s.ownershipMode==='stream_only'?'STREAM':''
  owner.classList.toggle('live',s.ownershipMode==='external')

  const elf=q('#sbElf',el)
  elf.hidden=!s.elfLabel
  q('span',elf).textContent=s.elfLabel

  const svd=q('#sbSvd',el)
  svd.hidden=!s.svdLabel
  q('span',svd).textContent=s.svdLabel

  q('#sbBlocks',el).textContent=s.summary

  const stream=q('#sbStream',el)
  stream.hidden=!s.stream
  if(s.stream){
   const chTxt=s.streams.length?`${s.streams.length}ch`:'检测中…'
   const rateTxt=s.streamReqFs>0?`${Math.round(s.streamReqFs)}/${s.actualStreamHz} Hz`:`${s.actualStreamHz} Hz`
   q('span',stream).textContent=`RTT · ${chTxt} · ${rateTxt}`
  }else{
   q('span',stream).textContent=''
  }

  const ser=q('#sbSerial',el)
  ser.hidden=!s.serial
  if(s.serial){
   q('span',ser).textContent=s.serialStreams.length?`${s.serial} · ${s.serialStreams.length}ch · ${s.actualSerialHz} Hz`:`${s.serial} · ${s.serialBaud}`
  }else{
   q('span',ser).textContent=''
  }

  const diag=q('#sbDiag',el)
  const st=s.streamStats
  const parts:string[]=[]
  if(st.mismatch_count>0)parts.push(`错位 ${st.mismatch_count}`+(st.detected_channels?`(收到${st.detected_channels}路)`:''))
  if(st.dropped_seq>0)parts.push(`丢帧 ${st.dropped_seq}`)
  if(st.dropped_queue>0)parts.push(`缓冲溢出 ${st.dropped_queue}`)
  if(st.ws_gaps>0)parts.push(`WS缺口 ${st.ws_gaps}`)
  diag.hidden=!parts.length
  diag.textContent=parts.join(' · ')
 }

 function tick(){
  frames++
  const now=performance.now()
  if(now-lastTime>=1000){
   const sps=Math.round((s.sampleCount-lastSamples)*1000/(now-lastTime))
   q('#sbPerf',el).textContent=`${frames} FPS | ${sps} 点/s`
   frames=0
   lastSamples=s.sampleCount
   lastTime=now
  }
  requestAnimationFrame(tick)
 }

 on('status',update)
 on('elf',update)
 on('svd',update)
 on('channels',update)
 on('stream-stats',update)
 on('rate',update)
 update()
 requestAnimationFrame(tick)
}
