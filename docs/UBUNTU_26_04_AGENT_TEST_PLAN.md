# CortexScope Studio v3.4.1 — Ubuntu 26.04 Agent 移植测试手册

本文档面向在 **Ubuntu 26.04** 主机上接手移植与验收的 **AI Agent**，提供可直接执行的分步命令、量化通过判据、安全约束与标准回传报告模板。

- **目标仓库**：`https://github.com/qiezibufu-ai/Cortexscope.git`
- **基线版本**：`v3.4.1`（提交 `1b2e8b5`，标签 `v3.4.1`）
- **Windows 11 已验证基线**：
  - 单元测试：`101/101 OK`
  - 桌面端：`CortexScope.exe --self-test` 退出码 `0`，`openocd.exe` 与 `libusb-1.0.dll` 随包就绪
  - Horco CMSIS-DAP v2 (`64B`, USB-FS 12 Mbps) + STM32F411CE `@ 12 MHz SWD`：
    - `16 B` 单包延迟：`0.153 ms`（`6,541 Hz`）
    - `16 KB` 持续 SRAM 读取吞吐：`495.6 KB/s`（峰值 `502.5 KB/s`）
    - `128 KB` 全 RAM RTT 控制块扫描：`66.9 ms`
    - 并发 `20 kHz` 4ch `justfloat` RTT + `100 Hz` SWD Watch：`RTT 20,332.8 Hz` + `Watch 100.3 Hz`，`mismatch=0`，MCU 丢帧 `0`（`0.0%`）
    - `reset_target()` 复位运行 + RTT 自动恢复：`0.6 s` 内恢复 `20,240 Hz`

---

## 0. Agent 执行规范与安全约束

1. **禁止以 `root` 运行应用或探针测试**：`sudo` 仅用于 `apt-get`、`dpkg` / `apt install`、`udev` 规则安装与 `usermod`。所有 `python`、`CortexScope`、OpenOCD、USB 枚举和串口打开测试**必须以普通登录用户执行**，用于真实检验 `udev` + `plugdev` / `dialout` 权限是否生效。
2. **电机安全红线**：若目标板接入了电机驱动或固件，**严禁烧录固件、严禁写 `TIM1`/PWM 寄存器、严禁调用任何校准/转动命令**。本手册仅执行只读内存读取、RTT 流接收、`g_foc` 采样与 `reset_target()` 安全复位测试。
3. **禁止静默掩盖失败**：遇到 Ubuntu 26.04 特有差异（例如 apt 包名变化、新 Python 版本缺失 `pyinstaller` wheel、Wayland WebKit2GTK 白屏/崩溃、`libusb` `EACCES`、Ubuntu 24.04 构建的 `.deb` 在 26.04 上缺库或 `.so` 符号冲突）时，必须完整保留原始 `stdout/stderr`，在报告中标为 `FAIL` 或 `WARN`，然后继续执行其余互不依赖的用例。
4. **注意用户组刷新**：若 `T1` 刚将当前用户加入 `dialout` 或 `plugdev` 组，当前 shell 可能尚未刷新组权限；可通过 `id` 核实，必要时提示用户重新登录或用 `newgrp` 检查（`udev` 的 `TAG+="uaccess"` 通常在重新插拔 USB 设备后对当前桌面登录会话立即生效）。
5. **最终交付物**：测试完成后，必须在仓库根目录生成 **`ubuntu_26_04_test_report.md`**（套用第 3 节模板），并在对话回复中给出通过/失败摘要与最关键的原始日志片段。

---

## 1. 测试矩阵总览（`T0`–`T9`）

| 用例 ID | 测试维度 | 依赖物理硬件 | 关键通过判据 |
| :--- | :--- | :--- | :--- |
| `T0` | 宿主机基线信息采集 | 否 | 完整记录 OS、内核、Python、会话类型（Wayland/X11）、GPU、USB 与串口 |
| `T1` | 克隆仓库、LF 行尾检查与一键部署 | 否 | `packaging/linux/*` 无 CRLF；`setup_ubuntu.sh --build-frontend` 退出码 `0` |
| `T2` | 环境预检与全量单元测试 | 否 | `linux_doctor.py` 无 `[FAIL]`；`101/101` 单元测试全部 `OK` |
| `T3` | 后端自检、HTTP/WS 契约与 `get_env` | 否 | `--self-test` 退出码 `0`；WS 精确收到 6 个初始事件；`get_env` 字段完整 |
| `T4` | 桌面壳（GTK 3.0 + WebKit2GTK 4.1） | 否（需图形会话） | Wayland 默认无白屏；主题切换零卡灰；`--browser` 可用；日志无异常 |
| `T5` | USB udev 权限与免 root 枚举 | 是（DAP v2 探针） | `getfacl` 有当前用户 ACL 或 `plugdev` 权限；免 root 识别到探针 |
| `T6` | `cmsis_dap_native` + `dap_rtt_native` 实机压测 | 是（DAP v2 + 目标板） | 对比 Windows 基线测得 `16B`、`16KB`、RTT 扫描、并发 RTT+Watch 与复位恢复 |
| `T7` | OpenOCD 与高速串口权限/波特率 | 是（可选） | `openocd --version` 正常；串口 `115200` 及 `2M`/`3M` 波特率可免 root 打开 |
| `T8` | 跨发行版兼容：Release `v3.4.1` `.deb` / `.tar.gz` | 否 | Ubuntu 24.04 构建包在 26.04 上无依赖错误、无 `.so` 冲突、`--self-test` 通过 |
| `T9` | Ubuntu 26.04 本机原生打包 | 否 | 产出 `.tar.gz` / `.sha256` / `.deb`，产物 `--self-test` 与内置 OpenOCD 通过 |

---

## 2. 逐项可执行测试步骤

### `T0`：宿主机基线信息采集

```bash
echo "=== OS ==="
cat /etc/os-release
uname -a
echo "=== Python / Node ==="
which python3 && python3 --version
command -v node && node -v || echo "node: not installed"
command -v npm && npm -v || echo "npm: not installed"
echo "=== Display Session & User ==="
echo "XDG_SESSION_TYPE=${XDG_SESSION_TYPE:-} DISPLAY=${DISPLAY:-} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-}"
id
echo "=== GPU ==="
lspci | grep -iE 'vga|3d|display' || true
echo "=== USB Probes & Serial ==="
lsusb || true
ls -la /dev/ttyACM* /dev/ttyUSB* 2>/dev/null || echo "no ttyACM/ttyUSB"
```

**判据**：完整保存输出至报告 `T0` 章节。

---

### `T1`：源码克隆、LF 行尾检查与一键环境部署

```bash
git clone https://github.com/qiezibufu-ai/Cortexscope.git
cd Cortexscope
git checkout v3.4.1

# 检查 Linux 脚本与规则无 CRLF
python3 - <<'PY'
from pathlib import Path
for name in (
    "99-cortexscope-debuggers.rules",
    "setup_ubuntu.sh",
    "install.sh",
    "cortexscope.desktop",
    "linux_doctor.py",
):
    raw = (Path("packaging/linux") / name).read_bytes()
    assert b"\r\n" not in raw, f"CRLF found in {name}"
print("LF check PASS")
PY

chmod +x packaging/linux/setup_ubuntu.sh packaging/linux/install.sh packaging/linux/linux_doctor.py
./packaging/linux/setup_ubuntu.sh --build-frontend
```

**判据**：
- `LF check PASS`
- `setup_ubuntu.sh --build-frontend` 退出码 `0`
- 记录以下 Ubuntu 26.04 关键细节：
  - apt 是否全部安装成功（是否有任何包提示找不到或改名）
  - `requirements.txt` 是否一次安装成功，还是触发了 `pyinstaller` wheel 缺失的自动回退
  - `frontend` 的 `npm ci && npm run build` 是否成功产出 `backend/web_dist/index.html`

> 如果主机无外网或你不想改动 apt/udev，可单独传 `--no-apt` 或 `--no-udev` 并在报告注明原因。

---

### `T2`：环境预检与全量单元测试

```bash
.venv/bin/python packaging/linux/linux_doctor.py
.venv/bin/python -m unittest discover -s tests -v
```

**判据**：
- `linux_doctor.py` 退出码 `0`，无 `[FAIL]`，且确认 `libusb-1.0` 已成功加载、`GTK 3.0 + WebKit2GTK 4.1`、`pywebview`、`OpenOCD` 状态清晰。
- 单元测试输出 **`Ran 101 tests ... OK`**（若出现平台相关失败，保留完整 traceback 并标明 `FAIL`）。

---

### `T3`：后端自检、HTTP/WS 契约与 `get_env` 核验

#### `T3.1` 启动自检
```bash
.venv/bin/python backend/main.py --self-test
```
**判据**：退出码 `0`，输出包含 `[CortexScope v3.4.1] SELF-TEST OK`。

#### `T3.2` 无头 HTTP + WS 握手与 `get_env`
```bash
.venv/bin/python - <<'PY'
import asyncio, json, re, subprocess, sys, time, urllib.request
import websockets

proc = subprocess.Popen(
    [sys.executable, "backend/main.py", "--headless", "--http-port", "18080", "--ws-port", "18765"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
)
try:
    url_line = ""
    deadline = time.time() + 10.0
    while time.time() < deadline:
        line = proc.stdout.readline()
        if "UI=" in line:
            url_line = line.strip()
            break
    assert url_line, "Headless server did not print UI URL"
    print("START:", url_line)
    m_url = re.search(r"UI=(\S+)", url_line)
    m_tok = re.search(r"token=([^&\s]+)", url_line)
    ui_url, token = m_url.group(1), m_tok.group(1)

    with urllib.request.urlopen(ui_url, timeout=5) as resp:
        assert resp.status == 200
        html = resp.read().decode("utf-8", errors="ignore")
        assert "CortexScope Studio v3.4.1" in html
    print("HTTP 200 OK")

    async def check_ws():
        async with websockets.connect(f"ws://127.0.0.1:18765/?token={token}") as ws:
            initial = []
            for _ in range(6):
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                initial.append(msg.get("type"))
            print("INITIAL 6 EVENTS:", initial)
            assert initial == [
                "connection_status",
                "sampling_status",
                "stream_status",
                "serial_status",
                "rtt_console_status",
                "openocd_status",
            ], f"Unexpected initial events: {initial}"
            await ws.send(json.dumps({"cmd": "get_env"}))
            env = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            assert env.get("type") == "env_info"
            print("ENV libusb_path :", env.get("libusb_path"))
            print("ENV openocd_path:", env.get("openocd_path"), f"({env.get('openocd_source')})")
            print("ENV dap_probes  :", env.get("dap_probes"))
            print("ENV serial_ports:", env.get("serial_ports"))
            print("ENV targets_cnt :", len(env.get("targets") or []))
            print("ENV svd_cnt     :", len(env.get("svd_files") or []))
            assert env.get("libusb_path"), "libusb_path missing in get_env"
    asyncio.run(check_ws())
    print("T3.2 PASS")
finally:
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except Exception:
        proc.kill()
PY
```

**判据**：输出 `T3.2 PASS`，且 `libusb_path` 非空、`INITIAL 6 EVENTS` 顺序完全一致。

---

### `T4`：桌面壳（GTK 3.0 + WebKit2GTK 4.1 + Wayland/X11）实测

> 若当前主机为纯无头 SSH（`DISPLAY` 与 `WAYLAND_DISPLAY` 均为空），将 `T4.1` 和 `T4.2` 标记为 `SKIPPED (headless)`，仅验证启动时自动退回 headless 模式不报错。

#### `T4.1` 默认桌面启动（Wayland 下自动启用 `WEBKIT_DISABLE_DMABUF_RENDERER=1`）
```bash
.venv/bin/python backend/main.py
```
人工/截图确认以下检查项（若 Agent 具备 GUI/截图工具，截取 Dark 与 Light 各一张）：
1. 窗口正常打开，内容完整渲染，无白屏、黑屏、花屏或段错误。
2. 顶栏与状态栏均显示 `v3.4.1`，无多余错位文本。
3. 切换 `JetBrains Dark` ↔ `JetBrains Light`，所有次级按钮（`导入 ELF 镜像`、`添加示波器`、`复位运行`、`扫描 RTT 通道`、顶栏 `未连接`/`RTT`/`COM`）立即切换颜色，无卡灰残留。
4. 点击左侧 `调试器与高速流` → 驱动切换为 **`CMSIS-DAP 原生`**：
   - `OpenOCD 本地服务` 自动折叠并显示 `无需启动`；
   - `RTT 模式` 自动切换为 `CMSIS-DAP 原生 RTT`；
   - `SWD kHz`（`12000`）自定义 ComboBox 下拉正常展开且对齐；
   - `DAP 探针` 若已插入探针，应能看到对应型号（如 `Horco CMSIS-DAP · 64B FULL (12M)`）。
5. 点击任意文件选择按钮（如 ELF「浏览」）能弹出 GTK 文件框并正常取消不崩溃。
6. 调整窗口大小后关闭，检查状态与日志：
   ```bash
   cat ~/.cortexscope/window_state.json
   tail -n 30 ~/.cortexscope/logs/cortexscope.log
   ```
**判据**：`window_state.json` 为合法 JSON（无 `null`/`NaN`），`cortexscope.log` 无 `ERROR` / `Traceback`。

#### `T4.2` Wayland 原生 DMABUF 对比测试
仅在 `WAYLAND_DISPLAY` 非空时执行：
```bash
WEBKIT_DISABLE_DMABUF_RENDERER=0 .venv/bin/python backend/main.py
```
**判据**：如实记录原生 DMABUF 是否正常渲染、闪烁、白屏或崩溃（此项用于决定未来是否需要保留默认 `=1` 策略，即使白屏也不算整体失败，但必须准确记录）。

#### `T4.3` 浏览器回退模式
```bash
timeout 8 .venv/bin/python backend/main.py --browser || true
```
**判据**：成功打印 `UI=http://127.0.0.1:...` 并尝试唤起浏览器，退出时无异常栈。

---

### `T5`：USB udev 权限与探针免 root 枚举

> 若未接入物理调试器，将 `T5`–`T6` 标记为 `SKIPPED (no hardware attached)`。

```bash
# 重新插拔探针后检查 ACL / 属组
lsusb | grep -iE 'faed|0d28|1a86|34b7|2e8a|0483|1366|cmsis|dap|link' || true
for dev in /dev/bus/usb/*/*; do
  if command -v getfacl >/dev/null 2>&1; then
    acl="$(getfacl -p "$dev" 2>/dev/null || true)"
    if echo "$acl" | grep -qE "user:${USER}:rw|group:plugdev:rw"; then
      echo "$dev -> OK"
    fi
  fi
done | head -n 20
ls -la /dev/ttyACM* /dev/ttyUSB* 2>/dev/null || true

# 普通用户免 root 枚举 CMSIS-DAP v2
.venv/bin/python - <<'PY'
from backend.drivers import discover_libusb, list_cmsis_dap_v2_probes
print("libusb:", discover_libusb())
probes = list_cmsis_dap_v2_probes()
print("probes:", probes)
assert len(probes) > 0, "No CMSIS-DAP v2 probe visible to non-root user"
print("T5 PASS")
PY
```

**判据**：普通用户无需 `sudo` 即可枚举到探针并输出 `T5 PASS`。若失败，记录 `lsusb` VID:PID 与 `getfacl` 输出（特别注意是否存在未覆盖的新 VID:PID）。

---

### `T6`：`cmsis_dap_native` + `dap_rtt_native` 实机性能与并发压测

> 仅在接入 **CMSIS-DAP v2 探针 + 运行 RTT 测试固件的 Cortex-M 目标板** 时执行。
> 若板子固件包含 `CrowieFOC_example_STM32` 基准符号（`_SEGGER_RTT` / `g_foc` / `test_sent_cnt` / `test_drop_cnt`），可通过环境变量传入 `ELF_PATH` 启用 MCU 丢帧计数器校验；否则仅执行通用 SWD 读速 + RTT 扫描 + 接收测试。

```bash
ELF_PATH="" .venv/bin/python - <<'PY'
import os, struct, time
from backend.drivers import CMSISDAPv2Client, CMSISDAPNativeRTTStreamSource
from backend.publisher import TelemetryHub
from backend.session import DebugSessionManager
from backend.stream_session import StreamSessionManager
from backend.watch_sampler import WatchSampler

elf_path = os.environ.get("ELF_PATH", "").strip()
syms = {}
if elf_path and os.path.isfile(elf_path):
    from elftools.elf.elffile import ELFFile
    with open(elf_path, "rb") as f:
        for s in ELFFile(f).get_section_by_name(".symtab").iter_symbols():
            if s.name in {"_SEGGER_RTT", "g_foc", "test_sent_cnt", "test_drop_cnt"}:
                syms[s.name] = s["st_value"]
print("ELF syms:", {k: hex(v) for k, v in syms.items()})

hub = TelemetryHub()
t0 = time.perf_counter()
sampler_h, streams_h = {}, {}
session = DebugSessionManager(
    hub,
    on_stop_sampling=lambda: sampler_h["s"].stop_sampling(),
    on_start_sampling=lambda r: sampler_h["s"].start_sampling(r),
    on_is_sampling=lambda: sampler_h["s"].is_sampling,
    on_get_sampling_desired=lambda: sampler_h["s"].sampling_desired,
    on_set_sampling_desired=lambda b: setattr(sampler_h["s"], "sampling_desired", b),
    on_get_sample_rate=lambda: sampler_h["s"].sample_rate_hz,
    on_stop_rtt_consumers=lambda stop_st: streams_h["st"].stop_rtt_consumers(stop_st),
    on_restore_rtt_after_recover=lambda a, b: streams_h["st"].restore_after_recover(a, b),
    on_restore_rtt_after_reset=lambda: streams_h["st"].restore_after_reset(),
    on_restore_streams_on_reconnect=lambda a, b: streams_h["st"].restore_on_reconnect(a, b),
    on_snapshot_stream_cfgs=lambda: (streams_h["st"].last_stream_cfg, streams_h["st"].last_console_cfg),
    on_has_active_rtt_consumer=lambda: streams_h["st"].has_active_rtt_consumer(),
    on_stream_status_payload=lambda: streams_h["st"].stream_status_payload(),
    on_console_status_payload=lambda: streams_h["st"].rtt_console_status_payload(),
    on_clear_rtt_state=lambda: streams_h["st"].clear_rtt_state(),
)
sampler = WatchSampler(session, hub, t0)
streams = StreamSessionManager(
    session, hub, t0,
    rtt_source_cls_provider=lambda: CMSISDAPNativeRTTStreamSource,
    serial_source_cls_provider=lambda: CMSISDAPNativeRTTStreamSource,
    is_sampling_provider=lambda: sampler.is_sampling,
)
sampler_h["s"], streams_h["st"] = sampler, streams

try:
    st_conn = session.connect("cmsis_dap_native", "", 0, "", 12000)
    print("[connect]", st_conn)
    assert st_conn["connected"], st_conn.get("error")
    cli = session.active_client
    assert isinstance(cli, CMSISDAPv2Client)
    print(f"[info] name={cli.name} fw={cli.fw_ver!r} pkt_size={cli.pkt_size} pkt_cnt={cli.pkt_cnt} depth={cli.pipeline_depth}")

    # 1. Raw 16B latency & 16KB SRAM sustained ceiling
    with session.io_lock:
        t1 = time.perf_counter()
        for _ in range(200):
            assert len(cli.read_memory(0x20000000, 16)) == 16
        dt16 = (time.perf_counter() - t1) / 200.0
        t2 = time.perf_counter()
        tot = 0
        while time.perf_counter() - t2 < 2.0:
            raw = cli.read_memory(0x20000000, 16384)
            assert len(raw) == 16384
            tot += len(raw)
        dt16k = time.perf_counter() - t2
    print(f"[raw] 16B={dt16*1000:.3f} ms ({1/dt16:.0f} Hz) | 16KB sustained={tot/dt16k/1024:.1f} KB/s")

    # 2. Full 128 KB RAM RTT scan
    t3 = time.perf_counter()
    scan = streams.scan_rtt({"ram_start": "0x20000000", "ram_size": "0x20000"})
    print(f"[scan] {(time.perf_counter()-t3)*1000:.1f} ms found={scan['found']} cb={scan.get('cb_address')} up={len(scan.get('up_channels', []))}")

    if scan["found"] and any(ch.get("role") == "stream" for ch in scan["up_channels"]):
        stream_ch = next(ch for ch in scan["up_channels"] if ch.get("role") == "stream")
        ch_idx = int(stream_ch["index"])
        watch_addr = syms.get("g_foc", 0x20000000)
        assert sampler.set_watch([
            {"name": "v0", "address": f"0x{watch_addr:08X}", "size": 4, "type": "float"},
            {"name": "v1", "address": f"0x{watch_addr+4:08X}", "size": 4, "type": "float"},
            {"name": "v2", "address": f"0x{watch_addr+8:08X}", "size": 4, "type": "float"},
            {"name": "v3", "address": f"0x{watch_addr+12:08X}", "size": 4, "type": "float"},
        ])["ok"]

        class Sink:
            def __init__(self): self.rtt = 0; self.watch = 0
            def on_watch(self, _ts, _row): self.watch += 1
            def on_stream_batch(self, src, batch):
                if src == "rtt": self.rtt += len(batch)
        sink = Sink()
        hub.add_sink(sink)

        def read_u32(addr):
            with session.io_lock:
                return struct.unpack("<I", cli.read_memory(addr, 4))[0]

        st_s = streams.start_stream({
            "source": "dap_rtt_native", "protocol": "justfloat", "rtt_channel": ch_idx,
            "channels": stream_ch.get("suggested_labels") or ["ch1", "ch2", "ch3", "ch4"],
            "sample_rate_hz": 0, "ram_start": "0x20000000", "ram_size": "0x20000",
        })
        assert st_s["running"], st_s.get("error")
        for whz in (100, 200):
            assert sampler.start_sampling(whz)
            time.sleep(0.25)
            sink.rtt = sink.watch = 0
            s0 = read_u32(syms["test_sent_cnt"]) if "test_sent_cnt" in syms else 0
            d0 = read_u32(syms["test_drop_cnt"]) if "test_drop_cnt" in syms else 0
            ts = time.perf_counter()
            time.sleep(3.0)
            dt = time.perf_counter() - ts
            s1 = read_u32(syms["test_sent_cnt"]) if "test_sent_cnt" in syms else 0
            d1 = read_u32(syms["test_drop_cnt"]) if "test_drop_cnt" in syms else 0
            ds, dd = (s1 - s0) & 0xFFFFFFFF, (d1 - d0) & 0xFFFFFFFF
            dec = streams.active_stream.decoder
            print(
                f"[LIVE watch_req={whz}Hz] RTT={sink.rtt/dt:.1f} Hz | Watch={sink.watch/dt:.1f} Hz | "
                f"mismatch={dec.mismatch_count} | MCU sent={ds/dt:.1f} Hz drop={dd}"
            )
            sampler.stop_sampling()

        # 3. Reset + auto-restore RTT
        pre = sink.rtt
        rst = session.reset_target()
        print("[reset_target]", rst)
        assert rst["ok"] and rst.get("stream_status", {}).get("running"), rst
        after = sink.rtt
        time.sleep(0.6)
        print(f"[post-reset] gained {sink.rtt - after} frames in 0.6s")
        assert sink.rtt - after > 100
    print("T6 PASS")
finally:
    sampler.stop_sampling()
    streams.stop_rtt_console()
    streams.stop_stream()
    session.disconnect(stop_rtt_stream=True)
PY
```

**判据**：输出 `T6 PASS`；对比 Windows 11 基线记录 `16B`、`16KB`、`scan`、`RTT Hz`、`Watch Hz`、`mismatch`、`drop`、`post-reset`。

---

### `T7`：OpenOCD 与高速串口权限/波特率（可选）

```bash
openocd --version
.venv/bin/python - <<'PY'
import glob, serial
ports = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
print("Found ports:", ports)
for p in ports:
    for baud in (115200, 2000000, 3000000):
        try:
            with serial.Serial(p, baudrate=baud, timeout=0.1) as s:
                print(f"  {p} @ {baud}: OPEN OK (actual={s.baudrate})")
        except Exception as exc:
            print(f"  {p} @ {baud}: FAIL -> {exc}")
PY
```

**判据**：记录 OpenOCD 版本与每个串口在不同波特率下的 `OPEN OK / FAIL` 结果（若因内核驱动不支持高波特率而报错，原样记录）。

---

### `T8`：跨发行版兼容验收（Ubuntu 24.04 构建的 `v3.4.1` 发行包运行在 Ubuntu 26.04）

从 GitHub Releases（`https://github.com/qiezibufu-ai/Cortexscope/releases/tag/v3.4.1`）下载 `cortexscope_3.4.1_amd64.deb` 与 `CortexScope-v3.4.1-linux-x86_64.tar.gz` 到 `/tmp/cs_rel` 后执行：

```bash
mkdir -p /tmp/cs_rel && cd /tmp/cs_rel

# 1. 验证 .deb 安装、依赖解析、运行与卸载
sudo apt-get install -y ./cortexscope_3.4.1_amd64.deb
cortexscope --self-test
/opt/cortexscope/openocd/bin/openocd --version
python3 /opt/cortexscope/linux_doctor.py --ci
# 有图形会话时可手动启动一次 cortexscope 检查无 GLib/GTK/WebKit 符号冲突，再关闭
sudo apt-get remove -y cortexscope

# 2. 验证 .tar.gz 解压、install.sh、运行与卸载
tar -xzf CortexScope-v3.4.1-linux-x86_64.tar.gz
cd CortexScope
./install.sh
~/.local/bin/cortexscope --self-test
~/.local/share/cortexscope/openocd/bin/openocd --version
python3 ~/.local/share/cortexscope/linux_doctor.py --ci
./install.sh --uninstall
```

**判据**：重点检查以下跨发行版风险点，如有任何 `.so` 报错（如 `undefined symbol` / `GLIBCXX_... not found` / `libwebkit2gtk` ABI 报错），完整复制报错信息：
- `apt-get install ./cortexscope_3.4.1_amd64.deb` 无未满足依赖；
- `cortexscope --self-test` 退出码 `0`；
- `_prune_linux_system_libs()` 裁剪后的包在 Ubuntu 26.04 上无动态库冲突；
- `install.sh` 与 `--uninstall` 均退出码 `0`。

---

### `T9`：Ubuntu 26.04 本机原生打包验收

回到源码仓库目录执行：

```bash
./packaging/linux/setup_ubuntu.sh --build-dist
ls -lh dist/
cat dist/CortexScope-v3.4.1-linux-x86_64.tar.gz.sha256
./dist/CortexScope/CortexScope --self-test
./dist/CortexScope/openocd/bin/openocd --version
.venv/bin/python packaging/linux/linux_doctor.py --ci
```

**判据**：
- `dist/` 下成功产出 `CortexScope-v3.4.1-linux-x86_64.tar.gz`、`.sha256` 以及 `cortexscope_3.4.1_amd64.deb`；
- 本机打包产物 `--self-test` 与内置 `openocd --version` 均退出码 `0`。
- 若 Ubuntu 26.04 默认 Python 版本尚无兼容 `pyinstaller` wheel，完整记录 `pip` 与 `PyInstaller` 报错并标 `WARN/FAIL`，不要强行降级系统 Python。

---

## 3. 标准回传报告模板（保存为 `ubuntu_26_04_test_report.md`）

请 Agent 测试完毕后按以下结构写入 `ubuntu_26_04_test_report.md`：

```markdown
# CortexScope Studio v3.4.1 — Ubuntu 26.04 测试报告

## 1. 测试环境摘要
- 操作系统 / 内核 / 架构：
- Python / Node 版本：
- 桌面会话（Wayland / X11）/ GPU：
- 当前用户与用户组（`id`）：
- 接入硬件（探针型号 VID:PID、目标板、串口）：

## 2. 测试结果总表

| 用例 | 结果 (`PASS`/`WARN`/`FAIL`/`SKIPPED`) | 关键结论 / 实测数值 |
| :--- | :--- | :--- |
| T0 基线采集 | | |
| T1 克隆与一键部署 | | |
| T2 Doctor 与 101 单测 | | |
| T3 自检与 HTTP/WS 契约 | | |
| T4.1 桌面壳（默认 Wayland 保护） | | |
| T4.2 桌面壳（`DMABUF=0` 对比） | | |
| T4.3 `--browser` 回退 | | |
| T5 udev 与免 root 枚举 | | |
| T6 `cmsis_dap_native` + RTT 压测 | | |
| T7 OpenOCD 与高波特率串口 | | |
| T8 Release `v3.4.1` `.deb`/`.tar.gz` 跨版本兼容 | | |
| T9 Ubuntu 26.04 本机原生打包 | | |

## 3. 实机性能对比（若已接硬件）

| 指标 | Windows 11 基线 (Horco) | Ubuntu 26.04 实测 |
| :--- | :--- | :--- |
| `16 B` 单包延迟 | `0.153 ms` (`6,541 Hz`) | |
| `16 KB` 持续读取吞吐 | `495.6 KB/s` | |
| `128 KB` RAM RTT 扫描 | `66.9 ms` | |
| `20 kHz` RTT + `100 Hz` Watch | `20,332.8 Hz` / `100.3 Hz` / `drop=0` | |
| `20 kHz` RTT + `200 Hz` Watch | `~20,312 Hz` / `199.9 Hz` / `drop=0` | |
| `reset_target()` 自动恢复 RTT | `20,240 Hz` | |

## 4. 故障与原始日志
（逐条列出所有 `FAIL` / `WARN` 用例的完整命令、关键 `stdout/stderr` 或 `~/.cortexscope/logs/cortexscope.log` 片段）

## 5. 需要开发主机跟进修复的事项
（按优先级 P0 / P1 / P2 列出具体的修改建议，如缺失的 udev VID:PID、apt 包名变更、PyInstaller 规则、Wayland 参数等）
```
