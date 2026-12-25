import {q,input,bind,btn,icon,options,esc,toast} from './ModalToast'
import {state as s,send,on,add,emit,labels} from '../core/store'
import type {Spec,SymbolNode,Driver,Protocol} from '../core/types'
import {registry,openPlugin} from '../core/pluginHost'

interface Branch{text:string;children?:Branch[];spec?:Spec;hint?:string}
function symbol(c:SymbolNode):Branch{
 return {
  text:c.name+'  '+c.address+' · '+c.type+(c.inferredType?' (?)':''),
  children:c.children.map(symbol),
  spec:c.children.length?undefined:{
   name:c.name,
   address:c.address,
   size:c.size,
   type:c.type,
   bitOffset:c.bitOffset,
   bitSize:c.bitSize,
   enums:c.enums,
   inferredType:c.inferredType,
  },
 }
}
function tree(r:HTMLElement,svd:boolean){
 const id=svd?'svd':'elf'
 r.innerHTML=`${svd?'<div class="row"><select class="svd-quick" title="本机 STM32 SVD 快捷选择"><option value="">选择本机 STM32CubeCLT SVD...</option></select></div>':''}<div class="row"><input class="path" placeholder="${id.toUpperCase()} 本机路径" list="list-${id}">${btn('browse','FolderOpen','浏览')}<button data-id="parse" class="primary">解析</button></div><datalist id="list-${id}"></datalist><div class="row search">${icon('Search')}<input type="search" placeholder="搜索${svd?'外设、寄存器、位域':'符号、成员、数组'}"></div><div class="tree"></div>`
 const path=input('.path',r),search=input('[type=search]',r),view=q('.tree',r),expanded=new Set<Branch>()
 let roots:Branch[]=[]
 if(svd){
  const quick=q<HTMLSelectElement>('.svd-quick',r)
  quick.onchange=()=>{if(quick.value){path.value=quick.value;send({cmd:'parse_svd',path:quick.value})}}
  on('env',()=>{
   const files=s.env!.svd_files
   q('datalist',r).innerHTML=files.map(f=>`<option value="${esc(f.path)}">${esc(f.name)}</option>`).join('')
   quick.innerHTML='<option value="">选择本机 STM32CubeCLT SVD ('+files.length+')...</option>'+files.map(f=>`<option value="${esc(f.path)}">${esc(f.name)}</option>`).join('')
  })
 }
 bind(r,{
  parse:()=>send(svd?{cmd:'parse_svd',path:path.value}:{cmd:'parse_elf',path:path.value}),
  browse:async()=>{
   const api=window.pywebview?.api
   if(api){
    const p=await(svd?api.pick_svd_file():api.pick_elf_file())
    if(p){path.value=p;send(svd?{cmd:'parse_svd',path:p}:{cmd:'parse_elf',path:p})}
    return
   }
   if(svd){path.focus();toast('浏览器模式请从下拉列表选择本机 SVD 或粘贴完整路径');return}
   const f=document.createElement('input');f.type='file';f.accept='.elf,.axf'
   f.onchange=()=>{
    const file=f.files![0],reader=new FileReader()
    reader.onload=()=>{path.value=file.name;send({cmd:'parse_elf',filename:file.name,b64data:String(reader.result).split(',')[1]})}
    reader.onerror=()=>{throw reader.error}
    reader.readAsDataURL(file)
   }
   f.click()
  },
 })
 function draw(){
  const needle=search.value.trim().toLowerCase(),frag=document.createDocumentFragment()
  const match=(t:string)=>!needle||t.toLowerCase().includes(needle)
  const score=(b:Branch)=>{
   if(!needle)return 0
   const low=b.text.toLowerCase().split(/\s+/)[0]
   if(low===needle)return 3
   if(low.startsWith(needle))return 2
   if(low.includes(needle))return 1
   return 0
  }
  function visit(b:Branch,depth:number,all:boolean){
   const hit=all||match(b.text),el=document.createElement('div'),branch=!!b.children?.length,open=expanded.has(b)||!!needle
   if(branch&&open){
    const kids=needle?[...b.children!].sort((a,c)=>score(c)-score(a)):b.children!
    kids.forEach(c=>{const node=visit(c,depth+1,hit&&!needle);if(node)el.append(node)})
   }
   if(!hit&&!el.childElementCount)return
   const item=document.createElement('button');item.className=branch?'tree-branch':'tree-leaf';item.style.paddingLeft=depth*13+4+'px';item.title=b.text+' '+(b.hint||'')
   item.innerHTML=(branch?icon(open?'ChevronDown':'ChevronRight',13)+'<span class="tree-ico struct">'+icon('Boxes',12)+'</span>':b.spec?'<span class="tree-ico leaf">'+icon('Plus',12)+'</span>':'')+'<span class="tree-label">'+esc(b.text)+'</span>'
   item.onclick=()=>{if(b.spec)add(b.spec);else{if(expanded.has(b))expanded.delete(b);else expanded.add(b);draw()}}
   el.prepend(item);return el
  }
  const ordered=needle?[...roots].sort((a,c)=>score(c)-score(a)):roots
  ordered.forEach(b=>{const node=visit(b,0,!needle);if(node)frag.append(node)})
  view.replaceChildren(frag)
  if(!view.children.length)view.textContent=roots.length?'没有匹配项':'请先解析文件'
 }
 search.oninput=draw;draw()
 on(id,()=>{
  expanded.clear()
  if(svd){
   roots=s.peripherals.map(p=>({
    text:p.name+' '+p.baseAddress,
    hint:p.description,
    children:p.registers.map(a=>{
     const meta=[a.access,a.readAction,a.modifiedWriteValues].filter(Boolean).join(' ')
     return {
      text:`${a.shortName} ${a.address} ${meta} reset ${a.resetValue}`,
      hint:a.description,
      children:[
       {text:'整个寄存器 '+a.name,spec:a},
       ...a.fields.map(f=>{
        const enums=f.enumeratedValues?.length?Object.fromEntries(f.enumeratedValues.map(ev=>[String(ev.value),ev.name])):undefined
        return {
         text:`[${f.bitOffset+f.bitWidth-1}:${f.bitOffset}] ${f.name} ${f.access}${f.readAction?' '+f.readAction:''}`,
         spec:{...a,name:a.name+'.'+f.name,access:f.access||a.access,readAction:f.readAction||a.readAction,modifiedWriteValues:f.modifiedWriteValues||a.modifiedWriteValues,bitOffset:f.bitOffset,bitSize:f.bitWidth,enums},
         hint:f.description,
        }
       }),
      ],
     }
    }),
   }))
   if(s.svdPath)path.value=s.svdPath
  }else{
   roots=s.symbols.map(symbol)
   if(s.elfPath)path.value=s.elfPath
  }
  draw()
 })
}

function connection(r:HTMLElement){
 function render(){
  const cfg=s.settings
  const field=(label:string,key:string,def:string|number,opts?:string[],optLabels?:Record<string,string>)=>{
   const value=cfg[key]??def
   return `<label>${label}${opts?`<select name="${key}">${opts.map(o=>`<option value="${esc(o)}" ${String(o)===String(value)?'selected':''}>${esc(optLabels?.[o]||o)}</option>`).join('')}</select>`:`<input name="${key}" value="${esc(value)}" ${typeof def==='number'?'type="number" min="0"':''}>`}</label>`
  }
  const targets=s.env?.stm32_targets||[],ports=s.env?.serial_ports.map(p=>p.device)||[]
  const rttHint=s.rttCb?`<small class="live">✓ 已从 ELF 定位 _SEGGER_RTT @ ${esc(s.rttCb.address)} (${s.rttCb.size}B)</small>`:''
  r.innerHTML=`<h4>OpenOCD ${btn('env','RefreshCw','刷新环境')}</h4>
   ${field('接口','iface','cmsis-dap',['cmsis-dap','stlink','jlink'])}
   ${field('目标','target','stm32f4x',targets.length?targets:undefined)}
   ${field('SWD kHz','speed',4000)}
   <label>启用 RTT<input name="rtt" type="checkbox" ${cfg.rtt==='1'?'checked':''}></label>
   ${rttHint}
   ${field('RAM 起址','ram','0x20000000')}
   ${field('RAM 大小','size','0x20000')}
   ${field('RTT 通道','rttCh',1)}
   ${field('RTT 轮询 ms','rttPoll',2)}
   <button data-id="ocd"></button>
   <h4>SWD 调试器</h4>
   ${field('驱动','driver','openocd_tcl',['openocd_tcl','openocd_telnet','gdb_rsp','jlink'],{openocd_tcl:'openocd_tcl (推荐 · 无扰)',openocd_telnet:'openocd_telnet (4444)',gdb_rsp:'gdb_rsp (可能暂停 MCU!)',jlink:'jlink (DLL)'})}
   ${field('主机','host','127.0.0.1')}
   ${field('端口','port',6666)}
   ${field('J-Link 设备','device','STM32F407VG')}
   <button data-id="debug"></button>
   <h4>高速数据流 · FOC</h4>
   ${field('数据源','source','rtt_tcp',['rtt_tcp','serial'])}
   <label title="连接 OpenOCD TCL 时自动下发 rtt setup/polling_interval/start/server">自动配 RTT<input name="rttAuto" type="checkbox" ${cfg.rttAuto!=='0'?'checked':''}></label>
   ${field('RTT 主机','tcp','127.0.0.1')}
   ${field('RTT 端口','tcpPort',9090)}
   ${field('串口','com','',ports.length?ports:undefined)}
   ${field('波特率','baud',921600)}
   ${field('协议','protocol','justfloat',['justfloat','cortex_seq','firewater','custom_bin','raw_text'])}
   ${field('固定 Fs Hz','fs',0)}
   ${field('通道','labels',labels)}
   <small class="muted">提示：固定 Fs=0 使用平滑主机时钟；填写 10000/20000 可锁定精准 FFT 频轴。</small>
   <button data-id="stream"></button>`
  const el=(key:string)=>input('[name='+key+']',r),v=(key:string)=>el(key).value
  function visibility(){
   const src=v('source'),d=v('driver')
   for(const [key,show] of Object.entries({com:src==='serial',baud:src==='serial',tcp:src==='rtt_tcp',tcpPort:src==='rtt_tcp',rttAuto:src==='rtt_tcp',device:d==='jlink',host:d!=='jlink',port:d!=='jlink'}))
    el(key).parentElement!.hidden=!show
  }
  r.oninput=e=>{
   const a=e.target as HTMLInputElement
   cfg[a.name]=a.type==='checkbox'?(a.checked?'1':'0'):a.value
   if(a.name==='driver')el('port').value=cfg.port=({openocd_telnet:'4444',gdb_rsp:'3333'} as Record<string,string>)[a.value]||'6666'
   visibility()
  }
  const num=(key:string,fallback=0)=>{
   const i=el(key);if(i.parentElement!.hidden)return fallback
   if(!i.value||!i.checkValidity())throw Error('无效参数 '+key)
   return +i.value
  }
  bind(r,{
   env:()=>send({cmd:'get_env'}),
   ocd:()=>send(s.ocd?{cmd:'openocd_stop'}:{
    cmd:'openocd_launch',
    interface:v('iface'),
    target:v('target'),
    speed_khz:num('speed',4000),
    enable_rtt:el('rtt').checked,
    rtt_ram_start:v('ram'),
    rtt_ram_size:v('size'),
    rtt_channel:num('rttCh',1),
    rtt_polling_interval_ms:Math.max(1,num('rttPoll',2)),
    rtt_port:num('tcpPort',9090),
   }),
   debug:()=>send(s.driver?{cmd:'disconnect_debugger'}:{
    cmd:'connect_debugger',
    driver:v('driver') as Driver,
    host:v('host'),
    port:num('port',6666),
    device:v('device'),
    speed_khz:num('speed',4000),
   }),
   stream:()=>send(s.stream?{cmd:'stop_stream'}:{
    cmd:'start_stream',
    source:v('source') as 'serial'|'rtt_tcp',
    channels:v('labels').split(',').map(x=>x.trim()).filter(Boolean),
    protocol:v('protocol') as Protocol,
    host:v('tcp'),
    port:num('tcpPort',9090),
    serial_port:v('com'),
    baudrate:num('baud',921600),
    sample_rate_hz:num('fs',0),
    rtt_auto_config:(v('source')==='rtt_tcp'&&el('rttAuto').checked&&s.driver==='openocd_tcl')?{
     ram_start:v('ram'),
     ram_size:v('size'),
     channel:num('rttCh',1),
     polling_interval_ms:Math.max(1,num('rttPoll',2)),
    }:undefined,
   }),
  })
  visibility();status()
 }
 function status(){
  for(const [key,label] of Object.entries({ocd:s.ocd?'停止 OpenOCD':'启动 OpenOCD',debug:s.driver?'断开 '+s.driver:'连接调试器',stream:s.stream?'停止数据流':'启动数据流'}))
   q('[data-id='+key+']',r).textContent=label
 }
 render();on('env',render);on('elf',render);on('restore',render);on('status',status)
}

export function sidebar(){
 const rail=q('nav'),r=q('aside'),names=['ELF 结构体树','外设寄存器 (SVD)','调试器与高速流','工作区插件']
 rail.innerHTML=
  ['FileCode2','Cpu','Cable','PanelsTopLeft'].map((g,i)=>btn(String(i),g,names[i])).join('')+
  '<span class="rail-sep"></span>'+
  btn('cpu-toggle','Boxes','CPU 内核寄存器')+
  '<i></i>'+
  btn('log-toggle','Terminal','运行日志 / RTT Console')
 r.innerHTML='<div class="bar"><strong></strong><i></i>'+btn('close','X','隐藏工具窗口')+'</div>'+names.map(()=>'<section></section>').join('')
 const panels=r.querySelectorAll('section')
 const tabBtns=Array.from(rail.querySelectorAll('button')).slice(0,4)
 function show(i:number){
  r.hidden=i<0
  if(i>=0)q('strong',r).textContent=names[i]
  panels.forEach((p,j)=>{p.hidden=i!==j;tabBtns[j].classList.toggle('active',i===j)})
 }
 tabBtns.forEach((b,i)=>(b as HTMLButtonElement).onclick=()=>show(b.classList.contains('active')?-1:i))
 bind(r,{close:()=>show(-1)})
 const cpuBtn=q('[data-id="cpu-toggle"]',rail)
 const logBtn=q('[data-id="log-toggle"]',rail)
 cpuBtn.onclick=()=>{cpuBtn.classList.toggle('active');emit('toggle-cpu')}
 logBtn.onclick=()=>{logBtn.classList.toggle('active');emit('toggle-logs')}
 on('connect',()=>show(2));on('open-elf',()=>show(0))
 tree(panels[0],false);tree(panels[1],true);connection(panels[2])
 const p=panels[3]
 p.innerHTML=registry.map(m=>`<button class="card">${icon(m.kind,20)}<div>${m.title}<small>${m.description}</small></div><i></i>${icon('Plus')}</button>`).join('')+btn('tile','LayoutGrid','自动平铺','自动平铺')
 registry.forEach((m,i)=>(p.children[i] as HTMLElement).onclick=()=>openPlugin(m.kind))
 bind(p,{tile:()=>emit('tile')})
}
