# Third-Party Licenses & Notices

CortexScope Studio (`GPL-3.0-or-later` for the main application; `MIT` for `firmware_snippets/` and `plugin_sdk/`) distributes or dynamically integrates the following third-party components.

## 1. xPack OpenOCD (`v0.12.0-7`) — Bundled Subprocess

- **Upstream project (OpenOCD)**: https://openocd.org/
- **Packaging distribution (xPack OpenOCD)**: https://github.com/xpack-dev-tools/openocd-xpack
- **Pinned release tag**: https://github.com/xpack-dev-tools/openocd-xpack/releases/tag/v0.12.0-7
- **Corresponding source archive**: https://github.com/xpack-dev-tools/openocd-xpack/archive/refs/tags/v0.12.0-7.tar.gz
- **License**: GNU General Public License v2.0 or later (`GPL-2.0-or-later`)
- **Bundled location**: `openocd/` alongside the CortexScope Studio executable
- **Complete license texts & component notices**: See `openocd/distro-info/licenses/` in the distributed archive or installation directory.

OpenOCD is launched strictly as a **separate external subprocess** via its CLI and TCL RPC interface (`127.0.0.1:6666`). It is not statically or dynamically linked into CortexScope Studio.

Users may override the bundled OpenOCD executable at any time by setting the `CORTEXSCOPE_OPENOCD_PATH` environment variable to point to another `openocd` binary.

**GPLv2 Section 3 Source Offer**: In addition to the upstream corresponding source links above, anyone who receives a CortexScope Studio binary distribution containing xPack OpenOCD `v0.12.0-7` may request the matching corresponding source materials via GitHub Issues or by contacting `CrowieHuang <qiezibufu@gmail.com>`.

## 2. `libusb-1.0` — Dynamically Loaded Runtime Library

- **Upstream project**: https://github.com/libusb/libusb
- **License**: GNU Lesser General Public License v2.1 or later (`LGPL-2.1-or-later`)
- **Usage**: Loaded dynamically at runtime via `ctypes.CDLL` in `backend/drivers/cmsis_dap.py` for native CMSIS-DAP v2 Bulk USB access.
  - On **Windows**, `openocd/bin/libusb-1.0.dll` (unmodified, distributed as part of xPack OpenOCD `v0.12.0-7`) is dynamically loaded.
  - On **Linux**, the system `libusb-1.0.so.0` (or the unmodified library bundled with xPack OpenOCD at `openocd/libexec/libusb-1.0.so.0`) is dynamically loaded.
- **User replaceability**: Because `libusb-1.0` is loaded dynamically by shared library path, users may freely replace `libusb-1.0.dll` / `libusb-1.0.so.0` with a compatible ABI version in place.
- **Corresponding source**: Available from https://github.com/libusb/libusb and the xPack OpenOCD `v0.12.0-7` source archive above.

## 3. Bundled Python & Frontend Runtime Dependencies

| Component | License | Role |
| --- | --- | --- |
| CPython | `PSF-2.0` | Bundled Python interpreter (PyInstaller `--onedir`) |
| PyInstaller | `GPL-2.0-or-later` with bootloader exception | Application bundler (official bootloader exception permits bundling non-GPL applications: https://pyinstaller.org/en/stable/license.html) |
| `websockets` | `BSD-3-Clause` | Local WebSocket telemetry server |
| `pyelftools` | `Unlicense` (Public Domain) | ELF / DWARF symbol parsing |
| `pyserial` | `BSD-3-Clause` | Serial COM transport |
| `pywebview` | `BSD-3-Clause` | Desktop WebView shell wrapper |
| `lucide` | `ISC` | Frontend vector icon set |

## 4. Optional User-Installed Proprietary Libraries

- **SEGGER J-Link (`JLink_x64.dll` / `libjlinkarm.so`)**: **NOT bundled** with CortexScope Studio. If installed separately by the user, CortexScope Studio may dynamically load it from the user's official SEGGER installation subject to SEGGER's own license terms.

**GPLv3 Section 7 Additional Permission**: As an additional permission under Section 7 of the GNU General Public License, version 3 (or any later version), the copyright holder grants you permission to combine or dynamically link the main CortexScope Studio application with optional, separately installed third-party debug probe vendor libraries (such as SEGGER J-Link `JLink_x64.dll` / `libjlinkarm.so`) solely for the purpose of communicating with debug probe hardware, provided that such proprietary libraries are not bundled with or distributed as part of CortexScope Studio.

## 5. Maintainer & Contact

- **CortexScope Studio**: Copyright 2026 **CrowieHuang** (`qiezibufu@gmail.com`)
- **Co-crafted with**: **Antigravity**
