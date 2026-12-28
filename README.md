<p align="left">
  <img src="assets/icon.svg" width="56" height="56" alt="CortexScope Studio logo" />
</p>

# CortexScope Studio v3.4.10

> **用你手边的 DAPLink / CMSIS-DAP 调试器，免 OpenOCD 把 STM32 内部变量和 20 kHz 高速 RTT 数据变成可观察、可分析、可调参的波形。**

![License](https://img.shields.io/badge/License-GPLv3%20%7C%20MIT%20SDK-blue)
![Platform](https://img.shields.io/badge/Platform-Windows%20x64%20%7C%20Linux%20x86__64-informational)
![Version](https://img.shields.io/badge/Version-v3.4.10-0ea5e9)
![Offline](https://img.shields.io/badge/Offline-100%25%20No%20CDN-16a34a)

![CortexScope Studio — Built-in 20 kHz FOC Demo](assets/screenshot_demo.png)

## 一键无硬件体验 Demo

打开 **CortexScope Studio** 后，即使手边没有开发板，只需点击欢迎页的 **「▶ 无硬件体验 Demo」**：
- 自动打开预设的 **示波器 + FOC 空间矢量 + FFT 频谱** 三联布局；
- 循环回放内置 CRC32 校验的 **STM32F411CE 4 通道 20 kHz FOC RTT + 200 Hz Watch** 示例录制（`demo_foc_20khz.csrec`，带 50 Hz 基波与 5 次谐波）；
- 顶栏会明确标注 **`DEMO`**，随时一键停止并切换为实机调试。

## 下载与安装（GitHub Releases）

每次推送 `v*` 标签后，GitHub Actions 自动构建并发布预编译包（附 `SHA256SUMS.txt`，均内置 **xPack OpenOCD `v0.12.0-7`**，免另装 OpenOCD）：

| 平台 | 文件 | 说明 |
| --- | --- | --- |
| Windows x64 | `CortexScope-v3.4.10-windows-x64-setup.exe` | Inno Setup 安装向导（支持无管理员安装、可选桌面快捷方式） |
| Windows x64 | `CortexScope-v3.4.10-windows-x64.zip` | 绿色便携版，解压直接运行 `CortexScope.exe` |
| Linux x86_64 | `cortexscope_3.4.10_amd64.deb` | Debian / Ubuntu 安装包（含桌面图标与调试器 udev 规则） |
| Linux x86_64 | `CortexScope-v3.4.10-linux-x86_64.tar.gz` | 通用便携包，附 `install.sh`、`cortexscope.desktop` 与 udev 规则 |

### Windows 安装提示
- **SmartScreen 提醒**：当前发行版为**未签名**个人开源构建，Windows 首次运行可能提示“Windows 已保护你的电脑”。请从官方 GitHub Releases 下载并核对 `SHA256SUMS.txt` 后，点击“更多信息 → 仍要运行”。
- **驱动要求**：`CMSIS-DAP 原生` 需要 **WinUSB** 接口（主流 CMSIS-DAP v2 / Horco / WCH-Link / CherryDAP / HSLink 免驱即用）；若运行提示缺少 WebView2，请安装 Microsoft Edge WebView2 Runtime。

### Linux 安装提示
```bash
# 方式 A：Debian / Ubuntu（推荐使用 apt 自动解析依赖）
sudo apt install ./cortexscope_3.4.10_amd64.deb
sudo usermod -aG dialout,plugdev "$USER"   # 重新登录后生效
cortexscope

# 方式 B：通用 .tar.gz（安装至 ~/.local/share/cortexscope）
tar -xzf CortexScope-v3.4.10-linux-x86_64.tar.gz
cd CortexScope && ./install.sh
sudo cp ~/.local/share/cortexscope/99-cortexscope-debuggers.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```
> Linux 默认优先使用 **Chrome / Chromium / Edge / Brave `--app`** 原生独立桌面窗口（GPU 满帧 60–90 FPS）；支持 `--webkit` / `--browser` / `--headless` 或 `CORTEXSCOPE_SHELL=webkit|chromium|auto` 覆盖。

### 从源码运行与打包
```bash
# 源码一键启动（Ubuntu 24.04 / 26.04）
./packaging/linux/setup_ubuntu.sh --build-frontend --run

# Windows / Linux 打包
cd frontend && npm ci && npm run build && cd ..
python build_dist.py --bundle-openocd --archive          # Linux 可追加 --deb
```
如需覆盖内置 OpenOCD，可设置环境变量 `CORTEXSCOPE_OPENOCD_PATH` 指向自定义 `openocd`。

## 3 分钟 STM32 实机接入（`4CH @ 20 kHz`）

1. **固件侧**：内置洁净 **MIT 许可**的 [SEGGER_RTT.h](firmware_snippets/SEGGER_RTT.h)、[SEGGER_RTT.c](firmware_snippets/SEGGER_RTT.c) 与 [cortexscope_foc_rtt.h](firmware_snippets/cortexscope_foc_rtt.h)（也可在软件右上角 **「文档 → 内置 RTT 源码」** 中一键复制/导出），加入工程并调用：
   ```c
   #define USE_SEGGER_RTT
   #include "cortexscope_foc_rtt.h"

   // 初始化阶段（默认 4 通道、16384 B 缓冲、通道名 "ia,ib,ic,theta_e"）
   SEGGER_RTT_Init();
   cortexscope_rtt_init();

   // 20 kHz 电流环 ISR（400 KB/s，适配 64B USB-FS CMSIS-DAP）
   cortexscope_foc_send4(ia, ib, ic, theta_e);
   ```
   > 如需发送完整 8 通道 FOC 数据（`ia,ib,ic,id,iq,theta_e,ta,tb`），请在 `#include` 前定义 `#define CORTEXSCOPE_PRESET_8CH_10KHZ` 并按 `10 kHz` 发送（`360 KB/s`）。`SEGGER_RTT_MODE_NO_BLOCK_SKIP` 在缓冲满时会跳过写入，可在 Watch 中监视 `cortexscope_rtt_drop_cnt`。
2. **上位机侧**：打开左侧 **连接与流**，选择 **`CMSIS-DAP 原生 (免 OpenOCD)`**（默认 `12000 kHz`）→ **连接调试器** → 点击 **扫描 RTT 通道** → 启动 `Ch1` 数据流即可看到波形。

## 核心能力

- **多调试器后端**：**CMSIS-DAP v2 原生直驱**（跨平台 `libusb-1.0` 异步池化管线，免 OpenOCD）、OpenOCD TCL (`6666`)、OpenOCD Telnet (`4444`)、GDB RSP (`3333/2331/61234`)、SEGGER J-Link 原生 DLL（需用户自装官方驱动）及 `19021` RTT 共存模式；支持 `managed` / `external` / `stream_only` 三种探头所有权模式。
- **独立串口 COM + 数据处理**：与 RTT 完全解耦（`0x03` 帧），支持 `115200`–`6M` 波特率与 JustFloat / `cortex_seq` / FireWater / raw_text；内置状态化滤波与跨变量表达式（`lpf`、`lpf_hz`、`hpf`、`ma`、`median`、`diff`、`integ`、`rms`、`CH1 + CH2`）。
- **ELF / DWARF + CMSIS-SVD**：两阶段缓存符号解析、多厂商 Cortex-M（STM32 / GD32 / AT32 / APM32 / MM32 / RP2040 等）与位域级读改写。
- **`.csrec` 持续录盘与离线回放**：直连 `TelemetryHub` 独立落盘、CRC32 断电截断恢复、`1×` 实时/极速/循环回放。
- **7 个内置可视化插件**：`Raw Monitor`、`Oscilloscope`（Min-Max 降采样、边沿触发、双游标、时间轴拖拽、PNG 快照）、`FOC Vector`（平滑播放头与时间窗彗尾拖影）、`XY Phase Plot`、`FFT 频谱`、`Live Tuner`（类型感知范围/步进）、`Gauge 指针仪表盘`。
- **4 套联动主题与 100% 离线**：JetBrains Dark / Light / Classic Darcula / Arctic Nord；前端经 Vite + TypeScript 编译（**`220 KB` JS / `58 KB` CSS**，零外部 CDN 依赖）。

## 实机性能摘要

完整测试方法、带宽预算与 CI/实机环境区分见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

| 场景 | 持续吞吐 / 采样率 | 并发 Watch | 丢帧 / 跳变 | 单核 CPU |
| --- | --- | --- | --- | --- |
| Horco CMSIS-DAP v2 + STM32F411CE (`12 MHz` SWD, Ubuntu 26.04) | **`560.2 KB/s`** / `20,328.5 Hz` (4ch) | `200 Hz` (`100–200 Hz`) | **`0` / `0`**（203,287 帧 = 10.15 s） | **`47.0%`**（池化前 `~57.3%`） |
| Horco CMSIS-DAP v2 + STM32F411CE (`12 MHz` SWD, Windows 11) | `495.6 KB/s` (峰值 `502.5 KB/s`) / `20,312.2 Hz` | `199.9 Hz` | **`0` / `0`** | — |
| SEGGER J-Link V9.70 + STM32F411CE (`12 MHz` SWD, Windows 11) | `~440 KB/s` 无损上限 / `20 kHz` (4ch) | `50–200 Hz` | **`0` / `0`** | — |

## 免编译外部插件系统（安全提示）

可将单文件 `.js` / `.mjs` 插件放入 `~/.cortexscope/plugins/` 热重载使用，类型声明与示例见 [plugin_sdk/cortexscope-plugin.d.ts](plugin_sdk/cortexscope-plugin.d.ts) 与 [bldc_duty_monitor.js](plugin_sdk/examples/bldc_duty_monitor.js)（`MIT` 许可）。

> **安全说明**：外部插件在应用前端页面上下文中直接执行 JavaScript，具备读取当前调试数据及向已连接设备发送写入/控制命令的权限。导入前软件会弹出确认提示，**请仅安装来源可信或已审查源码的插件**。

## 文档与版本记录

- [CHANGELOG.md](CHANGELOG.md) — 完整版本更新记录（`v2.3` – `v3.4.10`）
- [docs/BENCHMARKS.md](docs/BENCHMARKS.md) — 实机基准报告、零丢帧判定方法与协议带宽预算
- [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) — 第三方许可、xPack OpenOCD `v0.12.0-7` 与 `libusb-1.0` 源码说明

## 开源许可与维护

- **主程序**：[GNU General Public License v3.0 (GPL-3.0-or-later)](LICENSE)（含针对用户本机自装调试器厂商动态库的 GPLv3 第 7 条附加许可，见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)）
- **固件示例与插件 SDK**：[firmware_snippets/LICENSE](firmware_snippets/LICENSE) · [plugin_sdk/LICENSE](plugin_sdk/LICENSE)（**MIT License**）
- **第三方组件**：见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)（xPack OpenOCD `GPL-2.0-or-later` 独立子进程、`libusb-1.0` `LGPL-2.1-or-later` 动态加载；不含 SEGGER J-Link DLL）
- **维护者**：CrowieHuang (`qiezibufu@gmail.com`) · Co-crafted with Antigravity
