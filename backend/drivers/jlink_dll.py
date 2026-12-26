"""64-bit aware Segger J-Link Native DLL driver."""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import os
import sys
from typing import Optional

from .base import BaseDebuggerClient, DebuggerCapabilities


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
    found = ctypes.util.find_library("jlinkarm")
    if found:
        return found
    return None


class JLinkDLLClient(BaseDebuggerClient):
    """Segger J-Link native DLL client with full SWD handshake and Read/Write."""

    JLINKARM_TIF_SWD = 1

    def __init__(self, dll_path: str = "", device: str = "STM32F407VG", speed_khz: int = 4000):
        super().__init__(
            "Segger J-Link DLL",
            DebuggerCapabilities(live_write=True, rtt=False, registers=False),
        )
        self.dll_path = dll_path
        self.device = device
        self.speed_khz = speed_khz
        self._dll: Optional[ctypes.CDLL] = None

    def connect(self) -> bool:
        self.close()
        path = self.dll_path if self.dll_path and os.path.isfile(self.dll_path) else discover_jlink_dll()
        if not path:
            self.last_error = "J-Link DLL (JLink_x64.dll / JLinkARM.dll) not found."
            return False
        try:
            dll = ctypes.CDLL(path)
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

            open_err = dll.JLINKARM_Open()
            if open_err:
                self.last_error = f"JLINKARM_Open failed: {open_err.decode('utf-8', errors='ignore')}"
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
        self.connected = False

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
