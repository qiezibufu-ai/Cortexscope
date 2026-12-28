# Changelog

All notable changes to **CortexScope Studio** are documented here.

## v3.4.10 — Codex Audit Remediation (Session Isolation, K-Way Replay, Exact FFT Harmonics & Data Integrity)
- **Recorder session isolation (`backend/recorder.py`)**: Replaced shared mutable queue/accumulators with immutable per-run `_RecordingSession` + `_SessionSink` wrappers; `on_watch`/`on_stream_batch` seal and non-blocking enqueue under a single session lock, and `stop()` drains accepted tails atomically before joining outside locks. Eliminates cross-session contamination and silent tail drops.
- **Multi-rate interleaving & k-way replay (`backend/recorder.py`, `backend/replay.py`)**: Added `50 ms` time-windowed chunk sealing in the recorder (checked even under continuous `20 kHz` RTT load) and single-pass CRC32 indexing + min-timestamp k-way merge replay across Watch, RTT, and Serial (keeps legacy un-interleaved `.csrec` files synchronized within `<= 50 ms`).
- **Exact FFT harmonic analysis (`frontend/src/plugins/fftSpectrum.ts`)**: Replaced integer-bin harmonic indexing with exact 2-bin Hann ratio interpolation and scalloping gain correction (`H5` on the bundled demo now reads `250.0 Hz / -34.0 dBc` at `4096`/`8192` points and `249.6 Hz / -34.0 dBc` at `1024` points). Added non-overlapping narrowband local-peak search, local SNR & resolution guards, optional manual `基频` (`f0`) input, and tightened gap detection (`1.85× avgStep`).
- **Strict integer & bitfield write validation (`backend/memory_packer.py`, `backend/watch_sampler.py`)**: Validated exact integer parsing (`int`, decimal/hex `str`, safe integral `float`), signed/unsigned bounds, `bool`, and bitfield offsets/widths before calling `write_memory()`, preserving `reqId` and eliminating silent wrap/truncation.
- **Atomic recording creation, symmetric mutex & exact `drop_gap` (`backend/recorder.py`, `backend/server.py`)**: Defaulted explicit recording creation to atomic `"xb"` (`overwrite=False`) to prevent silent truncation on duplicate/sanitized-collision names; shared `_activity_lock` + `is_busy()` so record→replay and replay→record are symmetrically blocked; bound `drop_gap` metadata to exact chronological enqueue points (including trailing gaps) and emitted `replay_gap` events during playback.
- **Protocol, caching & UI accuracy (`backend/drivers/rtt_stream.py`, `cmsis_dap.py`, `recorder.py`, `replay.py`, `TitleBar.ts`, `store.ts`)**:
  - JustFloat decoder holds oversized initial pre-sync frames for confirmation before emitting/locking and flags persistent mismatches.
  - Fixed-Fs timestamper tracks drift and emits throttled diagnostics when sustained mismatch exceeds `0.5%` and `0.25 s`.
  - CMSIS-DAP native RTT read path marks desync and re-reads target `RdOff` on partial pipeline errors without adding normal-path overhead.
  - Added `(path, size, mtime_ns)` inspection cache in `list_recordings()` and fallback channel-label inference on replay when headers lack auto-detected channels.
  - Updated `TitleBar.ts` RTT tooltip bandwidth to use measured `rxBps` (`KiB/s`) or protocol-aware frame size (`cortex_seq` `+7`, `custom_bin` `+3`, `justfloat` `+4`, text variable).
- **Docs**: Clarified solo `10.00 s` wall-clock (`10.16 s` nominal) vs `3.0 s` concurrent Watch rows, synthetic demo origin, and PWM-disabled benchmark scope in `docs/BENCHMARKS.md`.

## v3.4.9 — Raw Monitor Anti-Freeze Fix, Built-in User Guide & MIT `SEGGER_RTT.c/.h`
- **Fixed Raw Monitor freezing & WS slow-consumer disconnects under 20 kHz RTT streams**:
  - `backend/publisher.py`: capped `rtt_stream` preview buffer to `512 B` and throttled `rtt_stream` flushes to `10 Hz` (`serial` `2048 B` / `20 Hz`, `rtt_console` `4096 B` immediate) while keeping exact `rx_bytes` / `dropped_preview` counters and strict RX→TX chronological ordering.
  - `frontend/src/core/store.ts` & `frontend/src/plugins/rawMonitor.ts`: capped live DOM preview to `60` chunks / `12 KB` / `512 B` per chunk (full buffered bytes remain available for Copy/Export), throttled redraws to `150 ms`, added `WeakMap` formatted-string caching, and displayed an automatic throttle notice when high-speed preview is capped.
- **Built-in clean-room MIT `SEGGER_RTT.h` / `SEGGER_RTT.c`**:
  - Added dependency-free, commercial-friendly MIT-licensed `firmware_snippets/SEGGER_RTT.h` and `firmware_snippets/SEGGER_RTT.c` (portable Cortex-M `DMB` barrier for GCC/Clang/ArmCC/IAR, reverse-order magic write, Up/Down ring buffers) and exposed them locally via whitelisted `/firmware-snippets/<name>`.
- **Built-in offline User Guide (`HelpModal.ts`)**:
  - Added **「文档」** button in `TitleBar` and quick link on `#welcome`, covering quick start, SWD wiring & debugger modes, watch/SVD/filters, step-by-step `20 kHz` RTT setup, one-click copy/export of built-in MIT RTT source files, recording/replay, and plugin safety.

## v3.4.8 — Welcome 2×2 Grid Polish & Dual-Platform Release
- Aligned the 4 action buttons on `#welcome` (`无硬件体验 Demo`, `连接调试器`, `导入 ELF 镜像`, `添加示波器`) into a strict equal-sized 2×2 CSS Grid (`182 × 36 px` each at `1440×900`).
- Published Windows x64 (`setup.exe`, `.zip`) and Linux x86_64 (`.deb`, `.tar.gz`) dual-platform release packages with `SHA256SUMS.txt`.

## v3.4.7 — Launch Readiness, Licenses, Zero-Hardware Demo & Compliance
- **Open-source licensing & third-party compliance**:
  - Added root `LICENSE` (**Apache-2.0**, Copyright 2026 CrowieHuang `<qiezibufu@gmail.com>`).
  - Added MIT licenses (`firmware_snippets/LICENSE`, `plugin_sdk/LICENSE`) with SPDX headers so firmware headers and external plugins can be freely embedded in commercial projects.
  - Upgraded `THIRD_PARTY_LICENSES.md` with pinned xPack OpenOCD `v0.12.0-7` corresponding source links & GPLv2 Section 3 offer, `libusb-1.0` (`LGPL-2.1-or-later`) replaceability notice, PyInstaller bootloader exception, bundled Python/frontend dependencies, and SEGGER J-Link non-bundling clarification.
- **Built-in zero-hardware FOC Demo (`backend/demo_assets/demo_foc_20khz.csrec`)**:
  - Generated deterministic CRC32-verified 1.0 s interleaved demo recording (`4ch 20 kHz FOC RTT + 200 Hz Watch`, 50 Hz fundamental + 5th harmonic for FFT).
  - Added seamless monotonic looping (`loop=True`, `demo=True`) to `RecordingReplayer` and `bundled_demo_path()`.
  - Added **「▶ 无硬件体验 Demo」** primary CTA on `#welcome` (auto-opens 3-panel Oscilloscope + FOC Vector + FFT preset) and inside the Recording Manager dialog, plus `DEMO` indicator and one-click stop in `TitleBar`.
- **Firmware preset alignment (`firmware_snippets/cortexscope_foc_rtt.h`)**:
  - Defaulted to **`4CH @ 20 kHz`** (`400 KB/s`, `16384 B` buffer, auto-detected label `"ia,ib,ic,theta_e"`) with `cortexscope_foc_send4(...)`, plus opt-in `CORTEXSCOPE_PRESET_8CH_10KHZ` (`360 KB/s`).
- **Security & packaging fixes**:
  - Removed unnecessary `Access-Control-Allow-Origin: *` from `/user-plugins/` handler; redacted `token=` in non-headless console logs (`_redact_ui_url`).
  - Added explicit JS code-execution risk confirmation modal before importing external `.js/.mjs` plugins.
  - Updated `packaging/linux/install.sh` to rewrite `Exec=${LAUNCHER}` inside the installed `.desktop` file so menu launch works even when `~/.local/bin` is omitted from desktop `PATH`.
  - Bundled `LICENSE`, `CHANGELOG.md`, `THIRD_PARTY_LICENSES.md`, `firmware_snippets/`, `plugin_sdk/`, and `demo_assets/` in `build_dist.py`.
- **Docs & metadata**:
  - Rewrote `README.md` as a concise product landing page with real screenshot, split full history into `CHANGELOG.md`, and added `docs/BENCHMARKS.md`.
  - Updated package maintainer metadata (`CrowieHuang <qiezibufu@gmail.com>`) and added subtle `CrowieHuang & Antigravity` Easter eggs (`--version`/`--about`, 5-click `#brand` Credits modal, DevTools console signature, HTML/SVG metadata, `.csrec` demo header).

## v3.4.6 — `libusb_transfer` Pooling, On-Demand Raw Preview, GPU Drag & Linux Chromium `--app`
- Pooled and reused `libusb_transfer`, `ctypes` buffers, and callback closures in `CMSISDAPv2Client` (safe cancel drop without UAF); reused `_sync_cmd()` RX buffer.
- Tuned `CMSISDAPNativeRTTStreamSource` default `read_chunk_bytes` from `8192` → `4096` for tighter `RdOff` commits and ring headroom.
- Verified on Ubuntu 26.04 + Horco CMSIS-DAP v2 + STM32F411CE (`12 MHz SWD`): 10 s solo `20 kHz` RTT 1-core Python CPU dropped from `~57.3%` → **`47.0%`** (`0` drop, `0` mismatch, `0` phase jumps across `203,287` frames); `16 KB` sustained `560.2 KB/s`; `128 KB` scan `58.9 ms`.
- Added on-demand `raw_preview_enabled` / `set_raw_preview` gating so `raw_data` Base64 frames are only buffered/emitted when Raw Monitor is visible (byte counters remain exact).
- Added zero-formula `sampleRow()` fast path, GPU `transform: translate3d` + `rAF` panel drag with cached snap rects, `rAF`-coalesced `ResizeObserver`, `alpha: false` canvases, Linux WebKit2GTK `DPR = 1` cap, and `oscilloscope.ts` DOM write caching.
- Added Linux Chromium `--app` standalone desktop shell auto-discovery (Chrome / Chromium / Edge / Brave) with `--webkit` / `--chromium` / `CORTEXSCOPE_SHELL` overrides and automatic GTK/WebKit2GTK fallback.

## v3.4.5 — Intel/AMD Mesa Wayland GPU DMA-BUF & Canvas/DOM Hot Path
- Restricted `WEBKIT_DISABLE_DMABUF_RENDERER=1` in `backend/main.py` (`_should_disable_webkit_dmabuf()`) to proprietary NVIDIA Wayland only, restoring hardware GPU DMA-BUF compositing on Intel Iris Xe / AMD Mesa Wayland (`3200x2000 @ 90 Hz`).
- Batched `grid()` into 2 draw calls (`common.ts`), capped HiDPI DPR at `2`, added `transform: translateZ(0)` GPU compositing layer (`app.css`), and cached oscilloscope timeline/trigger DOM writes (`oscilloscope.ts`).

## v3.4.4 — Ubuntu 24.04 → 26.04 Shared-Lib ABI Portability
- Pruned host-ABI-sensitive system libraries and GTK runtime dirs (`gi_typelibs/`, `gio_modules/`, `lib/gdk-pixbuf/`, `share/`) from PyInstaller `_internal/` (`build_dist.py`), preserving `libpython*.so*` and `*.cpython-*.so`.
- Cleared PyInstaller `_MEIPASS` GTK/GIO env overrides at runtime on frozen Linux (`_sanitize_frozen_linux_gtk_env()`).
- Cut Linux release archive size from `39.15 MB` → `17.70 MB` (`.deb`: `32.02 MB` → `15.89 MB`).

## v3.4.3 — LF Line Endings Fix for Windows CI
- Enforced `packaging/linux/*.py text eol=lf` in `.gitattributes`, resolving `windows-latest` `core.autocrlf=true` failures.

## v3.4.2 — Node 20 Contract Tests, Linux SVD Pack Test & CI Node 24
- Added `esbuild` / `typescript` fallback transpilation for Node 20 in `tests/test_contract.py`.
- Branched `test_discover_svd_keil_pack_layout` for Linux `~/.cache/arm/packs`.
- Upgraded CI/Release workflows to `node-version: '24'` and installed `libusb-1.0-0` on Linux CI.

## v3.4.1 — Ubuntu 26.04 Porting Readiness
- Improved Linux `libusb-1.0` discovery (prefer bundled OpenOCD's `libusb-1.0.so.0`, fallback to `find_library` / soname `dlopen`).
- Added `packaging/linux/setup_ubuntu.sh`, `packaging/linux/linux_doctor.py`, expanded udev rules (Horco, HSLink, CherryDAP, CH340/CH343/FTDI/CP210x), `.sha256` sidecars, and `.deb` `libusb-1.0-0` dependency.

## v3.4.0 — Native `CMSIS-DAP v2` (`libusb-1.0`) SWD & RTT Engine
- Added `backend/drivers/cmsis_dap.py` (`cmsis_dap_native`): cross-platform async pipelined Bulk USB driver supporting 64 B / 512 B probes (DAPLink v2 / Horco / CherryDAP / HSLink / Debugprobe / WCH-Link) with no OpenOCD required.
- Added `backend/drivers/cmsis_dap_rtt.py` (`dap_rtt_native`): pipelined `RdOff` + `WrOff` RTT reader sharing `io_lock` with `WatchSampler`.
- Achieved `502.5 KB/s` peak on Windows Horco CMSIS-DAP v2 + STM32F411CE (`20 kHz` 4ch `justfloat` + `200 Hz` Watch, `0` drop).

## v3.3.8 — Custom JetBrains ComboBox
- Replaced native Chromium `<datalist>` inputs (`J-Link 设备`, `SWD kHz`, `波特率`) with custom theme-aware ComboBox popovers.

## v3.3.7 — FOC Vector Smooth Playhead & Directional Trail
- Added zero-interpolation smooth playhead (`平滑 / 直通`), time-window comet trail (`10/15/25/50 ms`), and same-source `θe` auto-binding fix.

## v3.3.6 — Card-Based Driver-Aware Sidebar
- Refactored connection sidebar into `SWD 调试器`, `OpenOCD 本地服务`, `RTT 实时传输`, and `串口 COM` cards with driver-aware collapsing and TitleBar bandwidth/drop tooltips.

## v3.3.5 — J-Link V9.70 Hardware Acceptance
- Fixed `JLinkDLLClient.scan_rtt()` polling wait race, bumped `JLinkNativeRTTStreamSource` read chunk to `16384 B` (`20 kHz` 4ch + `200 Hz` Watch, `0` drop), and wired native `Reset`/`Go`.

## v3.3.4 — Dual-Window DPLL & High-Speed Serial Presets
- Upgraded `_ChunkTimestamper` to dual-window low-pass crystal DPLL (`±0.15%` steady-state trim), fixed fixed-`Fs` backlog recovery and exclusive RTT poll plan clamping, and added `1.5M–6M` serial baud presets.

## v3.3.3 — Live Tuner Type Awareness & Toast Dedup
- Added integer/float/bool/bitfield range & step auto-detection (`tunerRange.ts`) and deduplicated `ModalToast` notifications.

## v3.3.2 — Hotfix: TitleBar HTML Alignment
- Fixed stray text nodes after `<title>` in `frontend/index.html` and undefined `--jb-red-text` CSS variable.

## v3.3.1 — Codex Final Audit & E2E Regression Fixes
- Replay/live atomic mutual exclusion, J-Link `JLINK_RTTERMINAL_*` ABI fix, recorder stop/start generation guard & schema locking, replay backpressure, ownership detection fixes, and J-Link `19021` Ch0 terminal entry.

## v3.3.0 — Phase 4: High-Speed Decoder & Cached Two-Phase ELF Parser
- Cursor-based decoding (`cortex_seq` 971.9 kHz / `justfloat` 1,459.8 kHz pure Python without `tracemalloc`), cached `Struct` packing, and LRU-cached two-phase `symtab` + cancellable DWARF parser.

## v3.2.0 — Phase 3: J-Link `19021` Coexistence & Native DLL RTT
- Added `JLinkRttTcpStreamSource` (`19021`), J-Link `RTTERMINAL` native support, and hardened Telnet/GDB RSP fallback drivers.

## v3.1.0 — Phase 2: CRC32 `.csrec` Continuous Recorder & Offline Replay
- Added `backend/recorder.py` and `backend/replay.py` with `SampleSink` fan-out, crash-safe CRC32 truncation recovery, `1×`/max-speed replay, and recording manager UI.

## v3.0.0 — Phase 1: Modular Session Engine & Ownership Modes
- Split monolithic `server.py` into `session.py`, `watch_sampler.py`, `stream_session.py`, `publisher.py`, `workspace_service.py`, `plugin_service.py`.
- Added `managed`, `external`, and `stream_only` probe ownership modes and timeout-isolated concurrent WS broadcast.

## v2.11.0 — Phase 0: Contract Tests, Poll Planner & Rotating Logs
- Added Node cross-language `wsClient.ts` contract tests, bandwidth-aware `compute_rtt_poll_plan()`, serial diagnostics, `logging_setup.py`, and `benchmarks/bench_stream.py`.

## v2.10.0 — Multi-Vendor Cortex-M & 4 Themes
- Added 7 built-in OpenOCD target scripts (`GD32`, `AT32`, `APM32/MM32`, generic Cortex-M) and 4 synced themes (`Dark`, `Light`, `Darcula`, `Nord`) with Windows DWM titlebar sync.

## v2.9.2 — Animated Drawers, Popover Tooltips & Clear All
- Added animated sidebar/drawer transitions, `#jb-tip` hover detail popovers, and one-click clear-all workspace plugins.

## v2.9.1 — Auto-Tile on Close, Snap Fix & Codex Full-Repo Review
- Auto-retile remaining windows on close, fixed drag-out/top-snap, and landed 20+ Codex CLI audit fixes.

## v2.9.0 — Independent Serial COM & Raw Monitor Dashboard
- Decoupled Serial COM (`0x03`, `COM*`) from RTT and added pinned `Raw Monitor` plugin with interactive TX (`send_raw`).

## v2.8.0 — Zero-Compile External Runtime Plugin System
- Added hot-reloaded ESM plugins under `~/.cortexscope/plugins/`, `plugin_sdk/`, error isolation, `iconSvg` filtering, and AI prompt helper.

## v2.7.1 — New Brand Logo & Multi-Size Icons
- Added JetBrains-style vector icon (`assets/icon.svg`), transparent `icon.png`, and 7-size `icon.ico`.

## v2.7.0 — Bundled xPack OpenOCD `v0.12.0-7`
- Bundled verified xPack OpenOCD `v0.12.0-7` in Windows and Linux releases with explicit `-s <scripts>` and source badge.

## v2.6.0 – v2.6.1 — Linux Port & Automated GitHub Releases
- Added GTK/WebKit2GTK Linux shell compatibility, cross-platform path parsing, Inno Setup/deb/tar.gz packaging, and GitHub Actions CI + Release.

## v2.3.0 – v2.5.0 — Audit Fixes, Window Snap, PLL & Data Processing
- Stateful filter/math pipeline (`lpf`, `lpf_hz`, `hpf`, `ma`, `median`, `diff`, `integ`, `rms`), Windows 11-style window snapping, hardware reset auto-recovery, timeline drag, sliding-window PLL, and workspace import/export.
