import {state as s,on} from '../core/store'
import {q,icon,btn,bind,input} from './ModalToast'
export function logs(){
 let tab=0,dirty=false
 const r=q('footer')
 r.innerHTML=`<div class="bar">${icon('Terminal')}${['System','OpenOCD','RTT Console','Serial COM'].map(t=>'<button class="tab">'+t+'</button>').join('')}<i></i><label><input type="checkbox" checked>自动滚动</label>${btn('clear','Trash2','清空日志')}${btn('fold','ChevronDown','展开 / 收起')}</div><pre></pre>`
 const p=q('pre',r),tabs=r.querySelectorAll<HTMLButtonElement>('.tab')
 function syncToggle(){document.querySelector('nav [data-id="log-toggle"]')?.classList.toggle('active',r.classList.contains('open'))}
 function update(){dirty=false;syncToggle();if(!r.classList.contains('open'))return;p.textContent=s.logs[tab].join('');if(input('input',r).checked)p.scrollTop=p.scrollHeight}
 tabs.forEach((b,i)=>b.onclick=()=>{if(tab===i)r.classList.toggle('open');else r.classList.add('open');tab=i;tabs.forEach(t=>t.classList.toggle('active',b===t));update()})
 tabs[0].classList.add('active')
 bind(r,{clear:()=>{s.logs[tab]=[];update()},fold:()=>tabs[tab].click()})
 on('toggle-logs',()=>{r.classList.toggle('open');update()})
 on('logs',()=>dirty=true);setInterval(()=>{if(dirty)update()},100)
}