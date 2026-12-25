import {state} from './store'
import {toast} from '../components/ModalToast'
function download(blob:Blob,name:string){const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000)}
export function snapshot(canvas:HTMLCanvasElement){canvas.toBlob(blob=>{if(!blob)throw Error('PNG 编码失败');download(blob,'scope.png')})}
export async function csv(stream:boolean){
 const cols=stream?state.streams:state.watch,idx=cols.map(c=>c.buf.first)
 const rows=['time_s,'+cols.map(c=>'"'+c.chId+' '+c.name.replaceAll('"','""')+'"').join(',')]
 while(true){
 let t=Infinity
 cols.forEach(({buf:b},i)=>{if(idx[i]<b.count)t=Math.min(t,b.time(idx[i]))})
 if(t===Infinity)break
 rows.push(t+','+cols.map(({buf:b},i)=>idx[i]<b.count&&b.time(idx[i])===t?b.at(idx[i]++):'').join(','))
 }
 if(rows.length===1)throw Error('没有可导出的样本')
 const data='\uFEFF'+rows.join('\r\n'),name=(stream?'stream':'watch')+'.csv'
 if(window.pywebview){const path=await window.pywebview.api.save_text_file(name,data);if(path)toast(path)}
 else download(new Blob([data],{type:'text/csv'}),name)
}