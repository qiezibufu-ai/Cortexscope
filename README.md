# CortexScope Studio v2.5.0

面向 **STM32 + DAPLink + OpenOCD** 重构的离线嵌入式变量调试与高速 FOC 波形分析桌面应用。

## 快速启动

- **桌面成品**：双击桌面 `CortexScope.lnk`（指向 `dist/CortexScope/CortexScope.exe`）。
- **命令行开发/无头模式**：
  ```powershell
  python backend/main.py --headless --http-port 18080 --ws-port 18765
  ```
- **从源码构建与打包**：
  ```powershell
  pip install -r requirements.txt
  cd frontend; npm install; cd ..
  python build_dist.py --update-shortcut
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

- **多调试器后端**：OpenOCD TCL (`6666`)、OpenOCD Telnet (`4444`)、GDB RSP (`3333/2331/61234`，修复 `QStartNoAckMode` 与 RLE 解码)、SEGGER J-Link 64 位原生 DLL。
- **ELF / DWARF + 真 CMSIS-SVD**：修复跨 CU 类型引用与位域解析；自动发现本机 `STM32CubeCLT` 下 **196 个** STM32 `.svd` 文件，支持按外设/寄存器/位域搜索、添加监视及位域级读改写。
- **二进制 WebSocket 遥测 (`0xC5`)**：60 Hz 批处理推送，Watch 帧携带精确 `uint64 raw_bits`（HEX/BIN/DEC/FLOAT 零误差展示），Stream 帧支持 `float32[K]` 零拷贝解包。
- **6 个内置可视化插件**：Oscilloscope（Min-Max 降采样、边沿触发、A/B 游标、时间轴拖拽、PNG 快照）、FOC Vector（SVPWM 六边形扇区 + α-β 轨迹圆）、XY Phase Plot、FFT 频谱（Hann 窗 + 峰值与谐波）、Live Tuner（在线写参滑块/开关）、Gauge 指针仪表盘。
- **100% 离线**：前端经 Vite + TypeScript 编译（`58 KB` JS / `10 KB` CSS），零外部 CDN 依赖。

## 目录结构

- `backend/`：异步 WebSocket 调度器、硬件驱动抽象层、智能内存合包、ELF/SVD 解析、OpenOCD 启动器与 `pywebview` 无边框窗口壳。
- `frontend/`：Vite + TypeScript 模块化前端源码与 6 个插件。
- `firmware_snippets/cortexscope_foc_rtt.h`：STM32 零开销 JustFloat RTT/UART 发送头文件。
- **38 项单元测试**：`tests/`（`python -m unittest discover -s tests -v`）。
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
- `build_dist.py`：一键构建前端并打包离线 `dist/CortexScope/CortexScope.exe`。
