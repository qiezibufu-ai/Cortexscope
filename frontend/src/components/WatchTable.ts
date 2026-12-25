import {q,esc,btn,bind,modal,options,fmt,drag,icon} from './ModalToast'
import {state as s,on,add,specs,watch,write} from '../core/store'
import {compile} from '../core/mathExpr'
import {cpu} from './CpuRegPanel'
import type {WatchVar} from '../core/types'
function manual(){
 modal('手动添加地址',`<label>变量名<input name="name" placeholder="可选"></label><label>物理地址<input name="address" required pattern="0[xX][0-9a-fA-F]{1,8}" value="0x20000000"></label><label>数据类型<select name="type">${options('uint32 float double uint8 int8 uint16 int16 int32 uint64 int64 bool'.split(' '))}</select></label>`,({name,address,type})=>add({name:name||address,address,type,size:type==='double'?8:type==='float'?4:type==='bool'?1:Number(type.match(/\d+/)![0])/8}))
}
function formula(c:WatchVar){
 modal('换算公式 · '+esc(c.name),`<label>表达式<input name="formula" value="${esc(c.spec.formula||'x')}" required></label><small>x 或 val 为采样值 · 例如 (x / 4095) * 3.3</small><label>单位<input name="unit" value="${esc(c.spec.unit||'')}"></label>`,d=>{compile(d.formula);watch(specs().map(v=>v===c.spec?{...v,...d}:v))})
}
function raw(c:WatchVar){
 const b=c.rawBits,s=c.spec,n=s.bitSize||s.size*8
 if(b===undefined)return '—'
 switch(s.format){
 case 'BIN':return '0b'+b.toString(2).padStart(n,'0')
 case 'DEC':return (s.type.startsWith('int')?BigInt.asIntN(n,b):b).toString()
 case 'FLOAT':{const d=new DataView(new ArrayBuffer(8));d.setBigUint64(0,b,true);return String(n===64?d.getFloat64(0,true):d.getFloat32(0,true))}
 default:return '0x'+b.toString(16).toUpperCase().padStart(Math.ceil(n/4),'0')
 }
}
export function watchTable(){
 const r=q('#watch')
 r.innerHTML=`<div class="bar">${icon('Boxes')}<strong>变量监视</strong><span id="count" class="badge"></span><small id="blocks"></small><i></i>${btn('cpu','Cpu','CPU 内核寄存器','内核寄存器')}${btn('add','Plus','手动地址','手动地址')}${btn('fold','ChevronDown','折叠监视表')}</div><div id="cpu" hidden></div><div class="scroll"><table><thead><tr>${'CH 变量名 物理地址 类型 格式值 十进制/计算值 换算公式 Min/Max 操作'.split(' ').map(t=>'<th>'+t+'</th>').join('')}</tr></thead><tbody></tbody></table></div>`
 const toggleCpu=cpu()
 bind(r,{cpu:toggleCpu,add:manual,fold:()=>r.classList.toggle('collapsed')})
 on('toggle-cpu',toggleCpu)
 q('#split').onpointerdown=e=>{const h=r.offsetHeight;r.classList.remove('collapsed');drag(e,(_,y)=>r.style.height=Math.max(36,h+y)+'px')}
 let clean:(()=>void)[]=[],updates:(()=>void)[]=[]
 function render(){
 clean.forEach(f=>f());clean=[];updates=[]
 q('#count').textContent=String(s.watch.length)
 const body=q('tbody');body.innerHTML=s.watch.length?'':`<tr><td colspan="9" class="emptyrow">${icon('Plus')} 从 ELF 符号或 SVD 外设添加变量，或 <button>手动输入地址</button></td></tr>`
 if(!s.watch.length)q('button',body).onclick=manual
 s.watch.forEach((c,i)=>{
 const a=c.spec,row=document.createElement('tr')
 row.innerHTML=`<td><span class="ch-badge" style="background:${c.color}">${c.chId}</span></td><td class="sym-name">${esc(c.name)}</td><td class="addr-cell">${esc(a.address)}</td><td><span class="type-tag">${esc(a.type)}${a.bitSize?':'+a.bitSize:''}</span></td><td class="hex-cell"><select>${options(a.size>=4?['HEX','BIN','DEC','FLOAT']:['HEX','BIN','DEC'],a.format)}</select> <span></span></td><td class="edit dec-cell" title="单击写入原始值"></td><td><button class="formula-tag">ƒx ${esc(a.formula||'x')}</button></td><td class="minmax-cell"></td><td>${btn('del','Trash2','删除')}</td>`
 body.append(row);const cell=row.cells[5],sel=q<HTMLSelectElement>('select',row)
 sel.onchange=()=>a.format=sel.value
 bind(row,{del:()=>watch(specs().filter((_,j)=>i!==j))});q('button',row).onclick=()=>formula(c)
 cell.onclick=()=>{
 if(cell.firstChild instanceof HTMLInputElement)return
 if(!s.live||a.access==='read-only')throw Error('当前变量不可写')
 const field=document.createElement('input');field.value=String(c.value??'');cell.replaceChildren(field);field.focus();field.select()
 field.onblur=()=>cell.replaceChildren()
 field.onkeydown=e=>{if(e.key==='Escape')field.blur();if(e.key==='Enter'&&field.value.trim()){write(c,Number(field.value));field.blur()}}
 }
 clean.push(on('flash:'+a.address,()=>{if(c.ack&&c.ack!=='…')cell.animate([{backgroundColor:c.failed?'#ef4444':'#15834c'},{backgroundColor:'transparent'}],850)}))
 const bits=q('.hex-cell span',row)
 updates.push(()=>{bits.textContent=raw(c);if(!cell.children.length)cell.textContent=(c.value===undefined?'—':fmt(c.calc(c.value),6))+' '+(a.unit||'');row.cells[7].textContent=fmt(c.min)+' / '+fmt(c.max)})
 })
 }
 on('channels',render);on('status',()=>q('#blocks').textContent=s.summary);render();setInterval(()=>{if(!r.classList.contains('collapsed'))updates.forEach(f=>f())},90)
}