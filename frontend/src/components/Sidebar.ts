import {q,input,bind,btn,icon,pluginIcon,esc,toast,tipAttr} from './ModalToast'
import {state as s,send,on,add,emit} from '../core/store'
import type {Spec,SymbolNode,Driver,Protocol,OwnershipMode} from '../core/types'
import {builtinRegistry,externalRegistry,externalErrors,openPlugin} from '../core/pluginHost'
import {AGENT_PLUGIN_PROMPT} from '../core/pluginSdk'

const DRIVER_TIPS:Record<string,string>={
 openocd_tcl:'当前：openocd_tcl（推荐 · 运行时无扰）\n• 通过 OpenOCD TCL 端口 6666 直接读写内存与扫描 RTT，不暂停 CPU\n• 可与 CLion / VSCode GDB（3333）同时共存\n• 支持在线修改变量并回读校验',
 cmsis_dap_native:'当前：cmsis_dap_native（高速直连 · 免 OpenOCD）\n• 通过 libusb-1.0 / WinUSB 异步多包管线直驱标准 CMSIS-DAP v2（DAPLink v2 / Horco / CherryDAP / HSLink / Pico Debugprobe）\n• 无需启动 OpenOCD，USB-FS 实测达 500 KB/s（20 kHz RTT + 200 Hz Watch 0 丢包），USB-HS 探针可达 1–3 MB/s\n• 老式纯 HID v1 探针请使用 OpenOCD 模式',
 openocd_telnet:'当前：openocd_telnet\n• 通过 OpenOCD Telnet 端口 4444 执行 mdw/mww 读写\n• 兼容性好，但解析文本开销略高于 TCL，吞吐较低',
 gdb_rsp:'当前：gdb_rsp\n• 标准 GDB Remote Serial Protocol（3333 / 2331）\n• 部分探针或固件下读写内存可能短暂暂停 MCU，慎用于运行中电机控制',
 jlink:'当前：jlink\n• 直接调用本机 SEGGER J-Link 64 位原生 DLL\n• 支持 SWD 在线读写、暂停态内核寄存器读取与原生 RTT 高速流\n• 无需启动 OpenOCD',
}
const PROTO_TIPS:Record<string,string>={
 raw_text:'当前：raw_text\n• 原样透传 UTF-8 文本与 HEX 字节至 Raw Monitor / 日志抽屉，不做波形解帧',
 firewater:'当前：firewater\n• ASCII 逗号分隔文本帧（如 1.23,-0.45,3.14\\n，支持 label: 前缀）\n• 易于人眼阅读，适合中低速调试输出',
 justfloat:'当前：justfloat\n• VOFA+ JustFloat 小端 float32[N] + 帧尾 00 00 80 7F\n• 带宽利用率最高，推荐用于 1kHz–20kHz FOC 高速波形流',
 cortex_seq:'当前：cortex_seq\n• 帧头 AA 55 + 通道数 + uint32 递增序号 + float32[N]\n• 可精确统计丢帧数量',
 custom_bin:'当前：custom_bin\n• 帧头 AA 55 + 通道数 + float32[N]\n• 轻量级自定义二进制帧格式',
}
const RTT_POLL_TIP='RTT 轮询间隔（ms）\n• 填 0 时自动适配探针带宽：\n  - CMSIS-DAP HID：25–50 ms\n  - Full-Speed DAPv2 / ST-Link：20–30 ms\n  - High-Speed 探针：2 ms\n• 间隔过小会占用 SWD 带宽，导致变量监视采样率下降'

const SWD_SPEED_PRESETS=['1000','2000','4000','6000','8000','12000','15000','20000','24000','30000']
const JLINK_DEVICE_PRESETS=['STM32F103C8','STM32F407VG','STM32F411CE','STM32G431CB','STM32G474RE','STM32H743VI','GD32F303CC','AT32F435CG','NRF52840_XXAA','RP2040_M0_0']
const BAUD_PRESETS=['9600','115200','230400','460800','921600','1000000','1500000','2000000','3000000','4000000','4500000','6000000']
const COMBO_PRESETS:Record<string,string[]>={
 device:JLINK_DEVICE_PRESETS,
 jlinkSpeed:SWD_SPEED_PRESETS,
 dapSpeed:SWD_SPEED_PRESETS,
 speed:SWD_SPEED_PRESETS,
 baud:BAUD_PRESETS,
}

interface Branch{text:string;children?:Branch[];spec?:Spec;hint?:string;inferred?:boolean}
function symbol(c:SymbolNode):Branch{
 return {
  text:c.name+'  '+c.address+' · '+c.type,
  inferred:c.inferredType,
  hint:c.inferredType?'该类型由 DWARF 信息推断，若与固件源码不符请检查变量定义。':undefined,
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
 r.innerHTML=`${svd?`<div class="row"><select class="svd-quick"${tipAttr('从本机已发现的 CMSIS-SVD 文件中快速选择并解析外设寄存器。')}><option value="">选择本机 CMSIS-SVD 文件...</option></select></div>`:''}<div class="row"><input class="path" placeholder="${id.toUpperCase()} 本机路径">${btn('browse','FolderOpen','浏览')}<button data-id="parse" class="primary">解析</button></div><div class="row search">${icon('Search')}<input type="search" placeholder="搜索${svd?'外设、寄存器、位域':'符号、成员、数组'}"></div><div class="tree"></div>`
 const path=input('.path',r),search=input('[type=search]',r),view=q('.tree',r),expanded=new Set<Branch>()
 let roots:Branch[]=[]
 if(svd){
  const quick=q<HTMLSelectElement>('.svd-quick',r)
  quick.onchange=()=>{if(quick.value){path.value=quick.value;send({cmd:'parse_svd',path:quick.value})}}
  on('env',()=>{
   const files=s.env!.svd_files
   quick.innerHTML='<option value="">选择本机 CMSIS-SVD 文件...</option>'+files.map(f=>`<option value="${esc(f.path)}">${esc(f.name)}</option>`).join('')
   quick.dataset.tip=`本机已自动发现 ${files.length} 个 SVD 文件。\n自动扫描：STM32CubeCLT、Keil ARM Packs、CORTEXSCOPE_SVD_DIR 与 ~/.cortexscope/svd/。`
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
   const item=document.createElement('button');item.className=branch?'tree-branch':'tree-leaf';item.style.paddingLeft=depth*13+4+'px';item.dataset.tip=b.text+(b.hint?'\n'+b.hint:'')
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
 if(t.includes('stm32f1')||t.includes('gd32f1'))return {start:'0x20000000',size:'0x5000'}
 if(t.includes('gd32e23'))return {start:'0x20000000',size:'0x2000'}
 if(t.includes('gd32f3')||t.includes('gd32f4')||t.includes('gd32e5'))return {start:'0x20000000',size:'0x20000'}
 if(t.includes('at32'))return {start:'0x20000000',size:'0x18000'}
 if(t.includes('rp2040')||t.includes('rp2350'))return {start:'0x20000000',size:'0x40000'}
 if(t.includes('nrf52')||t.includes('nrf53')||t.includes('nrf91'))return {start:'0x20000000',size:'0x10000'}
 if(t.includes('lpc17')||t.includes('lpc40'))return {start:'0x10000000',size:'0x8000'}
 if(t.includes('cortex_m_generic')||t.includes('apm32')||t.includes('mm32'))return {start:'0x20000000',size:'0x8000'}
 if(t.includes('stm32f4'))return {start:'0x20000000',size:'0x20000'}
 if(t.includes('stm32f0')||t.includes('stm32g0'))return {start:'0x20000000',size:'0x2000'}
 return null
}

function connection(r:HTMLElement){
 let activeComboMenu:HTMLElement|null=null
 let activeComboWrap:HTMLElement|null=null
 let activeComboCleanup:(()=>void)|null=null
 let comboHighlight=-1

 function closeComboMenu(){
  if(activeComboWrap){activeComboWrap.classList.remove('open');activeComboWrap=null}
  if(activeComboMenu){activeComboMenu.remove();activeComboMenu=null}
  if(activeComboCleanup){activeComboCleanup();activeComboCleanup=null}
  comboHighlight=-1
 }

 function updateComboHighlight(items:HTMLButtonElement[]){
  items.forEach((it,idx)=>it.classList.toggle('kbd-focus',idx===comboHighlight))
  if(comboHighlight>=0&&items[comboHighlight])items[comboHighlight].scrollIntoView({block:'nearest'})
 }

 function openComboMenu(wrap:HTMLElement,inp:HTMLInputElement,key:string,filterText:string){
  closeComboMenu()
  const presets=COMBO_PRESETS[key]||[]
  const needle=filterText.trim().toLowerCase()
  const items=needle?presets.filter(o=>o.toLowerCase().includes(needle)):presets
  if(!items.length)return
  const curVal=inp.value.trim()
  const menu=document.createElement('div')
  menu.className='combo-menu'
  menu.setAttribute('role','listbox')
  menu.innerHTML=items.map(opt=>{
   const active=opt===curVal
   return `<button type="button" role="option" aria-selected="${active}" class="combo-item${active?' active':''}" data-val="${esc(opt)}"><span>${esc(opt)}</span><span class="combo-check">${active?icon('Check',12):''}</span></button>`
  }).join('')
  document.body.append(menu)
  const rect=wrap.getBoundingClientRect()
  const maxH=220
  const menuH=Math.min(maxH,menu.scrollHeight||items.length*27+8)
  const flipUp=rect.bottom+menuH+8>window.innerHeight&&rect.top>menuH+8
  menu.style.left=Math.round(rect.left)+'px'
  menu.style.width=Math.round(rect.width)+'px'
  menu.style.top=Math.round(flipUp?Math.max(4,rect.top-menuH-4):rect.bottom+4)+'px'
  wrap.classList.add('open')
  const btns=Array.from(menu.querySelectorAll<HTMLButtonElement>('.combo-item'))
  btns.forEach(b=>{
   b.onpointerdown=ev=>{
    ev.preventDefault()
    ev.stopPropagation()
    inp.value=b.dataset.val||''
    inp.dispatchEvent(new Event('input',{bubbles:true}))
    closeComboMenu()
    inp.focus()
   }
  })
  const activeIdx=btns.findIndex(b=>b.classList.contains('active'))
  if(activeIdx>=0){
   comboHighlight=activeIdx
   btns[activeIdx].scrollIntoView({block:'nearest'})
  }
  const onDocDown=(ev:PointerEvent)=>{
   const t=ev.target as Node
   if(menu.contains(t)||wrap.contains(t))return
   closeComboMenu()
  }
  const onClose=()=>closeComboMenu()
  document.addEventListener('pointerdown',onDocDown,true)
  window.addEventListener('resize',onClose)
  r.addEventListener('scroll',onClose)
  activeComboMenu=menu
  activeComboWrap=wrap
  activeComboCleanup=()=>{
   document.removeEventListener('pointerdown',onDocDown,true)
   window.removeEventListener('resize',onClose)
   r.removeEventListener('scroll',onClose)
  }
 }

 function render(){
  closeComboMenu()
  const cfg=s.settings
  const field=(label:string,key:string,def:string|number,opts?:string[],optLabels?:Record<string,string>,placeholder='',tip='')=>{
   const value=cfg[key]??def
   return `<label${tipAttr(tip)}>${label}${opts?`<select name="${key}">${opts.map(o=>`<option value="${esc(o)}" ${String(o)===String(value)?'selected':''}>${esc(optLabels?.[o]||o)}</option>`).join('')}</select>`:`<input name="${key}" value="${esc(value)}" ${placeholder?`placeholder="${esc(placeholder)}"`:''} ${typeof def==='number'?'type="number" min="0"':''}>`}</label>`
  }
  const comboField=(label:string,key:string,def:string|number,attrs='',tip='')=>
   `<label${tipAttr(tip)}>${label}<span class="combo-wrap" data-combo="${key}"><input name="${key}" autocomplete="off" ${attrs} value="${esc(cfg[key]??def)}"><button type="button" class="combo-btn" tabindex="-1" aria-label="展开预设">${icon('ChevronDown',12)}</button></span></label>`
  const targetList=s.env?.targets||[]
  const targets=s.env?.stm32_targets||[]
  const curTarget=String(cfg.target??'stm32f4x')
  const buildTargetSelect=()=>{
   if(targetList.length){
    const groups=new Map<string,{id:string;label:string}[]>()
    let hasCur=false
    for(const t of targetList){
     if(t.id===curTarget)hasCur=true
     let arr=groups.get(t.vendor)
     if(!arr){arr=[];groups.set(t.vendor,arr)}
     arr.push({id:t.id,label:t.label})
    }
    const extra=!hasCur&&curTarget?`<option value="${esc(curTarget)}" selected>${esc(curTarget)}</option>`:''
    return `<select name="target">${extra}${Array.from(groups.entries()).map(([vendor,items])=>`<optgroup label="${esc(vendor)}">${items.map(it=>`<option value="${esc(it.id)}" ${it.id===curTarget?'selected':''}>${esc(it.label)}</option>`).join('')}</optgroup>`).join('')}</select>`
   }
   if(targets.length){
    return `<select name="target">${targets.map(o=>`<option value="${esc(o)}" ${o===curTarget?'selected':''}>${esc(o)}</option>`).join('')}</select>`
   }
   return `<input name="target" value="${esc(curTarget)}">`
  }
  const serialEntries=s.env?.serial_ports||[]
  const ports=serialEntries.map(p=>p.device)
  const portLabels=Object.fromEntries(serialEntries.map(p=>[p.device,p.description&&p.description!==p.device?`${p.device} — ${p.description}`:p.device]))
  const dapProbes=s.env?.dap_probes||[]
  const dapProbeOpts=['',...dapProbes.map(p=>p.selector)]
  const dapProbeLabels:Record<string,string>={'':dapProbes.length?'自动识别 (首个 v2)':'自动识别 (未检测到)'}
  for(const dp of dapProbes){
   dapProbeLabels[dp.selector]=`${dp.product} · ${dp.max_packet_size}B ${dp.usb_speed}${dp.serial?` [${dp.serial}]`:''}`
  }
  const comBadge=`<span id="comBadge" class="ocd-src-badge live" hidden>已连接</span>`
  const scan=s.rttScan
  const initDrv=String(cfg.driver||'openocd_tcl')
  const rttScanHint=initDrv==='jlink'?'连接 J-Link 后点击扫描 RTT 通道':(initDrv==='cmsis_dap_native'?'连接 CMSIS-DAP 原生后点击扫描 RTT 通道':'连接 OpenOCD 后点击扫描 RTT 通道')
  const rttBadge=scan
   ?(scan.found
    ?`<small class="live"${tipAttr(`控制块地址：${scan.cb_address||'未知'}\n共发现 ${scan.up_channels.length} 个上行通道与 ${scan.down_channels.length} 个下行通道。`)}>✓ 运行时发现 ${scan.up_channels.length} 个通道${scan.cb_address?` @ ${esc(scan.cb_address)}`:''}</small>`
    :`<small class="amber"${tipAttr('未在指定 RAM 区间内定位到 SEGGER RTT 控制块。\n请确认固件已调用 SEGGER_RTT_Init()，且高级 RTT 参数中的 RAM 起址与大小覆盖 _SEGGER_RTT 所在区域。')}>未检测到 RTT 控制块</small>`)
   :(s.rttCb
    ?`<small class="live"${tipAttr(`已从 ELF 符号表直接定位 _SEGGER_RTT，大小 ${s.rttCb.size} 字节。\n点击「扫描 RTT 通道」将直接扫描该地址并读取通道列表。`)}>✓ ELF 定位 _SEGGER_RTT @ ${esc(s.rttCb.address)}</small>`
    :`<small class="muted" id="rttScanHint"${tipAttr('连接 OpenOCD 或 J-Link 后点击「扫描 RTT 通道」，自动识别控制块、通道角色与建议子通道名。')}>${rttScanHint}</small>`)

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

  r.innerHTML=`
   <div class="conn-card">
    <div class="conn-card-head">${icon('Cpu',13)}<h4>SWD 调试器</h4><i></i><span id="dbgBadge" class="conn-pill muted">未连接</span></div>
    ${field('会话模式','ownership','auto',['auto','managed','external','stream_only'],{auto:'自动识别',managed:'托管 Managed',external:'外部共存 External',stream_only:'仅数据流 Stream Only'},'','控制调试探针所有权：\n• 自动识别：本软件启动 OpenOCD 时为托管模式，接入外部 OpenOCD 时自动切为外部共存\n• 托管 (Managed)：允许复位、恢复运行与异常自愈\n• 外部共存 (External)：与 CLion / Keil 断点调试共存，严禁自动复位/恢复/改速\n• 仅数据流 (Stream Only)：禁用 SWD 读写与控制，仅接收 RTT / 串口数据流')}
    ${field('驱动','driver','openocd_tcl',['openocd_tcl','cmsis_dap_native','jlink','openocd_telnet','gdb_rsp'],{openocd_tcl:'OpenOCD TCL (6666)',cmsis_dap_native:'CMSIS-DAP 原生',jlink:'J-Link 原生 DLL',openocd_telnet:'OpenOCD Telnet (4444)',gdb_rsp:'GDB RSP (3333)'},'',DRIVER_TIPS[String(cfg.driver||'openocd_tcl')]||DRIVER_TIPS.openocd_tcl)}
    ${field('主机','host','127.0.0.1',undefined,undefined,'','调试服务主机地址，本地 OpenOCD 通常为 127.0.0.1。')}
    ${field('端口','port',6666,undefined,undefined,'','TCL 默认 6666，Telnet 默认 4444，GDB RSP 默认 3333。')}
    ${field('DAP 探针','dapProbe','',dapProbeOpts,dapProbeLabels,'','选择要直连的 CMSIS-DAP v2（WinUSB Bulk）探针；支持 DAPLink v2 / Horco / CherryDAP / HSLink / Pico Debugprobe。')}
    ${comboField('SWD kHz','dapSpeed',12000,'type="number" min="100"','CMSIS-DAP v2 原生直连 SWD 时钟频率（kHz）。\n• 推荐 12000–20000 kHz（USB-FS 探针如 Horco V208 实测 12000 kHz 即达 500 KB/s 满速）\n• USB-HS 探针（HSLink / CherryDAP HS）可拉至 20000–30000 kHz')}
    ${comboField('J-Link 设备','device','STM32F407VG','','SEGGER J-Link DLL 模式使用的目标器件型号，支持下拉预设或手动输入。')}
    ${comboField('SWD kHz','jlinkSpeed',12000,'type="number" min="100"','J-Link SWD 时钟频率（kHz）。\n• J-Link V9 最高实测 12000 kHz（可稳跑 20 kHz FOC RTT）\n• J-Link V11+/PRO 可选 15000–20000+ kHz')}
    <div id="jlinkDirectHint" class="conn-hint-pill" hidden>${icon('Zap',12)}<span id="directHintText">原生 DLL 直连 · 无需启动 OpenOCD</span></div>
    <button data-id="debug" class="conn-action"></button>
    <div class="dbg-recovery-row">
     <button type="button" data-id="resetTgt"${tipAttr('向 OpenOCD / J-Link 发送复位并立即全速运行目标 MCU。')}>${icon('RotateCcw',12)}复位运行</button>
     <button type="button" data-id="resumeTgt"${tipAttr('向 OpenOCD / J-Link 发送恢复命令，让处于暂停状态的目标 MCU 恢复运行。')}>${icon('Play',12)}恢复运行</button>
     <button type="button" data-id="reconnect"${tipAttr('清理异常会话并重启 OpenOCD，自动重连调试器与原有采样/数据流。')}>${icon('RefreshCw',12)}一键重连</button>
    </div>
   </div>

   <details class="conn-card conn-ocd-card" id="ocdCard">
    <summary class="conn-card-head"${tipAttr('管理本地 OpenOCD 进程生命周期，默认优先使用安装包内置的 xPack OpenOCD v0.12.0-7。')}>${icon('Terminal',13)}<h4>OpenOCD 本地服务</h4>${ocdSrcBadge}<span id="ocdSummaryHint" class="conn-summary-hint"></span><i></i>${btn('env','RefreshCw','','','','重新扫描本机 OpenOCD、SVD、串口与目标脚本')}<span class="conn-chev">${icon('ChevronDown',12)}</span></summary>
    <div class="conn-card-body">
     ${field('接口','iface','cmsis-dap',['cmsis-dap','stlink','jlink'],undefined,'','选择调试探针类型：DAPLink / CMSIS-DAP、ST-Link 或 J-Link。')}
     <label${tipAttr('选择 OpenOCD 目标配置文件。\n支持 STM32、GD32、AT32、APM32/MM32、RP2040/2350、nRF、NXP、SAM、TI、Infineon 等 Cortex-M 芯片。\n可将自定义 .cfg 放入 ~/.cortexscope/targets/ 后刷新环境。')}>目标${buildTargetSelect()}</label>
     ${comboField('SWD kHz','speed',4000,'type="number" min="100"','OpenOCD SWD 时钟频率（kHz）。推荐 4000 kHz；线缆较长或干扰大时可降至 1000–2000 kHz。')}
     <button data-id="ocd" class="conn-action"></button>
    </div>
   </details>

   <div class="conn-card">
    <div class="conn-card-head"${tipAttr('通过 SWD 运行时读取 SEGGER RTT 环形缓冲区，无需外接串口线，也不暂停 CPU。\n支持 OpenOCD RTT、J-Link 19021 共存 TCP 与 J-Link 原生 DLL 三种模式。')}>${icon('Radio',13)}<h4>RTT 实时传输</h4><i></i><span id="rttLiveBadge" class="conn-pill muted" hidden></span></div>
    <div data-sec="rtt">
     ${field('RTT 模式','rttSrc','rtt_tcp',['rtt_tcp','dap_rtt_native','jlink_rtt_tcp','jlink_rtt_native'],{rtt_tcp:'OpenOCD RTT (9090)',dap_rtt_native:'CMSIS-DAP 原生 RTT',jlink_rtt_tcp:'J-Link 共存 (19021)',jlink_rtt_native:'J-Link 原生 DLL'},'','选择 RTT 传输方式：\n• OpenOCD RTT：配合 OpenOCD 运行时扫描与 TCP 拉流\n• CMSIS-DAP 原生 RTT：配合 cmsis_dap_native 驱动异步直读环形缓冲（USB-FS 实测 20 kHz + 200 Hz Watch 0 丢包）\n• J-Link 共存 (19021)：直连 SEGGER RTT Telnet 通道，可与 Keil / CLion / Ozone 共存（无需本软件连接调试器）\n• J-Link 原生 DLL：通过 jlink 驱动直调 RTTERMINAL API，与 SWD 监视串行防竞态')}
     <button type="button" data-id="scanRtt" class="rtt-scan-btn"${tipAttr('连接 OpenOCD 或 J-Link 调试器后扫描 RTT 控制块，自动发现终端与高速波形通道。')}>${icon('Search',13)}扫描 RTT 通道</button>
     <div class="rtt-badge-row">${rttBadge}</div>
     ${rttCards?`<div class="rtt-ch-list">${rttCards}</div>`:''}
     <div id="jlinkConCard" class="rtt-ch-card console" hidden>
      <div class="rtt-ch-meta"><span class="rtt-ch-badge console">Ch0</span><strong>Terminal · J-Link 19021</strong></div>
      <button type="button" class="rtt-console-btn ${s.rttConsole.running&&s.rttConsole.channel===0?'active':''}" data-console-ch="0">${s.rttConsole.running&&s.rttConsole.channel===0?'关闭终端':'终端'}</button>
     </div>
     <details class="rtt-adv">
      <summary${tipAttr('手动指定 RAM 扫描范围、轮询间隔以及 RTT TCP 端口等高级参数。')}>高级 RTT 参数</summary>
      ${field('RAM 起址','ram','0x20000000',undefined,undefined,'','RTT 控制块扫描起始地址（十六进制）。')}
      ${field('RAM 大小','size','0x8000',undefined,undefined,'','RTT 控制块扫描长度（字节，十六进制）。')}
      ${field('轮询 ms','rttPoll',0,undefined,undefined,'',RTT_POLL_TIP)}
      ${field('波形通道','rttCh',1,undefined,undefined,'','作为高速波形数据流的 RTT 上行通道号（通常为 Ch1）。')}
      ${field('波形端口','tcpPort',9090,undefined,undefined,'','RTT 波形通道开放的本地 TCP 端口。')}
      ${field('终端端口','conPort',9091,undefined,undefined,'','RTT 文本终端开放的本地 TCP 端口。')}
      ${field('RTT 主机','tcp','127.0.0.1',undefined,undefined,'','RTT TCP 流监听主机，默认 127.0.0.1。')}
     </details>
    </div>
    ${field('协议','protocol','justfloat',['justfloat','cortex_seq','firewater','custom_bin','raw_text'],undefined,'',PROTO_TIPS[String(cfg.protocol||'justfloat')]||PROTO_TIPS.justfloat)}
    ${field('固定 Fs Hz','fs',0,undefined,undefined,'','填写 0 时使用平滑主机接收时钟；填写固件真实发送频率（如 1000 或 10000）可锁定 FFT 频谱横轴。')}
    ${field('子通道名','labels','',undefined,undefined,'留空自动识别，或逗号分隔','留空自动识别帧宽并生成 ch1..chN；也可填写逗号分隔名称，如 ia,ib,ic,theta_e。')}
    <button data-id="stream" class="conn-action"></button>
   </div>

   <div class="conn-card">
    <div class="conn-card-head"${tipAttr('独立串口通信模块，可与 OpenOCD / RTT 同时运行且互不打断。\n支持原始文本/HEX 透传与 FireWater / JustFloat 等波形协议解帧。')}>${icon('Cable',13)}<h4>串口 COM</h4>${comBadge}<i></i>${btn('refreshCom','RefreshCw','','','','重新扫描系统可用串口设备')}</div>
    ${field('串口','com',ports[0]||'',ports.length?ports:undefined,portLabels,'无可用串口','选择目标 USB-CDC 或 USB-TTL 串口设备。')}
    ${comboField('波特率','baud',115200,'type="number" min="300"','串口通信波特率，支持下拉预设或手动输入任意高速波特率（如 921600 / 2000000 / 4500000）。')}
    ${field('协议','comProto','raw_text',['raw_text','firewater','justfloat','cortex_seq','custom_bin'],undefined,'',PROTO_TIPS[String(cfg.comProto||'raw_text')]||PROTO_TIPS.raw_text)}
    ${field('固定 Fs Hz','comFs',0,undefined,undefined,'','仅在波形协议下生效：填 0 使用主机接收时钟，填写固定采样率可锁定 FFT 频轴。')}
    ${field('子通道名','comLabels','',undefined,undefined,'留空自动识别 COM1..N','仅在波形协议下生效：留空自动识别并生成 COM1..N。')}
    <button data-id="serialBtn" class="conn-action"></button>
   </div>`

  const el=(key:string)=>input('[name='+key+']',r),v=(key:string)=>el(key).value
  const ocdCard=q<HTMLDetailsElement>('#ocdCard',r)
  const ocdHint=q('#ocdSummaryHint',r)
  let ocdUserToggled=false
  const envBtn=q<HTMLButtonElement>('[data-id=env]',r)
  envBtn.addEventListener('click',e=>e.stopPropagation(),true)
  ocdCard.ontoggle=()=>{if(ocdCard.matches(':hover'))ocdUserToggled=true}
  function syncOcdCard(){
   const drv=v('driver')
   const isDirect=drv==='jlink'||drv==='cmsis_dap_native'
   ocdHint.textContent=s.ocd?'运行中':(isDirect?'无需启动':'')
   if(!ocdUserToggled){
    ocdCard.open=!isDirect||s.ocd
   }
  }
  function syncTips(){
   for(const [name,map] of [['driver',DRIVER_TIPS],['protocol',PROTO_TIPS],['comProto',PROTO_TIPS]] as const){
    const ctrl=el(name)
    const tip=map[v(name)]||''
    ctrl.dataset.tip=tip
    if(ctrl.parentElement)ctrl.parentElement.dataset.tip=tip
   }
  }
  function visibility(){
   const d=v('driver'),cp=v('comProto'),rs=v('rttSrc')
   const comWave=cp!=='raw_text'
   const isJLink=d==='jlink'
   const isDap=d==='cmsis_dap_native'
   const isDirect=isJLink||isDap
   const isNativeRtt=rs==='jlink_rtt_native'||rs==='dap_rtt_native'
   for(const [key,show] of Object.entries({
    comFs:comWave,
    comLabels:comWave,
    dapProbe:isDap,
    dapSpeed:isDap,
    device:isJLink,
    jlinkSpeed:isJLink,
    host:!isDirect,
    port:!isDirect,
    ram:rs==='rtt_tcp'||isNativeRtt,
    size:rs==='rtt_tcp'||isNativeRtt,
    rttPoll:rs==='rtt_tcp',
    rttCh:true,
    tcpPort:!isNativeRtt,
    conPort:!isNativeRtt,
    tcp:!isNativeRtt,
   })) {
    const lbl=el(key).closest('label')
    if(lbl)lbl.hidden=!show
   }
   const jh=r.querySelector<HTMLElement>('#jlinkDirectHint')
   if(jh)jh.hidden=!isDirect
   const dht=r.querySelector<HTMLElement>('#directHintText')
   if(dht)dht.textContent=isDap?'WinUSB 原生异步直连 · 无需启动 OpenOCD':'原生 DLL 直连 · 无需启动 OpenOCD'
   const rh=r.querySelector<HTMLElement>('#rttScanHint')
   if(rh)rh.textContent=isJLink?'连接 J-Link 后点击扫描 RTT 通道':(isDap?'连接 CMSIS-DAP 原生后点击扫描 RTT 通道':'连接 OpenOCD 后点击扫描 RTT 通道')
   const jc=r.querySelector<HTMLElement>('#jlinkConCard')
   if(jc)jc.hidden=(rs!=='jlink_rtt_tcp'||!!scan?.found)
   syncOcdCard()
   syncTips()
  }
  r.oninput=e=>{
   const a=e.target as HTMLInputElement
   if(!a.name)return
   cfg[a.name]=a.type==='checkbox'?(a.checked?'1':'0'):a.value
   if(a.name==='driver'){
    ocdUserToggled=false
    el('port').value=cfg.port=({openocd_telnet:'4444',gdb_rsp:'3333'} as Record<string,string>)[a.value]||'6666'
    if(a.value==='jlink'&&(v('rttSrc')==='rtt_tcp'||v('rttSrc')==='dap_rtt_native')){
     el('rttSrc').value=cfg.rttSrc='jlink_rtt_native'
    }else if(a.value==='cmsis_dap_native'&&(v('rttSrc')==='rtt_tcp'||v('rttSrc')==='jlink_rtt_native')){
     el('rttSrc').value=cfg.rttSrc='dap_rtt_native'
    }else if(a.value!=='jlink'&&a.value!=='cmsis_dap_native'&&(v('rttSrc')==='jlink_rtt_native'||v('rttSrc')==='dap_rtt_native')){
     el('rttSrc').value=cfg.rttSrc='rtt_tcp'
    }
   }
   if(a.name==='rttSrc'){
    const isJLinkTcp=a.value==='jlink_rtt_tcp'
    el('tcpPort').value=cfg.tcpPort=isJLinkTcp?'19021':'9090'
    el('conPort').value=cfg.conPort=isJLinkTcp?'19021':'9091'
   }
   if(a.name==='ownership')send({cmd:'set_ownership_mode',mode:a.value as OwnershipMode})
   if(a.name==='target'&&!s.rttCb){
    const def=targetRamDefaults(a.value)
    if(def){
     el('ram').value=cfg.ram=def.start
     el('size').value=cfg.size=def.size
    }
   }
   visibility()
  }
  r.querySelectorAll<HTMLElement>('.combo-wrap').forEach(wrap=>{
   const key=wrap.dataset.combo||''
   const inp=q<HTMLInputElement>('input',wrap)
   const toggle=q<HTMLButtonElement>('.combo-btn',wrap)
   toggle.onclick=ev=>{
    ev.preventDefault()
    ev.stopPropagation()
    if(activeComboWrap===wrap){closeComboMenu();return}
    openComboMenu(wrap,inp,key,'')
    inp.focus()
   }
   inp.addEventListener('input',ev=>{
    if(ev.isTrusted&&document.activeElement===inp){
     openComboMenu(wrap,inp,key,inp.value)
    }
   })
   inp.addEventListener('keydown',ev=>{
    if(ev.key==='ArrowDown'){
     ev.preventDefault()
     if(activeComboWrap!==wrap){openComboMenu(wrap,inp,key,'');return}
     const items=Array.from(activeComboMenu?.querySelectorAll<HTMLButtonElement>('.combo-item')||[])
     if(!items.length)return
     comboHighlight=(comboHighlight+1)%items.length
     updateComboHighlight(items)
    }else if(ev.key==='ArrowUp'&&activeComboWrap===wrap){
     ev.preventDefault()
     const items=Array.from(activeComboMenu?.querySelectorAll<HTMLButtonElement>('.combo-item')||[])
     if(!items.length)return
     comboHighlight=comboHighlight<=0?items.length-1:comboHighlight-1
     updateComboHighlight(items)
    }else if(ev.key==='Enter'&&activeComboWrap===wrap&&comboHighlight>=0){
     const items=Array.from(activeComboMenu?.querySelectorAll<HTMLButtonElement>('.combo-item')||[])
     const chosen=items[comboHighlight]
     if(chosen){
      ev.preventDefault()
      inp.value=chosen.dataset.val||''
      inp.dispatchEvent(new Event('input',{bubbles:true}))
      closeComboMenu()
     }
    }else if(ev.key==='Escape'&&activeComboWrap===wrap){
     ev.preventDefault()
     closeComboMenu()
    }
   })
  })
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
     const rttSrc=(v('rttSrc')||'rtt_tcp') as 'rtt_tcp'|'jlink_rtt_tcp'|'jlink_rtt_native'|'dap_rtt_native'
     send({
      cmd:'start_rtt_console',
      source:rttSrc,
      host:v('tcp')||'127.0.0.1',
      port:num('conPort',rttSrc==='jlink_rtt_tcp'?19021:9091),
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
    device:v('driver')==='cmsis_dap_native'?v('dapProbe'):v('device'),
    speed_khz:v('driver')==='cmsis_dap_native'?num('dapSpeed',12000):(v('driver')==='jlink'?num('jlinkSpeed',12000):num('speed',4000)),
    ownership_mode:(v('ownership')||'auto') as OwnershipMode,
   }),
   resetTgt:()=>send({cmd:'reset_target'}),
   resumeTgt:()=>send({cmd:'resume_target'}),
   reconnect:()=>send({
    cmd:'reconnect_all',
    ocd:{interface:v('iface'),target:v('target'),speed_khz:num('speed',4000)},
    conn:{driver:v('driver') as Driver,host:v('host'),port:num('port',6666),device:v('driver')==='cmsis_dap_native'?v('dapProbe'):v('device'),speed_khz:v('driver')==='cmsis_dap_native'?num('dapSpeed',12000):(v('driver')==='jlink'?num('jlinkSpeed',12000):num('speed',4000)),ownership_mode:(v('ownership')||'auto') as OwnershipMode},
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
    const rttSrc=(v('rttSrc')||'rtt_tcp') as 'rtt_tcp'|'jlink_rtt_tcp'|'jlink_rtt_native'
    send({
     cmd:'start_stream',
     source:rttSrc,
     channels:v('labels').split(',').map(x=>x.trim()).filter(Boolean),
     protocol:v('protocol') as Protocol,
     host:v('tcp')||'127.0.0.1',
     port:num('tcpPort',rttSrc==='jlink_rtt_tcp'?19021:9090),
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
  const btnMeta:[string,string,boolean][]=[
   ['ocd',s.ocd?'停止 OpenOCD':'启动 OpenOCD',!!s.ocd],
   ['debug',s.driver?'断开 '+s.driver:'连接调试器',!!s.driver],
   ['stream',s.stream?'停止 RTT 数据流':'启动 RTT 数据流',!!s.stream],
   ['serialBtn',s.serial?'关闭串口':'打开串口',!!s.serial],
  ]
  for(const [key,label,active] of btnMeta){
   const b=q('[data-id='+key+']',r)
   b.textContent=label
   b.classList.toggle('conn-btn-stop',active)
   b.classList.toggle('conn-btn-primary',!active)
  }
  const dbgBadge=r.querySelector<HTMLElement>('#dbgBadge')
  if(dbgBadge){
   const st=s.driver?(s.targetState==='halted'?'已暂停':'运行中'):'未连接'
   dbgBadge.textContent=st
   dbgBadge.className='conn-pill '+(s.driver?(s.targetState==='halted'?'amber':'live'):'muted')
  }
  const rttLive=r.querySelector<HTMLElement>('#rttLiveBadge')
  if(rttLive){
   rttLive.hidden=!s.stream
   if(s.stream){
    const lagging=s.streamReqFs>0&&s.actualStreamHz>0&&s.actualStreamHz<s.streamReqFs*0.85
    const hasDrop=s.streamStats.dropped_seq>0||s.streamStats.mismatch_count>0||s.streamStats.dropped_queue>0
    rttLive.textContent=`${s.actualStreamHz} Hz`
    rttLive.className='conn-pill '+(lagging||hasDrop?'amber':'live')
   }
  }
  const ocdHint=r.querySelector<HTMLElement>('#ocdSummaryHint')
  const drvEl=r.querySelector<HTMLSelectElement>('select[name=driver]')
  if(ocdHint)ocdHint.textContent=s.ocd?'运行中':(drvEl?.value==='jlink'||drvEl?.value==='cmsis_dap_native'?'无需启动':'')
  const sb=q('[data-id=serialBtn]',r)
  sb.dataset.tip=s.serial?`当前已连接串口 ${s.serial}，波特率 ${s.serialBaud}。\n点击断开串口。`:'使用上方配置的串口与波特率建立独立通信连接。'
  const rstBtn=q<HTMLButtonElement>('[data-id=resetTgt]',r)
  const resBtn=q<HTMLButtonElement>('[data-id=resumeTgt]',r)
  const ctrlBlocked=!s.driver||s.ownershipMode==='external'||s.ownershipMode==='stream_only'
  rstBtn.disabled=ctrlBlocked
  resBtn.disabled=ctrlBlocked
  resBtn.classList.toggle('amber',!ctrlBlocked&&s.targetState==='halted')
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
 render();on('env',render);on('elf',render);on('restore',render);on('status',status);on('rate',status)
}

export function sidebar(){
 const rail=q('nav'),r=q('aside'),names=['ELF 结构体树','外设寄存器','调试器与高速流','工作区插件']
 const railTips=[
  'ELF / AXF 结构体符号树\n解析 DWARF 调试信息并添加变量到监视表。',
  'CMSIS-SVD 外设寄存器浏览\n支持寄存器与位域只读监视及安全的读改写。',
  'OpenOCD、SWD 调试器、RTT 实时传输与独立串口连接配置。',
  '内置与外部免编译插件管理\n点击添加面板、平铺或一键清空工作区。',
 ]
 rail.innerHTML=
  ['FileCode2','Cpu','Cable','PanelsTopLeft'].map((g,i)=>btn(String(i),g,'','','',railTips[i])).join('')+
  '<span class="rail-sep"></span>'+
  btn('cpu-toggle','Boxes','','','','展开或收起 CPU 内核寄存器栏')+
  '<i></i>'+
  btn('log-toggle','Terminal','','','','展开或收起运行日志 / RTT / 串口终端抽屉')
 r.innerHTML='<div class="bar"><strong></strong><i></i>'+btn('close','X','','','','隐藏侧边工具窗口')+'</div>'+names.map(()=>'<section></section>').join('')
 const panels=r.querySelectorAll('section')
 const tabBtns=Array.from(rail.querySelectorAll('button')).slice(0,4)
 function show(i:number){
  const closed=i<0
  r.classList.toggle('collapsed',closed)
  ;(r as HTMLElement&{inert:boolean}).inert=closed
  if(i>=0)q('strong',r).textContent=names[i]
  panels.forEach((p,j)=>{p.hidden=i!==j;tabBtns[j].classList.toggle('active',i===j)})
 }
 tabBtns.forEach((b,i)=>(b as HTMLButtonElement).onclick=()=>show(b.classList.contains('active')?-1:i))
 bind(r,{close:()=>show(-1)})
 const cpuBtn=q('[data-id="cpu-toggle"]',rail)
 const logBtn=q('[data-id="log-toggle"]',rail)
 cpuBtn.onclick=()=>{emit('toggle-cpu')}
 logBtn.onclick=()=>{emit('toggle-logs')}
 on('connect',()=>show(2));on('open-elf',()=>show(0))
 tree(panels[0],false);tree(panels[1],true);connection(panels[2])
 const p=panels[3]
 let confirmDelFile=''
 let confirmDelTimer=0
 const openSdkPromptModal=()=>{
  const d=document.createElement('dialog')
  d.innerHTML=`<form><h3>外部插件 AI 开发规范 <span class="badge">SDK v2.8.0</span></h3><p class="sdk-dir-hint">插件目录：${esc(s.pluginDir||'~/.cortexscope/plugins')}</p><textarea class="sdk-prompt-box" readonly>${esc(AGENT_PLUGIN_PROMPT)}</textarea><div class="row end"><button type="button" data-copy class="primary">复制规范</button><button type="button" data-close>关闭</button></div></form>`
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
 const confirmPluginTrust=():Promise<boolean>=>new Promise(resolve=>{
  const d=document.createElement('dialog')
  d.className='ws-dialog plugin-trust-dialog'
  d.innerHTML=`<form><h3>导入外部插件 · 安全提示</h3><p class="sdk-dir-hint">外部插件（<code>.js</code> / <code>.mjs</code>）将在应用前端页面上下文中直接执行 JavaScript，可读取当前调试数据并向已连接设备发送写入或控制命令。</p><p class="sdk-dir-hint">请仅导入来自可信作者或已自行审查源码的插件。</p><div class="row end"><button type="button" data-cancel>取消</button><button type="button" data-ok class="primary">我了解风险，继续导入</button></div></form>`
  document.body.append(d)
  let ok=false
  d.onclose=()=>{d.remove();resolve(ok)}
  q('[data-cancel]',d).onclick=()=>d.close()
  q('[data-ok]',d).onclick=()=>{ok=true;d.close()}
  d.showModal()
 })
 const importPluginFlow=async()=>{
  if(!(await confirmPluginTrust()))return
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
   `<div class="plugin-stage-actions">`+
   btn('tile','LayoutGrid','','自动平铺','','按最优网格自动平铺当前所有已展开的工作区插件窗口')+
   btn('clearAll','Trash2','','清空全部','danger-btn','一键关闭工作区中所有已打开及折叠的插件窗口，恢复空白画布')+
   `</div>`+
   `<div class="ext-plugin-head"${tipAttr('放入 ~/.cortexscope/plugins/*.js 后点击「重载」即可免编译热加载。')}><span>外部插件 <span class="badge">${externalRegistry.length}</span></span></div>`+
   `<div class="ext-plugin-actions">`+
   `<button type="button" data-id="impPlug"${tipAttr('从本机选择 .js / .mjs 单文件插件并复制到外部插件目录。')}>${icon('Upload',12)}导入 .js</button>`+
   `<button type="button" data-id="relPlug"${tipAttr('重新扫描外部插件目录并热重载已变更的插件窗口。')}>${icon('RefreshCw',12)}重载</button>`+
   `<button type="button" data-id="dirPlug"${tipAttr('在系统文件管理器中打开 ~/.cortexscope/plugins 目录。')}>${icon('FolderOpen',12)}目录</button>`+
   `<button type="button" data-id="sdkPlug"${tipAttr('查看并一键复制完整的 AI Agent 插件开发规范与 SDK 说明。')}>${icon('FileCode2',12)}AI 规范</button>`+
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
   clearAll:()=>emit('clear-plugins'),
   impPlug:()=>{void importPluginFlow()},
   relPlug:()=>send({cmd:'list_plugins'}),
   dirPlug:()=>send({cmd:'open_plugins_dir'}),
   sdkPlug:openSdkPromptModal,
  })
 }
 renderPlugins()
 on('plugins-registry',renderPlugins)
}
