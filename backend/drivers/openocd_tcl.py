"""OpenOCD TCL RPC Client (default port 6666, framed with 0x1A).

Preferred driver for STM32 + DAPLink + OpenOCD:
- Machine-readable responses with unambiguous `\\x1a` framing (no prompt parsing hacks).
- Uses Jim Tcl `catch` + `format "%d|%s"` so every OpenOCD error (including
  `"failed to read memory"` / `"failed to write memory"`) is caught strictly.
- Strictly validates memory read tokens (never regex-extracts `"fa"` from `"failed"`).
- Batches multiple RAM/MMIO block reads into one TCP round-trip with per-block isolation.
- Supports fast non-intrusive `write_memory`, `target curstate`, and RTT setup with
  explicit `rtt polling_interval`.
- Coexists peacefully with CLion / VSCode GDB debugging on port 3333.
"""

from __future__ import annotations

import math
import re
import socket
import struct
from typing import Dict, List, Optional, Tuple

from backend.memory_packer import MemoryBlock, MemoryPacker

from .base import BaseDebuggerClient, DebuggerCapabilities

TCL_TERMINATOR = b"\x1a"
_STRICT_MEM_TOKEN_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)$")
_MDW_LINE_RE = re.compile(r"0x[0-9a-fA-F]+:\s+((?:[0-9a-fA-F]{2,8}\s*)+)")
_REG_LINE_RE = re.compile(r"\(?\d+\)?\s*([rR]\d+|sp|lr|pc|xpsr|msp|psp)\s*\([^)]*\):\s*(0x[0-9a-fA-F]+)")
_ERROR_WORDS = ("error", "failed", "invalid", "timed out", "not halted", "cannot")


def _parse_memory_words(resp: str, width: int, count: int) -> Optional[bytes]:
    """Strictly parse `count` integer tokens of bit-width `width` into LE bytes."""
    text = resp.strip()
    if not text or count <= 0:
        return None
    tokens = text.split()
    if len(tokens) != count:
        return None
    if width == 32:
        fmt, limit = "<I", 1 << 32
    elif width == 16:
        fmt, limit = "<H", 1 << 16
    elif width == 8:
        fmt, limit = "<B", 1 << 8
    else:
        return None

    out = bytearray(count * (width // 8))
    stride = width // 8
    for idx, tok in enumerate(tokens):
        if not _STRICT_MEM_TOKEN_RE.match(tok):
            return None
        val = int(tok, 0)
        if val < 0 or val >= limit:
            return None
        struct.pack_into(fmt, out, idx * stride, val)
    return bytes(out)


def _block_width_count(address: int, length: int) -> Tuple[int, int]:
    if (address & 3) == 0 and (length & 3) == 0:
        return 32, length // 4
    if (address & 1) == 0 and (length & 1) == 0:
        return 16, length // 2
    return 8, length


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
            return self.connected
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

    def _exec_checked(self, tcl_cmd: str) -> Tuple[bool, str]:
        """Run `tcl_cmd` wrapped in Jim Tcl `catch` and return `(ok, body)`."""
        wrapped = f'set __rc [catch {{{tcl_cmd}}} __res]; format "%d|%s" $__rc $__res'
        resp = self.command(wrapped)
        if not self.connected:
            return False, self.last_error or "Disconnected"
        if "|" in resp:
            rc_s, body = resp.split("|", 1)
            rc_s = rc_s.strip()
            body = body.strip()
            if rc_s == "0":
                return True, body
            self.last_error = body or f"OpenOCD TCL error (rc={rc_s})"
            return False, body
        # Fallback for non-catch-aware servers/mocks: reject if any error keyword appears
        low = resp.lower()
        if any(w in low for w in _ERROR_WORDS):
            self.last_error = resp
            return False, resp
        return True, resp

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
        width, count = _block_width_count(address, length)
        ok, body = self._exec_checked(f"read_memory 0x{address:08X} {width} {count}")
        if not ok:
            if "invalid command name" in body.lower():
                return None
            return b""
        if not self.connected:
            return b""
        parsed = _parse_memory_words(body, width, count)
        if parsed is None:
            self.last_error = f"read_memory invalid response at 0x{address:08X}: {body[:120]}"
            return b""
        return parsed

    def _read_via_md(self, address: int, length: int) -> bytes:
        if (address & 3) == 0 and (length & 3) == 0:
            cmd, fmt, count = f"capture {{mdw 0x{address:08X} {length // 4}}}", "<I", length // 4
        elif (address & 1) == 0 and (length & 1) == 0:
            cmd, fmt, count = f"capture {{mdh 0x{address:08X} {length // 2}}}", "<H", length // 2
        else:
            cmd, fmt, count = f"capture {{mdb 0x{address:08X} {length}}}", "<B", length

        ok, resp = self._exec_checked(cmd)
        if not ok:
            return b""
        matches = _MDW_LINE_RE.findall(resp)
        if not matches:
            self.last_error = f"md read invalid response at 0x{address:08X}: {resp[:120]}"
            return b""
        tokens = " ".join(matches).split()
        if len(tokens) < count:
            self.last_error = f"md read short response at 0x{address:08X}: got {len(tokens)}, expected {count}"
            return b""
        out = bytearray()
        for token in tokens[:count]:
            try:
                out.extend(struct.pack(fmt, int(token, 16)))
            except (ValueError, struct.error):
                return b""
        return bytes(out[:length])

    def read_memory_blocks(
        self,
        blocks: List[MemoryBlock],
        channel_count: int,
    ) -> List[Tuple[float, int]]:
        """Batch multiple block reads into a single TCP round-trip with per-block fault isolation."""
        if len(blocks) <= 1 or self._use_legacy_md or not self.connected:
            return super().read_memory_blocks(blocks, channel_count)

        row: List[Tuple[float, int]] = [(math.nan, 0) for _ in range(channel_count)]
        # Build a compact Jim Tcl script that catches each block independently and joins with '\n'
        parts: List[str] = ["set __out {}"]
        meta: List[Tuple[MemoryBlock, int, int]] = []
        for b in blocks:
            width, count = _block_width_count(b.start_address, b.length)
            meta.append((b, width, count))
            parts.append(
                f'if {{[catch {{read_memory 0x{b.start_address:08X} {width} {count}}} __v]}} '
                f'{{lappend __out "ERR:$__v"}} else {{lappend __out $__v}}'
            )
        parts.append('join $__out "\\n"')
        script = "; ".join(parts)

        ok, body = self._exec_checked(script)
        if not ok:
            if "invalid command name" in body.lower():
                self._use_legacy_md = True
            return super().read_memory_blocks(blocks, channel_count)

        lines = body.split("\n")
        if len(lines) != len(blocks):
            return super().read_memory_blocks(blocks, channel_count)

        for (block, width, count), line in zip(meta, lines):
            text = line.strip()
            if text.startswith("ERR:"):
                if "invalid command name" in text.lower():
                    self._use_legacy_md = True
                    return super().read_memory_blocks(blocks, channel_count)
                continue
            raw = _parse_memory_words(text, width, count)
            if raw is None or len(raw) < block.length:
                continue
            for var in block.variables:
                val, raw_bits = MemoryPacker.unpack_variable(
                    raw,
                    var.offset,
                    var.size,
                    var.var_type,
                    var.bit_offset,
                    var.bit_size,
                )
                if 0 <= var.index < channel_count:
                    row[var.index] = (val, raw_bits)
        return row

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
            ok, _ = self._exec_checked(fallback)
            return ok and self.connected

        ok, body = self._exec_checked(cmd)
        if not ok:
            if "invalid command name" in body.lower():
                self._use_legacy_md = True
                fb_ok, _ = self._exec_checked(fallback)
                return fb_ok and self.connected
            return False
        return self.connected

    def read_registers(self) -> Dict[str, str]:
        if not self.connected:
            return {}
        ok, resp = self._exec_checked("capture {reg}")
        if not ok:
            return {}
        regs: Dict[str, str] = {}
        for name, val in _REG_LINE_RE.findall(resp):
            regs[name.upper()] = val
        return regs

    def get_target_state(self) -> str:
        if not self.connected:
            return ""
        ok, resp = self._exec_checked("[target current] curstate")
        if not ok:
            return ""
        state = resp.strip().lower()
        return state if state in ("running", "halted", "reset", "debug-running", "unknown") else ""

    def configure_rtt(
        self,
        ram_start: int = 0x20000000,
        ram_size: int = 0x20000,
        rtt_port: int = 9090,
        channel: int = 0,
        polling_interval_ms: int = 2,
    ) -> Tuple[bool, List[str]]:
        """Configure and start OpenOCD RTT server with low-latency polling interval."""
        logs: List[str] = []
        poll_ms = max(1, int(polling_interval_ms))
        cmds = [
            f'rtt setup 0x{ram_start:08X} 0x{ram_size:X} "SEGGER RTT"',
            f"rtt polling_interval {poll_ms}",
            "rtt start",
            f"rtt server start {int(rtt_port)} {int(channel)}",
        ]
        all_ok = True
        for c in cmds:
            ok, out = self._exec_checked(c)
            if out:
                logs.append(out)
            if not ok:
                all_ok = False
                logs.append(f"FAILED: {c}")
                break
        return all_ok, logs
