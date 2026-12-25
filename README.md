# CortexScope Studio v2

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
2. **OpenOCD 一键启动**：选择 `cmsis-dap`、目标芯片（自动扫描本机 `openocd` 的 `stm32*.cfg`）、SWD 速率（推荐 `4000 kHz`）。如需 RTT 高速流，勾选 **启用 RTT** 并填写 SRAM 起始地址/大小（如 `0x20000000` / `0x20000`）。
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
- `tests/`：17 项单元与环回 TCP/WS 集成测试（`python -m unittest discover -s tests -v`）。
- `build_dist.py`：一键构建前端并打包离线 `dist/CortexScope/CortexScope.exe`。
