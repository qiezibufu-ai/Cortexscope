import {esc,icon,q,toast} from './ModalToast'

export type HelpTabId='start'|'connect'|'watch'|'rtt'|'snippets'|'advanced'

const SNIPPET_FILES=[
 {name:'SEGGER_RTT.h',desc:'MIT 洁净实现 · 控制块与 API 声明（零外部依赖）'},
 {name:'SEGGER_RTT.c',desc:'MIT 洁净实现 · 环形缓冲读写与跨编译器 DMB 屏障'},
 {name:'cortexscope_foc_rtt.h',desc:'MIT 封装 · 默认 4CH @ 20 kHz JustFloat / 8CH @ 10 kHz 预设'},
] as const

const NAV_ITEMS:{id:HelpTabId;label:string;ico:string}[]=[
 {id:'start',label:'快速上手',ico:'Play'},
 {id:'connect',label:'调试器连接',ico:'PlugZap'},
 {id:'watch',label:'变量监视与处理',ico:'Activity'},
 {id:'rtt',label:'RTT 高速波形接入',ico:'Radio'},
 {id:'snippets',label:'内置 RTT 源码',ico:'FileCode2'},
 {id:'advanced',label:'录盘回放与插件',ico:'Boxes'},
]

const TAB_HTML:Record<Exclude<HelpTabId,'snippets'>,string>={
 start:`
  <h4>快速上手（10 秒体验）</h4>
  <p>CortexScope Studio 是一款 100% 离线的跨平台嵌入式 SWD/RTT 调试器与高速 FOC 示波器，无需安装 OpenOCD 即可开箱使用。</p>
  <div class="help-callout"><strong>手边没有开发板？</strong> 在欢迎页直接点击 <b>「无硬件体验 Demo」</b>（或在「录制与回放管理」内点击体验），即可循环回放内置的 <code>STM32F411CE 4ch 20 kHz FOC + 200 Hz Watch</code> 示例波形。</div>
  <h5>界面 4 大区域</h5>
  <ul>
   <li><b>左侧边栏</b>：ELF 符号树、SVD 外设寄存器、连接与高速流、工作区插件。</li>
   <li><b>顶部监视表</b>：<code>CH*</code>（SWD 周期采样，可读写）、<code>ST*</code>（RTT 高速流，只读）、<code>COM*</code>（独立串口流，只读）。</li>
   <li><b>中央舞台</b>：支持 <b>7 个内置插件</b>（Raw Monitor、示波器、FOC Vector、XY、FFT、Live Tuner、仪表盘），拖动标题栏可吸附分屏，拖动共享接缝可联动缩放。</li>
   <li><b>底部抽屉与状态栏</b>：System / OpenOCD / RTT Console / Serial COM 日志、实时 FPS 与采样速率。</li>
  </ul>
  <h5>常用小技巧</h5>
  <ul>
   <li>示波器画布<b>直接左右拖动</b>可回看历史时间轴，双击或拖回最右端恢复跟随；<code>Ctrl/Shift + 滚轮</code> 缩放时间轴，普通滚轮缩放 Y 轴。</li>
   <li>右上角调色板可切换 <b>4 套联动主题</b>（JetBrains Dark / Light / Classic Darcula / Arctic Nord）。</li>
   <li>右上角「工作区」支持导入 / 导出 JSON 配置，保存变量、公式、布局与窗口大小。</li>
  </ul>`,
 connect:`
  <h4>调试器连接与 SWD 接线</h4>
  <h5>SWD 最小 4 线接法</h5>
  <table class="help-table">
   <thead><tr><th>探针引脚</th><th>MCU 引脚</th><th>说明</th></tr></thead>
   <tbody>
    <tr><td><code>SWDIO</code></td><td><code>SWDIO (PA13)</code></td><td>双向数据线</td></tr>
    <tr><td><code>SWCLK</code></td><td><code>SWCLK (PA14)</code></td><td>时钟线（建议走线 ≤ 10 cm）</td></tr>
    <tr><td><code>GND</code></td><td><code>GND</code></td><td><b>必须共地</b></td></tr>
    <tr><td><code>3V3 / VTref</code></td><td><code>3V3</code></td><td>电平参考（若目标板独立供电可仅接参考）</td></tr>
   </tbody>
  </table>
  <h5>4 种接入方式对比</h5>
  <table class="help-table">
   <thead><tr><th>驱动模式</th><th>适用探针</th><th>特点</th></tr></thead>
   <tbody>
    <tr><td><code>CMSIS-DAP 原生</code>（<b>推荐</b>）</td><td>Horco / DAPLink v2 / WCH-Link / CherryDAP / HSLink</td><td>免 OpenOCD，<code>libusb</code> 异步池化管线，STM32F411 实测 <code>560 KB/s</code>、<code>20 kHz 4ch</code> 零丢包</td></tr>
    <tr><td><code>openocd_tcl</code></td><td>ST-Link V2/V3、HID v1 DAPLink、全系 Cortex-M</td><td>内置 xPack OpenOCD <code>v0.12.0-7</code>，一键启停，支持 GD32 / AT32 / RP2040 等</td></tr>
    <tr><td><code>jlink</code> 原生 DLL</td><td>SEGGER J-Link V9/V10/V11</td><td>需用户自装官方驱动，支持原生 <code>RTTERMINAL</code> 与 <code>19021</code> 共存模式</td></tr>
    <tr><td>独立串口 <code>COM</code></td><td>CH340 / CH343 / CP210x / FTDI / CDC</td><td>与 RTT 完全解耦，支持 <code>115200</code>–<code>6M</code> 波特率与 JustFloat / FireWater</td></tr>
   </tbody>
  </table>
  <h5>系统权限与驱动提示</h5>
  <ul>
   <li><b>Windows</b>：CMSIS-DAP v2（WinUSB）免驱即用；若报“访问被拒绝”，请先关闭 Keil / OpenOCD / 其他占用探针的程序。</li>
   <li><b>Linux</b>：使用 <code>.deb</code> 安装会自动部署 <code>99-cortexscope-debuggers.rules</code>；将当前用户加入 <code>dialout</code> 和 <code>plugdev</code> 组后重新登录即可免 root 访问探针与串口。</li>
   <li><b>所有权模式</b>：<code>managed</code>（托管，支持复位/恢复）｜<code>external</code>（与 CLion/Keil 断点共存，不自动改速/复位）｜<code>stream_only</code>（仅读高速流）。</li>
  </ul>`,
 watch:`
  <h4>变量监视、SVD 寄存器与数据处理</h4>
  <ul>
   <li><b>导入 ELF / AXF</b>：解析 DWARF 符号表与结构体成员，支持<b>文件变更热重载</b>；点击变量右侧 <code>+</code> 即可加入监视表，无需手输地址。</li>
   <li><b>SVD 外设寄存器</b>：自动发现本机 STM32CubeCLT / Keil Packs 下的 <code>.svd</code> 文件，支持按外设 / 寄存器 / 位域搜索与位域级读改写。</li>
   <li><b>在线改参</b>：监视表中双击十进制数值列即可写入并回读校验；也可将变量绑定到 <b>Live Tuner</b> 插件，自动识别 <code>uint/int/bool/float</code> 范围与步进滑块调节。</li>
   <li><b><code>ƒx</code> 数据处理与跨变量公式</b>：支持为任意 <code>CH*</code> / <code>ST*</code> / <code>COM*</code> 行配置状态化滤波与表达式：</li>
  </ul>
  <pre class="help-code">lpf(x, 0.2)           // 一阶低通滤波（α = 0.2）
lpf_hz(x, 50)         // 截止频率 50 Hz 的低通滤波（自适应 dt）
hpf(x, 0.95)          // 一阶高通去直流偏置
ma(x, 16)             // 16 点滑动平均
median(x, 5)          // 5 点中值滤波（去尖峰毛刺）
diff(x)               // 微分 / 变化率
rms(x, 100)           // 100 点滑动有效值
CH1 - CH2             // 跨变量实时运算（支持引用变量名或通道号）</pre>`,
 rtt:`
  <h4>RTT 高速波形接入指南（从 0 到 20 kHz）</h4>
  <p><b>RTT（Real-Time Transfer）</b>是 MCU 在 SRAM 中维护的无锁环形缓冲，调试器在芯片全速运行时通过 SWD 后台批量读取内存，无需暂停 CPU、不占用 UART 引脚，也几乎不产生中断阻塞。</p>
  <h5>带宽预算参考（Horco CMSIS-DAP v2 USB-FS @ 12 MHz SWD ≈ 560 KB/s）</h5>
  <table class="help-table">
   <thead><tr><th>预设</th><th>单帧大小</th><th>10 kHz</th><th>20 kHz</th><th>建议</th></tr></thead>
   <tbody>
    <tr><td><b>4CH JustFloat（默认）</b></td><td>20 B</td><td>200 KB/s</td><td><b>400 KB/s</b></td><td>✅ 推荐，已实测零丢包</td></tr>
    <tr><td><b>8CH JustFloat</b></td><td>36 B</td><td><b>360 KB/s</b></td><td>720 KB/s</td><td><code>10 kHz</code> 可用；<code>20 kHz</code> 会超 USB-FS 带宽</td></tr>
    <tr><td>4CH <code>cortex_seq</code></td><td>23 B</td><td>230 KB/s</td><td>460 KB/s</td><td>带硬件序号，可精确统计丢帧</td></tr>
   </tbody>
  </table>
  <h5>第 1 步：把内置 RTT 文件加入固件工程</h5>
  <p>切换到左侧 <b>「内置 RTT 源码」</b> 标签页，一键复制或导出以下 3 个 <b>MIT 许可</b>文件（可直接用于商业工程，无需依赖 <code>main.h</code>）：</p>
  <ul>
   <li><code>SEGGER_RTT.h</code>、<code>SEGGER_RTT.c</code>（洁净实现，支持 GCC / Clang / Keil ArmCC / IAR）</li>
   <li><code>cortexscope_foc_rtt.h</code>（JustFloat / <code>cortex_seq</code> 封装，默认 4 通道 + 16 KB 缓冲 + 自动识别通道名）</li>
  </ul>
  <h5>第 2 步：在固件中初始化并发送</h5>
  <pre class="help-code">#define USE_SEGGER_RTT
#include "cortexscope_foc_rtt.h"

/* 1) 系统时钟初始化后调用一次 */
SEGGER_RTT_Init();
cortexscope_rtt_init();   // 配置 Ch1 为 16384 B, 通道名 "ia,ib,ic,theta_e"

/* 2) 在 20 kHz 电流环 ISR 中调用（非阻塞，不会卡死控制环） */
cortexscope_foc_send4(ia, ib, ic, theta_e);

/* 如需 8 通道 10 kHz，请在 #include 前定义：
 * #define CORTEXSCOPE_PRESET_8CH_10KHZ
 * 然后调用 cortexscope_foc_send(ia, ib, ic, id, iq, theta_e, ta, tb);
 */</pre>
  <h5>第 3 步：上位机 4 步启动波形</h5>
  <ol>
   <li>左侧 <b>连接与流 → SWD 调试器</b> 选择 <code>CMSIS-DAP 原生</code>（默认 <code>12000 kHz</code>），点击<b>连接调试器</b>。</li>
   <li>点击 RTT 卡片中的<b>「扫描 RTT 通道」</b>（约 <code>60 ms</code> 自动扫描 SRAM 找到 <code>_SEGGER_RTT</code> 与 <code>Ch1</code>）。</li>
   <li>点击发现的 <code>Ch1 ia,ib,ic,theta_e</code> 卡片，自动填入协议 <code>justfloat</code> 与通道名。</li>
   <li>点击<b>「启动 RTT 数据流」</b>，打开示波器或 FOC Vector 即可看到 20 kHz 实时波形。</li>
  </ol>
  <h5>常见排坑</h5>
  <ul>
   <li><b>扫描不到控制块</b>：确认已调用 <code>SEGGER_RTT_Init()</code>；若 MCU RAM 超过 128 KB，请展开「高级 RTT 参数」调大 <code>ram_size</code>（例如 <code>0x80000</code>）或先导入 ELF 自动定位 <code>_SEGGER_RTT</code>。</li>
   <li><b>STM32F7 / H7 开启 D-Cache</b>：务必将 <code>_SEGGER_RTT</code> 与 <code>cortexscope_rtt_up_buf</code> 放入 <b>DTCM</b> 或 MPU <b>Non-Cacheable</b> 区域。</li>
   <li><b>担心是否丢帧</b>：在监视表添加固件全局变量 <code>cortexscope_rtt_drop_cnt</code>，为 <code>0</code> 即代表片上缓冲从未溢出。</li>
   <li><b>关于「原始数据看板」</b>：查看 20 kHz 二进制 RTT 流时看板会自动限流预览（<code>10 Hz / 512 B</code>），以避免浏览器 DOM 卡死；波形绘制与 <code>.csrec</code> 录盘仍是全速无损。</li>
  </ul>`,
 advanced:`
  <h4>持续录盘、离线回放与外部插件</h4>
  <h5>分块二进制 <code>.csrec</code> 录盘与回放</h5>
  <ul>
   <li>点击顶栏<b>「录制」</b>即可将 Watch / RTT / 串口数据直连后端落盘（即使关闭 UI 窗口也不会中断）。</li>
   <li>每个数据块带 <b>CRC32 校验</b>，突发断电或强制退出后可在「录制与回放管理」中自动恢复到最后一个完整块。</li>
   <li>回放期间监视表自动锁定为只读，结束后自动恢复你原本的在线监视配置。</li>
  </ul>
  <h5>免编译外部插件（AI Agent 友好）</h5>
  <ul>
   <li>将单文件 <code>.js</code> / <code>.mjs</code> 放入 <code>~/.cortexscope/plugins/</code> 并在侧边栏点击「重载」即可生效（支持 <code>api.chart</code>、<code>api.draw</code>、<code>api.latest</code>、<code>api.write</code>）。</li>
   <li>在侧边栏「工作区插件」可点击<b>「AI 规范」</b>一键复制开发规范喂给任意 AI Agent。</li>
   <li><b>安全提示</b>：外部插件以应用页面权限执行 JavaScript，请仅导入来自可信作者或已审查源码的插件。</li>
  </ul>`,
}

let activeDialog:HTMLDialogElement|null=null
const snippetCache=new Map<string,string>()

async function loadSnippet(name:string):Promise<string>{
 const cached=snippetCache.get(name)
 if(cached!==undefined)return cached
 const resp=await fetch(`/firmware-snippets/${encodeURIComponent(name)}`,{cache:'no-cache'})
 if(!resp.ok)throw new Error(`HTTP ${resp.status}`)
 const txt=await resp.text()
 snippetCache.set(name,txt)
 return txt
}

function saveSnippetFile(filename:string,content:string){
 if(window.pywebview?.api?.save_text_file){
  void window.pywebview.api.save_text_file(filename,content,'C/Header Files (*.c;*.h)')
  return
 }
 const a=document.createElement('a')
 a.href=URL.createObjectURL(new Blob([content],{type:'text/plain;charset=utf-8'}))
 a.download=filename
 a.click()
 setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}

export function openHelpModal(initialTab:HelpTabId='start'){
 if(activeDialog){
  const btn=activeDialog.querySelector<HTMLButtonElement>(`[data-htab="${initialTab}"]`)
  btn?.click()
  return
 }
 const d=document.createElement('dialog')
 d.className='help-dialog'
 d.innerHTML=`
  <div class="help-shell">
   <aside class="help-nav">
    <div class="help-nav-title">${icon('BookOpen',15)}<strong>使用文档</strong></div>
    ${NAV_ITEMS.map(it=>`<button type="button" class="help-tab" data-htab="${it.id}">${icon(it.ico,14)}<span>${esc(it.label)}</span></button>`).join('')}
    <div class="help-nav-foot">100% 离线内置<br>RTT 源码 MIT 许可</div>
   </aside>
   <section class="help-main">
    <div class="help-head">
     <strong data-el="headTitle">使用文档</strong>
     <button type="button" class="help-close" data-close title="关闭">${icon('X',15)}</button>
    </div>
    <div class="help-body" data-el="body"></div>
   </section>
  </div>`
 document.body.append(d)
 activeDialog=d
 d.onclose=()=>{activeDialog=null;d.remove()}
 q('[data-close]',d).onclick=()=>d.close()

 const body=q<HTMLDivElement>('[data-el="body"]',d)
 const headTitle=q<HTMLElement>('[data-el="headTitle"]',d)
 let currentSnippet:string=SNIPPET_FILES[0].name

 const renderSnippetsTab=async(selected:string)=>{
  currentSnippet=selected
  const info=SNIPPET_FILES.find(f=>f.name===selected)||SNIPPET_FILES[0]
  body.innerHTML=`
   <h4>内置洁净 MIT <code>SEGGER_RTT</code> 源码</h4>
   <p>直接复制或导出以下 3 个文件到你的 Keil / STM32CubeIDE / CMake / PlatformIO 工程即可启用 RTT 高速波形（无外部厂商头文件依赖，可商用）。</p>
   <div class="help-snip-tabs">
    ${SNIPPET_FILES.map(f=>`<button type="button" data-snip="${f.name}" class="${f.name===selected?'active':''}">${esc(f.name)}</button>`).join('')}
   </div>
   <div class="help-snip-bar">
    <small>${esc(info.desc)}</small>
    <div class="help-snip-acts">
     <button type="button" data-copy-snip>${icon('Copy',13)}一键复制源码</button>
     <button type="button" data-save-snip class="primary">${icon('Download',13)}导出保存文件</button>
    </div>
   </div>
   <pre class="help-code help-snip-code" data-el="snipCode">正在加载 ${esc(selected)}…</pre>`

  body.querySelectorAll<HTMLButtonElement>('[data-snip]').forEach(b=>{
   b.onclick=()=>void renderSnippetsTab(b.dataset.snip!)
  })
  const codeEl=q<HTMLPreElement>('[data-el="snipCode"]',body)
  let loadedText=''
  try{
   loadedText=await loadSnippet(selected)
   if(currentSnippet===selected)codeEl.textContent=loadedText
  }catch(err){
   if(currentSnippet===selected){
    codeEl.textContent=`加载 ${selected} 失败：${String(err)}\n可在安装目录 firmware_snippets/${selected} 中直接获取。`
   }
  }
  q('[data-copy-snip]',body).onclick=async()=>{
   if(!loadedText){toast('源码尚未加载完成',true);return}
   try{
    await navigator.clipboard.writeText(loadedText)
    toast(`已复制 ${selected}`)
   }catch{
    const ta=document.createElement('textarea')
    ta.value=loadedText
    document.body.append(ta)
    ta.select()
    document.execCommand('copy')
    ta.remove()
    toast(`已复制 ${selected}`)
   }
  }
  q('[data-save-snip]',body).onclick=()=>{
   if(!loadedText){toast('源码尚未加载完成',true);return}
   saveSnippetFile(selected,loadedText)
  }
 }

 const selectTab=(id:HelpTabId)=>{
  d.querySelectorAll<HTMLButtonElement>('[data-htab]').forEach(b=>{
   b.classList.toggle('active',b.dataset.htab===id)
  })
  const item=NAV_ITEMS.find(it=>it.id===id)
  headTitle.textContent=item?item.label:'使用文档'
  body.scrollTop=0
  if(id==='snippets'){
   void renderSnippetsTab(currentSnippet)
   return
  }
  body.innerHTML=TAB_HTML[id]
 }

 d.querySelectorAll<HTMLButtonElement>('[data-htab]').forEach(b=>{
  b.onclick=()=>selectTab(b.dataset.htab as HelpTabId)
 })
 selectTab(initialTab)
 d.showModal()
}
