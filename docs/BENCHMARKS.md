# Real-Hardware Benchmarks & Bandwidth Budget

All numbers below were measured on real STM32 hardware (read-only acquisition; no motor PWM enabled) and distinguish **GitHub Actions CI runners** from **independent physical test hosts**.

## Test Environments

| Role | Environment | Notes |
| --- | --- | --- |
| **GitHub Actions CI / Release** | `windows-latest` & `ubuntu-24.04` | Automated unit tests, frontend build, PyInstaller bundling, `.zip` / `-setup.exe` / `.tar.gz` / `.deb` release packaging |
| **Windows Real-Hardware Host** | Windows 11 x64 (`WinUSB` / `libusb-1.0.dll`) | Native CMSIS-DAP v2, J-Link V9.70 DLL, OpenOCD TCL, CH340 2M/3M serial |
| **Linux Real-Hardware Host** | Ubuntu 26.04.1 LTS x86_64 (`kernel 7.0`, `usbfs` / `libusb-1.0.so.0`, i5-11300H, Intel Iris Xe, `3200×2000 @ 90 Hz` Wayland) | Non-root udev ACL, Chromium `--app` & WebKit2GTK GPU DMA-BUF verification |
| **Target MCU** | STM32F411CE (`CPUID 0x410FC241`, `DEV_ID 0x431`) | `CrowieFOC_example_STM32`, `16384 B` RTT Up Channel 1 (`ia,ib,ic,theta_e`), `20 kHz` 4ch JustFloat + firmware `test_sent_cnt`/`test_drop_cnt` |

## Horco CMSIS-DAP v2 (`FAED:4873`, 64 B USB-FS @ 12 MHz SWD)

### `v3.4.4` → `v3.4.6` Transfer Pool & `4096 B` RTT Chunking (Ubuntu 26.04)

| Metric | `v3.4.4` (unpooled, `8192 B`) | `v3.4.6` (pooled `libusb_transfer`, `4096 B`) | Change |
| --- | --- | --- | --- |
| `16 B` single-block latency | `0.187 ms` (`5,361 Hz`) | **`0.172 ms` (`5,818 Hz`)** | **-8.0% latency** |
| `16 KB` sustained SRAM read | `546.8 KB/s` | **`560.2 KB/s`** | **+2.5%** |
| `128 KB` full RAM RTT scan | `59.9 ms` (`0x20004B30`) | **`58.9 ms` (`0x20004B30`, exact ELF match)** | **-1.7%** |
| Transfer pool reuse (`depth=16`) | Per-call alloc | **`len=16`, `ids_same=True` (203,287 frames)** | **0 reallocs** |
| **10 s solo `20 kHz` RTT** (`4ch JustFloat`, `16384 B` buf) | `~57.3%` Python CPU (pre-pool baseline) | **`47.0%` Python CPU** (`20,328.5 Hz`, `203,287` frames, **`10.00 s` wall-clock** / `10.16 s` at nominal `20 kHz`) | **-10.3 pp (~18% lower)** |
| **10 s solo waveform continuity & drop** | — | `mismatch=0`, `bad=0`, `max\|ia+ib+ic\|=0.0426`, `max\|Δia\|=0.0736`, `ia_jumps=0`, `theta_e med=max=1.40625°`, `th_jumps=0`, **`drop=0`** | Perfect continuity |
| `20 kHz RTT + 100 Hz Watch` (**3.0 s concurrent run**) | `20,356.5 Hz / 100.0 Hz / drop=0` | **`20,405.7 Hz / 100.7 Hz / CPU=44.8% / drop=0`** | PASS |
| `20 kHz RTT + 200 Hz Watch` (**3.0 s concurrent run**) | `20,338.1 Hz / 197.3 Hz / drop=0` | **`20,348.6 Hz / 200.0 Hz / CPU=46.8% / drop=0`** | PASS |
| `reset_target()` auto-restore | `12,175 frames / 0.6 s` | **`12,180 frames / 0.6 s` (`20,300.0 Hz`)** | PASS |
| Frozen binary WS E2E (`raw_preview=OFF`, 3 s) | `20,419.6 Hz` (no toggle) | **`20,324.7 Hz`, `CPU=59.4%`, `raw_data=0`, `ia_jumps=0`** | PASS |
| Frozen binary WS E2E (`raw_preview=ON`, 1 s) | N/A | **`20,289.2 Hz`, `CPU=59.7%`, `raw_data=56`, `ia_jumps=0`** | PASS |

### Windows 11 vs Ubuntu 26.04 (Horco CMSIS-DAP v2 @ 12 MHz SWD)

| Metric | Windows 11 (`WinUSB`) | Ubuntu 26.04 (`usbfs`) |
| --- | --- | --- |
| `16 B` single-block latency | **`0.153 ms` (`6,541 Hz`)** | `0.172 ms` (`5,818 Hz`) |
| `16 KB` sustained SRAM read | `495.6 KB/s` (peak `502.5 KB/s`) | **`560.2 KB/s`** |
| `128 KB` full RAM RTT scan | `66.9 ms` | **`58.9 ms`** |
| `20 kHz RTT + 200 Hz Watch` | `20,312.2 Hz / 199.9 Hz / drop=0` | `20,348.6 Hz / 200.0 Hz / drop=0` |

## Additional Hardware Tested

- **SEGGER J-Link V9.70 + STM32F411CE @ 12 MHz SWD (Windows)**: `20 kHz` 4ch JustFloat (`397 KB/s`) + `50–200 Hz` Watch concurrent, `0` drop, `0` decode errors (lossless ceiling `~440 KB/s`).
- **STM32G431 + 4T_DAPLINK (HID v1)**, **STM32F103 + ST-Link V2**, **STM32F103 + WCH CMSIS-DAP v2**, **CH340 USB-UART** (`2M / 3M bps` verified).

## Zero-Drop Measurement Methodology & Honest Scope

- Because **JustFloat** has no sequence-number field, zero-drop verification reads two volatile firmware counters before and after each window via SWD: `test_sent_cnt` (incremented only when `SEGGER_RTT_WriteNoLock` accepts the full frame) and `test_drop_cnt` (incremented on skip).
- Decoder integrity checks `mismatch_count == 0`, finite values, three-phase sum `max|ia+ib+ic|`, sample-to-sample step `max|Δia|`, and wrapped electric-angle step (`theta_e` stepped by an exact `1.40625° = 360° / 256` on every consecutive frame).
- **Duration scope**: The `203,287`-frame solo test ran for **`10.00 s` wall-clock** at the measured **`20,328.5 Hz`** (`203,287 / 20,328.5 = 10.0001 s`), which equals **`10.16 s`** when divided by the nominal `20,000 Hz` rate. The concurrent `Watch + RTT` runs above are separate **`3.0 s`** windows. All hardware benchmarks were executed **read-only with motor PWM disabled**. The bundled zero-hardware Demo `.csrec` is **mathematically synthesized** (`50 Hz` fundamental `3.0 A` + `250 Hz` H5 `0.06 A`, theoretical `-33.98 dBc`). Multi-minute / 30-minute endurance runs are planned as follow-up benchmarks.

## Protocol Bandwidth Budget (`float32` channels)

| Preset | Bytes / frame | `10 kHz` | `20 kHz` | Fits Horco USB-FS (`560 KB/s`)? |
| --- | ---: | ---: | ---: | --- |
| **4CH JustFloat** (default) | `20 B` | `200 KB/s` | **`400 KB/s`** | **YES** (28% headroom) |
| **8CH JustFloat** (`CORTEXSCOPE_PRESET_8CH_10KHZ`) | `36 B` | **`360 KB/s`** | `720 KB/s` | `10 kHz`: **YES** / `20 kHz`: **NO** |
| **4CH `cortex_seq`** | `23 B` | `230 KB/s` | `460 KB/s` | **YES** (18% headroom) |
| **8CH `cortex_seq`** | `39 B` | `390 KB/s` | `780 KB/s` | `10 kHz`: **YES** / `20 kHz`: **NO** |

## Pure-Python Stream Decoder Microbenchmark (`benchmarks/bench_stream.py`)

Measured offline without `tracemalloc`:
- `cortex_seq`: **`971.9 kHz`** (`36.2 MB/s`)
- `justfloat`: **`1,459.8 kHz`** (`50.1 MB/s`)
