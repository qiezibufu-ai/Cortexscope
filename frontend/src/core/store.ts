import type {Env,Config,Spec,WatchVar,StreamChannel,SymbolNode,SVDPeripheral,ServerEvent,WorkspaceState,WorkspaceSummary,Layout,RttControlBlock,RttScanInfo,StreamStats,UserPluginFile} from './types'
import {Client} from './wsClient'
import {RingBuffer} from './ringBuffer'
import {compile} from './mathExpr'
import {toast} from '../components/ModalToast'

export const palette=['#56a8f5','#6aab73','#e09953','#db5c5c','#c77dbb','#2aacb8','#d5b778','#86a5ff']
export const labels='ia,ib,ic,id,iq,theta_e,ta,tb'

export const state={
 online:false,
 driver:'',
 mode:'',
 targetState:'',
 live:false,
 ocd:false,
 stream:'',
 sampling:false,
 rate:50,
 summary:'',
 elfPath:'',
 elfLabel:'',
 svdPath:'',
 svdLabel:'',
 rttCb:null as RttControlBlock|null,
 rttScan:null as RttScanInfo|null,
 rttConsole:{running:false,channel:0,port:9091},
 sampleCount:0,
 watchSampleCount:0,
 streamSampleCount:0,
 streamReqFs:0,
 actualWatchHz:0,
 actualStreamHz:0,
 dataVersion:0,
 env:null as Env|null,
 workspaces:[] as string[],
 workspaceItems:[] as WorkspaceSummary[],
 currentWorkspace:'',
 lastExport:null as {name:string;payload:WorkspaceState}|null,
 pluginDir:'',
 userPlugins:[] as UserPluginFile[],
 symbols:[] as SymbolNode[],
 peripherals:[] as SVDPeripheral[],
 watch:[] as WatchVar[],
 streams:[] as StreamChannel[],
 regs:{} as Config,
 warning:'',
 streamStats:{dropped_queue:0,dropped_seq:0,mismatch_count:0,detected_channels:0,ws_gaps:0} as StreamStats,
 logs:[[] as string[],[] as string[],[] as string[]],
 layout:[] as Layout[],
 settings:{} as Config,
}

const s=state,client=new Client(),bus=new EventTarget()
export const send=client.send.bind(client)
export function on(key:string,fn:()=>void){bus.addEventListener(key,fn);return ()=>bus.removeEventListener(key,fn)}
export function emit(key:string){bus.dispatchEvent(new Event(key))}
export function log(msg:string,tab=0){
 const arr=s.logs[tab]
 arr.push(tab===2?msg:new Date().toLocaleTimeString()+'  '+msg+'\n')
 if(arr.length>1500)arr.shift()
 emit('logs')
}
export function fail(msg:string){toast(msg,true);log(msg)}
export const channels=():StreamChannel[]=>[...s.streams,...s.watch]
export const find=(id:string)=>channels().find(c=>c.chId===id||c.uid===id)
export const specs=()=>s.watch.map(c=>({...c.spec,uid:c.uid}))
export function knownExprVars():Set<string>{
 const out=new Set<string>()
 for(const c of s.watch){out.add(c.chId);out.add(c.name)}
 for(const c of s.streams){out.add(c.chId);out.add(c.name)}
 return out
}
export function resolveVar(name:string):number{
 const low=name.toLowerCase()
 const w=s.watch.find(c=>c.chId.toLowerCase()===low||c.name===name)||s.watch.find(c=>c.name.toLowerCase()===low)
 if(w)return w.lastCalc!==undefined?w.lastCalc:(w.value??NaN)
 const st=s.streams.find(c=>c.chId.toLowerCase()===low||c.name===name)||s.streams.find(c=>c.name.toLowerCase()===low)
 if(st)return st.lastCalc!==undefined?st.lastCalc:(st.buf.count?st.buf.at():NaN)
 return NaN
}

let uidSeq=1
function syncUidSeq(uid:string){
 const m=/^w_(\d+)$/.exec(uid)
 if(m)uidSeq=Math.max(uidSeq,Number(m[1])+1)
}
function nextUid(used:Set<string>){
 let cand='w_'+(uidSeq++)
 while(used.has(cand))cand='w_'+(uidSeq++)
 return cand
}

interface PendingReq{uid:string;address:string;bitOffset?:number;bitSize?:number;immediate:boolean}
let reqSeq=1
const pendingByReq=new Map<number,PendingReq>()
const inFlightByUid=new Set<string>()
const queuedByUid=new Map<string,{value:number;immediate:boolean}>()
const lastWriteTsByUid=new Map<string,number>()
const flushTimerByUid=new Map<string,number>()

function cancelPendingForUid(uid:string){
 queuedByUid.delete(uid)
 const t=flushTimerByUid.get(uid)
 if(t){clearTimeout(t);flushTimerByUid.delete(uid)}
}

let acks=0
export function watch(vars:Spec[]){
 const usedUids=new Set<string>()
 const usedOld=new Set<WatchVar>()
 const next=vars.map((spec,i)=>{
  // Prefer exact identity match first, then unused uid match; NEVER reuse one old entry twice!
  let old=s.watch.find(c=>
   !usedOld.has(c)&&
   c.spec.address===spec.address&&
   c.spec.name===spec.name&&
   c.spec.type===spec.type&&
   c.spec.size===spec.size&&
   c.spec.bitOffset===spec.bitOffset&&
   c.spec.bitSize===spec.bitSize
  )
  let sameIdentity=!!old
  if(!old&&spec.uid){
   old=s.watch.find(c=>!usedOld.has(c)&&c.uid===spec.uid)
   sameIdentity=!!old&&(
    old.spec.address===spec.address&&
    old.spec.name===spec.name&&
    old.spec.type===spec.type&&
    old.spec.size===spec.size&&
    old.spec.bitOffset===spec.bitOffset&&
    old.spec.bitSize===spec.bitSize
   )
  }
  if(old)usedOld.add(old)
  let uid=old?.uid||spec.uid||''
  if(!uid||usedUids.has(uid))uid=nextUid(usedUids)
  syncUidSeq(uid)
  usedUids.add(uid)

  const formula=spec.formula||'x'
  const oldFormula=old?.spec.formula||'x'
  const formulaChanged=!!old&&formula!==oldFormula
  const addrChanged=!!old&&(!sameIdentity||Boolean(spec.stale))
  if(addrChanged)cancelPendingForUid(uid)

  const cleanSpec:Spec={...spec,uid}
  const reuse=!!old&&sameIdentity&&!formulaChanged
  return {
   uid,
   spec:cleanSpec,
   name:spec.name,
   chId:'CH'+(i+1),
   color:palette[i%8],
   buf:reuse?old!.buf:new RingBuffer(200000,true),
   formula,
   unit:cleanSpec.unit||'',
   calc:reuse?old!.calc:compile(formula),
   rawBits:reuse?old!.rawBits:undefined,
   value:reuse?old!.value:undefined,
   lastCalc:reuse?old!.lastCalc:undefined,
   prevSampleT:reuse?old!.prevSampleT:undefined,
   min:reuse?old!.min:Infinity,
   max:reuse?old!.max:-Infinity,
   ack:addrChanged?undefined:old?.ack,
   ackStatus:addrChanged?undefined:old?.ackStatus,
   failed:addrChanged?false:old?.failed,
  }
 })

 // Cancel queued timers for removed watch variables
 for(const old of s.watch){
  if(!usedUids.has(old.uid))cancelPendingForUid(old.uid)
 }

 send({cmd:'set_watch',vars:next.map(c=>c.spec)})
 acks++
 s.watch=next
 s.summary=''
 s.dataVersion++
 emit('channels')
}

export function add(spec:Spec){
 if(s.watch.some(c=>c.name===spec.name&&c.spec.address===spec.address&&c.spec.bitOffset===spec.bitOffset))return toast('已添加 '+spec.name)
 if(![1,2,4,8].includes(spec.size))throw Error('不支持的变量长度 '+spec.size)
 watch([...specs(),{
  name:spec.name,
  address:spec.address,
  type:spec.type,
  size:spec.size,
  bitOffset:spec.bitOffset,
  bitSize:spec.bitSize,
  access:spec.access,
  readAction:spec.readAction,
  modifiedWriteValues:spec.modifiedWriteValues,
  enums:spec.enums,
  inferredType:spec.inferredType,
 }])
}

export function setStreamFormula(chId:string,formula:string,unit:string){
 const c=s.streams.find(x=>x.chId===chId)
 if(!c)return
 const clean=(formula||'x').trim()||'x'
 c.formula=clean
 c.unit=(unit||'').trim()
 c.calc=compile(clean)
 c.buf=new RingBuffer(200000,false)
 c.min=Infinity;c.max=-Infinity
 c.lastCalc=undefined;c.prevSampleT=undefined
 s.dataVersion++
 emit('channels')
}

export function resetChannelMinMax(chIdOrUid:string){
 const w=s.watch.find(c=>c.uid===chIdOrUid||c.chId===chIdOrUid)
 const st=!w?s.streams.find(c=>c.chId===chIdOrUid):undefined
 const t=w||st
 if(!t)return
 t.min=Infinity;t.max=-Infinity
 t.calc.reset();t.prevSampleT=undefined
 emit('channels')
}

export function clearMinMax(){
 for(const c of s.watch){c.min=Infinity;c.max=-Infinity;c.calc.reset();c.prevSampleT=undefined}
 for(const c of s.streams){c.min=Infinity;c.max=-Infinity;c.calc.reset();c.prevSampleT=undefined}
 emit('channels')
}

function sendWriteNow(c:WatchVar,value:number,immediate=false){
 const spec=c.spec
 if(!s.live||spec.access==='read-only'||spec.stale)throw Error('当前变量或调试器不支持写入')
 const bits=spec.bitSize||spec.size*8,signed=spec.type.startsWith('i')
 if(!Number.isFinite(value)||(/^(u?int|bool)/.test(spec.type)&&(!Number.isSafeInteger(value)||value<(signed?-(2**(bits-1)):0)||value>=2**(signed?bits-1:bits)))||spec.type==='float'&&Math.abs(value)>3.40282346e38)
  throw Error('写入值超出类型范围')
 const reqId=reqSeq++
 pendingByReq.set(reqId,{uid:c.uid,address:spec.address,bitOffset:spec.bitOffset,bitSize:spec.bitSize,immediate})
 inFlightByUid.add(c.uid)
 lastWriteTsByUid.set(c.uid,performance.now())
 c.ack='…';c.ackStatus='pending';c.failed=false
 send({...spec,cmd:'write_var',reqId,value})
}

export function write(c:WatchVar,value:number){
 sendWriteNow(c,value,true)
}

function scheduleQueuedWrite(uid:string){
 if(inFlightByUid.has(uid)||flushTimerByUid.has(uid))return
 const queued=queuedByUid.get(uid)
 if(!queued)return
 const elapsed=performance.now()-(lastWriteTsByUid.get(uid)||0)
 const wait=queued.immediate?0:Math.max(0,40-elapsed)
 const fire=()=>{
  flushTimerByUid.delete(uid)
  if(inFlightByUid.has(uid))return
  const entry=queuedByUid.get(uid)
  if(!entry)return
  queuedByUid.delete(uid)
  const target=s.watch.find(w=>w.uid===uid)
  if(!target||target.spec.stale||target.spec.access==='read-only')return
  try{sendWriteNow(target,entry.value,entry.immediate)}catch(err){fail(String(err))}
 }
 if(wait===0)fire()
 else flushTimerByUid.set(uid,window.setTimeout(fire,wait))
}

/** Coalescing live-tuning write: max 1 in-flight request per variable, <=25Hz while dragging. */
export function writeCoalesced(c:WatchVar,value:number,immediate=false):'sent'|'queued'{
 if(immediate){
  const t=flushTimerByUid.get(c.uid)
  if(t){clearTimeout(t);flushTimerByUid.delete(c.uid)}
  queuedByUid.delete(c.uid)
  if(inFlightByUid.has(c.uid)){
   queuedByUid.set(c.uid,{value,immediate:true})
   return 'queued'
  }
  sendWriteNow(c,value,true)
  return 'sent'
 }
 queuedByUid.set(c.uid,{value,immediate:false})
 if(inFlightByUid.has(c.uid)||flushTimerByUid.has(c.uid))return 'queued'
 const prev=lastWriteTsByUid.get(c.uid)||0
 if(performance.now()-prev>=40){
  const entry=queuedByUid.get(c.uid)!;queuedByUid.delete(c.uid)
  sendWriteNow(c,entry.value,false)
  return 'sent'
 }
 scheduleQueuedWrite(c.uid)
 return 'queued'
}

/** Build symbol map where duplicate names map to `null` (ambiguous -> never auto-write). */
function flattenSymbols(nodes:SymbolNode[],out=new Map<string,SymbolNode|null>()){
 for(const n of nodes){
  if(!n.children?.length){
   out.set(n.name,out.has(n.name)?null:n)
  }else{
   flattenSymbols(n.children,out)
  }
 }
 return out
}

function rebindWatchesAfterElf(symbols:SymbolNode[]){
 if(!s.watch.length)return
 const symMap=flattenSymbols(symbols)
 let moved=0,staleCnt=0,recovered=0,changed=false
 const updated:Spec[]=[]
 for(const w of s.watch){
  const sp=w.spec
  const addrNum=parseInt(sp.address,16)
  if((addrNum>=0x40000000&&addrNum<0x60000000)||addrNum>=0xE0000000){
   updated.push(sp)
   continue
  }
  if(!symMap.has(sp.name)){
   if(!sp.stale){staleCnt++;changed=true;updated.push({...sp,stale:true})}
   else updated.push(sp)
   continue
  }
  const hit=symMap.get(sp.name)
  if(hit===null){
   if(!sp.stale){staleCnt++;changed=true;updated.push({...sp,stale:true})}
   else updated.push(sp)
   continue
  }
  const layoutMismatch=
   hit!.size!==sp.size||
   hit!.type!==sp.type||
   hit!.bitOffset!==sp.bitOffset||
   hit!.bitSize!==sp.bitSize
  if(layoutMismatch){
   staleCnt++;changed=true
   updated.push({...sp,address:hit!.address,stale:true})
   continue
  }
  const addrMoved=hit!.address!==sp.address
  const wasStale=Boolean(sp.stale)
  if(addrMoved||wasStale){
   if(addrMoved)moved++
   if(wasStale)recovered++
   changed=true
   updated.push({...sp,address:hit!.address,enums:hit!.enums||sp.enums,stale:false})
  }else{
   updated.push(sp)
  }
 }
 if(changed){
  watch(updated)
  const parts:string[]=[]
  if(moved)parts.push(`${moved} 个地址已自动重绑定`)
  if(recovered)parts.push(`${recovered} 个已恢复`)
  if(staleCnt)parts.push(`${staleCnt} 个已标为失效只读`)
  toast(`ELF 更新：${parts.join('，')}`)
 }
}

// Same-frame lazy evaluation state so cross-channel formulas (e.g. CH1 = x - CH2) see current-row values
let rowEvalActive=false
let rowEvalStream=false
let rowEvalT=0
let rowEvalRaw:Float64Array|null=null
let rowEvalCount=0
let rowEvalState:Uint8Array|null=null // 0=todo, 1=visiting, 2=done

function evalChannelInRow(isStream:boolean,idx:number):number{
 const list=isStream?s.streams:s.watch
 const c=list[idx]
 if(!c||!rowEvalRaw||!rowEvalState)return NaN
 if(rowEvalState[idx]===2)return c.lastCalc??NaN
 if(rowEvalState[idx]===1)return c.value??NaN // cycle guard
 rowEvalState[idx]=1
 const y=rowEvalRaw[idx]
 let v=NaN
 if(Number.isFinite(y)){
  const dt=c.prevSampleT!==undefined&&rowEvalT>=c.prevSampleT?rowEvalT-c.prevSampleT:0
  c.prevSampleT=rowEvalT
  v=c.formula==='x'?y:c.calc(y,{t:rowEvalT,dt,resolve:resolveVarInRow})
 }
 c.lastCalc=v
 rowEvalState[idx]=2
 return v
}

function resolveVarInRow(name:string):number{
 const low=name.toLowerCase()
 if(rowEvalActive){
  const list=rowEvalStream?s.streams:s.watch
  const lim=Math.min(rowEvalCount,list.length)
  for(let i=0;i<lim;i++){
   const c=list[i]
   if(c.chId.toLowerCase()===low||c.name===name||c.name.toLowerCase()===low){
    return evalChannelInRow(rowEvalStream,i)
   }
  }
 }
 return resolveVar(name)
}

function sampleRow(stream:boolean,t:number,vals:Float64Array,raws:BigUint64Array|null,k:number){
 if(!stream&&acks)return
 const list=stream?s.streams:s.watch
 const n=Math.min(k,list.length)
 if(!n)return
 s.sampleCount++
 if(stream)s.streamSampleCount++
 else s.watchSampleCount++
 s.dataVersion++

 if(!rowEvalState||rowEvalState.length<n)rowEvalState=new Uint8Array(n)
 else rowEvalState.fill(0,0,n)
 rowEvalActive=true;rowEvalStream=stream;rowEvalT=t;rowEvalRaw=vals;rowEvalCount=n

 // Pass 1: publish raw values & rawBits across all channels in this frame
 for(let i=0;i<n;i++){
  const c=list[i]
  const y=vals[i]
  c.value=y
  if(!stream){
   const w=c as WatchVar
   w.rawBits=Number.isFinite(y)&&raws?raws[i]:undefined
  }
 }
 // Pass 2: lazily evaluate formulas with same-frame peer resolution & cycle guard
 try{
  for(let i=0;i<n;i++){
   const c=list[i]
   const v=evalChannelInRow(stream,i)
   c.buf.push(t,v)
   if(Number.isFinite(v)){c.min=Math.min(v,c.min);c.max=Math.max(v,c.max)}
  }
 }finally{
  rowEvalActive=false;rowEvalRaw=null
 }
}

function receive(e:ServerEvent){
 if(e.error&&e.type!=='write_ack')fail(e.error)
 switch(e.type){
 case 'connection_status':
  s.driver=e.connected?e.driver:''
  s.mode=e.mode
  s.targetState=e.target_state||''
  s.live=e.capabilities.live_write
  if(!e.connected){
   s.sampling=false;s.regs={};s.warning=''
   s.rttScan=null;s.rttConsole={running:false,channel:0,port:9091}
   s.actualStreamHz=0;s.streamReqFs=0
   emit('regs');emit('rtt');emit('rate')
  }
  log(e.mode+(s.targetState?` [${s.targetState}]`:''))
  break
 case 'openocd_status':
  s.ocd=e.running
  break
 case 'env_info':
  s.env=e;emit('env');break
 case 'workspaces_list':
  s.workspaces=e.names
  s.workspaceItems=e.items||e.names.map(name=>({name,mtime:0,size:0,var_count:0,panel_count:0,rate:50,elf_name:'',target:'',valid:true}))
  emit('workspaces');break
 case 'stream_status':
  s.stream=e.running?e.source:''
  s.streamReqFs=e.running?(e.sample_rate_hz||0):0
  s.streamStats={dropped_queue:0,dropped_seq:0,mismatch_count:0,detected_channels:0,ws_gaps:client.wsGaps}
  if(e.running){
   const same=s.streams.length===e.channels.length&&s.streams.every((c,i)=>c.chId===e.channels[i].chId&&c.name===e.channels[i].name)
   if(!same){
    s.streams=e.channels.map((c,i)=>({
     ...c,
     color:palette[i%8],
     buf:new RingBuffer(200000,false),
     formula:'x',
     unit:'',
     calc:compile('x'),
     min:Infinity,
     max:-Infinity,
    }))
   }
  }else{
   s.streams=[]
   s.actualStreamHz=0
  }
  s.dataVersion++
  emit('channels')
  emit('stream-stats')
  emit('rate')
  break
 case 'rtt_channels':
  s.rttScan={
   found:e.found,
   cb_address:e.cb_address,
   ram_start:e.ram_start,
   ram_size:e.ram_size,
   polling_interval_ms:e.polling_interval_ms,
   up_channels:e.up_channels||[],
   down_channels:e.down_channels||[],
  }
  emit('rtt')
  return
 case 'rtt_console_status':
  s.rttConsole={running:e.running,channel:e.channel,port:e.port}
  emit('rtt')
  break
 case 'stream_stats':
  s.streamStats={
   dropped_queue:e.dropped_queue,
   dropped_seq:e.dropped_seq,
   mismatch_count:e.mismatch_count,
   detected_channels:e.detected_channels,
   ws_gaps:client.wsGaps,
  }
  emit('stream-stats')
  return
 case 'stream_diag':
  log(e.message,1)
  toast(e.message,true)
  return
 case 'sampling_status':
  s.sampling=e.running
  if(e.rate)s.rate=e.rate
  if(!e.running){s.actualWatchHz=0;emit('rate')}
  break
 case 'elf_symbols':
 case 'elf_reloaded':{
  const base=e.path.split(/[\\/]/).pop()||e.path
  s.elfPath=e.path
  s.symbols=e.symbols
  s.rttCb=e.rtt_cb||null
  if(e.rtt_cb){
   s.settings.ram=e.rtt_cb.address
   s.settings.size='0x'+e.rtt_cb.size.toString(16)
  }
  s.elfLabel=`${e.count} 符号 · ${base}`
  rebindWatchesAfterElf(e.symbols)
  emit('elf')
  break
 }
 case 'svd_peripherals':
  s.svdPath=e.path
  s.peripherals=e.peripherals
  s.svdLabel=`SVD · ${e.device}`
  emit('svd')
  break
 case 'cpu_registers':
  s.regs=e.registers;s.warning=e.warning||'';emit('regs');break
 case 'watch_ack':
  acks=Math.max(0,acks-1)
  s.summary=`${e.count} vars → ${e.blocks-e.mmio_blocks} RAM blocks + ${e.mmio_blocks} MMIO`+(e.skipped_unsafe?` (跳过 ${e.skipped_unsafe} 只写/副作用寄存器)`:'')
  break
 case 'write_ack':{
  const req=e.reqId!==undefined?pendingByReq.get(e.reqId):undefined
  if(e.reqId!==undefined)pendingByReq.delete(e.reqId)
  if(req){
   inFlightByUid.delete(req.uid)
   const c=s.watch.find(w=>w.uid===req.uid)
   if(c&&c.spec.address===req.address&&c.spec.bitOffset===req.bitOffset&&c.spec.bitSize===req.bitSize){
    if(e.readback_raw){
     c.rawBits=BigInt(e.readback_raw)
     c.value=e.readback_value??NaN
     c.lastCalc=Number.isFinite(c.value)
      ?(c.formula==='x'?c.value:c.calc(c.value,{t:performance.now()*0.001,dt:0,resolve:resolveVar}))
      :NaN
    }
    const st=e.status||(e.ok?'verified':'failed')
    c.ackStatus=st
    c.failed=st==='failed'||st==='mismatch'
    c.ack=st==='verified'?'✓ '+(e.readback_value??'OK'):st==='unverified'?(e.ok?'无回读':'回读失败'):st==='mismatch'?'不匹配':'失败'
    if(c.failed&&e.error)fail(c.name+': '+e.error)
    emit('flash:'+c.uid)
    log(c.name+' '+c.ack)
    scheduleQueuedWrite(req.uid)
   }
  }
  break
 }
 case 'workspace_saved':
  s.currentWorkspace=e.name;toast('已保存工作区 '+e.name);emit('workspaces');break
 case 'workspace_data':
  s.currentWorkspace=e.name;restore(e.payload,e.name);emit('workspaces');break
 case 'workspace_deleted':
  if(s.currentWorkspace===e.name)s.currentWorkspace=''
  toast('已删除工作区 '+e.name);break
 case 'workspace_renamed':
  if(s.currentWorkspace===e.old_name)s.currentWorkspace=e.new_name
  toast(`已重命名：${e.old_name} → ${e.new_name}`);break
 case 'workspace_imported':
  toast(e.renamed?`已导入工作区 "${e.name}"（同名已自动编号）`:`已导入工作区 "${e.name}"`);break
 case 'workspace_export_data':
  s.lastExport={name:e.name,payload:e.payload};emit('workspace-export');return
 case 'plugins_list':
  s.pluginDir=e.dir;s.userPlugins=e.items||[];emit('plugins-files');return
 case 'plugin_imported':
  toast(`已导入外部插件：${e.filename}`);return
 case 'plugin_deleted':
  toast(`已删除外部插件：${e.filename}`);return
 case 'openocd_log':
  return log(e.level+' '+e.text,1)
 case 'rtt_text':
  return log(e.text,2)
 case 'notice':
  toast(e.message);log(e.message);return
 case 'error':
 case 'elf_error':
  return fail(e.message)
 }
 emit('status')
}

function restore(p:WorkspaceState,name?:string){
 if(Array.isArray(p.vars))watch(p.vars)
 s.layout=p.layout||[]
 if(p.rate)s.rate=p.rate
 s.settings=p.settings||{}
 if(p.height)document.getElementById('watch')!.style.height=p.height+'px'
 if(p.elfPath){
  send({cmd:'parse_elf',path:p.elfPath})
 }else{
  s.elfPath='';s.elfLabel='';s.symbols=[];s.rttCb=null
  send({cmd:'clear_elf'})
  emit('elf')
 }
 if(p.svdPath){
  send({cmd:'parse_svd',path:p.svdPath})
 }else{
  s.svdPath='';s.svdLabel='';s.peripherals=[]
  emit('svd')
 }
 emit('restore')
 toast(name?`已加载工作区：${name}`:'已加载工作区')
}

export function start(){
 window.onerror=(_,_f,_l,_col,err)=>fail(err?.message||String(_))
 window.onunhandledrejection=e=>fail(String(e.reason))
 const params=new URLSearchParams(location.search)
 const startupElf=params.get('elf')
 const startupWs=params.get('workspace')
 let startupDone=false
 client.addEventListener('open',()=>{
  s.online=true
  send({cmd:'get_env'})
  send({cmd:'list_workspaces'})
  send({cmd:'list_plugins'})
  if(s.watch.length)watch(specs())
  if(!startupDone){
   startupDone=true
   if(startupElf)send({cmd:'parse_elf',path:startupElf})
   if(startupWs)send({cmd:'load_workspace',name:startupWs})
  }
  emit('status')
 })
 client.addEventListener('close',()=>{
  if(s.online)fail('本地服务已断开，正在重连')
  s.online=s.live=s.ocd=s.sampling=false
  s.actualWatchHz=0;s.actualStreamHz=0;s.streamReqFs=0
  s.driver=s.stream=s.targetState=''
  s.rttScan=null;s.rttConsole={running:false,channel:0,port:9091}
  if(s.streams.length){s.streams=[];s.dataVersion++;emit('channels')}
  acks=0
  pendingByReq.clear();inFlightByUid.clear();queuedByUid.clear()
  flushTimerByUid.forEach(t=>clearTimeout(t));flushTimerByUid.clear()
  emit('rtt');emit('rate');emit('status')
 })
 client.connect(sampleRow,receive)
 const rateHist:{t:number;w:number;st:number}[]=[{t:performance.now(),w:s.watchSampleCount,st:s.streamSampleCount}]
 setInterval(()=>{
  const now=performance.now()
  if(!s.sampling&&!s.stream){
   rateHist.length=0
   rateHist.push({t:now,w:s.watchSampleCount,st:s.streamSampleCount})
   if(s.actualWatchHz||s.actualStreamHz){s.actualWatchHz=0;s.actualStreamHz=0;emit('rate')}
   return
  }
  rateHist.push({t:now,w:s.watchSampleCount,st:s.streamSampleCount})
  // 2-bucket (~1.0s) sliding window updated every 500ms for smooth yet responsive Hz readout
  while(rateHist.length>3)rateHist.shift()
  const base=rateHist[0]
  const dt=(now-base.t)/1000
  if(dt<=0)return
  s.actualWatchHz=s.sampling?Math.round((s.watchSampleCount-base.w)/dt):0
  s.actualStreamHz=s.stream?Math.round((s.streamSampleCount-base.st)/dt):0
  emit('rate')
 },500)
}
