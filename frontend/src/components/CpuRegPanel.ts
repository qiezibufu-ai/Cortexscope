import {state as s,on,send} from '../core/store'
import {btn,q,esc,bind} from './ModalToast'
export function cpu(){
 const r=q('#cpu');let prev=s.regs
 function update(){r.innerHTML=btn('refresh','RefreshCw','刷新寄存器')+(s.warning?`<span class="amber">${esc(s.warning)}</span>`:Object.entries(s.regs).map(([k,v])=>`<code class="${prev[k]&&prev[k]!==v?'changed':''}">${esc(k)} <b>${esc(v)}</b></code>`).join(''));prev=s.regs;bind(r,{refresh:()=>send({cmd:'read_registers'})})}
 on('regs',update);update()
 return ()=>{
  const open=r.classList.toggle('open')
  document.querySelector('nav [data-id="cpu-toggle"]')?.classList.toggle('active',open)
  if(open)send({cmd:'read_registers'})
 }
}