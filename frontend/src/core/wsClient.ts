import type {Command,ServerEvent} from './types'
export type SampleRow=(kind:1|2|3,time:number,values:Float64Array,raws:BigUint64Array|null,k:number)=>void
export function decode(data:ArrayBuffer,onRow:SampleRow){
 if(data.byteLength<12)throw Error('遥测帧过短')
 const d=new DataView(data),type=d.getUint8(1),k=d.getUint16(2,true),n=d.getUint32(4,true),seqId=d.getUint32(8,true),isFloatStream=type===2||type===3
 if(d.getUint8(0)!==197||![1,2,3].includes(type)||data.byteLength!==12+n*(8+k*(isFloatStream?4:16)))throw Error('遥测帧无效')
 const vals=new Float64Array(k)
 const raws=isFloatStream?null:new BigUint64Array(k)
 let p=12
 for(let j=0;j<n;j++){
  const t=d.getFloat64(p,true);p+=8
  for(let i=0;i<k;i++){
   if(isFloatStream){vals[i]=d.getFloat32(p,true);p+=4}
   else{vals[i]=d.getFloat64(p,true);raws![i]=d.getBigUint64(p+8,true);p+=16}
  }
  onRow(type as 1|2|3,t,vals,raws,k)
 }
 return {seqId,type,k,n}
}
export class Client extends EventTarget{
 ws!:WebSocket
 lastWatchSeq=0
 lastStreamSeq=0
 lastSerialSeq=0
 wsGaps=0
 private reconnectTimer=0
 connect(onRow:SampleRow,receive:(e:ServerEvent)=>void){
  const params=new URLSearchParams(location.search)
  const wsPort=params.get('ws_port')||'8765'
  const token=params.get('token')
  const url=token?`ws://127.0.0.1:${wsPort}/?token=${encodeURIComponent(token)}`:`ws://127.0.0.1:${wsPort}`
  const ws=this.ws=new WebSocket(url)
  ws.binaryType='arraybuffer'
  ws.onopen=()=>{this.lastWatchSeq=0;this.lastStreamSeq=0;this.lastSerialSeq=0;this.dispatchEvent(new Event('open'))}
  ws.onclose=ev=>{
   this.dispatchEvent(new Event('close'))
   clearTimeout(this.reconnectTimer)
   if(ev.code===4401)return
   this.reconnectTimer=window.setTimeout(()=>this.connect(onRow,receive),1500)
  }
  ws.onmessage=({data})=>{
   if(typeof data==='string'){receive(JSON.parse(data));return}
   const info=decode(data,onRow)
   if(info.type===2){
    if(this.lastStreamSeq>0&&info.seqId>this.lastStreamSeq+1)this.wsGaps+=info.seqId-this.lastStreamSeq-1
    this.lastStreamSeq=info.seqId
   }else if(info.type===3){
    if(this.lastSerialSeq>0&&info.seqId>this.lastSerialSeq+1)this.wsGaps+=info.seqId-this.lastSerialSeq-1
    this.lastSerialSeq=info.seqId
   }else{
    if(this.lastWatchSeq>0&&info.seqId>this.lastWatchSeq+1)this.wsGaps+=info.seqId-this.lastWatchSeq-1
    this.lastWatchSeq=info.seqId
   }
  }
 }
 send(cmd:Command){if(!this.ws||this.ws.readyState!==WebSocket.OPEN)throw Error('本地服务未连接');this.ws.send(JSON.stringify(cmd))}
}
