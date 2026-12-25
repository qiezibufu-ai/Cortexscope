import {state as s,on,send} from '../core/store'
import {btn,q,esc,bind} from './ModalToast'
export function cpu(){
 const r=q('#cpu');let prev=s.regs
 function update(){r.innerHTML=btn('refresh','RefreshCw','刷新寄存器')+(s.warning?`<span class="amber">${esc(s.warning)}</span>`:Object.entries(s.regs).map(([k,v])=>`<code class="${prev[k]&&prev[k]!==v?'changed':''}">${esc(k)} <b>${esc(v)}</b></code>`).join(''));prev=s.regs;bind(r,{refresh:()=>send({cmd:'read_registers'})})}
 on('regs',update);update()
 return ()=>{r.hidden=!r.hidden;if(!r.hidden)send({cmd:'read_registers'})}
}