import type {Command,ServerEvent} from './types'
type Sample=(stream:boolean,index:number,time:number,value:number,raw?:bigint)=>void
export function decode(data:ArrayBuffer,sample:Sample){
 if(data.byteLength<12)throw Error('遥测帧过短')
 const d=new DataView(data),type=d.getUint8(1),k=d.getUint16(2,true),n=d.getUint32(4,true),seqId=d.getUint32(8,true),stream=type===2
 if(d.getUint8(0)!==197||![1,2].includes(type)||data.byteLength!==12+n*(8+k*(stream?4:16)))throw Error('遥测帧无效')
 let p=12
 for(let j=0;j<n;j++){const t=d.getFloat64(p,true);p+=8
 for(let i=0;i<k;i++){if(stream){sample(true,i,t,d.getFloat32(p,true));p+=4}else{sample(false,i,t,d.getFloat64(p,true),d.getBigUint64(p+8,true));p+=16}}}
 return {seqId,type,k,n}
}
export class Client extends EventTarget{
 ws!:WebSocket
 connect(sample:Sample,receive:(e:ServerEvent)=>void){
 const wsPort=new URLSearchParams(location.search).get('ws_port')||'8765'
 const ws=this.ws=new WebSocket(`ws://127.0.0.1:${wsPort}`)
 ws.binaryType='arraybuffer'
 ws.onopen=()=>this.dispatchEvent(new Event('open'))
 ws.onclose=()=>{this.dispatchEvent(new Event('close'));setTimeout(()=>this.connect(sample,receive),1500)}
 ws.onmessage=({data})=>{if(typeof data==='string')receive(JSON.parse(data));else decode(data,sample)}
 }
 send(cmd:Command){if(this.ws.readyState!==WebSocket.OPEN)throw Error('本地服务未连接');this.ws.send(JSON.stringify(cmd))}
}