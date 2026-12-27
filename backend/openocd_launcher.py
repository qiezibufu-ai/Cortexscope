"""Auto-discovery and managed lifecycle launcher for OpenOCD (STM32 + DAPLink/ST-Link)."""

from __future__ import annotations

import atexit
import glob
import inspect
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional

USER_TARGETS_DIR = Path.home() / ".cortexscope" / "targets"

_PROBE_LOST_SUBSTRINGS = (
    "libusb_error_no_device",
    "unable to open cmsis-dap",
    "unable to find a matching cmsis-dap",
    "cmsis-dap command",
    "cmsis-dap: read error",
    "hid_write",
    "hid_read",
    "stlink_usb_xfer_rw",
    "stlink_usb_open",
    "failed to connect to adapter",
    "error: open failed",
    "jtag status contains invalid mode value",
)


def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.05):
            return True
    except OSError:
        return False


def _is_usable_exe(path: Optional[str]) -> bool:
    return bool(path and os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)))


def discover_bundled_openocd() -> Optional[str]:
    """Return path to OpenOCD bundled beside CortexScope (frozen or dev checkout)."""
    exe_name = "openocd.exe" if os.name == "nt" else "openocd"
    candidates: List[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "openocd" / "bin" / exe_name)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "openocd" / "bin" / exe_name)
    candidates.append(Path(__file__).resolve().parent.parent / "openocd" / "bin" / exe_name)
    for c in candidates:
        s = str(c)
        if _is_usable_exe(s):
            return s
    return None


def discover_openocd_with_source() -> tuple[Optional[str], str]:
    """Locate OpenOCD and report source: 'env' | 'bundled' | 'system' | 'missing'."""
    env_override = os.environ.get("CORTEXSCOPE_OPENOCD_PATH", "").strip()
    if env_override:
        expanded = os.path.expanduser(os.path.expandvars(env_override))
        if _is_usable_exe(expanded):
            return expanded, "env"

    bundled = discover_bundled_openocd()
    if bundled:
        return bundled, "bundled"

    found = shutil.which("openocd")
    if found and _is_usable_exe(found):
        return found, "system"

    if os.name == "nt":
        patterns = [
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\xpack-dev-tools.openocd*\*\bin\openocd.exe",
            r"C:\ST\STM32CubeCLT_*\**\openocd.exe",
            r"C:\openocd\bin\openocd.exe",
        ]
    else:
        home = str(Path.home())
        patterns = [
            "/usr/bin/openocd",
            "/usr/local/bin/openocd",
            "/opt/st/stm32cubeclt_*/**/openocd",
            "/opt/xpack-openocd*/**/bin/openocd",
            "/opt/openocd/bin/openocd",
            f"{home}/.local/bin/openocd",
            f"{home}/.local/share/xpack-openocd*/**/bin/openocd",
        ]
    for pat in patterns:
        expanded = os.path.expandvars(os.path.expanduser(pat))
        for p in sorted(glob.glob(expanded, recursive=True), reverse=True):
            if _is_usable_exe(p):
                return p, "system"
    return None, "missing"


def discover_openocd() -> Optional[str]:
    return discover_openocd_with_source()[0]


def discover_openocd_scripts(openocd_exe: Optional[str]) -> Optional[Path]:
    candidates: List[Path] = []
    if openocd_exe:
        exe_path = Path(openocd_exe).resolve()
        candidates += [
            exe_path.parent.parent / "openocd" / "scripts",
            exe_path.parent.parent / "share" / "openocd" / "scripts",
            exe_path.parent / "scripts",
        ]
    if os.name != "nt":
        candidates += [
            Path("/usr/share/openocd/scripts"),
            Path("/usr/local/share/openocd/scripts"),
        ]
    for c in candidates:
        if c.is_dir():
            return c
    return None


def discover_builtin_targets_dir() -> Optional[Path]:
    """Return path to built-in multi-vendor Cortex-M OpenOCD target configs."""
    candidates: List[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "targets")
        candidates.append(Path(sys.executable).resolve().parent / "targets")
    candidates.append(Path(__file__).resolve().parent / "targets")
    for c in candidates:
        if c.is_dir():
            return c
    return None


def _classify_openocd_target(rel_posix: str) -> Optional[str]:
    """Classify an OpenOCD target/*.cfg relative path into a Cortex-M vendor group, or None to exclude."""
    stem = rel_posix[:-4] if rel_posix.lower().endswith(".cfg") else rel_posix
    low = stem.lower()
    base = low.rsplit("/", 1)[-1]
    if base.endswith("_common") or base in ("swj-dp", "vd_cortex_m", "gd32vf103", "at32ap7000"):
        return None
    if base.startswith("stm32"):
        return "STMicroelectronics (STM32)"
    if base.startswith("gd32"):
        return "GigaDevice (GD32)"
    if low.startswith("artery/") or base.startswith("at32"):
        return "Artery (AT32)"
    if base.startswith(("nrf51", "nrf52", "nrf53", "nrf91")):
        return "Nordic (nRF)"
    if base in ("rp2040", "rp2350"):
        return "Raspberry Pi (RP2xxx)"
    if base.startswith(("lpc8", "lpc11", "lpc12", "lpc13", "lpc17", "lpc18", "lpc40", "lpc43")) or base in ("klx", "kx", "ke0x", "imxrt"):
        return "NXP (LPC / Kinetis / i.MX RT)"
    if base.startswith(("at91sam3", "at91sam4", "at91samd", "at91samg", "atsame5", "atsaml1", "atsamv")):
        return "Microchip / Atmel (SAM)"
    if base.startswith(("ti_mspm0", "ti_msp432", "ti_cc13", "ti_cc26", "ti_cc32")):
        return "TI (MSPM0 / MSP432 / CC)"
    if base.startswith(("xmc1", "xmc4", "psoc4", "psoc5lp", "psoc6")):
        return "Infineon / Cypress"
    if base in ("efm32", "numicro", "numicro_m4") or base.startswith("max326"):
        return "其他 Cortex-M"
    return None


_VENDOR_ORDER = (
    "STMicroelectronics (STM32)",
    "GigaDevice (GD32)",
    "Artery (AT32)",
    "国产 / 通用 Cortex-M",
    "Nordic (nRF)",
    "Raspberry Pi (RP2xxx)",
    "NXP (LPC / Kinetis / i.MX RT)",
    "Microchip / Atmel (SAM)",
    "TI (MSPM0 / MSP432 / CC)",
    "Infineon / Cypress",
    "其他 Cortex-M",
    "自定义目标",
)

_BUILTIN_TARGET_META: Dict[str, tuple[str, str]] = {
    "gd32f1x": ("GigaDevice (GD32)", "gd32f1x · F10x / F20x"),
    "gd32f3x": ("GigaDevice (GD32)", "gd32f3x · F30x / F3x0"),
    "gd32f4x": ("GigaDevice (GD32)", "gd32f4x · F4xx"),
    "gd32e5x": ("GigaDevice (GD32)", "gd32e5x · E5xx / G5xx"),
    "at32f4xx": ("Artery (AT32)", "at32f4xx · F403A–F437"),
    "cortex_m_generic": ("国产 / 通用 Cortex-M", "cortex_m_generic · 通用 RAM/RTT"),
    "apm32_mm32": ("国产 / 通用 Cortex-M", "apm32_mm32 · APM32 / MM32 / HK32 / HC32"),
}


def list_targets(openocd_exe: Optional[str] = None) -> List[Dict[str, str]]:
    """List multi-vendor Cortex-M targets grouped cleanly for UI selection."""
    entries: Dict[str, Dict[str, str]] = {}

    builtin_dir = discover_builtin_targets_dir()
    if builtin_dir is not None:
        for p in sorted(builtin_dir.glob("*.cfg")):
            tid = p.stem
            vendor, label = _BUILTIN_TARGET_META.get(tid, ("国产 / 通用 Cortex-M", tid))
            entries[tid] = {"id": tid, "vendor": vendor, "label": label, "source": "builtin"}

    exe = openocd_exe or discover_openocd()
    scripts = discover_openocd_scripts(exe)
    if scripts is not None and (scripts / "target").is_dir():
        target_root = scripts / "target"
        for p in sorted(target_root.rglob("*.cfg")):
            rel = p.relative_to(target_root).as_posix()
            vendor = _classify_openocd_target(rel)
            if not vendor:
                continue
            tid = rel[:-4]
            if tid not in entries:
                label = tid.rsplit("/", 1)[-1] if "/" in tid else tid
                entries[tid] = {"id": tid, "vendor": vendor, "label": label, "source": "openocd"}
    else:
        for tid in ("stm32f1x", "stm32f4x", "stm32g4x", "stm32h7x"):
            entries.setdefault(tid, {"id": tid, "vendor": "STMicroelectronics (STM32)", "label": tid, "source": "openocd"})

    if USER_TARGETS_DIR.is_dir():
        for p in sorted(USER_TARGETS_DIR.glob("*.cfg")):
            if p.name.startswith("."):
                continue
            tid = f"user/{p.stem}"
            entries[tid] = {"id": tid, "vendor": "自定义目标", "label": p.stem, "source": "user"}

    rank = {v: i for i, v in enumerate(_VENDOR_ORDER)}
    return sorted(
        entries.values(),
        key=lambda e: (rank.get(e["vendor"], len(_VENDOR_ORDER)), e["label"].lower()),
    )


def list_stm32_targets(openocd_exe: Optional[str] = None) -> List[str]:
    exe = openocd_exe or discover_openocd()
    scripts = discover_openocd_scripts(exe)
    if not scripts:
        return ["stm32f1x", "stm32f4x", "stm32g4x", "stm32h7x"]
    targets = sorted(p.stem for p in (scripts / "target").glob("stm32*.cfg"))
    return targets or ["stm32f1x", "stm32f4x", "stm32g4x", "stm32h7x"]


def _resolve_target_args(target: str) -> tuple[List[str], Optional[str]]:
    """Safely resolve a target id into extra OpenOCD `-s`/`-f` args, or return an error message."""
    raw = str(target or "").strip().replace("\\", "/")
    if not raw or ".." in raw.split("/") or raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        return [], f"无效的目标名称：{target}"
    cfg_rel = raw if raw.lower().endswith(".cfg") else f"{raw}.cfg"

    if cfg_rel.startswith("user/"):
        name = cfg_rel[5:]
        if not name or "/" in name or name.startswith("."):
            return [], f"无效的自定义目标：{target}"
        root = USER_TARGETS_DIR.resolve()
        candidate = root / name
        if candidate.parent != root or not candidate.is_file():
            return [], f"未找到自定义目标脚本：{candidate}"
        return ["-s", str(root), "-f", name], None

    if "/" not in cfg_rel:
        if USER_TARGETS_DIR.is_dir():
            user_cand = USER_TARGETS_DIR.resolve() / cfg_rel
            if user_cand.is_file():
                return ["-s", str(USER_TARGETS_DIR.resolve()), "-f", cfg_rel], None
        builtin_dir = discover_builtin_targets_dir()
        if builtin_dir is not None:
            b_cand = builtin_dir.resolve() / cfg_rel
            if b_cand.is_file():
                return ["-s", str(builtin_dir.resolve()), "-f", cfg_rel], None

    return ["-f", f"target/{cfg_rel}"], None


class OpenOCDLauncher:
    """Starts/stops a managed OpenOCD subprocess and streams logs via callback."""

    def __init__(
        self,
        on_log: Optional[Callable[[str, str], None]] = None,
        on_exit: Optional[Callable[..., None]] = None,
    ):
        self.on_log = on_log
        self.on_exit = on_exit
        self._proc: Optional[subprocess.Popen[str]] = None
        self._log_thread: Optional[threading.Thread] = None
        self._last_cmd: str = ""
        self._last_tcl_port: int = 6666
        self._last_telnet_port: int = 0
        self._last_gdb_port: int = 0
        self._stopping = False
        self._probe_lost = False
        self.last_exit_reason: str = ""
        self._recent_errors: Deque[str] = deque(maxlen=8)
        self._probe_error_times: Deque[float] = deque(maxlen=8)
        atexit.register(self.stop)

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self.running and self._proc is not None else None

    @property
    def last_command(self) -> str:
        return self._last_cmd

    def _emit(self, level: str, text: str) -> None:
        if self.on_log is not None:
            self.on_log(level, text)

    def _invoke_on_exit(self, rc: int, reason: str) -> None:
        if self.on_exit is None:
            return
        try:
            sig = inspect.signature(self.on_exit)
            positional = [
                p for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
            if has_varargs or len(positional) >= 2:
                self.on_exit(rc, reason)
            else:
                self.on_exit(rc)
        except (ValueError, TypeError):
            self.on_exit(rc)

    def start(
        self,
        interface: str = "cmsis-dap",
        target: str = "stm32f4x",
        speed_khz: int = 4000,
        tcl_port: int = 6666,
        telnet_port: int = 4444,
        gdb_port: int = 3333,
        enable_rtt: bool = False,
        rtt_port: int = 9090,
        rtt_ram_start: str = "0x20000000",
        rtt_ram_size: str = "0x20000",
        rtt_channel: int = 0,
        rtt_polling_interval_ms: int = 2,
    ) -> dict:
        self.stop()
        self._last_tcl_port = int(tcl_port)
        self._last_telnet_port = int(telnet_port)
        self._last_gdb_port = int(gdb_port)
        self._probe_lost = False
        self._probe_error_times.clear()
        self.last_exit_reason = ""
        if _is_port_open(int(tcl_port)):
            return {
                "running": False,
                "error": f"TCL 端口 {tcl_port} 已被其他进程占用，请先关闭冲突的 OpenOCD。",
            }
        exe = discover_openocd()
        if not exe:
            msg = (
                "未找到 OpenOCD（请确认内置 openocd/ 目录完整、设置 CORTEXSCOPE_OPENOCD_PATH，或安装 xPack OpenOCD）。"
                if os.name == "nt"
                else "未找到 OpenOCD（请确认内置 openocd/ 目录完整、设置 CORTEXSCOPE_OPENOCD_PATH，或通过 apt/dnf/pacman 安装 openocd）。"
            )
            return {"running": False, "error": msg}

        interface_cfg_map = {
            "cmsis-dap": "interface/cmsis-dap.cfg",
            "daplink": "interface/cmsis-dap.cfg",
            "stlink": "interface/stlink.cfg",
            "jlink": "interface/jlink.cfg",
        }
        iface_cfg = interface_cfg_map.get(interface.lower(), "interface/cmsis-dap.cfg")
        target_args, target_err = _resolve_target_args(target)
        if target_err:
            return {"running": False, "error": target_err}
        scripts = discover_openocd_scripts(exe)

        cmd = [exe]
        if scripts is not None:
            cmd += ["-s", str(scripts)]
        cmd += [
            "-f", iface_cfg,
            "-c", "transport select swd",
            *target_args,
            "-c", f"adapter speed {int(speed_khz)}",
            "-c", f"tcl port {int(tcl_port)}",
            "-c", f"telnet port {int(telnet_port)}",
            "-c", f"gdb port {int(gdb_port)}",
        ]
        if enable_rtt:
            ram_start_int = int(rtt_ram_start, 0)
            ram_size_int = int(rtt_ram_size, 0)
            poll_ms = max(1, int(rtt_polling_interval_ms))
            cmd += [
                "-c", "init",
                "-c", f'rtt setup 0x{ram_start_int:08X} 0x{ram_size_int:X} "SEGGER RTT"',
                "-c", f"rtt polling_interval {poll_ms}",
                "-c", "rtt start",
                "-c", f"rtt server start {int(rtt_port)} {int(rtt_channel)}",
            ]

        self._last_cmd = " ".join(cmd)
        self._stopping = False
        self._recent_errors.clear()
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except OSError as exc:
            return {"running": False, "error": f"Failed to launch OpenOCD: {exc}"}

        self._proc = proc
        self._emit("info", f"Launched: {self._last_cmd}")
        self._log_thread = threading.Thread(
            target=self._pump_output,
            args=(proc,),
            daemon=True,
            name="CortexScope-OpenOCD-Log",
        )
        self._log_thread.start()

        # Wait up to 3.5s for TCL port to start accepting connections (or detect immediate crash)
        deadline = time.perf_counter() + 3.5
        while time.perf_counter() < deadline:
            rc = proc.poll()
            if rc is not None:
                if self._proc is proc:
                    self._proc = None
                err_msg = self._recent_errors[-1] if self._recent_errors else f"OpenOCD exited immediately (code {rc})."
                return {"running": False, "exit_code": rc, "error": err_msg}
            if _is_port_open(int(tcl_port)):
                time.sleep(0.12)
                rc_after = proc.poll()
                if rc_after is not None:
                    if self._proc is proc:
                        self._proc = None
                    err_msg = self._recent_errors[-1] if self._recent_errors else f"OpenOCD exited immediately (code {rc_after})."
                    return {"running": False, "exit_code": rc_after, "error": err_msg}
                return {"running": True, "pid": proc.pid, "command": self._last_cmd}
            time.sleep(0.05)

        rc = proc.poll()
        if rc is not None:
            if self._proc is proc:
                self._proc = None
            err_msg = self._recent_errors[-1] if self._recent_errors else f"OpenOCD exited immediately (code {rc})."
            return {"running": False, "exit_code": rc, "error": err_msg}
        self.stop()
        return {"running": False, "error": f"OpenOCD 启动超时：TCL 端口 {tcl_port} 未就绪。"}

    def _pump_output(self, proc: subprocess.Popen[str]) -> None:
        if proc.stdout is not None:
            for line in proc.stdout:
                text = line.rstrip()
                if not text:
                    continue
                low = text.lower()
                level = "error" if "error" in low else ("warn" if "warn" in low else "info")
                if level == "error":
                    self._recent_errors.append(text)
                self._emit(level, text)

                if not self._stopping and self._proc is proc and not self._probe_lost:
                    is_fatal_match = any(sig in low for sig in _PROBE_LOST_SUBSTRINGS)
                    is_burst_match = False
                    if level == "error" and any(k in low for k in ("libusb", "cmsis-dap", "stlink")):
                        now = time.perf_counter()
                        self._probe_error_times.append(now)
                        while self._probe_error_times and (now - self._probe_error_times[0]) > 2.0:
                            self._probe_error_times.popleft()
                        if len(self._probe_error_times) >= 3:
                            is_burst_match = True
                    if is_fatal_match or is_burst_match:
                        self._probe_lost = True
                        self._emit("error", "[Recovery] 检测到调试器 USB 连接断开，正在自动清理失效的 OpenOCD 进程…")
                        try:
                            proc.kill()
                        except OSError:
                            pass
        rc = proc.wait()
        unexpected = False
        reason = "probe_disconnected" if self._probe_lost else "exited"
        if self._proc is proc:
            self._proc = None
            unexpected = not self._stopping
        if unexpected:
            self.last_exit_reason = reason
            self._emit("error" if rc != 0 else "info", f"OpenOCD exited (code {rc}, reason={reason}).")
            self._invoke_on_exit(rc, reason)

    def stop(self) -> None:
        self._stopping = True
        proc = self._proc
        self._proc = None
        had_proc = proc is not None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=0.6)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            self._emit("info", "OpenOCD process stopped.")
        if had_proc and self._last_tcl_port > 0:
            deadline = time.perf_counter() + 1.2
            while time.perf_counter() < deadline:
                if not _is_port_open(self._last_tcl_port):
                    break
                time.sleep(0.05)
