import type {Env,Config,Spec,WatchVar,StreamChannel,SymbolNode,SVDPeripheral,ServerEvent,WorkspaceState,Layout} from './types'
import {Client} from './wsClient'
import {RingBuffer} from './ringBuffer'
import {compile} from './mathExpr'
import {toast} from '../components/ModalToast'
export const palette=['#56a8f5','#6aab73','#e09953','#db5c5c','#c77dbb','#2aacb8','#d5b778','#86a5ff']
export const state={online:false,driver:'',mode:'',live:false,ocd:false,stream:'',sampling:false,rate:50,summary:'',elfLabel:'',svdLabel:'',sampleCount:0,env:null as Env|null,symbols:[] as SymbolNode[],peripherals:[] as SVDPeripheral[],watch:[] as WatchVar[],streams:[] as StreamChannel[],regs:{} as Config,warning:'',logs:[[] as string[],[] as string[],[] as string[]],layout:[] as Layout[],settings:{} as Config}
const s=state,client=new Client(),bus=new EventTarget()
export const send=client.send.bind(client)
export function on(key:string,fn:()=>void){bus.addEventListener(key,fn);return ()=>bus.removeEventListener(key,fn)}
export function emit(key:string){bus.dispatchEvent(new Event(key))}
export function log(msg:string,tab=0){const arr=s.logs[tab];arr.push(tab===2?msg:new Date().toLocaleTimeString()+'  '+msg+'\n');if(arr.length>1500)arr.shift();emit('logs')}
export function fail(msg:string){toast(msg,true);log(msg)}
export const channels=():StreamChannel[]=>[...s.streams,...s.watch]
export const find=(id:string)=>channels().find(c=>c.chId===id)
export const specs=()=>s.watch.map(c=>c.spec)
const pending:WatchVar[]=[]
let acks=0
export function watch(vars:Spec[]){
 const next=vars.map((spec,i)=>{
 const old=s.watch.find(c=>c.spec===spec||(c.spec.address===spec.address&&c.spec.name===spec.name&&c.spec.bitOffset===spec.bitOffset&&c.spec.formula===spec.formula))
 return {...(old||{buf:new RingBuffer(),calc:compile(spec.formula||'x'),min:Infinity,max:-Infinity}),spec,name:spec.name,chId:'CH'+(i+1),color:palette[i%8]}
 })
 send({cmd:'set_watch',vars});acks++;s.watch=next;s.summary='';emit('channels')
}
export function add({name,address,type,size,bitOffset,bitSize,access}:Spec){
 if(s.watch.some(c=>c.name===name&&c.spec.address===address))return toast('已添加 '+name)
 if(![1,2,4,8].includes(size))throw Error('不支持的变量长度 '+size)
 watch([...specs(),{name,address,type,size,bitOffset,bitSize,access}])
}
export function write(c:WatchVar,value:number){
 const spec=c.spec
 if(!s.live||spec.access==='read-only')throw Error('当前变量或调试器不支持写入')
 const bits=spec.bitSize||spec.size*8,signed=spec.type.startsWith('i')
 if(!Number.isFinite(value)||(/^(u?int|bool)/.test(spec.type)&&(!Number.isSafeInteger(value)||value<(signed?-(2**(bits-1)):0)||value>=2**(signed?bits-1:bits)))||spec.type==='float'&&Math.abs(value)>3.40282346e38)throw Error('写入值超出类型范围')
 send({...spec,cmd:'write_var',value});pending.push(c);c.ack='…';c.failed=false
}
export const labels='ia,ib,ic,id,iq,theta_e,ta,tb'
function sample(stream:boolean,i:number,t:number,y:number,raw?:bigint){
 if(i===0)s.sampleCount++
 if(stream){s.streams[i]?.buf.push(t,y);return}
 if(acks||!s.watch[i])return
 const c=s.watch[i];c.value=y;c.rawBits=raw;const v=c.calc(y);c.buf.push(t,v)
 if(Number.isFinite(v)){c.min=Math.min(v,c.min);c.max=Math.max(v,c.max)}
}
function receive(e:ServerEvent){
 if(e.error)fail(e.error)
 switch(e.type){
 case 'connection_status':s.driver=e.connected?e.driver:'';s.mode=e.mode;s.live=e.capabilities.live_write;s.sampling=false;s.regs={};s.warning='';emit('regs');log(e.mode);break
 case 'openocd_status':s.ocd=e.running;break
 case 'env_info':s.env=e;emit('env');break
 case 'stream_status':s.stream=e.running?e.source:'';if(e.running){s.streams=e.channels.map((c,i)=>({...c,color:palette[i%8],buf:new RingBuffer()}));emit('channels')}break
 case 'sampling_status':s.sampling=e.running;if(e.rate)s.rate=e.rate;break
 case 'elf_symbols':{const base=e.path.split(/[\\/]/).pop()||e.path;s.symbols=e.symbols;s.elfLabel=`${e.count} 符号 · ${base}`;emit('elf');break}
 case 'svd_peripherals':s.peripherals=e.peripherals;s.svdLabel=`SVD · ${e.device}`;emit('svd');break
 case 'cpu_registers':s.regs=e.registers;s.warning=e.warning||'';emit('regs');break
 case 'watch_ack':acks=Math.max(0,acks-1);s.summary=`${e.count} vars → ${e.blocks-e.mmio_blocks} RAM blocks + ${e.mmio_blocks} MMIO`;break
 case 'write_ack':{
 const c=pending.shift()
 if(!c)break
 if(e.readback_raw){c.rawBits=BigInt(e.readback_raw);c.value=e.readback_value??NaN}
 c.ack=!e.ok?'失败':e.readback_raw?'✓ '+e.readback_value:'无回读';c.failed=!e.ok
 if(!e.ok||e.readback_raw)emit('flash:'+c.spec.address)
 log(c.name+' '+c.ack);break}
 case 'workspace_saved':toast('已保存 '+e.path);break
 case 'workspace_data':restore(e.payload);break
 case 'openocd_log':return log(e.level+' '+e.text,1)
 case 'rtt_text':return log(e.text,2)
 case 'error':case 'elf_error':return fail(e.message)
 }
 emit('status')
}
function restore(p:WorkspaceState){watch(p.vars);s.layout=p.layout;s.rate=p.rate;s.settings=p.settings;document.getElementById('watch')!.style.height=p.height+'px';emit('restore');toast('已加载工作区')}
export function start(){
 window.onerror=(_,f,l,col,err)=>fail(err?.message||String(_))
 window.onunhandledrejection=e=>fail(String(e.reason))
 client.addEventListener('open',()=>{s.online=true;send({cmd:'get_env'});if(s.watch.length)watch(specs());emit('status')})
 client.addEventListener('close',()=>{if(s.online)fail('本地服务已断开，正在重连');s.online=s.live=s.ocd=s.sampling=false;s.driver=s.stream='';acks=pending.length=0;emit('status')})
 client.connect(sample,receive)
}