"""64-bit aware Segger J-Link Native DLL driver with optional RTT & register support."""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import os
import sys
import time
from typing import Any, Dict, List, Optional

from .base import BaseDebuggerClient, DebuggerCapabilities

JLINKARM_RTTERMINAL_CMD_START = 0
JLINKARM_RTTERMINAL_CMD_STOP = 1
JLINKARM_RTTERMINAL_CMD_GETDESC = 2
JLINKARM_RTTERMINAL_CMD_GETNUMBUF = 3
JLINKARM_RTTERMINAL_DIR_UP = 0
JLINKARM_RTTERMINAL_DIR_DOWN = 1

_CORTEX_M_REG_NAMES = (
    "R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7",
    "R8", "R9", "R10", "R11", "R12", "SP", "LR", "PC", "xPSR",
)


class _JLinkRttDesc(ctypes.Structure):
    _fields_ = [
        ("BufferIndex", ctypes.c_int),
        ("Direction", ctypes.c_uint32),
        ("acName", ctypes.c_char * 32),
        ("SizeOfBuffer", ctypes.c_uint32),
        ("Flags", ctypes.c_uint32),
    ]


def discover_jlink_dll() -> Optional[str]:
    """Find matching-architecture J-Link native library in standard SEGGER install directories."""
    if os.name == "nt":
        is_64bit = sys.maxsize > 2**32
        dll_names = ["JLink_x64.dll", "JLinkARM.dll"] if is_64bit else ["JLinkARM.dll"]
        roots = sorted(glob.glob(r"C:\Program Files\SEGGER\JLink*"), reverse=True)
        roots += sorted(glob.glob(r"C:\Program Files (x86)\SEGGER\JLink*"), reverse=True)
        for root in roots:
            for dll_name in dll_names:
                candidate = os.path.join(root, dll_name)
                if os.path.isfile(candidate):
                    return candidate
        return None

    patterns = [
        "/opt/SEGGER/JLink*/libjlinkarm.so",
        "/opt/SEGGER/JLink*/libjlinkarm.so.*",
        "/usr/lib/libjlinkarm.so*",
        "/usr/local/lib/libjlinkarm.so*",
    ]
    for pat in patterns:
        for candidate in sorted(glob.glob(pat), reverse=True):
            if os.path.isfile(candidate):
                return candidate
    return ctypes.util.find_library("jlinkarm")


class JLinkDLLClient(BaseDebuggerClient):
    """Segger J-Link native DLL client with SWD Read/Write, registers, and native RTT."""

    JLINKARM_TIF_SWD = 1

    def __init__(
        self,
        dll_path: str = "",
        device: str = "STM32F407VG",
        speed_khz: int = 4000,
        dll_override: Any = None,
    ):
        super().__init__(
            "Segger J-Link DLL",
            DebuggerCapabilities(live_write=True, rtt=True, registers=True),
        )
        self.dll_path = dll_path
        self.device = device
        self.speed_khz = speed_khz
        self._dll_override = dll_override
        self._dll: Optional[Any] = None
        self._has_rtt = False
        self._has_regs = False
        self._has_halt_check = False
        self._has_reset_go = False

    def _configure_prototypes(self, dll: Any) -> None:
        is_ctypes = isinstance(dll, ctypes.CDLL)
        if is_ctypes:
            dll.JLINKARM_Open.restype = ctypes.c_char_p
            dll.JLINKARM_Close.restype = None
            dll.JLINKARM_ExecCommand.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
            dll.JLINKARM_ExecCommand.restype = ctypes.c_int
            dll.JLINKARM_TIF_Select.argtypes = [ctypes.c_int]
            dll.JLINKARM_TIF_Select.restype = ctypes.c_int
            dll.JLINKARM_SetSpeed.argtypes = [ctypes.c_uint32]
            dll.JLINKARM_SetSpeed.restype = None
            dll.JLINKARM_Connect.restype = ctypes.c_int
            dll.JLINKARM_ReadMem.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            dll.JLINKARM_ReadMem.restype = ctypes.c_int
            dll.JLINKARM_WriteMem.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            dll.JLINKARM_WriteMem.restype = ctypes.c_int

        self._has_halt_check = hasattr(dll, "JLINKARM_IsHalted")
        if self._has_halt_check and is_ctypes:
            dll.JLINKARM_IsHalted.restype = ctypes.c_int

        self._has_regs = self._has_halt_check and hasattr(dll, "JLINKARM_ReadReg")
        if self._has_regs and is_ctypes:
            dll.JLINKARM_ReadReg.argtypes = [ctypes.c_uint32]
            dll.JLINKARM_ReadReg.restype = ctypes.c_uint32

        self._has_reset_go = hasattr(dll, "JLINKARM_Reset") and hasattr(dll, "JLINKARM_Go")
        if self._has_reset_go and is_ctypes:
            dll.JLINKARM_Reset.restype = ctypes.c_int
            dll.JLINKARM_Go.restype = None

        self._has_rtt = all(
            hasattr(dll, sym)
            for sym in ("JLINK_RTTERMINAL_Control", "JLINK_RTTERMINAL_Read", "JLINK_RTTERMINAL_Write")
        )
        if self._has_rtt and is_ctypes:
            dll.JLINK_RTTERMINAL_Control.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            dll.JLINK_RTTERMINAL_Control.restype = ctypes.c_int
            dll.JLINK_RTTERMINAL_Read.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
            dll.JLINK_RTTERMINAL_Read.restype = ctypes.c_int
            dll.JLINK_RTTERMINAL_Write.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
            dll.JLINK_RTTERMINAL_Write.restype = ctypes.c_int

    def connect(self) -> bool:
        self.close()
        path = ""
        try:
            if self._dll_override is not None:
                dll = self._dll_override
                path = "<injected>"
            else:
                path = self.dll_path if self.dll_path and os.path.isfile(self.dll_path) else (discover_jlink_dll() or "")
                if not path:
                    self.last_error = "J-Link DLL (JLink_x64.dll / JLinkARM.dll) not found."
                    return False
                dll = ctypes.CDLL(path)

            self._configure_prototypes(dll)
            open_err = dll.JLINKARM_Open()
            if open_err:
                msg = open_err.decode("utf-8", errors="ignore") if isinstance(open_err, (bytes, bytearray)) else str(open_err)
                self.last_error = f"JLINKARM_Open failed: {msg}"
                return False

            err_buf = ctypes.create_string_buffer(256)
            if self.device:
                cmd = f"device = {self.device}".encode("ascii")
                dll.JLINKARM_ExecCommand(cmd, err_buf, len(err_buf))
            dll.JLINKARM_TIF_Select(self.JLINKARM_TIF_SWD)
            dll.JLINKARM_SetSpeed(int(self.speed_khz))
            conn_res = dll.JLINKARM_Connect()
            if conn_res < 0:
                dll.JLINKARM_Close()
                self.last_error = f"JLINKARM_Connect failed (code {conn_res})"
                return False

            self._dll = dll
            self.dll_path = path
            self.capabilities = DebuggerCapabilities(
                live_write=True,
                rtt=self._has_rtt,
                registers=self._has_regs,
            )
            self.connected = True
            self.last_error = ""
            return True
        except OSError as exc:
            self.last_error = f"Failed to load J-Link DLL ({path}): {exc}"
            self.close()
            return False

    def close(self) -> None:
        if self._dll is not None:
            try:
                self._dll.JLINKARM_Close()
            except Exception:
                pass
        self._dll = None
        self._has_rtt = False
        self._has_regs = False
        self._has_halt_check = False
        self._has_reset_go = False
        self.connected = False

    def get_target_state(self) -> str:
        if not self.connected or self._dll is None or not self._has_halt_check:
            return ""
        res = int(self._dll.JLINKARM_IsHalted())
        if res > 0:
            return "halted"
        if res == 0:
            return "running"
        return ""

    def read_registers(self) -> Dict[str, str]:
        if not self.connected or self._dll is None or not self._has_regs:
            return {}
        if int(self._dll.JLINKARM_IsHalted()) <= 0:
            return {}
        regs: Dict[str, str] = {}
        for idx, name in enumerate(_CORTEX_M_REG_NAMES):
            val = int(self._dll.JLINKARM_ReadReg(idx)) & 0xFFFFFFFF
            regs[name] = f"0x{val:08X}"
        return regs

    def read_memory(self, address: int, length: int) -> bytes:
        if not self.connected or self._dll is None or length <= 0:
            return b""
        buf = ctypes.create_string_buffer(length)
        res = self._dll.JLINKARM_ReadMem(address, length, buf)
        return buf.raw[:length] if res >= 0 else b""

    def write_memory(self, address: int, data: bytes) -> bool:
        if not self.connected or self._dll is None or not data:
            return False
        buf = ctypes.create_string_buffer(data, len(data))
        res = self._dll.JLINKARM_WriteMem(address, len(data), buf)
        return res >= 0

    def rtt_start(self) -> bool:
        if not self.connected or self._dll is None or not self._has_rtt:
            return False
        res = int(self._dll.JLINK_RTTERMINAL_Control(JLINKARM_RTTERMINAL_CMD_START, None))
        return res >= 0

    def rtt_stop(self) -> bool:
        if not self.connected or self._dll is None or not self._has_rtt:
            return False
        res = int(self._dll.JLINK_RTTERMINAL_Control(JLINKARM_RTTERMINAL_CMD_STOP, None))
        return res >= 0

    def rtt_read(self, channel: int, max_bytes: int = 4096) -> bytes:
        if not self.connected or self._dll is None or not self._has_rtt or max_bytes <= 0:
            return b""
        buf = ctypes.create_string_buffer(max_bytes)
        n = int(self._dll.JLINK_RTTERMINAL_Read(int(channel), buf, int(max_bytes)))
        return buf.raw[:n] if n > 0 else b""

    def rtt_write(self, channel: int, data: bytes) -> int:
        if not self.connected or self._dll is None or not self._has_rtt or not data:
            return 0
        buf = ctypes.create_string_buffer(data, len(data))
        n = int(self._dll.JLINK_RTTERMINAL_Write(int(channel), buf, len(data)))
        return n if n >= 0 else 0

    def reset_run(self) -> tuple[bool, str, List[str]]:
        if not self.connected or self._dll is None or not self._has_reset_go:
            return False, "", ["当前 J-Link DLL 不支持复位控制"]
        rc = int(self._dll.JLINKARM_Reset())
        if rc < 0:
            return False, "", [f"JLINKARM_Reset failed ({rc})"]
        self._dll.JLINKARM_Go()
        time.sleep(0.05)
        state = self.get_target_state() or "running"
        return True, state, [f"J-Link Reset + Go OK (state={state})"]

    def resume_target(self) -> tuple[bool, str, List[str]]:
        if not self.connected or self._dll is None or not self._has_reset_go:
            return False, "", ["当前 J-Link DLL 不支持恢复运行"]
        self._dll.JLINKARM_Go()
        time.sleep(0.02)
        state = self.get_target_state() or "running"
        return True, state, [f"J-Link Go OK (state={state})"]

    def scan_rtt(
        self,
        ram_start: int = 0,
        ram_size: int = 0,
        keep_running: bool = False,
        timeout_s: float = 0.8,
    ) -> Dict[str, Any]:
        if not self.connected or self._dll is None or not self._has_rtt:
            return {
                "found": False,
                "cb_address": "",
                "up_channels": [],
                "down_channels": [],
                "error": "当前 J-Link DLL 不支持原生 RTT。",
            }
        exact_cb = ram_start > 0 and 0 < ram_size <= 256
        if ram_start > 0:
            err_buf = ctypes.create_string_buffer(256)
            if exact_cb:
                cmd = f"SetRTTAddr {int(ram_start):#x}".encode("ascii")
                self._dll.JLINKARM_ExecCommand(cmd, err_buf, len(err_buf))
            elif ram_size > 256:
                cmd = f"SetRTTSearchRanges {int(ram_start):#x} {int(ram_size):#x}".encode("ascii")
                self._dll.JLINKARM_ExecCommand(cmd, err_buf, len(err_buf))
        if not self.rtt_start():
            return {
                "found": False,
                "cb_address": "",
                "up_channels": [],
                "down_channels": [],
                "error": "J-Link 原生 RTT 启动失败。",
            }

        dir_up = ctypes.c_uint32(JLINKARM_RTTERMINAL_DIR_UP)
        dir_down = ctypes.c_uint32(JLINKARM_RTTERMINAL_DIR_DOWN)
        deadline = time.perf_counter() + max(0.0, float(timeout_s))
        num_up = 0
        num_down = 0
        while True:
            num_up = max(0, int(self._dll.JLINK_RTTERMINAL_Control(JLINKARM_RTTERMINAL_CMD_GETNUMBUF, ctypes.byref(dir_up))))
            num_down = max(0, int(self._dll.JLINK_RTTERMINAL_Control(JLINKARM_RTTERMINAL_CMD_GETNUMBUF, ctypes.byref(dir_down))))
            if num_up > 0 or time.perf_counter() >= deadline:
                break
            time.sleep(0.025)

        up_channels: List[Dict[str, Any]] = []
        down_channels: List[Dict[str, Any]] = []
        for idx in range(num_up):
            desc = _JLinkRttDesc(BufferIndex=idx, Direction=JLINKARM_RTTERMINAL_DIR_UP)
            rc = int(self._dll.JLINK_RTTERMINAL_Control(JLINKARM_RTTERMINAL_CMD_GETDESC, ctypes.byref(desc)))
            if rc < 0 or desc.SizeOfBuffer <= 0:
                continue
            name = desc.acName.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
            is_console = (
                idx == 0
                and "," not in name
                and name.lower() in ("terminal", "log", "console", "stdout", "")
            )
            suggested = [p.strip() for p in name.split(",") if p.strip()] if "," in name else []
            up_channels.append({
                "index": idx,
                "name": name,
                "size": int(desc.SizeOfBuffer),
                "flags": int(desc.Flags),
                "role": "console" if is_console else "stream",
                "suggested_labels": suggested,
            })

        for idx in range(num_down):
            desc = _JLinkRttDesc(BufferIndex=idx, Direction=JLINKARM_RTTERMINAL_DIR_DOWN)
            rc = int(self._dll.JLINK_RTTERMINAL_Control(JLINKARM_RTTERMINAL_CMD_GETDESC, ctypes.byref(desc)))
            if rc < 0 or desc.SizeOfBuffer <= 0:
                continue
            name = desc.acName.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
            down_channels.append({
                "index": idx,
                "name": name,
                "size": int(desc.SizeOfBuffer),
                "flags": int(desc.Flags),
            })

        if not keep_running:
            self.rtt_stop()

        res: Dict[str, Any] = {
            "found": bool(up_channels),
            "cb_address": f"0x{ram_start:08X}" if exact_cb else "J-Link Native",
            "up_channels": up_channels,
            "down_channels": down_channels,
        }
        if not up_channels:
            res["error"] = "未检测到 RTT 控制块（请确认固件已初始化 SEGGER RTT）。"
        return res
