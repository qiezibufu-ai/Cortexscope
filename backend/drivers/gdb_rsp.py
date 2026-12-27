"""Fixed GDB Remote Serial Protocol (RSP) client.

Fixes critical bugs from v1:
- Tracks `no_ack_mode` boolean: once `QStartNoAckMode` responds `OK`, skips waiting for `+` ACK
  so the leading `$` of subsequent responses is never swallowed!
- Implements GDB RSP run-length encoding (`*`) expansion on incoming packet payloads.
- Implements `M<addr>,<len>:<hex>` live memory writes.
"""

from __future__ import annotations

import socket
from typing import Dict, Optional

from .base import BaseDebuggerClient, DebuggerCapabilities


def decode_rle(payload: str) -> str:
    """Expand GDB RSP run-length encoding (`c*n` repeats char `c`, count = ord(n) - 29)."""
    if "*" not in payload:
        return payload
    out: list[str] = []
    i = 0
    n = len(payload)
    while i < n:
        ch = payload[i]
        if ch == "*" and i + 1 < n and out:
            repeat = ord(payload[i + 1]) - 29
            out.append(out[-1] * max(0, repeat))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


class GDBRSPClient(BaseDebuggerClient):
    """GDB RSP TCP client (OpenOCD 3333, J-Link 2331, ST-LINK_gdbserver 61234)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 3333, timeout: float = 1.5):
        super().__init__(
            "GDB RSP Server",
            DebuggerCapabilities(live_write=True, rtt=False, registers=True),
        )
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self.no_ack_mode = False
        self._buf = bytearray()
        self._buf_pos = 0

    @staticmethod
    def _checksum(data: str) -> str:
        return f"{sum(data.encode('ascii')) & 0xFF:02x}"

    def _read_byte(self) -> int:
        assert self.sock is not None
        while self._buf_pos >= len(self._buf):
            self._buf.clear()
            self._buf_pos = 0
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("GDB RSP socket closed by peer")
            self._buf.extend(chunk)
        b = self._buf[self._buf_pos]
        self._buf_pos += 1
        if self._buf_pos >= len(self._buf):
            self._buf.clear()
            self._buf_pos = 0
        return b

    def send_packet(self, data: str) -> str:
        if self.sock is None:
            return ""
        packet = f"${data}#{self._checksum(data)}".encode("ascii")
        try:
            self.sock.sendall(packet)

            if not self.no_ack_mode:
                ack = self._read_byte()
                if ack == ord("-"):
                    self.sock.sendall(packet)
                    ack = self._read_byte()
                if ack == ord("$"):
                    # Server omitted '+' unexpectedly; keep '$' unread in buffer
                    if self._buf_pos > 0:
                        self._buf_pos -= 1
                        self._buf[self._buf_pos] = ack
                    else:
                        self._buf.insert(0, ack)

            # Seek packet start '$'
            while True:
                b = self._read_byte()
                if b == ord("$"):
                    break

            payload_bytes = bytearray()
            while True:
                b = self._read_byte()
                if b == ord("#"):
                    break
                payload_bytes.append(b)
            # Consume 2-byte checksum
            self._read_byte()
            self._read_byte()

            if not self.no_ack_mode:
                self.sock.sendall(b"+")

            return decode_rle(payload_bytes.decode("ascii", errors="ignore"))
        except OSError as exc:
            self.last_error = str(exc)
            self.close()
            return ""

    def connect(self) -> bool:
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = sock
            self._buf.clear()
            self._buf_pos = 0
            self.no_ack_mode = False

            # Request no-ack mode; only enable after server confirms OK
            resp = self.send_packet("QStartNoAckMode")
            if self.sock is None:
                return False
            if resp == "OK":
                self.no_ack_mode = True

            self.connected = True
            self.last_error = ""
            return True
        except OSError as exc:
            self.last_error = f"GDB RSP connection failed ({self.host}:{self.port}): {exc}"
            self.close()
            return False

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self._buf.clear()
        self._buf_pos = 0
        self.no_ack_mode = False
        self.connected = False

    def read_memory(self, address: int, length: int) -> bytes:
        if not self.connected or length <= 0:
            return b""
        resp = self.send_packet(f"m{address:x},{length:x}")
        if not resp or resp.startswith("E"):
            return b""
        try:
            raw = bytes.fromhex(resp)
            return raw[:length]
        except ValueError:
            return b""

    def write_memory(self, address: int, data: bytes) -> bool:
        if not self.connected or not data:
            return False
        resp = self.send_packet(f"M{address:x},{len(data):x}:{data.hex()}")
        if resp == "OK":
            return True
        self.last_error = f"GDB write failed at 0x{address:08X}: {resp}"
        return False

    def read_registers(self) -> Dict[str, str]:
        if not self.connected:
            return {}
        resp = self.send_packet("g")
        if not resp or resp.startswith("E"):
            return {}
        names = [
            "R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7",
            "R8", "R9", "R10", "R11", "R12", "SP", "LR", "PC", "xPSR",
        ]
        regs: Dict[str, str] = {}
        for i, name in enumerate(names):
            start = i * 8
            if len(resp) >= start + 8:
                val = int.from_bytes(bytes.fromhex(resp[start : start + 8]), "little")
                regs[name] = f"0x{val:08X}"
        return regs
