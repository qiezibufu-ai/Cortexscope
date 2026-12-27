import {q,input,bind,btn,icon,pluginIcon,options,esc,toast} from './ModalToast'
import {state as s,send,on,add,emit} from '../core/store'
import type {Spec,SymbolNode,Driver,Protocol} from '../core/types'
import {builtinRegistry,externalRegistry,externalErrors,openPlugin} from '../core/pluginHost'
import {AGENT_PLUGIN_PROMPT} from '../core/pluginSdk'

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

function targetRamDefaults(target:string):{start:string;size:string}|null{
 const t=target.toLowerCase()
 if(t.includes('stm32h7'))return {start:'0x24000000',size:'0x80000'}
 if(t.includes('stm32g4'))return {start:'0x20000000',size:'0x8000'}
 if(t.includes('stm32f1'))return {start:'0x20000000',size:'0x5000'}
 if(t.includes('stm32f4'))return {start:'0x20000000',size:'0x20000'}
 if(t.includes('stm32f0')||t.includes('stm32g0'))return {start:'0x20000000',size:'0x2000'}
 return null
}

function connection(r:HTMLElement){
 function render(){
  const cfg=s.settings
  const field=(label:string,key:string,def:string|number,opts?:string[],optLabels?:Record<string,string>,placeholder='')=>{
   const value=cfg[key]??def
   return `<label>${label}${opts?`<select name="${key}">${opts.map(o=>`<option value="${esc(o)}" ${String(o)===String(value)?'selected':''}>${esc(optLabels?.[o]||o)}</option>`).join('')}</select>`:`<input name="${key}" value="${esc(value)}" ${placeholder?`placeholder="${esc(placeholder)}"`:''} ${typeof def==='number'?'type="number" min="0"':''}>`}</label>`
  }
  const targets=s.env?.stm32_targets||[]
  const serialEntries=s.env?.serial_ports||[]
  const ports=serialEntries.map(p=>p.device)
  const portLabels=Object.fromEntries(serialEntries.map(p=>[p.device,p.description&&p.description!==p.device?`${p.device} — ${p.description}`:p.device]))
  const comBadge=`<span id="comBadge" class="ocd-src-badge live" hidden>已连接</span>`
  const scan=s.rttScan
  const rttBadge=scan
   ?(scan.found
    ?`<small class="live">✓ 运行时发现 ${scan.up_channels.length} 个通道${scan.cb_address?` @ ${esc(scan.cb_address)}`:''}</small>`
    :`<small class="amber">未检测到 RTT 控制块（确认固件已调用 SEGGER_RTT_Init）</small>`)
   :(s.rttCb
    ?`<small class="live">✓ ELF 定位 _SEGGER_RTT @ ${esc(s.rttCb.address)} (${s.rttCb.size}B)</small>`
    :`<small class="muted">连接 OpenOCD 后点击「扫描 RTT 通道」自动发现</small>`)

  const curStreamCh=String(cfg.rttCh??'1')
  const rttCards=scan?.found?scan.up_channels.map(ch=>{
   if(ch.role==='console'){
    const onCon=s.rttConsole.running&&s.rttConsole.channel===ch.index
    return `<div class="rtt-ch-card console">
     <div class="rtt-ch-meta">
      <span class="rtt-ch-badge console">Ch${ch.index}</span>
      <strong>${esc(ch.name||'Terminal')}</strong>
      <small>${ch.size}B</small>
     </div>
     <button type="button" class="rtt-console-btn ${onCon?'active':''}" data-console-ch="${ch.index}">${onCon?'关闭终端':'终端'}</button>
    </div>`
   }
   const sel=curStreamCh===String(ch.index)
   return `<button type="button" class="rtt-ch-card stream ${sel?'selected':''}" data-stream-ch="${ch.index}">
    <div class="rtt-ch-meta">
     <span class="rtt-ch-badge stream">Ch${ch.index}</span>
     <strong>${esc(ch.name||'Stream')}</strong>
     <small>${ch.size}B</small>
    </div>
    <small class="muted">${ch.suggested_labels.length?`${ch.suggested_labels.length}路 · 点击选用`:'波形通道'}</small>
   </button>`
  }).join(''):''

  const ocdSrc=s.env?.openocd_source||(s.env?.openocd_path?'system':s.env?'missing':'')
  const ocdSrcMeta:Record<string,[string,string]>={
   bundled:['内置','live'],
   env:['自定义','live'],
   system:['系统',''],
   missing:['未安装','amber'],
  }
  const ocdSrcBadge=ocdSrc&&ocdSrcMeta[ocdSrc]
   ?`<span class="ocd-src-badge ${ocdSrcMeta[ocdSrc][1]}" title="${esc(s.env?.openocd_path||'未检测到 OpenOCD')}">${ocdSrcMeta[ocdSrc][0]}</span>`
   :''

  r.innerHTML=`<h4>OpenOCD 调试器 ${ocdSrcBadge}${btn('env','RefreshCw','刷新环境')}</h4>
   ${field('接口','iface','cmsis-dap',['cmsis-dap','stlink','jlink'])}
   ${field('目标','target','stm32f4x',targets.length?targets:undefined)}
   ${field('SWD kHz','speed',4000)}
   <button data-id="ocd"></button>
   <h4>SWD 调试器</h4>
   ${field('驱动','driver','openocd_tcl',['openocd_tcl','openocd_telnet','gdb_rsp','jlink'],{openocd_tcl:'openocd_tcl (推荐 · 无扰)',openocd_telnet:'openocd_telnet (4444)',gdb_rsp:'gdb_rsp (可能暂停 MCU!)',jlink:'jlink (DLL)'})}
   ${field('主机','host','127.0.0.1')}
   ${field('端口','port',6666)}
   ${field('J-Link 设备','device','STM32F407VG')}
   <button data-id="debug"></button>
   <div class="dbg-recovery-row">
    <button type="button" data-id="resetTgt" title="复位并运行目标 MCU (reset run)">${icon('RotateCcw',12)}复位运行</button>
    <button type="button" data-id="resumeTgt" title="从暂停状态恢复目标运行 (resume)">${icon('Play',12)}恢复运行</button>
    <button type="button" data-id="reconnect" title="清理并重启 OpenOCD，重新连接调试器与原数据流">${icon('RefreshCw',12)}一键重连</button>
   </div>
   <h4>RTT 实时传输</h4>
   <div data-sec="rtt">
    <button type="button" data-id="scanRtt" class="rtt-scan-btn">${icon('Search',13)}扫描 RTT 通道</button>
    <div class="rtt-badge-row">${rttBadge}</div>
    ${rttCards?`<div class="rtt-ch-list">${rttCards}</div>`:''}
    <details class="rtt-adv">
     <summary>高级 RTT 参数</summary>
     ${field('RAM 起址','ram','0x20000000')}
     ${field('RAM 大小','size','0x8000')}
     ${field('轮询 ms (0=自动)','rttPoll',0)}
     ${field('波形通道','rttCh',1)}
     ${field('波形端口','tcpPort',9090)}
     ${field('终端端口','conPort',9091)}
     ${field('RTT 主机','tcp','127.0.0.1')}
     <small class="muted">轮询 ms 填 0 自动适配（HID 用 25–50ms，FS DAPv2/ST-Link 用 20–30ms，HS 探针用 2ms）。</small>
    </details>
   </div>
   ${field('协议','protocol','justfloat',['justfloat','cortex_seq','firewater','custom_bin','raw_text'])}
   ${field('固定 Fs Hz','fs',0)}
   ${field('子通道名','labels','',undefined,undefined,'留空自动识别，或逗号分隔')}
   <small class="muted">提示：留空自动识别帧宽并生成 ch1..chN；固定 Fs=0 使用平滑主机时钟，填写 1000/10000 可锁定 FFT 频轴。</small>
   <button data-id="stream"></button>
   <h4>串口 (COM) ${comBadge}${btn('refreshCom','RefreshCw','刷新串口列表')}</h4>
   ${field('串口','com',ports[0]||'',ports.length?ports:undefined,portLabels,'无可用串口')}
   <label>波特率<input name="baud" type="number" min="300" list="baudPresets" value="${esc(cfg.baud??115200)}"></label>
   <datalist id="baudPresets"><option value="9600"><option value="115200"><option value="230400"><option value="460800"><option value="921600"><option value="1000000"><option value="2000000"></datalist>
   ${field('协议','comProto','raw_text',['raw_text','firewater','justfloat','cortex_seq','custom_bin'],{raw_text:'raw_text (原始文本/HEX)',firewater:'firewater (逗号文本帧)',justfloat:'justfloat (高速浮点帧)',cortex_seq:'cortex_seq (带序号帧)',custom_bin:'custom_bin (自定义二进制)'})}
   ${field('固定 Fs Hz','comFs',0)}
   ${field('子通道名','comLabels','',undefined,undefined,'留空自动识别 COM1..N')}
   <button data-id="serialBtn"></button>`

  const el=(key:string)=>input('[name='+key+']',r),v=(key:string)=>el(key).value
  function visibility(){
   const d=v('driver'),cp=v('comProto')
   const comWave=cp!=='raw_text'
   for(const [key,show] of Object.entries({comFs:comWave,comLabels:comWave,device:d==='jlink',host:d!=='jlink',port:d!=='jlink'}))
    el(key).parentElement!.hidden=!show
  }
  r.oninput=e=>{
   const a=e.target as HTMLInputElement
   if(!a.name)return
   cfg[a.name]=a.type==='checkbox'?(a.checked?'1':'0'):a.value
   if(a.name==='driver')el('port').value=cfg.port=({openocd_telnet:'4444',gdb_rsp:'3333'} as Record<string,string>)[a.value]||'6666'
   if(a.name==='target'&&!s.rttCb){
    const def=targetRamDefaults(a.value)
    if(def){
     el('ram').value=cfg.ram=def.start
     el('size').value=cfg.size=def.size
    }
   }
   visibility()
  }
  const num=(key:string,fallback=0)=>{
   const i=el(key)
   if(!i.value)return fallback
   if(!i.checkValidity())throw Error('无效参数 '+key)
   return +i.value
  }
  r.querySelectorAll<HTMLButtonElement>('[data-stream-ch]').forEach(btnEl=>{
   btnEl.onclick=()=>{
    const idx=Number(btnEl.dataset.streamCh)
    cfg.rttCh=String(idx)
    el('rttCh').value=String(idx)
    const ch=s.rttScan?.up_channels.find(c=>c.index===idx)
    if(ch&&ch.suggested_labels.length){
     cfg.labels=ch.suggested_labels.join(',')
     el('labels').value=cfg.labels
    }
    render()
   }
  })
  r.querySelectorAll<HTMLButtonElement>('[data-console-ch]').forEach(btnEl=>{
   btnEl.onclick=()=>{
    const idx=Number(btnEl.dataset.consoleCh)
    if(s.rttConsole.running&&s.rttConsole.channel===idx){
     send({cmd:'stop_rtt_console'})
    }else{
     send({
      cmd:'start_rtt_console',
      host:v('tcp')||'127.0.0.1',
      port:num('conPort',9091),
      channel:idx,
      ram_start:v('ram')||'0x20000000',
      ram_size:v('size')||'0x8000',
      polling_interval_ms:Math.max(0,num('rttPoll',0)),
     })
    }
   }
  })
  bind(r,{
   env:()=>send({cmd:'get_env'}),
   refreshCom:()=>send({cmd:'get_env'}),
   ocd:()=>send(s.ocd?{cmd:'openocd_stop'}:{
    cmd:'openocd_launch',
    interface:v('iface'),
    target:v('target'),
    speed_khz:num('speed',4000),
   }),
   debug:()=>send(s.driver?{cmd:'disconnect_debugger'}:{
    cmd:'connect_debugger',
    driver:v('driver') as Driver,
    host:v('host'),
    port:num('port',6666),
    device:v('device'),
    speed_khz:num('speed',4000),
   }),
   resetTgt:()=>send({cmd:'reset_target'}),
   resumeTgt:()=>send({cmd:'resume_target'}),
   reconnect:()=>send({
    cmd:'reconnect_all',
    ocd:{interface:v('iface'),target:v('target'),speed_khz:num('speed',4000)},
    conn:{driver:v('driver') as Driver,host:v('host'),port:num('port',6666),device:v('device'),speed_khz:num('speed',4000)},
    was_sampling:s.sampling,
   }),
   scanRtt:()=>send({
    cmd:'scan_rtt',
    ram_start:v('ram')||'0x20000000',
    ram_size:v('size')||'0x8000',
    polling_interval_ms:Math.max(0,num('rttPoll',0)),
   }),
   stream:()=>{
    if(s.stream){send({cmd:'stop_stream'});return}
    const chIdx=num('rttCh',1)
    send({
     cmd:'start_stream',
     source:'rtt_tcp',
     channels:v('labels').split(',').map(x=>x.trim()).filter(Boolean),
     protocol:v('protocol') as Protocol,
     host:v('tcp')||'127.0.0.1',
     port:num('tcpPort',9090),
     sample_rate_hz:num('fs',0),
     rtt_channel:chIdx,
     rtt_scan_config:{
      ram_start:v('ram')||'0x20000000',
      ram_size:v('size')||'0x8000',
      channel:chIdx,
      polling_interval_ms:Math.max(0,num('rttPoll',0)),
     },
    })
   },
   serialBtn:()=>{
    if(s.serial){send({cmd:'stop_serial'});return}
    const port=v('com')
    if(!port)throw Error('未检测到可用串口，请先插入设备并刷新')
    send({
     cmd:'start_serial',
     serial_port:port,
     baudrate:num('baud',115200),
     protocol:v('comProto') as Protocol,
     channels:v('comLabels').split(',').map(x=>x.trim()).filter(Boolean),
     sample_rate_hz:num('comFs',0),
    })
   },
  })
  visibility();status()
 }
 function status(){
  for(const [key,label] of Object.entries({
   ocd:s.ocd?'停止 OpenOCD':'启动 OpenOCD',
   debug:s.driver?'断开 '+s.driver:'连接调试器',
   stream:s.stream?'停止 RTT 数据流':'启动 RTT 数据流',
   serialBtn:s.serial?`关闭串口 (${s.serial})`:'打开串口',
  }))
   q('[data-id='+key+']',r).textContent=label
  const rstBtn=q<HTMLButtonElement>('[data-id=resetTgt]',r)
  const resBtn=q<HTMLButtonElement>('[data-id=resumeTgt]',r)
  rstBtn.disabled=!s.driver
  resBtn.disabled=!s.driver
  resBtn.classList.toggle('amber',!!s.driver&&s.targetState==='halted')
  const badge=r.querySelector<HTMLElement>('#comBadge')
  if(badge){
   badge.hidden=!s.serial
   badge.title=s.serial?`${s.serial} @ ${s.serialBaud}`:''
  }
 }
 on('rtt',()=>{
  const first=s.rttScan?.up_channels.find(c=>c.role==='stream')
  if(first){
   const curOk=s.rttScan?.up_channels.some(c=>String(c.index)===String(s.settings.rttCh))
   if(!curOk)s.settings.rttCh=String(first.index)
   if(!s.settings.labels&&first.suggested_labels.length){
    s.settings.labels=first.suggested_labels.join(',')
   }
  }
  render()
 })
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
 let confirmDelFile=''
 let confirmDelTimer=0
 const openSdkPromptModal=()=>{
  const d=document.createElement('dialog')
  d.innerHTML=`<form><h3>外部插件 AI 开发规范 (SDK v2.8.0)</h3><p class="sdk-dir-hint">插件目录：${esc(s.pluginDir||'~/.cortexscope/plugins')}</p><textarea class="sdk-prompt-box" readonly>${esc(AGENT_PLUGIN_PROMPT)}</textarea><div class="row end"><button type="button" data-copy class="primary">复制规范</button><button type="button" data-close>关闭</button></div></form>`
  document.body.append(d)
  d.onclose=()=>d.remove()
  q('[data-close]',d).onclick=()=>d.close()
  const ta=q<HTMLTextAreaElement>('.sdk-prompt-box',d)
  q('[data-copy]',d).onclick=async()=>{
   try{
    await navigator.clipboard.writeText(AGENT_PLUGIN_PROMPT)
    toast('已复制 AI 插件开发规范')
   }catch{
    ta.select()
    document.execCommand('copy')
    toast('已复制 AI 插件开发规范')
   }
  }
  d.showModal()
 }
 const importPluginFlow=async()=>{
  if(window.pywebview?.api?.pick_plugin_file){
   const picked=await window.pywebview.api.pick_plugin_file()
   if(picked)send({cmd:'import_plugin',path:picked})
   return
  }
  const fi=document.createElement('input')
  fi.type='file'
  fi.accept='.js,.mjs,application/javascript,text/javascript'
  fi.onchange=async()=>{
   const file=fi.files?.[0]
   if(!file)return
   const content=await file.text()
   send({cmd:'import_plugin',filename:file.name,content})
  }
  fi.click()
 }
 const renderPlugins=()=>{
  const builtinHtml=builtinRegistry.map((m,i)=>`<button class="card" data-builtin="${i}">${pluginIcon(m,20)}<div>${esc(m.title)}<small>${esc(m.description)}</small></div><i></i>${icon('Plus')}</button>`).join('')
  const extCardsHtml=externalRegistry.length
   ?externalRegistry.map((m,i)=>{
     const fn=m.sourceFile||''
     const armed=confirmDelFile===fn
     return `<div class="ext-plugin-card"><button type="button" class="card" data-ext="${i}">${pluginIcon(m,20)}<div>${esc(m.title)}<span class="ext-badge">外</span><small>${esc(m.description)}</small></div><i></i>${icon('Plus')}</button><button type="button" class="ext-plugin-del ${armed?'confirm':''}" data-del="${esc(fn)}" title="${armed?'再次点击确认删除':'删除外部插件'}">${armed?'确认':icon('Trash2',13)}</button></div>`
    }).join('')
   :(externalErrors.length?'':`<div class="ext-plugin-empty">暂无外部插件<br>放入 <code>~/.cortexscope/plugins/*.js</code> 或点击「导入 .js」</div>`)
  const errHtml=externalErrors.map(e=>`<div class="ext-plugin-err"><strong>${esc(e.filename)}</strong><small>${esc(e.error)}</small></div>`).join('')
  p.innerHTML=
   builtinHtml+
   btn('tile','LayoutGrid','自动平铺','自动平铺')+
   `<div class="ext-plugin-head"><span>外部插件 (${externalRegistry.length})</span></div>`+
   `<div class="ext-plugin-actions">`+
   `<button type="button" data-id="impPlug" title="导入本地 .js / .mjs 插件">${icon('Upload',12)}导入 .js</button>`+
   `<button type="button" data-id="relPlug" title="重新扫描并热重载外部插件">${icon('RefreshCw',12)}重载</button>`+
   `<button type="button" data-id="dirPlug" title="打开 ~/.cortexscope/plugins 插件目录">${icon('FolderOpen',12)}目录</button>`+
   `<button type="button" data-id="sdkPlug" title="查看并复制 AI Agent 插件开发规范">${icon('FileCode2',12)}AI 规范</button>`+
   `</div>`+
   errHtml+
   extCardsHtml
  p.querySelectorAll<HTMLButtonElement>('[data-builtin]').forEach(el=>{
   el.onclick=()=>openPlugin(builtinRegistry[Number(el.dataset.builtin)].kind)
  })
  p.querySelectorAll<HTMLButtonElement>('[data-ext]').forEach(el=>{
   el.onclick=()=>openPlugin(externalRegistry[Number(el.dataset.ext)].kind)
  })
  p.querySelectorAll<HTMLButtonElement>('[data-del]').forEach(el=>{
   el.onclick=e=>{
    e.stopPropagation()
    const fn=el.dataset.del||''
    if(!fn)return
    if(confirmDelFile===fn){
     confirmDelFile=''
     clearTimeout(confirmDelTimer)
     send({cmd:'delete_plugin',filename:fn})
    }else{
     confirmDelFile=fn
     clearTimeout(confirmDelTimer)
     confirmDelTimer=window.setTimeout(()=>{confirmDelFile='';renderPlugins()},3500)
     renderPlugins()
    }
   }
  })
  bind(p,{
   tile:()=>emit('tile'),
   impPlug:()=>{void importPluginFlow()},
   relPlug:()=>send({cmd:'list_plugins'}),
   dirPlug:()=>send({cmd:'open_plugins_dir'}),
   sdkPlug:openSdkPromptModal,
  })
 }
 renderPlugins()
 on('plugins-registry',renderPlugins)
}
