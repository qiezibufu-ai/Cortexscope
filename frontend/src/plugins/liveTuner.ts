import type {PluginManifest,WatchVar} from '../core/types'
import {state as s,writeCoalesced} from '../core/store'
import {input,q,btn,bind,esc,modal,fmt,toast} from '../components/ModalToast'

const defaults:Record<string,number[]>={
 speed_ref:[0,4000,10],
 iq_ref:[-20,20,.1],
 id_ref:[-20,20,.1],
 kp_i:[0,10,.01],
 ki_i:[0,1,.001],
 load_torque:[0,5,.01],
 enable:[0,1,1],
}
function isMmio(addr:string){
 const n=parseInt(addr,16)
 return (n>=0x40000000&&n<0x60000000)||n>=0xE0000000
}
function isBoolVar(c:WatchVar){
 return c.spec.type==='bool'||c.spec.bitSize===1
}

export const tuner:PluginManifest={
 kind:'tuner',
 title:'Live Tuner · 参数调节',
 description:'在线合并写参、软急停与回读校验',
 create(root,p){
  let refresh:(()=>void)[]=[]
  function estop(){
   const targets=s.watch.filter(c=>{
    if(c.spec.access==='read-only'||c.spec.stale||isMmio(c.spec.address))return false
    const leaf=(c.name.split(/[.\->:]/).pop()||'').toLowerCase()
    return /^(enable|motor_enable|foc_enable|iq_ref|id_ref|speed_ref|duty|torque_ref)$/.test(leaf)
   })
   if(!targets.length){toast('未找到可急停变量（如 enable / iq_ref / id_ref / speed_ref）',true);return}
   const sent:string[]=[],queued:string[]=[],failed:string[]=[]
   for(const c of targets){
    try{
     const st=writeCoalesced(c,0,true)
     if(st==='sent')sent.push(c.name);else queued.push(c.name)
    }catch(e){
     failed.push(c.name)
     toast(c.name+': '+String(e),true)
    }
   }
   const msg=[
    sent.length?`已发送: ${sent.join(', ')}`:'',
    queued.length?`排队: ${queued.join(', ')}`:'',
    failed.length?`失败: ${failed.join(', ')}`:'',
   ].filter(Boolean).join('；')
   toast('软急停 → '+msg,failed.length>0)
  }
  function setup(){
   const vars=s.watch.filter(c=>c.spec.access!=='read-only'&&!c.spec.stale&&!isMmio(c.spec.address))
   const list=Object.keys(defaults).map(n=>'foc.'+n)
   root.innerHTML=`<div class="tools"><select><option value="">＋ 绑定变量</option>${vars.map(c=>`<option value="${esc(c.uid)}">${c.chId} · ${esc(c.name)}</option>`).join('')}</select><i></i>${btn('estop','Square','一键写 enable / iq_ref / id_ref / speed_ref = 0','急停','estop-btn')}</div><div class="scroll"></div>`
   bind(root,{estop})
   const sel=input('select',root)
   sel.onchange=()=>{
    const a=vars.find(c=>c.uid===sel.value)
    if(a){p['use:'+a.name]='1';setup()}
   }
   refresh=[]
   for(const c of vars.sort((a,b)=>list.indexOf(a.name)-list.indexOf(b.name))){
    const key='use:'+c.name
    if(!(p[key]==='1'||(p[key]===undefined&&list.includes(c.name))))continue
    const flag=isBoolVar(c),row=document.createElement('div'),range='range:'+c.name
    const short=c.name.split('.').pop()||c.name
    const [min,max,step]=p[range]?p[range].split(',').map(Number):defaults[short]||[0,100,.1]
    row.className='parameter'
    row.innerHTML=`<div class="row"><strong>${esc(c.name)}</strong><small></small><i></i>${flag?'':btn('settings','Settings2','范围与步进')}${btn('remove','X','取消绑定')}</div><div class="row">${flag?'<input type="checkbox" class="switch">':`<input type="range" min="${min}" max="${max}" step="${step}"><input type="number" min="${min}" max="${max}" step="${step}">`}</div>`
    q('.scroll',root).append(row)
    bind(row,{remove:()=>{p[key]='0';setup()}})
    if(!flag)bind(row,{settings:()=>modal('范围与步进',['Min','Max','Step'].map((k,i)=>`<label>${k}<input type="number" step="any" required name="${k}" value="${[min,max,step][i]}"></label>`).join(''),d=>{
     if(+d.Min>=+d.Max||+d.Step<=0)throw Error('范围或步进无效')
     p[range]=[d.Min,d.Max,d.Step].join(',');setup()
    })})
    const slider=input('input',row),num=q<HTMLInputElement>('[type=number]',row),badge=q('small',row)
    if(flag){
     slider.onchange=()=>writeCoalesced(c,+slider.checked,true)
    }else{
     slider.oninput=()=>{num.value=slider.value;writeCoalesced(c,+slider.value,false)}
     slider.onchange=()=>{num.value=slider.value;writeCoalesced(c,+slider.value,true)}
     num.onchange=()=>{
      if(!num.value||+num.value<min||+num.value>max)throw Error('超出设定范围')
      writeCoalesced(c,+num.value,true)
     }
     num.onkeydown=e=>{if(e.key==='Enter')num.blur()}
    }
    refresh.push(()=>{
     const st=c.ackStatus
     badge.textContent=c.ack||''
     badge.className=st==='verified'?'live':st==='unverified'?'amber':(c.failed?'error':'muted')
     if(c.value===undefined||!Number.isFinite(c.value)||row.matches(':focus-within')&&!flag)return
     if(flag)slider.checked=!!c.value
     else slider.value=num.value=fmt(c.value,6)
    })
   }
  }
  let last=0
  return {
   onInit(){},
   onChannelsChanged:setup,
   onRender(){if(performance.now()-last>100){last=performance.now();refresh.forEach(f=>f())}},
   onResize(){},
   onDestroy(){refresh=[]},
  }
 }
}
