import {state} from './store'
import {toast} from '../components/ModalToast'
const CHUNK_ROWS=4096
function download(blob:Blob,name:string){
 const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;a.click()
 setTimeout(()=>URL.revokeObjectURL(a.href),5000)
}
export function snapshot(canvas:HTMLCanvasElement){
 canvas.toBlob(blob=>{if(!blob)throw Error('PNG 编码失败');download(blob,'scope.png')})
}
export async function csv(source:'watch'|'stream'|'serial'|boolean){
 const mode=typeof source==='boolean'?(source?'stream':'watch'):source
 const cols=mode==='stream'?state.streams:mode==='serial'?state.serialStreams:state.watch
 // Snapshot immutable buffer copies BEFORE opening save dialog so live sampling never overwrites rows mid-export
 const snaps=cols.map(c=>({
  chId:c.chId,
  name:c.name,
  buf:c.buf.count?c.buf.snapshot(c.buf.time(c.buf.first),c.buf.time()):null,
 })).filter(c=>c.buf&&c.buf.count>0)

 if(!snaps.length)throw Error('没有可导出的样本')

 const idx=snaps.map(()=>0)
 const header='time_s,'+snaps.map(c=>'"'+c.chId+' '+c.name.replaceAll('"','""')+'"').join(',')
 const name=mode+'.csv'
 const api=window.pywebview?.api

 if(api?.open_save_file){
  const {handle,path}=await api.open_save_file(name,'CSV Files (*.csv)')
  if(!handle)return
  try{
   let written=0
   let batch:string[]=['\uFEFF'+header]
   while(true){
    let t=Infinity
    for(let i=0;i<snaps.length;i++){const b=snaps[i].buf!;if(idx[i]<b.count)t=Math.min(t,b.time(idx[i]))}
    if(t===Infinity)break
    batch.push(t+','+snaps.map((c,i)=>{const b=c.buf!;return idx[i]<b.count&&b.time(idx[i])===t?b.at(idx[i]++):''}).join(','))
    written++
    if(batch.length>=CHUNK_ROWS){
     await api.write_save_chunk(handle,batch.join('\r\n')+'\r\n')
     batch=[]
    }
   }
   if(batch.length)await api.write_save_chunk(handle,batch.join('\r\n')+'\r\n')
   await api.close_save_file(handle)
   toast(`已导出 ${written} 行 → ${path}`)
  }catch(err){
   await api.close_save_file(handle)
   throw err
  }
  return
 }

 const rows=[header]
 while(true){
  let t=Infinity
  for(let i=0;i<snaps.length;i++){const b=snaps[i].buf!;if(idx[i]<b.count)t=Math.min(t,b.time(idx[i]))}
  if(t===Infinity)break
  rows.push(t+','+snaps.map((c,i)=>{const b=c.buf!;return idx[i]<b.count&&b.time(idx[i])===t?b.at(idx[i]++):''}).join(','))
 }
 download(new Blob(['\uFEFF'+rows.join('\r\n')],{type:'text/csv'}),name)
}
