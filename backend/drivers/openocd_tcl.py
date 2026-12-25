"""OpenOCD TCL RPC Client (default port 6666, framed with 0x1A).

Preferred driver for STM32 + DAPLink + OpenOCD:
- Machine-readable responses with unambiguous `\\x1a` framing (no prompt parsing hacks).
- Uses native `read_memory <addr> <width> <count>` (falls back to `mdw`/`mdh`/`mdb` on older builds).
- Supports fast non-intrusive `write_memory` and `rtt setup/start/server start` configuration.
- Coexists peacefully with CLion / VSCode GDB debugging on port 3333.
"""

from __future__ import annotations

import re
import socket
import struct
from typing import Dict, List, Optional

from .base import BaseDebuggerClient, DebuggerCapabilities

TCL_TERMINATOR = b"\x1a"
_HEX_TOKEN_RE = re.compile(r"(?:0x)?([0-9a-fA-F]+)")
_MDW_LINE_RE = re.compile(r"0x[0-9a-fA-F]+:\s+((?:[0-9a-fA-F]{2,8}\s*)+)")
_REG_LINE_RE = re.compile(r"\(?\d+\)?\s*([rR]\d+|sp|lr|pc|xpsr|msp|psp)\s*\([^)]*\):\s*(0x[0-9a-fA-F]+)")


class OpenOCDTCLClient(BaseDebuggerClient):
    """High-speed OpenOCD TCL RPC client."""

    def __init__(self, host: str = "127.0.0.1", port: int = 6666, timeout: float = 1.5):
        super().__init__(
            "OpenOCD TCL RPC",
            DebuggerCapabilities(live_write=True, rtt=True, registers=True),
        )
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self._recv_buf = bytearray()
        self._use_legacy_md = False

    def connect(self) -> bool:
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = sock
            self._recv_buf.clear()
            self.connected = True
            self.last_error = ""
            # Probe connectivity with lightweight command
            _ = self.command("version")
            return True
        except OSError as exc:
            self.last_error = f"OpenOCD TCL connection failed ({self.host}:{self.port}): {exc}"
            self.close()
            return False

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self._recv_buf.clear()
        self.connected = False

    def command(self, cmd: str) -> str:
        """Send a TCL command terminated with 0x1A and return the framed response text."""
        if not self.connected or self.sock is None:
            return ""
        payload = cmd.encode("utf-8") + TCL_TERMINATOR
        try:
            self.sock.sendall(payload)
            while True:
                idx = self._recv_buf.find(TCL_TERMINATOR)
                if idx != -1:
                    raw = bytes(self._recv_buf[:idx])
                    del self._recv_buf[: idx + 1]
                    return raw.decode("utf-8", errors="ignore").strip()
                chunk = self.sock.recv(8192)
                if not chunk:
                    raise ConnectionError("OpenOCD TCL socket closed by peer")
                self._recv_buf.extend(chunk)
        except OSError as exc:
            self.last_error = str(exc)
            self.close()
            return ""

    def read_memory(self, address: int, length: int) -> bytes:
        if not self.connected or length <= 0:
            return b""

        if not self._use_legacy_md:
            data = self._read_via_read_memory(address, length)
            if data is not None:
                return data
            self._use_legacy_md = True

        return self._read_via_md(address, length)

    def _read_via_read_memory(self, address: int, length: int) -> Optional[bytes]:
        if (address & 3) == 0 and (length & 3) == 0:
            width, count, fmt = 32, length // 4, "<I"
        elif (address & 1) == 0 and (length & 1) == 0:
            width, count, fmt = 16, length // 2, "<H"
        else:
            width, count, fmt = 8, length, "<B"

        resp = self.command(f"read_memory 0x{address:08X} {width} {count}")
        if not resp:
            return b"" if not self.connected else None
        if "invalid command name" in resp.lower():
            return None

        tokens = _HEX_TOKEN_RE.findall(resp)
        if len(tokens) < count:
            self.last_error = f"read_memory short response at 0x{address:08X}: {resp[:120]}"
            return b""

        out = bytearray()
        for tok in tokens[:count]:
            out.extend(struct.pack(fmt, int(tok, 16)))
        return bytes(out)

    def _read_via_md(self, address: int, length: int) -> bytes:
        if (address & 3) == 0 and (length & 3) == 0:
            cmd, stride, fmt = f"capture {{mdw 0x{address:08X} {length // 4}}}", 4, "<I"
        elif (address & 1) == 0 and (length & 1) == 0:
            cmd, stride, fmt = f"capture {{mdh 0x{address:08X} {length // 2}}}", 2, "<H"
        else:
            cmd, stride, fmt = f"capture {{mdb 0x{address:08X} {length}}}", 1, "<B"

        resp = self.command(cmd)
        matches = _MDW_LINE_RE.findall(resp)
        if not matches:
            return b""
        out = bytearray()
        for token in " ".join(matches).split():
            out.extend(struct.pack(fmt, int(token, 16)))
        return bytes(out[:length])

    def write_memory(self, address: int, data: bytes) -> bool:
        if not self.connected or not data:
            return False
        length = len(data)
        if (address & 3) == 0 and (length & 3) == 0:
            words = [f"0x{w:08X}" for (w,) in struct.iter_unpack("<I", data)]
            cmd = f"write_memory 0x{address:08X} 32 {{{' '.join(words)}}}"
            fallback = " ".join(f"mww 0x{address + i * 4:08X} {w};" for i, w in enumerate(words))
        elif (address & 1) == 0 and (length & 1) == 0:
            halfs = [f"0x{h:04X}" for (h,) in struct.iter_unpack("<H", data)]
            cmd = f"write_memory 0x{address:08X} 16 {{{' '.join(halfs)}}}"
            fallback = " ".join(f"mwh 0x{address + i * 2:08X} {h};" for i, h in enumerate(halfs))
        else:
            bs = [f"0x{b:02X}" for b in data]
            cmd = f"write_memory 0x{address:08X} 8 {{{' '.join(bs)}}}"
            fallback = " ".join(f"mwb 0x{address + i:08X} {b};" for i, b in enumerate(bs))

        if self._use_legacy_md:
            self.command(f"capture {{{fallback}}}")
            return self.connected

        resp = self.command(cmd)
        if "invalid command name" in resp.lower():
            self._use_legacy_md = True
            self.command(f"capture {{{fallback}}}")
        elif "error" in resp.lower():
            self.last_error = resp
            return False
        return self.connected

    def read_registers(self) -> Dict[str, str]:
        if not self.connected:
            return {}
        resp = self.command("capture {reg}")
        regs: Dict[str, str] = {}
        for name, val in _REG_LINE_RE.findall(resp):
            regs[name.upper()] = val
        return regs

    def configure_rtt(
        self,
        ram_start: int = 0x20000000,
        ram_size: int = 0x20000,
        rtt_port: int = 9090,
        channel: int = 0,
    ) -> List[str]:
        """Configure and start OpenOCD RTT server on TCP `rtt_port`."""
        logs: List[str] = []
        cmds = [
            f"rtt setup 0x{ram_start:08X} 0x{ram_size:X} \"SEGGER RTT\"",
            "rtt start",
            f"rtt server start {rtt_port} {channel}",
        ]
        for c in cmds:
            out = self.command(f"capture {{{c}}}")
            if out:
                logs.append(out)
        return logs
