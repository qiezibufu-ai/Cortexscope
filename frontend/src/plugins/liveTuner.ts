import type {PluginManifest} from '../core/types'
import {state as s,write} from '../core/store'
import {input,q,btn,bind,esc,modal,fmt} from '../components/ModalToast'
const defaults:Record<string,number[]>={speed_ref:[0,4000,10],iq_ref:[-20,20,.1],id_ref:[-20,20,.1],kp_i:[0,10,.01],ki_i:[0,1,.001],load_torque:[0,5,.01],enable:[0,1,1]}
export const tuner:PluginManifest={kind:'tuner',title:'Live Tuner · 参数调节',description:'在线写入、步进与回读',create(root,p){
 let refresh:(()=>void)[]=[]
 function setup(){
 const vars=s.watch.filter(c=>c.spec.access!=='read-only')
 const list=Object.keys(defaults).map(n=>'foc.'+n)
 root.innerHTML='<div class="tools"><select><option value="">＋ 绑定变量</option>'+vars.map(c=>`<option value="${c.chId}">${c.chId} · ${esc(c.name)}</option>`).join('')+'</select></div><div class="scroll"></div>'
 const sel=input('select',root)
 sel.onchange=()=>{const a=vars.find(c=>c.chId===sel.value);if(a){p['use:'+a.name]='1';setup()}}
 refresh=[]
 for(const c of vars.sort((a,b)=>list.indexOf(a.name)-list.indexOf(b.name))){
 const key='use:'+c.name
 if(!(p[key]==='1'||(p[key]===undefined&&list.includes(c.name))))continue
 const flag=['uint8','bool'].includes(c.spec.type),row=document.createElement('div'),range='range:'+c.name
 const [min,max,step]=p[range]?p[range].split(',').map(Number):defaults[c.name.slice(4)]||[0,100,.1]
 row.className='parameter'
 row.innerHTML=`<div class="row"><strong>${esc(c.name)}</strong><small></small><i></i>${flag?'':btn('settings','Settings2','范围与步进')}${btn('remove','X','取消绑定')}</div><div class="row">${flag?'<input type="checkbox" class="switch">':`<input type="range" min="${min}" max="${max}" step="${step}"><input type="number" min="${min}" max="${max}" step="${step}">`}</div>`
 q('.scroll',root).append(row)
 bind(row,{remove:()=>{p[key]='0';setup()}})
 if(!flag)bind(row,{settings:()=>modal('范围与步进',['Min','Max','Step'].map((k,i)=>`<label>${k}<input type="number" step="any" required name="${k}" value="${[min,max,step][i]}"></label>`).join(''),d=>{if(+d.Min>=+d.Max||+d.Step<=0)throw Error('范围或步进无效');p[range]=[d.Min,d.Max,d.Step].join(',');setup()})})
 const slider=input('input',row),num=input('[type=number]',row),badge=q('small',row)
 if(flag)slider.onchange=()=>write(c,+slider.checked)
 else{
 slider.oninput=()=>{num.value=slider.value;write(c,+slider.value)}
 num.onchange=()=>{if(!num.value||+num.value<min||+num.value>max)throw Error('超出设定范围');write(c,+num.value)}
 num.onkeydown=e=>{if(e.key==='Enter')num.blur()}
 }
 refresh.push(()=>{
 badge.textContent=c.ack||'';badge.className=c.failed?'error':'live'
 if(c.value===undefined||row.matches(':focus-within')&&!flag)return
 if(flag)slider.checked=!!c.value
 else slider.value=num.value=fmt(c.value,6)
 })
 }
 }
 let last=0
 return {onInit(){},onChannelsChanged:setup,onRender(){if(performance.now()-last>100){last=performance.now();refresh.forEach(f=>f())}},onResize(){},onDestroy(){refresh=[]}}
}}