"""OpenOCD Telnet Client (default port 4444) with aligned reads and live writes."""

from __future__ import annotations

import re
import socket
import struct
from typing import Dict, Optional

from .base import BaseDebuggerClient, DebuggerCapabilities

_MD_LINE_RE = re.compile(r"0x[0-9a-fA-F]+:\s+((?:[0-9a-fA-F]{2,8}\s*)+)")
_REG_LINE_RE = re.compile(r"\(?\d+\)?\s*([rR]\d+|sp|lr|pc|xpsr|msp|psp)\s*\([^)]*\):\s*(0x[0-9a-fA-F]+)")


class OpenOCDTelnetClient(BaseDebuggerClient):
    """OpenOCD Telnet RPC client supporting aligned reads and mww/mwh/mwb writes."""

    def __init__(self, host: str = "127.0.0.1", port: int = 4444, timeout: float = 1.5):
        super().__init__(
            "OpenOCD Telnet",
            DebuggerCapabilities(live_write=True, rtt=True, registers=True),
        )
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None

    def connect(self) -> bool:
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = sock
            self._drain_until_prompt()
            self.connected = True
            self.last_error = ""
            return True
        except OSError as exc:
            self.last_error = f"OpenOCD Telnet connection failed ({self.host}:{self.port}): {exc}"
            self.close()
            return False

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.connected = False

    def _drain_until_prompt(self) -> str:
        assert self.sock is not None
        data = bytearray()
        while True:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("OpenOCD Telnet closed by peer")
            data.extend(chunk)
            # OpenOCD prompts end with `> ` or `\n> `
            if data.endswith(b"> ") or data.endswith(b"\n>") or data.strip().endswith(b">"):
                break
        return data.decode("utf-8", errors="ignore")

    def _exec(self, cmd: str) -> str:
        if not self.connected or self.sock is None:
            return ""
        try:
            self.sock.sendall((cmd.strip() + "\n").encode("utf-8"))
            return self._drain_until_prompt()
        except OSError as exc:
            self.last_error = str(exc)
            self.close()
            return ""

    def read_memory(self, address: int, length: int) -> bytes:
        if not self.connected or length <= 0:
            return b""
        if (address & 3) == 0 and (length & 3) == 0:
            cmd, fmt = f"mdw 0x{address:08X} {length // 4}", "<I"
        elif (address & 1) == 0 and (length & 1) == 0:
            cmd, fmt = f"mdh 0x{address:08X} {length // 2}", "<H"
        else:
            cmd, fmt = f"mdb 0x{address:08X} {length}", "<B"

        text = self._exec(cmd)
        matches = _MD_LINE_RE.findall(text)
        if not matches:
            return b""
        out = bytearray()
        for token in " ".join(matches).split():
            try:
                out.extend(struct.pack(fmt, int(token, 16)))
            except (ValueError, struct.error):
                return b""
        return bytes(out[:length])

    def write_memory(self, address: int, data: bytes) -> bool:
        if not self.connected or not data:
            return False
        length = len(data)
        if (address & 3) == 0 and (length & 3) == 0:
            for i, (w,) in enumerate(struct.iter_unpack("<I", data)):
                resp = self._exec(f"mww 0x{address + i * 4:08X} 0x{w:08X}")
                if not self.connected or "error" in resp.lower():
                    return False
        elif (address & 1) == 0 and (length & 1) == 0:
            for i, (h,) in enumerate(struct.iter_unpack("<H", data)):
                resp = self._exec(f"mwh 0x{address + i * 2:08X} 0x{h:04X}")
                if not self.connected or "error" in resp.lower():
                    return False
        else:
            for i, b in enumerate(data):
                resp = self._exec(f"mwb 0x{address + i:08X} 0x{b:02X}")
                if not self.connected or "error" in resp.lower():
                    return False
        return True

    def read_registers(self) -> Dict[str, str]:
        if not self.connected:
            return {}
        text = self._exec("reg")
        regs: Dict[str, str] = {}
        for name, val in _REG_LINE_RE.findall(text):
            regs[name.upper()] = val
        return regs
