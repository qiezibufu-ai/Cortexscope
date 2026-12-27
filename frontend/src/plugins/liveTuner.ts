import type {PluginManifest,WatchVar} from '../core/types'
import {state as s,writeCoalesced} from '../core/store'
import {TUNER_DEFAULTS,resolveTunerRange,sanitizeTunerValue,validateTunerSettings} from '../core/tunerRange'
import {input,q,btn,bind,esc,modal,fmt,toast,tipAttr} from '../components/ModalToast'

function isMmio(addr:string){
 const n=parseInt(addr,16)
 return (n>=0x40000000&&n<0x60000000)||n>=0xE0000000
}
function isBoolVar(c:WatchVar){
 return c.spec.type==='bool'||c.spec.bitSize===1
}
function safeWrite(c:WatchVar,value:number,immediate:boolean){
 try{
  writeCoalesced(c,value,immediate)
 }catch(err){
  toast(err instanceof Error?err.message:String(err),true)
 }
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
     toast(c.name+': '+(e instanceof Error?e.message:String(e)),true)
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
   const list=Object.keys(TUNER_DEFAULTS).map(n=>'foc.'+n)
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
    const flag=isBoolVar(c),row=document.createElement('div'),rangeKey='range:'+c.name
    const resolved=resolveTunerRange(c.spec,c.name,c.value,p[rangeKey])
    const {min,max,step,bounds}=resolved
    const typeTip=bounds.isInt?`${c.spec.type}（整数，范围 ${bounds.min} ~ ${bounds.max}，步进 ≥ 1）`:`${c.spec.type}（浮点类型）`
    row.className='parameter'
    row.innerHTML=`<div class="row"><strong>${esc(c.name)}</strong><span class="badge"${tipAttr(typeTip)}>${esc(c.spec.type)}</span><small></small><i></i>${flag?'':btn('settings','Settings2','范围与步进')}${btn('remove','X','取消绑定')}</div><div class="row">${flag?'<input type="checkbox" class="switch">':`<input type="range" min="${min}" max="${max}" step="${step}"><input type="number" min="${min}" max="${max}" step="${step}">`}</div>`
    q('.scroll',root).append(row)
    bind(row,{remove:()=>{p[key]='0';setup()}})
    if(!flag){
     const hint=bounds.isInt
      ?`类型：${esc(c.spec.type)}（整数，范围 ${bounds.min} ~ ${bounds.max}，步进 ≥ 1）`
      :`类型：${esc(c.spec.type)}（浮点）`
     const stepAttr=bounds.isInt?'1':'any'
     bind(row,{settings:()=>modal('范围与步进',`<p class="sdk-dir-hint">${hint}</p>`+['Min','Max','Step'].map((k,i)=>`<label>${k}<input type="number" step="${stepAttr}" required name="${k}" value="${[min,max,step][i]}"></label>`).join(''),d=>{
      const [vMin,vMax,vStep]=validateTunerSettings(+d.Min,+d.Max,+d.Step,bounds,c.spec.type)
      p[rangeKey]=[vMin,vMax,vStep].join(',')
      setup()
     })})
    }
    const slider=input('input',row),num=q<HTMLInputElement>('[type=number]',row),badge=q('small',row)
    if(flag){
     slider.onchange=()=>safeWrite(c,+slider.checked,true)
    }else{
     slider.oninput=()=>{
      const val=sanitizeTunerValue(+slider.value,resolved)
      num.value=String(val)
      safeWrite(c,val,false)
     }
     slider.onchange=()=>{
      const val=sanitizeTunerValue(+slider.value,resolved)
      num.value=String(val)
      safeWrite(c,val,true)
     }
     num.onchange=()=>{
      if(!num.value){toast('请输入有效数值',true);return}
      const raw=+num.value
      if(!Number.isFinite(raw)){toast('请输入有效数值',true);return}
      if(bounds.isInt&&!Number.isInteger(raw)){
       toast(`整数变量 ${c.name} 仅支持整数值`,true)
       return
      }
      if(raw<min||raw>max){
       toast(`超出设定范围 [${min}, ${max}]`,true)
       return
      }
      safeWrite(c,sanitizeTunerValue(raw,resolved),true)
     }
     num.onkeydown=e=>{if(e.key==='Enter')num.blur()}
    }
    refresh.push(()=>{
     const st=c.ackStatus
     badge.textContent=c.ack||''
     badge.className=st==='verified'?'live':st==='unverified'?'amber':(c.failed?'error':'muted')
     if(c.value===undefined||!Number.isFinite(c.value)||row.matches(':focus-within')&&!flag)return
     if(flag)slider.checked=!!c.value
     else slider.value=num.value=bounds.isInt?String(Math.round(c.value)):fmt(c.value,6)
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
