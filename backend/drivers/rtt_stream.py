"""High-speed streaming frame decoder & OpenOCD RTT TCP stream client.

Supported protocols for FOC / high-rate embedded telemetry:
- `justfloat`  : VOFA+ JustFloat binary stream: float32[N] followed by tail `00 00 80 7F`
- `custom_bin` : `AA 55 <uint8 count> <float32[count]>`
- `firewater`  : ASCII CSV lines like `1.23,-0.45,3.14\\n` (or `label:1.23,-0.45\\n`)
- `raw_text`   : Raw UTF-8 RTT/UART console output passed to `on_text`
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable, List, Optional

from .base import BaseStreamSource

JUSTFLOAT_TAIL = b"\x00\x00\x80\x7f"
CUSTOM_SYNC = b"\xaa\x55"


class FrameStreamDecoder:
    """Incremental byte-stream parser handling arbitrary TCP/UART chunk boundaries."""

    def __init__(self, protocol: str, channel_count: int):
        self.protocol = protocol
        self.channel_count = max(1, channel_count)
        self._buf = bytearray()
        self._jf_fmt = struct.Struct(f"<{self.channel_count}f")
        self._jf_payload_len = self._jf_fmt.size

    def feed(
        self,
        chunk: bytes,
        on_frame: Callable[[List[float]], None],
        on_text: Callable[[str], None] | None = None,
    ) -> None:
        if not chunk:
            return
        if self.protocol == "raw_text":
            if on_text is not None:
                on_text(chunk.decode("utf-8", errors="replace"))
            return

        self._buf.extend(chunk)
        if self.protocol == "justfloat":
            self._decode_justfloat(on_frame)
        elif self.protocol == "custom_bin":
            self._decode_custom_bin(on_frame)
        elif self.protocol == "firewater":
            self._decode_firewater(on_frame, on_text)

        # Prevent unbounded growth if framing sync is permanently wrong
        if len(self._buf) > 131072:
            del self._buf[:-4096]

    def _decode_justfloat(self, on_frame: Callable[[List[float]], None]) -> None:
        expected = self._jf_payload_len
        while True:
            tail_idx = self._buf.find(JUSTFLOAT_TAIL)
            if tail_idx == -1:
                return
            if tail_idx == expected:
                vals = list(self._jf_fmt.unpack_from(self._buf, 0))
                del self._buf[: tail_idx + 4]
                on_frame(vals)
            elif tail_idx > expected:
                # Use the last `expected` bytes immediately preceding the tail to resync fast
                vals = list(self._jf_fmt.unpack_from(self._buf, tail_idx - expected))
                del self._buf[: tail_idx + 4]
                on_frame(vals)
            else:
                # Incomplete / misaligned frame before first tail; discard up to tail
                del self._buf[: tail_idx + 4]

    def _decode_custom_bin(self, on_frame: Callable[[List[float]], None]) -> None:
        while True:
            sync_idx = self._buf.find(CUSTOM_SYNC)
            if sync_idx == -1:
                if len(self._buf) > 1:
                    del self._buf[:-1]
                return
            if sync_idx > 0:
                del self._buf[:sync_idx]
            if len(self._buf) < 3:
                return
            count = self._buf[2]
            if count == 0 or count > 64:
                del self._buf[:2]
                continue
            frame_len = 3 + count * 4
            if len(self._buf) < frame_len:
                return
            vals = list(struct.unpack_from(f"<{count}f", self._buf, 3))
            del self._buf[:frame_len]
            on_frame(vals)

    def _decode_firewater(
        self,
        on_frame: Callable[[List[float]], None],
        on_text: Callable[[str], None] | None,
    ) -> None:
        while True:
            nl = self._buf.find(b"\n")
            if nl == -1:
                return
            raw_line = bytes(self._buf[:nl]).decode("utf-8", errors="replace").strip()
            del self._buf[: nl + 1]
            if not raw_line:
                continue
            # Support optional "tag:" prefix (FireWater format)
            payload = raw_line.split(":", 1)[1] if ":" in raw_line else raw_line
            parts = [p.strip() for p in payload.split(",") if p.strip()]
            try:
                vals = [float(p) for p in parts]
                if vals:
                    on_frame(vals)
                    continue
            except ValueError:
                pass
            if on_text is not None:
                on_text(raw_line + "\n")


class RTTStreamSource(BaseStreamSource):
    """Connects to OpenOCD's `rtt server start <port> <channel>` TCP endpoint."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9090,
        protocol: str = "justfloat",
        channel_count: int = 6,
    ):
        super().__init__(f"OpenOCD RTT ({host}:{port})")
        self.host = host
        self.port = port
        self.protocol = protocol
        self.channel_count = channel_count
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def start(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None = None,
    ) -> bool:
        self.stop()
        try:
            sock = socket.create_connection((self.host, self.port), timeout=2.0)
            sock.settimeout(0.25)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock = sock
        except OSError as exc:
            self.last_error = f"RTT TCP connect failed ({self.host}:{self.port}): {exc}"
            return False

        self._stop_event.clear()
        self.running = True
        self.last_error = ""
        self._thread = threading.Thread(
            target=self._reader_loop,
            args=(on_sample, on_text),
            daemon=True,
            name="CortexScope-RTT",
        )
        self._thread.start()
        return True

    def _reader_loop(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None,
    ) -> None:
        decoder = FrameStreamDecoder(self.protocol, self.channel_count)
        t0 = time.perf_counter()

        def emit_frame(vals: List[float]) -> None:
            on_sample(time.perf_counter() - t0, vals)

        try:
            while not self._stop_event.is_set() and self._sock is not None:
                try:
                    chunk = self._sock.recv(8192)
                except socket.timeout:
                    continue
                if not chunk:
                    self.last_error = "RTT stream closed by remote"
                    break
                decoder.feed(chunk, emit_frame, on_text)
        except OSError as exc:
            if not self._stop_event.is_set():
                self.last_error = str(exc)
        finally:
            self.running = False

    def stop(self) -> None:
        self._stop_event.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self.running = False
