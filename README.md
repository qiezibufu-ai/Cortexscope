<p align="left">
  <img src="assets/icon.svg" width="56" height="56" alt="CortexScope Studio logo" />
</p>

# CortexScope Studio v3.4.6

面向 **STM32 + DAPLink / ST-Link / J-Link + OpenOCD** 重构的跨平台离线嵌入式变量调试与高速 FOC 波形分析桌面应用（支持 **Windows** 与 **Linux**，发布包**内置 xPack OpenOCD `v0.12.0-7`**，开箱即用免安装 OpenOCD）。

## 下载预编译发布包（GitHub Releases）

每次推送 `v*` 标签后，GitHub Actions 自动构建并发布以下产物（附 `SHA256SUMS.txt` 校验文件，均内置 xPack OpenOCD `v0.12.0-7` 及完整 `scripts/`，并附 `THIRD_PARTY_LICENSES.md`）：

| 平台 | 文件 | 说明 |
| --- | --- | --- |
| Windows x64 | `CortexScope-v3.4.6-windows-x64-setup.exe` | Inno Setup 安装向导（支持无管理员安装、开始菜单/桌面快捷方式，内置 OpenOCD） |
| Windows x64 | `CortexScope-v3.4.6-windows-x64.zip` | 绿色免安装便携版，解压运行 `CortexScope.exe`（内置 OpenOCD） |
| Linux x86_64 | `cortexscope_3.4.6_amd64.deb` | Debian/Ubuntu 安装包（内置 OpenOCD、桌面入口、图标与调试器 udev 规则） |
| Linux x86_64 | `CortexScope-v3.4.6-linux-x86_64.tar.gz` | 通用便携包，内置 OpenOCD，附 `install.sh`、`cortexscope.desktop` 与 udev 规则 |

> 如需覆盖内置 OpenOCD，可设置环境变量 `CORTEXSCOPE_OPENOCD_PATH` 指向自定义 `openocd` 可执行文件；侧边栏标题栏会显示当前来源徽章（`内置` / `自定义` / `系统` / `未安装`）。

## 快速启动

- **Windows 桌面成品**：双击桌面 `CortexScope.lnk`（指向 `dist/CortexScope/CortexScope.exe`）。
- **Linux 安装与调试器权限**：
  ```bash
  # 方式 A：Debian / Ubuntu .deb
  sudo dpkg -i cortexscope_3.4.6_amd64.deb
  sudo usermod -aG dialout,plugdev "$USER"   # 重新登录后生效
  cortexscope

  # 方式 B：通用 .tar.gz（安装到 ~/.local/share/cortexscope）
  tar -xzf CortexScope-v3.4.6-linux-x86_64.tar.gz
  cd CortexScope && ./install.sh
  # 如需免 root 访问 DAPLink/Horco/ST-Link/J-Link/WCH 调试器与串口：
  sudo cp ~/.local/share/cortexscope/99-cortexscope-debuggers.rules /etc/udev/rules.d/
  sudo udevadm control --reload-rules && sudo udevadm trigger

  # 方式 C：Ubuntu 24.04 / 26.04 源码一键移植测试（推荐开发者）
  git clone https://github.com/qiezibufu-ai/Cortexscope.git
  cd Cortexscope
  chmod +x packaging/linux/setup_ubuntu.sh
  ./packaging/linux/setup_ubuntu.sh --build-frontend --run
  # 仅做环境诊断：
  .venv/bin/python packaging/linux/linux_doctor.py
  # 同时打包本机 .deb / .tar.gz：
  ./packaging/linux/setup_ubuntu.sh --build-dist
  ```
  > 若 Linux 环境缺少 GTK/WebKit2GTK 桌面组件，可使用 `cortexscope --browser` 在默认浏览器打开 UI；无 `DISPLAY`/`WAYLAND_DISPLAY` 时会自动退回无头服务模式。
- **命令行开发/无头/浏览器模式**：
  ```bash
  python backend/main.py --headless --http-port 18080 --ws-port 18765
  python backend/main.py --browser
  ```
- **从源码构建与打包**：
  ```bash
  # Windows：生成 dist/CortexScope/ + .zip，并更新桌面快捷方式
  pip install -r requirements.txt
  cd frontend && npm ci && cd ..
  python build_dist.py --bundle-openocd --update-shortcut --archive

  # Linux（Ubuntu 24.04 建议使用 --system-site-packages 复用系统 python3-gi）
  sudo apt-get install -y python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-soup-3.0 gir1.2-webkit2-4.1 libwebkit2gtk-4.1-0 dpkg-dev
  /usr/bin/python3 -m venv --system-site-packages .venv
  .venv/bin/pip install -r requirements.txt
  cd frontend && npm ci && cd ..
  .venv/bin/python build_dist.py --bundle-openocd --archive --deb
  ```

## STM32 + DAPLink + OpenOCD 实机接入

1. 打开左侧 **连接与流** 选项卡。
2. **OpenOCD 一键启动**：选择 `cmsis-dap`、目标芯片（自动扫描本机 `openocd` 的 `stm32*.cfg`）、SWD 速率（推荐 `4000 kHz`）。RTT 已与 OpenOCD 启动解耦，连接后在 RTT 区域点击扫描即可运行时自动发现 SRAM 控制块、通道角色与轮询间隔。
3. **SWD 调试器**：默认使用 **`openocd_tcl` (端口 6666)**，支持 `\x1a` 帧定界、4 字节对齐合包、MMIO 间隙隔离保护、**在线双击/滑块写变量并回读校验**，可与 CLion / VSCode GDB (3333) 共存。
4. **高速 FOC 数据流（1 kHz – 20 kHz）**：
   - 将 [cortexscope_foc_rtt.h](firmware_snippets/cortexscope_foc_rtt.h) 加入固件，定义 `#define USE_SEGGER_RTT` 并在电流环 ISR 中调用：
     ```c
     cortexscope_foc_send(ia, ib, ic, id, iq, theta_e, ta, tb);
     ```
   - 在 **高速数据流 · FOC** 中选择 `rtt_tcp`（`127.0.0.1:9090`，协议 `justfloat`）或 `serial`（UART/USB-CDC DMA `921600+`），点击启动即可。

## 主要功能

- **多调试器后端**：OpenOCD TCL (`6666`)、**CMSIS-DAP v2 原生直驱（跨平台 `libusb-1.0` 异步管线，免 OpenOCD）**、OpenOCD Telnet (`4444`)、GDB RSP (`3333/2331/61234`，修复 `QStartNoAckMode` 与 RLE 解码)、SEGGER J-Link 64 位原生 DLL。
- **ELF / DWARF + 真 CMSIS-SVD**：修复跨 CU 类型引用与位域解析；自动发现本机 `STM32CubeCLT` 下 **196 个** STM32 `.svd` 文件，支持按外设/寄存器/位域搜索、添加监视及位域级读改写。
- **二进制 WebSocket 遥测 (`0xC5`)**：60 Hz 批处理推送，Watch 帧携带精确 `uint64 raw_bits`（HEX/BIN/DEC/FLOAT 零误差展示），Stream 帧支持 `float32[K]` 零拷贝解包。
- **6 个内置可视化插件**：Oscilloscope（Min-Max 降采样、边沿触发、A/B 游标、时间轴拖拽、PNG 快照）、FOC Vector（SVPWM 六边形扇区 + α-β 轨迹圆）、XY Phase Plot、FFT 频谱（Hann 窗 + 峰值与谐波）、Live Tuner（在线写参滑块/开关）、Gauge 指针仪表盘。
- **100% 离线**：前端经 Vite + TypeScript 编译（`58 KB` JS / `10 KB` CSS），零外部 CDN 依赖。

## 免编译外部插件系统（AI Agent 友好）

CortexScope Studio `v2.8.0` 支持**免编译、热重载的单文件 ESM 插件**，让用户或任意 AI Agent 只需往 `~/.cortexscope/plugins/` 放入一个 `.js` / `.mjs` 文件即可立即加载使用：

- 侧边栏 **工作区插件** 面板内置 **导入 .js / 重载 / 目录 / AI 规范** 按钮，可一键复制标准开发规范喂给任意 Agent。
- 完整 TypeScript 声明与可直接运行的示例见 [cortexscope-plugin.d.ts](plugin_sdk/cortexscope-plugin.d.ts) 与 [bldc_duty_monitor.js](plugin_sdk/examples/bldc_duty_monitor.js)（已随 Windows / Linux 发行包一同分发至 `plugin_sdk/`）。
- 宿主对外部插件实行完整的 `try/catch` 故障隔离与 `iconSvg` XSS 过滤，单个插件异常绝不影响示波器或主进程。

## 目录结构

- `backend/`：异步 WebSocket 调度器、硬件驱动抽象层、智能内存合包、ELF/SVD 解析、OpenOCD 启动器与 `pywebview` 无边框窗口壳。
- `frontend/`：Vite + TypeScript 模块化前端源码与 6 个插件。
- `firmware_snippets/cortexscope_foc_rtt.h`：STM32 零开销 JustFloat RTT/UART 发送头文件。
- **106 项单元测试**：`tests/`（`python -m unittest discover -s tests -v`）。
- **v3.4.6 更新（`libusb_transfer` 池化、按需原始流预览、GPU 窗口拖动与 Linux Chromium `--app` 独立桌面窗口）**：
  - **后端采集减负与抗溢出 (`cmsis_dap.py` / `cmsis_dap_rtt.py`)**：`pipeline_exchange()` 池化复用 `libusb_transfer`、`ctypes` 缓冲与回调闭包（异常取消未完成时安全丢弃池引用防 UAF），`_sync_cmd()` 复用 RX 缓冲；RTT 单次读块调优至 `4096 B`（缩短 `RdOff` 提交间隔），降低 20 kHz `justfloat` 偶发断层错位概率；
  - **原始数据预览按需开启 (`publisher.py` / `server.py` / `store.ts` / `pluginHost.ts`)**：仅在「原始数据看板」可见时向前端发送 `raw_data` Base64 分片（字节统计始终保持精确），消除平时每秒 60 次无谓编解码与 GC；
  - **前端零公式快路径、GPU 拖动与 WebKit2GTK 降载 (`store.ts` / `pluginHost.ts` / `common.ts` / `app.css`)**：全通道为原始 `x` 时跳过双轮求值状态机；插件窗口拖动改用 `rAF` + `transform: translate3d()` 并缓存吸附区坐标消灭强制同步回流，`ResizeObserver` 按 `rAF` 合批，移除 `.snap-preview::before` 高开销毛玻璃；Canvas 使用 `alpha: false`，Linux WebKit2GTK 回退模式下将画布 DPR 限制为 `1`（正式带上 `oscilloscope.ts` DOM 缓存补丁）；
  - **Linux Chromium `--app` 独立窗口模式 (`backend/main.py` / `linux_doctor.py`)**：自动探测 Chrome / Chromium / Edge / Brave 以无地址栏独立应用窗口启动（V8 + Skia GPU 满帧 60–90 FPS），支持 `--webkit` / `--chromium` 与 `CORTEXSCOPE_SHELL=webkit|chromium|auto` 切换，缺失或早退自动回退 GTK/WebKit2GTK。
- **v3.4.5 更新（修复 Intel/AMD Mesa Wayland 下 WebKit2GTK 10 FPS 性能瓶颈与示波器热路径优化）**：
  - **恢复 Intel/AMD Mesa Wayland 原生 GPU DMA-BUF 合成 (`backend/main.py`)**：仅在检测到 NVIDIA 闭源驱动（`/proc/driver/nvidia/version`）且处于 Wayland 会话时默认设置 `WEBKIT_DISABLE_DMABUF_RENDERER=1`（仍可由环境变量手动覆盖），消除高分屏（如 `3200x2000 @ 90 Hz`）下强制软件渲染与 CPU `wl_shm` 拷贝导致 `WebKitWebProcess` 满载掉帧至 10 FPS 的问题；若个别老旧 GPU 驱动出现白屏，可手动加 `WEBKIT_DISABLE_DMABUF_RENDERER=1` 启动；
  - **Canvas 与 DOM 热路径优化 (`common.ts` / `Oscilloscope.ts` / `app.css`)**：`grid()` 合并为 2 次 `stroke()` 绘制，HiDPI 画布 `devicePixelRatio` 上限为 `2` 并启用 `transform: translateZ(0)` GPU 合成层，缓存示波器时间轴 `left/width` 与触发状态文本避免每帧触发 DOM 重排，消除重复 `measureText()`。
- **v3.4.4 更新（修复 Ubuntu 24.04 构建包在 Ubuntu 26.04 上的 `libmount.so.1` / GTK ABI 冲突）**：
  - **彻底裁剪 PyInstaller `_internal/` 中的宿主系统库与 GTK 运行时目录 (`build_dist.py`)**：保留 `libpython*.so*` 与 `*.cpython-*.so` 扩展，移除顶层其他 `lib*.so*` 以及 `gi_typelibs/`、`gio_modules/`、`lib/gdk-pixbuf/`、`share/`，确保 Ubuntu 24.04 构建的发行包在 Ubuntu 26.04+ 原生加载宿主 GTK 3.0 / WebKit2GTK 4.1（并显著缩小 Linux 发行包体积）；
  - **冻结版 Linux 清理 PyInstaller GTK/GIO 环境变量覆盖 (`backend/main.py`)**：启动时在裁剪包环境下移除指向 `_MEIPASS` 的 `GI_TYPELIB_PATH`、`GIO_MODULE_DIR`、`GTK_*`、`PANGO_*`、`GDK_PIXBUF_MODULE_FILE` 与 `XDG_DATA_DIRS` 项。
- **v3.4.3 更新（强制 `packaging/linux/*.py` 在 Windows 检出时保持 LF）**：
  - 在 `.gitattributes` 增加 `packaging/linux/*.py text eol=lf`，避免 GitHub Actions `windows-latest`（`core.autocrlf=true`）将 `packaging/linux/linux_doctor.py` 转为 CRLF 导致 `test_linux_packaging_files_lf_and_udev_rules` 失败。
- **v3.4.2 更新（修复 Node 20 契约测试、Linux SVD Pack 发现单测与 CI/Release Node 24 流水线）**：
  - **跨语言契约测试兼容 Node 20 (`tests/test_contract.py`)**：Node >= 22.6 继续走原生 `.ts` 导入，Node 20（如 Ubuntu 26.04 默认 `v20.18.0`）自动回退至 `frontend/node_modules` 的 `esbuild` / `typescript` 转译临时 `.mjs`；
  - **修复 Linux SVD Pack 单测 (`tests/test_svd_parser.py`)**：`test_discover_svd_keil_pack_layout` 按平台覆盖 Windows `%LOCALAPPDATA%\Arm\Packs` 与 Linux `~/.cache/arm/packs` 布局；
  - **修复 CI & Release 流水线 (`.github/workflows/ci.yml` / `release.yml`)**：升级至 `node-version: '24'` 并补齐 Linux CI `libusb-1.0-0` 依赖，解决 `v3.3.7`–`v3.4.1` 流水线失败问题；
  - **Ubuntu 26.04 实测通过 (`setup_ubuntu.sh`)**：非交互 SSH 自动追加 `~/.local/bin` 至 `PATH`；在 Ubuntu 26.04.1 LTS（Python 3.14.4、内核 7.0、Wayland + WebKit2GTK 4.1）上通过 `100/100 + 1 skipped` 单测、无头 HTTP/WS 契约测试、桌面壳冒烟测试与 PyInstaller 6.22.3 本地 `.deb`/`.tar.gz` 打包自检。
- **v3.4.1 更新（Windows 发行版与 Ubuntu 26.04 Linux 移植就绪）**：
  - **Linux `libusb-1.0` 健壮加载 (`cmsis_dap.py`)**：优先查找内置 OpenOCD 旁的 `libusb-1.0.so.0`，兼容 `ctypes.util.find_library`、多架构路径与裸 soname 直接 `dlopen`，并支持 `CMSISDAPv2Client` 直接接收 soname 字符串；
  - **Ubuntu 24.04 / 26.04 Wayland + WebKit2GTK 4.1 适配 (`main.py`)**：Wayland 会话自动设置 `WEBKIT_DISABLE_DMABUF_RENDERER=1`（可由环境变量覆盖）并安全跳过不可用/为 `None` 的窗口坐标记忆，防止白屏或崩溃；
  - **Linux 移植工具箱与 udev 规则升级 (`packaging/linux/`)**：新增一键脚本 `setup_ubuntu.sh`（自动装依赖、配 udev、建 `.venv`、`linux_doctor.py` 诊断与 `--self-test`，并兼容新 Python 版本缺少 `pyinstaller` wheel 时的源码运行回退）和 `linux_doctor.py` 预检脚本；补齐 Horco (`faed:4873`)、HSLink (`34b7`)、CherryDAP、CH340/CH343/FTDI/CP210x 与探针 CDC 串口 udev 规则，新增 `.gitattributes` 强制 Linux 脚本保持 `LF` 换行；
  - **构建与发布流水线加固 (`build_dist.py` / `release.yml`)**：补充 `cmsis_dap` hidden-import、Linux 裁剪宿主敏感系统 `.so` 库以提升 Ubuntu 24.04 → 26.04 可移植性、`.deb` 显式依赖 `libusb-1.0-0`、打包自动生成 `.sha256` 校验文件，以及 CI 端校验 `libusb-1.0.dll` 与 `linux_doctor.py --ci`。
- **v3.4.0 更新（跨平台原生 `CMSIS-DAP v2` `libusb-1.0` 异步直驱与原生 RTT 引擎）**：
  - **新增 `cmsis_dap_native` 原生直驱驱动 (`backend/drivers/cmsis_dap.py`)**：绕过 OpenOCD 直接通过 `libusb-1.0`（Windows 复用内置 OpenOCD 旁的 `libusb-1.0.dll`，Linux 自动加载系统 `libusb-1.0.so.0` 并启用 `auto_detach_kernel_driver`）以异步多包管线驱动所有标准 **CMSIS-DAP v2（WinUSB Bulk）** 探针（DAPLink v2 / Horco / CherryDAP / HSLink / RP2040 Debugprobe / WCH-Link 等）；自动适配 `64 B`（USB-FS）与 `512 B`（USB-HS）包长、1 KB TAR 边界切分、8/16/32 位 MMIO 访问、`read_memory_blocks` 批量打包、暂停态内核寄存器读取与 `AIRCR` 复位恢复；
  - **新增 `dap_rtt_native` 高速 RTT 流引擎 (`backend/drivers/cmsis_dap_rtt.py`)**：扫描 RAM 控制块并将 `RdOff` 回写与下一轮 `WrOff` 预读合并进同一管线尾部，与 `WatchSampler` 通过 `io_lock` 公平交错；真机实测 **Horco CMSIS-DAP v2 + STM32F411CE @ 12 MHz SWD** 原始吞吐达 **`502.5 KB/s`**，`20 kHz` 4ch `justfloat` + `200 Hz` 并发 Watch 达到 **`0` 丢包、`0` 错帧**；
  - **前端联动 (`Sidebar.ts` / `types.ts`)**：驱动下拉新增 `CMSIS-DAP 原生 (免 OpenOCD)`、自动探测探针列表与 `SWD kHz` 预设（默认 `12000`），切换后自动折叠 `OpenOCD 本地服务` 并联动切换 `RTT 模式` 为 `CMSIS-DAP 原生 RTT`。
- **v3.3.8 更新（自研 JetBrains 风格 ComboBox 彻底替代 Chromium 原生 `<datalist>`）**：
  - **彻底根除原生 `<datalist>` 两大缺陷 (`Sidebar.ts` / `app.css`)**：移除全部 `<datalist>`，为 `J-Link 设备`、`SWD kHz`（J-Link / OpenOCD）与 `波特率` 实现自研可编辑 ComboBox（`combo-wrap` + 毛玻璃悬浮 `.combo-menu`）；点击下拉箭头始终展示**全部预设**（不再只剩当前值 1 项），严格与输入框等宽对齐，靠近窗口底部自动向上翻转，支持键盘上下选择/回车/ESC 与输入实时筛选，完美适配 Dark / Light / Darcula / Nord 四套主题。
- **v3.3.7 更新（FOC Vector 真实采样平滑播放头、可控渐变拖影与跨源 `θe` 误绑修复）**：
  - **零伪造平滑播放头 (`focVector.ts` / `pluginHost.ts`)**：`FOC Vector` 接入显示器原生刷新率连续渲染并新增 **`平滑 / 直通`** 开关；`平滑` 模式绝不伪造/插值中间值，仅增加约 1 个传输周期（~15–25 ms）缓冲并按时间轴顺序播放真实采样点，`直通` 模式为 0 ms 零附加延迟；
  - **时间窗方向性彗尾拖影**：新增 **`10ms / 15ms / 25ms / 50ms`** 下拉选择（默认 `15ms`，保留若隐若现的旋转方向渐变），高/低采样率下均呈现一致比例且自动降采样至 ≤240 顶点；
  - **修复 `θe` 跨源误绑**：默认仅在与 `Ia/U` 相同数据源（`ST*` / `COM*` / `CH*`）内按名匹配 `theta / elec / angle`，绝不再盲抓其他源的 `CH2`，并将混用采样源告警扩展至 `θe`。
- **v3.3.6 更新（连接侧边栏卡片化重构与多处 UI/UX 细节打磨）**：
  - **卡片化驱动感知连接侧边栏 (`Sidebar.ts` / `app.css`)**：拆分为 `SWD 调试器`、`OpenOCD 本地服务`、`RTT 实时传输`、`串口 COM` 四张清晰卡片；切换 `jlink` 时内联显示 `J-Link 设备`、`SWD kHz`（默认 **`12000`**）及 `原生 DLL 直连 · 无需启动 OpenOCD` 提示，同时自动折叠 `OpenOCD 本地服务` 卡片并精简 `高级 RTT 参数`；新增 SWD 速率与常用芯片型号下拉预设，统一主操作蓝底与运行态红框停止按钮；
  - **状态反馈与徽标修复**：`WatchTable.ts` 修复 J-Link RTT 渠道徽标显示（`流` → `RTT`）；`TitleBar.ts` 顶栏 `RTT` / `COM` 徽标新增实时带宽与丢帧/帧错/溢出告警提示；`focVector.ts` 支持自动绑定 `theta/elec/angle` 通道；欢迎页文案同步更新为支持 OpenOCD / J-Link 原生 DLL 与高速串口。
- **v3.3.5 更新（J-Link V9.70 + STM32F411 真机验收与原生驱动修复）**：
  - **修复 `JLinkDLLClient.scan_rtt()` 异步搜索竞态与旧缓冲积压 (`jlink_dll.py`)**：启动 RTT 后自动轮询等待最多 `0.8 s`（消除首次点击扫描必然未找到的问题），支持 `SetRTTAddr` / `SetRTTSearchRanges` 加速定位，空闲扫描结束后自动调用 `rtt_stop()` 防止旧缓冲堆积；
  - **升级 `JLinkNativeRTTStreamSource` 读取块 (`jlink_rtt.py`)**：默认单次 `rtt_read` 由 `4096 B` 升至 `16384 B`，真机实测 **J-Link V9.70 + STM32F411 @ 12 MHz SWD** 并发 `20 kHz justfloat (397 KB/s)` + `50–200 Hz` SWD Watch 达到 **0 丢帧、0 解码异常**（无损上限约 `440 KB/s`）；
  - **补齐 J-Link 原生复位/恢复与侧边栏自动联动**：`JLinkDLLClient` 接入 `JLINKARM_Reset` / `JLINKARM_Go`（`session.py` / `stream_session.py` 复位后自动恢复原生 RTT 流），侧边栏切换驱动至 `jlink` 时自动选用 `J-Link 原生 DLL` 模式。
- **v3.3.4 更新（RTT 晶振锁相环、固定 Fs 启动积压抑制、独占轮询修复与高速串口预设）**：
  - **双窗口低通阻尼晶振 DPLL (`_ChunkTimestamper`)**：自动时钟模式（`Fs=0`）升级为 3.0 s 稳态测频 + 0.35 s 变速快捕 + `±0.15%` 稳态微调限幅（低通 `τ=0.6 s`），消除 OpenOCD RTT `15–45 ms` 突发引起的 2.59 ms 手风琴晃动；
  - **固定 `Fs > 0` 启动积压回收与晶振微调**：在启动前 3 s 自动柔和回收片上 RTT/FIFO 预积压的 30–40 ms 偏移，并对晶振频差做 `±0.15%` 微调以紧贴主机时钟，避免与串口叠加时超前甩出视窗截断闪烁或相位持续漂移；
  - **修复 RTT 独占轮询退化 Bug (`compute_rtt_poll_plan`)**：SWD 监视暂停时，即使填写 `固定 Fs > 0` 也按独占基准（`5 ms / 15 ms`）封顶，不再退化回 `30 ms / 50 ms`；
  - **补齐高速串口波特率预设**：侧边栏下拉列表新增 `1500000 / 3000000 / 4000000 / 4500000 / 6000000` 常用高速档位。
- **v3.3.3 更新（Live Tuner 类型感知范围/步进与 Toast 去重）**：
  - **Live Tuner 类型感知 (`frontend/src/core/tunerRange.ts`)**：自动识别 `uint8/16/32/64`、`int8/16/32/64`、`bool`、位域及 `float/double` 类型与合法边界，整数变量默认 `step=1` 并自动修正历史保存的浮点配置（如 `0,100,0.1`）；变量标题旁新增紧凑类型徽章与范围悬停提示；写入异常改为弹窗提示而非泄漏至全局错误处理器；
  - **弹窗去重与防刷屏 (`ModalToast.ts`)**：相同提示合并计数（`×N`）并重置计时，最多同时保留 5 条；`store.ts` 排队写入异常去掉重复 `"Error: "` 前缀。
- **v3.3.2 更新（热修复：窗口标题栏错位与 HTML 校验测试）**：
  - 修复 `frontend/index.html` `<title>` 后历史累积的多余 `>>>>` 文本节点导致 `<header>` 被向下顶偏、与 `WinChrome` 40px 原生拖动/控制按钮区域错位的窗口化问题，并新增 HTML 解析回归测试防止复发；
  - 修复 `app.css` 录制激活态未定义的 `--jb-red-text` 变量，改为 `--jb-tint-red-fg`。
- **v3.3.1 更新（Codex 终审与 E2E 回归全量修复）**：
  - **C1 / H6 回放与实时互斥隔离**：回放期间 Watch 变量强制 `read-only`、后端禁止 `write_var`、结束后自动恢复原 Live Watch 与流配置并释放 `Replay:` 徽标；回放与 `start_sampling` / `start_stream` / `start_serial` / `recorder.start` 双向原子互斥；
  - **H1 J-Link 原生 RTT ABI 修正**：适配 SEGGER V9.62 真实导出符号 `JLINK_RTTERMINAL_Control/Read/Write`（修正原 `JLINKARM_RTTERMINAL_*` 导致 `_has_rtt=False` 问题），并修复 Native RTT Console 停止时未调用 `rtt_stop()`；
  - **H2 / H3 录盘并发与 Schema 锁定**：`SessionRecorder` 引入 `_stopping` 与代际隔离防止 Stop/Start 竞态丢 Sink/Queue；录盘期间锁定对应源的 Watch/流通道配置防止数据误标；
  - **H4 / M1 / M3 背压、1× 定时与慢客户端断开**：Watch 极速回放加入队列背压（零丢样）并将每拍 Watch 排空上限升至 2048；1× 回放改为可中断完整 deadline 等待；超时 WS 客户端主动 `close(1001)` 触发前端重连；
  - **H5 / M2 / M4 / U1 所有权判定与 J-Link 19021 终端**：`auto` 按托管 OpenOCD 实际 `(host, port, driver)` 判定归属并修复断开后 `stream_only → auto` 徽标残留；`stream_only` 提前拦截 `openocd_launch`/`reconnect_all`；侧边栏补齐 J-Link `19021` 免扫描 Ch0 终端入口。
- **v3.3.0 更新（v3 Phase 4：高速数据面游标优化与两阶段缓存 ELF 解析）**：
  - **高速流解码与批打包热点优化**：`FrameStreamDecoder`（`justfloat`/`cortex_seq`/`custom_bin`/`firewater`）改为单次游标裁剪与同步快路径并直接传递不可变元组，`_ChunkTimestamper` 无丢帧快路径，`protocol.py` 缓存 `Struct` 对象；`tracemalloc` 基准下 `cortex_seq` 提升 +33%（`~65 → 88–90 kHz`）、`justfloat` 提升 +16%（`~93 → 108.5 kHz`）、峰值内存降 30%；**无 `tracemalloc` 实测纯 Python 管线达 `cortex_seq` 971.9 kHz（36.2 MB/s）与 `justfloat` 1,459.8 kHz（50.1 MB/s）**；
  - **两阶段缓存 ELF 解析**：`elf_parser.py` 新增 `parse_quick_symtab()`（秒出基础符号与 `_SEGGER_RTT`）、`(abspath, mtime_ns, size)` LRU 缓存、`ELFParseCancelled` 取消机制及 DWARF 每 4 个 CU 协作让出 GIL（大 ELF 热重载不拖慢录盘）；`main.py` 补充 `multiprocessing.freeze_support()`。
- **v3.2.0 更新（v3 Phase 3：SEGGER J-Link RTT `19021` 共存、原生 DLL RTT 与备用驱动加固）**：
  - **J-Link RTT `19021` 共存模式 (`JLinkRttTcpStreamSource`)**：连接后自动发送 `$$SEGGER_TELNET_ConfigStr=RTTCh;<N>$$` 切换上行/下行通道，可在 `Stream Only` / `External` 模式下与 Keil / CLion / Ozone 并行查看高速波形；
  - **J-Link Native DLL 扩展**：支持 `RTTERMINAL` 通道扫描/收发（严格复用 `io_lock` 与 SWD 监视串行防竞态）及暂停态内核寄存器读取；
  - **备用驱动加固**：`OpenOCDTelnetClient` 异常十六进制容错、`GDBRSPClient` O(1) 游标缓冲减少分片拷贝；以上已通过本地模拟服务与 DLL 桩测试（待 J-Link 真机台架验收）。
- **v3.1.0 更新（v3 Phase 2：分块二进制 `.csrec` 持续录盘与离线波形回放）**：
  - **独立磁盘录制引擎 (`backend/recorder.py`)**：直连 `TelemetryHub` `SampleSink`，零前端连接亦可无损持续落盘（`~/.cortexscope/recordings/*.csrec`），每块带 CRC32 校验与 `drop_gap` 缺口标记；支持磁盘满 (`ENOSPC`) 安全停录并自动解绑 Sink；
  - **断电恢复与离线回放 (`backend/replay.py`)**：强制中断/尾部截断时自动恢复至最后一个完整 CRC 校验块；回放直接复用现有 `0xC5` 协议推送至示波器与频谱插件（`1×` 实时或极速载入），并阻止与实时流并发冲突；
  - **轻量录制/回放管理 UI**：顶部栏新增「录制」与「录制管理」按钮，查看文件大小、点数、时长、截断恢复标识并支持一键回放/极速载入/删除。
- **v3.0.0 更新（v3 Phase 1：模块化会话引擎、探头所有权模式与采集/推送解耦）**：
  - **解耦 2300 行 `server.py`**：按单一职责拆分为 `backend/session.py`、`watch_sampler.py`、`stream_session.py`、`publisher.py`、`workspace_service.py`、`plugin_service.py`，`server.py` 收敛为薄 WebSocket 门面；
  - **三种探头所有权模式**：新增 `managed`（托管）、`external`（外部共存，与 CLion / Keil 断点共存，严禁自动复位/恢复/改速/启停 OpenOCD）与 `stream_only`（仅数据流，禁用 SWD 读写），支持 `auto` 自动识别及状态栏 `EXT` / `STREAM` 徽标；
  - **采集与 WS 推送解耦**：`TelemetryHub` 支持无客户端 `SampleSink` 直连分流（为 `v3.1` 持续录盘铺平道路），`WebSocketPublisher` 改为带超时隔离的并发广播，防止单个慢客户端拖垮全站；
  - **回归验证**：新增 `tests/test_session_v3.py`（100 次连断零线程泄漏、External 断点保护、Stream Only 隔离、慢客户端隔离与并发串行化）。
- **v2.11.0 更新（v3 Phase 0：契约冻结、带宽感知 RTT 轮询、黑匣子日志与基准基线）**：
  - **跨语言契约冻结测试**：完善 `backend/protocol.py` 三种帧格式（`0x01`/`0x02`/`0x03`）规范说明，新增 `tests/test_contract.py` 使用 Node v24 直接导入前端真实 `wsClient.ts` 解码 Python 黄金帧，并校验 WS 鉴权（`4401`）、`Origin`（`4403`）与初始事件序列；
  - **带宽与模式感知 RTT 自动轮询**：`openocd_tcl.py` 新增 `compute_rtt_poll_plan()` 与帧宽估算，区分「RTT 独享」与「SWD Watch 共生」模式并在带宽不足时主动推送 `stream_diag` 预警；
  - **串口诊断闭环与 RTT 异常清理**：为独立串口补齐 `on_diag`、队列溢出统计与 `serial_stats` 周期广播；修复 RTT 意外断流未释放 OpenOCD RTT 服务端口及 TCP 连接期间停止的竞态；
  - **本地滚动黑匣子日志与基准脚本**：新增 `backend/logging_setup.py`（`~/.cortexscope/logs/cortexscope.log`，5 MB × 3 轮转 + 未捕获异常堆栈，支持 `CORTEXSCOPE_LOG_DIR`），新增 `benchmarks/bench_stream.py` 离线/环回 TCP 吞吐基准工具。
- **v2.10.0 更新（多厂商 Cortex-M 芯片支持与 4 套原生联动主题）**：
  - **多厂商 ARM Cortex-M 支持**：新增 `backend/targets/`（`cortex_m_generic`、`gd32f1x`、`gd32f3x`、`gd32f4x`、`gd32e5x`、`at32f4xx`、`apm32_mm32` 7 个内置 OpenOCD 目标脚本并随发行包分发），扩展 `openocd_launcher.py` 自动扫描并按 11+ 厂商分组展示 OpenOCD 内置的 Cortex-M 目标（GD32 / AT32 / RP2040 / RP2350 / nRF / NXP / SAM / TI / Infineon 等）与 `~/.cortexscope/targets/` 自定义 `.cfg`（排除非 Cortex-M 脚本）；同步扩展 `svd_parser.py` 自动扫描 Keil MDK / ARM CMSIS Packs 及扩展各芯片默认 SRAM 范围。
  - **4 套主题切换与原生标题栏/Canvas 全量联动**：新增 `frontend/src/core/theme.ts` 与标题栏主题选择器（**JetBrains Dark / JetBrains Light / Classic Darcula / Arctic Nord**，自动记忆并持久化），完整 Token 化 `app.css` 语义色板；所有内置 Canvas 插件、曲线调色板及外部插件 SDK `api.theme` 实时响应主题切换；`WinChrome.cs` 新增 `SetTheme(...)` 同步 Windows 原生 DWM 深浅色与右上角自绘控制按钮。
- **v2.9.2 更新（侧边栏收放动效、悬停详细提示与一键清空工作区插件）**：
  - **全量侧边栏/抽屉收放动效**：左侧工具窗口 `<aside>`（`inert` + 宽度/透明度滑入滑出）、顶部监视表 `#watch`（拖动分隔条自动禁用过渡防拖影）、CPU 内核寄存器栏 `#cpu`、底部日志抽屉 `<footer>`、右侧折叠停靠栏 `#dock` 与高级 RTT `<details>` 均加入 JetBrains 风格平滑过渡动画与图标旋转指示，并适配 `prefers-reduced-motion`；
  - **界面去括号化与悬停详述卡片**：新增全局 Popover 工具提示组件 `#jb-tip`（位于 `<dialog>` top-layer 之上、自动贴边防遮挡），移除 `openocd_tcl`、协议下拉、`轮询 ms`、标题栏与欢迎页等处的括号说明，改为鼠标悬停显示详细多行说明（下拉框切换后提示内容实时更新）；
  - **一键清空工作区插件**：在侧边栏「工作区插件」面板（与「自动平铺」并排）及顶部工具栏新增一键清空按钮，同时清除展开与折叠至右侧停靠栏的全部插件窗口并恢复欢迎页。
- **v2.9.1 更新（关闭自动平铺、窗口拖顶/拖出修复与 Codex CLI 全仓代码审查修复）**：
  - **关闭插件自动平铺**：关闭任意插件窗口后自动重新平铺剩余展开窗口（3→2→1 全自动填满舞台，不留空洞）；
  - **窗口拖动还原与拖顶自动铺满**：修复单窗口 `100%×100%` 与分屏贴边窗口无法拖动标题栏脱离为浮窗的问题，保留拖动前浮窗矩形并持久化 `snapped`/`restore` 至工作区；修复顶部分屏栏拦截 `relY <= 14px` 导致拖顶无法自动最大化的问题（`.snap-bar` 下移至 `top: 16px`）；
  - **Codex CLI (`gpt-6.3-astra`, high) 全仓审查修复**：修复 Raw Monitor 纯原始流不重绘与暂停复制/导出快照不一致、跨通道 `CH#/ST#/COM#` 公式解析错误、无效 `set_watch` 锁死采样（改为原子提交 + `watch_ack ok=false`）、Live Tuner 急停写队列在 ELF 重绑定时丢失、headless 鉴权与 `Origin` 校验、多标签页 `watch_synced` 同步、SVD 寄存器级 `derivedFrom` 安全继承、工作区 `bitOffset`/`bitSize` 整数校验与 HTML 转义、UTF-8 分片增量解码、RX/TX 原始流时序与计数回退、串口 `write_timeout` 防阻塞、`serial_gen` 过期事件过滤、外部 RTT 服务误关、RTT 终端恢复竞态、工作区切换保留旧 ELF、插件删除同名碰撞、示波器无关通道变更误清冻结波形、真实 IEEE-754 `NaN` 保留原始位、Linux `install.sh` 原地自覆盖及 Windows 快捷方式单引号转义；新增回归测试，全量 **45/45** 通过。
- **v2.9.0 更新（独立串口 COM 与 Raw Monitor 原始数据看板）**：
  - **串口 (COM) 与 RTT 完全解耦**：侧边栏拆分为独立的 **「RTT 实时传输」** 与 **「串口 (COM)」** 模块，可同时运行且互不打断；新增独立二进制帧 `0x03`（`COM*` 通道，支持波形/监视表/数据处理与 `Serial COM` 日志页）及顶部/状态栏独立 `COM` 指示；
  - **内置插件之首新增 `Raw Monitor · 原始数据看板`**：置顶于工作区插件第一位，实时汇总 RTT 终端、RTT 流与串口 COM 的原始字节流，支持 `UTF-8 文本 / HEX / HEX + ASCII` 三种视图、关键词过滤、时间戳/暂停/清屏/复制/导出、限流统计与三源 KPI 切换，并内置支持文本/`\r\n`/HEX 与历史记录的交互式发送栏（`send_raw`）。
- **v2.8.0 更新（免编译外部插件系统与 Runtime Plugin SDK）**：
  - **零编译热加载插件架构**：后端新增 `~/.cortexscope/plugins/` 扫描、`/user-plugins/<name>.js` 无缓存 ESM 服务（防路径穿越校验）及 `list_plugins` / `import_plugin` / `delete_plugin` / `open_plugins_dir` WebSocket RPC，支持 `pywebview` 原生 `.js/.mjs` 文件选择器与浏览器回退；
  - **稳定 Runtime Plugin SDK**：新增 `pluginSdk.ts`（`window.CortexScope` + `create(root, cfg, api)` 注入）、[cortexscope-plugin.d.ts](plugin_sdk/cortexscope-plugin.d.ts) 与 [bldc_duty_monitor.js](plugin_sdk/examples/bldc_duty_monitor.js) 示例插件（随发行包分发至 `plugin_sdk/`）；
  - **故障隔离与自定义图标安全**：支持外部插件自定义 `iconSvg`（自动剔除危险标签与事件属性）、缺图标回退默认图标、`try/catch` 隔离运行异常（单窗口错误卡片 + 重试按钮），工作区遇到缺失插件自动显示占位提示；插件热更新时自动重载对应窗口；
  - **侧边栏外部插件管理与 AI 规范复制**：工作区插件面板新增外部插件列表（行内两步删除、加载错误展示）及「导入 .js / 重载 / 目录 / AI 规范」操作栏，一键复制开发 Prompt 供任意 Agent 使用；同步升级 `cortex-plugin-developer` Skill。
- **v2.7.1 更新（全新 JetBrains 风格矢量 Logo 与透明多尺寸图标）**：
  - 全新设计方案 A（JetBrains 芯片核心 × 示波脉冲 + 琥珀触发点）矢量图标 [icon.svg](assets/icon.svg)，通过黑白双底差分抠图生成透明圆角 `assets/icon.png`（`256×256`）与 7 尺寸 `assets/icon.ico`（`16/24/32/48/64/128/256`）；
  - 同步替换标题栏、欢迎页 Hero、网页 `favicon.svg` 与 README 品牌标识。
- **v2.7.0 更新（内置 xPack OpenOCD `v0.12.0-7`，开箱即用）**：
  - **内置 OpenOCD 免安装发布**：Windows 与 Linux Release 包均自动下载校验（SHA256）并完整内置 **xPack OpenOCD `v0.12.0-7`**（含 `bin/`、`libexec/` 与完整 `openocd/scripts/`，保持相对路径与符号链接完整），附带 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)（GPL-2.0-or-later）；
  - **内置优先发现与显式 `-s` 脚本目录**：`openocd_launcher.py` 按 `CORTEXSCOPE_OPENOCD_PATH`（`自定义`）→ 内置 `openocd/`（`内置`）→ 系统 `PATH`/常见目录（`系统`）的顺序发现，并在启动命令中显式传入 `-s <scripts>` 确保任何工作目录下都能找到目标脚本；
  - **侧边栏来源徽章**：在「OpenOCD 调试器」标题栏显示 `内置` / `自定义` / `系统` / `未安装` 状态徽章（悬停查看完整路径）。
- **v2.6.1 更新（修复 Linux 发布流水线与跨平台路径解析）**：
  - 修复 Linux/POSIX 下解析工作区中 Windows 风格路径（如 `F:\fw\PMW3901.elf`）时 `Path().name` 返回完整路径的问题（新增跨平台 `_path_basename()` 辅助函数，同时覆盖导入工作区 `fallback_name`），解决 `v2.6.0` Linux CI 单元测试失败导致 Release 跳过的问题；
  - 加固 Linux 打包与 CI：补齐 Ubuntu `gir1.2-soup-3.0` 依赖、`PyInstaller` 显式收集 `gi.repository.WebKit2` / `Soup` 并移除无效的 Linux `--icon`，显式设置 `.deb` 的 `DEBIAN/` 权限与 `gir1.2-webkit2` / `gir1.2-gtk-3.0` 依赖声明。
- **v2.6.0 更新（Linux 移植与 Windows/Linux 多平台自动发布）**：
  - **Linux 后端与窗口壳适配**：`WindowAPI` 安全兼容 GTK/Qt 原生窗口（消除 `.Handle` 崩溃，补充 `is_maximized()`/`isMaximized()`）；新增 `--browser` 参数、无显示环境自动无头回退、`pywebview` 缺失/启动失败自动回退浏览器及 `SIGTERM` 优雅退出；
  - **跨平台工具链自动发现**：`openocd_launcher.py`、`svd_parser.py`（新增 `CORTEXSCOPE_SVD_DIR` 环境变量与 `~/.cortexscope/svd/`）、`jlink_dll.py`（支持 `libjlinkarm.so` + `ctypes.util.find_library`）全部支持 Linux 路径；修复 POSIX 大小写敏感文件系统下工作区重命名冲突判断；
  - **前端 Linux 字体与标题栏适配**：仅在 Windows 原生无边框壳（`chrome=win`）下启用 `body.win-chrome` 右侧按钮留白，并补充 Linux 等宽与中文 CJK 字体回退；
  - **跨平台打包与 GitHub Actions 发布流水线**：提取 `assets/icon.png`，新增 `packaging/linux/`（`99-cortexscope-debuggers.rules`、`cortexscope.desktop`、`install.sh`）与 `packaging/windows/cortexscope.iss`；`build_dist.py` 动态读取版本号并支持 `--archive`（`.zip`/`.tar.gz`）与 `--deb`；新增 `.github/workflows/ci.yml` 与 `release.yml`（推送 `v*` 标签自动发布 Windows/Linux 四件套及 `SHA256SUMS.txt`）。
- **v2.5.0 更新（全面审计修复）**：
  - **数据完整性与跨通道公式**：修复 `watch()` 复用同一个 `RingBuffer`、切换无 ELF 工作区时旧 ELF 热重载改写写入地址、暂停采样后写入回读未刷新十进制列、`STALE` 变量仍从旧地址采样、FireWater 空字段静默串道，并将 `wsClient` 升级为按行原子解码以支持同帧跨通道公式求值（含循环引用保护）；
  - **后端稳定性与恢复竞态修复**：隔离 `_flusher_loop` 与 `ws_handler` 异常、`encode_stream_batch` 钳制超 `float32` 数值防止 `OverflowError`；修复自动通道识别启动竞态、RTT TCP 失败未回滚、USB 拔出采样状态丢失、自动恢复覆盖用户停止操作、合法 IEEE-754 `NaN` 误触发恢复、扫描无 RTT 固件误触发恢复、外接外部 OpenOCD 时「一键重连」误启新进程、OpenOCD 启动超时误报成功及 `reset_run` 未检查 `resume` 结果；
  - **PLL 与工作区修复**：修复 `cortex_seq` 丢帧双重计入与冷启动小包接大包时间跳变；强化导入工作区 `vars` 地址校验；修复 Windows NTFS 仅改工作区大小写失效；
  - **示波器与窗口管理修复**：修复 `Single` 缩放覆盖快照、`Normal/Single` 无触发时 `AutoSet` 无法居中、画布二次拖回最右无法恢复跟随、短时基 `5ms` 吸附阈值吞没拖拽，以及最大化插件后后台接缝仍拦截鼠标拖动。
- **v2.4.4 更新**：
  - **示波器画布左右拖动时间轴**：支持在波形区直接左右拖拽平滑平移历史时间轴（`Shared`/`Stacked` 均支持，自动区分水平/垂直手势阈值避免误触发）；拖拽结束自动冻结窗口，拖回最右端或双击画布立即恢复实时跟随；暂停状态下 `Ctrl/Shift + 滚轮` 改为以鼠标位置为锚点缩放时间轴；底部时间条同步改为基于活动通道范围计算。
- **v2.4.3 更新**：
  - **硬件复位自动恢复**：按下板载 `RESET` 或出现 `halted due to undefined` 时自动降速至 `1000 kHz` 重新 `arp_examine` / `resume` 并恢复原 SWD 速率与 RTT 数据流；`reset run` 后自动检测并解除 `VC_CORERESET` 卡在复位向量的问题；
  - **USB 调试器断开自动清理僵尸进程**：检测 `LIBUSB_ERROR_NO_DEVICE` / `CMSIS-DAP` / `ST-Link` 断连错误后立即终止失效的 OpenOCD 并等待端口释放，启动前检测端口占用防止假连接；
  - **生命周期联动与手动恢复按钮**：侧边栏新增 **复位运行 / 恢复运行 / 一键重连** 三个控制按钮（保留原采样率与 RTT 流配置，一键重启 OpenOCD 并恢复连接）；
  - 已在真实 **STM32F103 + WCH CMSIS-DAP v2** 上完成复位自愈、RTT 重连与一键重连全链路验证。
- **v2.4.2 更新**：
  - **修复示波器 `Auto` 模式无波形与残留提示**：当默认触发源（如未启动 SWD 采样时的 `CH1`）无数据时自动对齐到有数据的显示通道，`Auto` 自由运行下始终按最新活动通道窗口渲染并清除陈旧 `Roll 过快 · 切 Auto` 角标；
  - **升级高速流时间戳为滑动窗口 PLL（消除波形错位/拉扁挤压）**：替代按单次 `recv()` 包线性摊平算法，消除 RTT 环形缓冲回绕拆分及 USB 轮询抖动导致的水平畸变，支持暂停恢复与动态变速平滑收敛。
- **v2.4.1 更新**：
  - **工作区管理增强**：新增独立「工作区管理」与「保存工作区」弹窗，支持 JSON 文件**导入**（自动校验/包络解包、重名自动编号、可选导入后自动加载）、**导出**（已存或当前工作区独立导出为 `.json`）、**内联重命名**（兼容 Windows 仅改大小写）与**行内两步确认删除**；
  - **元数据与原生对话框**：列表展示变量数、面板数、采样率、目标芯片、ELF 名、修改时间与损坏标记（双击快速加载），桌面端接入 `pywebview` 原生 JSON 文件选择与保存对话框。
- **v2.4 更新**：
  - **Windows 11 风格工作区窗口管理**：新增 6 种贴靠预设、标题栏顶部贴靠栏与最大化按钮悬停弹层、Snap Assist 补槽器、共享接缝联动缩放与 8 方向边缘缩放，OS 主窗口最小尺寸放宽至 `760×480`；
  - **OpenOCD 与 RTT 解耦及运行时通道自动发现**：独立开关 Ch0 RTT 文本终端（`9091`）与 Ch1+ 高速波形流（`9090`），支持协议通道数自动识别与顶部/状态栏实时 RTT 采样率显示；
  - **高精度 SWD 采样定时与 3 档自适应 RTT 轮询**：引入 Windows `1 ms` 定时器精度（消除 15.625 ms 系统时钟量化抖动），按探针延迟自适应 RTT 轮询（USB-HS `2 ms` / USB-FS Bulk `20-30 ms` / HID v1 `25-50 ms`），空闲时自动 `rtt stop` 释放 SWD 带宽；
  - **变量监视表增强**：支持只读高速流通道 `ST*`（完整支持 `ƒx` 数据处理与跨变量表达式）、逐行重置极值/滤波状态，并修复侧边栏插件卡片溢出；
  - **示波器显示与触发优化**：平滑 Roll 游标与子采样线性插值边沿触发（消除高速周期波横移糊屏与抖动），`AutoSet` 自动居中电平并锁定周期波，短时基（`≤ 100 ms`）智能切 `Auto` 触发；
  - 已在 **STM32G431 + 4T_DAPLINK (HID v1)**、**STM32F103 + ST-Link V2**、**STM32F103 + WCH CMSIS-DAP v2 (WinUSB Bulk)** 三组实机环境验证通过。
- **v2.3 更新**：
  - 顶部采样率改为 **`请求/实际 Hz`**（如 `500/186 Hz`），低于目标 85% 自动橙色提醒；
  - 变量监视 **「数据处理」**：内置状态化滤波器（`lpf`、`lpf_hz`、`hpf`、`ma`、`median`、`diff`、`integ`、`rms`、`peak`/`valley`）、常用嵌入式换算预置及**跨变量表达式引用**（如 `lpf(x, 0.2) - P`、`CH1 + CH2`）；
  - 示波器默认 **`Roll` 实时跟随**，清晰区分「跟随中 / 恢复跟随」状态，停止 RTT/串口流自动清除 `ST*` 通道；
  - 已在真实 **STM32G431 + 4T_DAPLINK + OpenOCD 0.12** 上完成无扰读取、写入回读校验、MMIO 保护与 SVD 瘦身验证。
- `packaging/`：Linux（udev / desktop / `install.sh`）与 Windows（Inno Setup）打包配置。
- `.github/workflows/`：Windows + Linux 双平台 CI 测试与 `v*` 标签自动 Release 发布流水线。
- `build_dist.py`：跨平台一键构建前端、打包离线应用并生成 `.zip` / `.tar.gz` / `.deb` 发行包。
