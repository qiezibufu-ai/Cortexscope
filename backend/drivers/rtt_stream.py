"""High-speed streaming frame decoder & OpenOCD RTT TCP stream client.

Supported protocols for FOC / high-rate embedded telemetry:
- `justfloat`  : VOFA+ JustFloat binary stream: float32[N] followed by tail `00 00 80 7F`
                 (strict frame-width check after initial lock prevents silent channel shifting)
- `cortex_seq` : `AA 55 <uint8 count> <uint32 seq_le> <float32[count]>` (exact drop counting)
- `custom_bin` : `AA 55 <uint8 count> <float32[count]>`
- `firewater`  : ASCII CSV lines like `1.23,-0.45,3.14\\n` (or `label:1.23,-0.45\\n`)
- `raw_text`   : Raw UTF-8 RTT/UART console output passed to `on_text`
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import BaseStreamSource

JUSTFLOAT_TAIL = b"\x00\x00\x80\x7f"
CUSTOM_SYNC = b"\xaa\x55"


class FrameStreamDecoder:
    """Incremental byte-stream parser handling arbitrary TCP/UART chunk boundaries."""

    def __init__(
        self,
        protocol: str,
        channel_count: int,
        on_diag: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_channels_detected: Optional[Callable[[int], None]] = None,
    ):
        self.protocol = protocol
        self._auto_channels = channel_count <= 0
        self.channel_count = 0 if self._auto_channels else int(channel_count)
        self.on_diag = on_diag
        self.on_channels_detected = on_channels_detected
        self._buf = bytearray()
        self._jf_fmt: Optional[struct.Struct] = None
        self._jf_payload_len = 0
        self._seq_fmt: Optional[struct.Struct] = None
        self._custom_fmt: Optional[struct.Struct] = None
        if not self._auto_channels:
            self._init_structs(self.channel_count)

        self._synced = False
        self._pending_auto_ch = 0
        self._last_seq: Optional[int] = None
        self._last_diag_ts = 0.0
        self.frame_count = 0
        self.mismatch_count = 0
        self.dropped_frames = 0
        self.last_detected_channels = 0
        self.pending_seq_gap = 0

    def _init_structs(self, count: int) -> None:
        self._jf_fmt = struct.Struct(f"<{count}f")
        self._jf_payload_len = self._jf_fmt.size
        self._seq_fmt = struct.Struct(f"<I{count}f")
        self._custom_fmt = struct.Struct(f"<{count}f")

    def _lock_channels(self, count: int) -> None:
        self.channel_count = count
        self._auto_channels = False
        self.last_detected_channels = count
        self._init_structs(count)
        if self.on_channels_detected is not None:
            self.on_channels_detected(count)

    def _emit_diag(self, message: str, force: bool = False) -> None:
        if self.on_diag is None:
            return
        now = time.perf_counter()
        if not force and (now - self._last_diag_ts) < 0.5:
            return
        self._last_diag_ts = now
        self.on_diag({
            "protocol": self.protocol,
            "expected_channels": self.channel_count,
            "detected_channels": self.last_detected_channels,
            "mismatch_count": self.mismatch_count,
            "dropped_seq": self.dropped_frames,
            "message": message,
        })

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
        elif self.protocol == "cortex_seq":
            self._decode_cortex_seq(on_frame)
        elif self.protocol == "custom_bin":
            self._decode_custom_bin(on_frame)
        elif self.protocol == "firewater":
            self._decode_firewater(on_frame, on_text)

        # Prevent unbounded growth if framing sync is permanently wrong
        if len(self._buf) > 131072:
            del self._buf[:-4096]
            self._synced = False

    def _decode_justfloat(self, on_frame: Callable[[List[float]], None]) -> None:
        while True:
            tail_idx = self._buf.find(JUSTFLOAT_TAIL)
            if tail_idx == -1:
                return
            if self._auto_channels:
                if 4 <= tail_idx <= 256 and (tail_idx % 4) == 0:
                    cand = tail_idx // 4
                    if cand == self._pending_auto_ch:
                        self._lock_channels(cand)
                        vals = list(self._jf_fmt.unpack_from(self._buf, 0))  # type: ignore[union-attr]
                        del self._buf[: tail_idx + 4]
                        self._synced = True
                        self.frame_count += 1
                        on_frame(vals)
                        continue
                    self._pending_auto_ch = cand
                else:
                    self._pending_auto_ch = 0
                del self._buf[: tail_idx + 4]
                continue

            expected = self._jf_payload_len
            if tail_idx == expected:
                vals = list(self._jf_fmt.unpack_from(self._buf, 0))  # type: ignore[union-attr]
                del self._buf[: tail_idx + 4]
                self._synced = True
                self.frame_count += 1
                on_frame(vals)
            elif not self._synced and tail_idx > expected:
                # Initial lock: allow leading garbage bytes before first valid frame
                vals = list(self._jf_fmt.unpack_from(self._buf, tail_idx - expected))  # type: ignore[union-attr]
                del self._buf[: tail_idx + 4]
                self._synced = True
                self.frame_count += 1
                on_frame(vals)
            else:
                # After lock (or short frame), flag channel-width mismatch instead of shifting silently
                self.mismatch_count += 1
                if tail_idx > 0 and (tail_idx % 4) == 0:
                    self.last_detected_channels = tail_idx // 4
                    self._emit_diag(
                        f"JustFloat 通道数不匹配：检测到 {self.last_detected_channels} 路，当前配置 {self.channel_count} 路"
                    )
                else:
                    self._emit_diag(
                        f"JustFloat 帧宽异常：{tail_idx}B，预期 {expected}B（{self.channel_count} 路）"
                    )
                del self._buf[: tail_idx + 4]

    def _decode_cortex_seq(self, on_frame: Callable[[List[float]], None]) -> None:
        while True:
            sync_idx = self._buf.find(CUSTOM_SYNC)
            if sync_idx == -1:
                if len(self._buf) > 1:
                    del self._buf[:-1]
                return
            if sync_idx > 0:
                del self._buf[:sync_idx]
            if len(self._buf) < 7:
                return
            count = self._buf[2]
            if count == 0 or count > 64:
                del self._buf[:2]
                continue
            frame_len = 7 + count * 4
            if len(self._buf) < frame_len:
                return
            if self._auto_channels:
                self._lock_channels(count)
            elif count != self.channel_count:
                self.mismatch_count += 1
                self.last_detected_channels = count
                self._emit_diag(f"cortex_seq 通道数不匹配：收到 {count} 路，当前配置 {self.channel_count} 路")
                del self._buf[:frame_len]
                continue
            unpacked = self._seq_fmt.unpack_from(self._buf, 3)  # type: ignore[union-attr]
            del self._buf[:frame_len]
            seq = unpacked[0]
            gap = 0
            if self._last_seq is not None:
                delta = (seq - self._last_seq) & 0xFFFFFFFF
                if 1 < delta < 1_000_000:
                    gap = delta - 1
                    self.dropped_frames += gap
            self._last_seq = seq
            self.pending_seq_gap = gap
            self.frame_count += 1
            on_frame(list(unpacked[1:]))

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
            if self._auto_channels:
                self._lock_channels(count)
            elif count != self.channel_count:
                self.mismatch_count += 1
                self.last_detected_channels = count
                self._emit_diag(f"custom_bin 通道数不匹配：收到 {count} 路，当前配置 {self.channel_count} 路")
                del self._buf[:frame_len]
                continue
            vals = list(self._custom_fmt.unpack_from(self._buf, 3))  # type: ignore[union-attr]
            del self._buf[:frame_len]
            self.frame_count += 1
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
            payload = raw_line.split(":", 1)[1] if ":" in raw_line else raw_line
            parts = [p.strip() for p in payload.split(",") if p.strip()]
            try:
                vals = [float(p) for p in parts]
                if vals:
                    if self._auto_channels:
                        self._lock_channels(len(vals))
                    self.frame_count += 1
                    on_frame(vals)
                    continue
            except ValueError:
                pass
            if on_text is not None:
                on_text(raw_line + "\n")


class _ChunkTimestamper:
    """Assigns monotonic timestamps: exact `idx / Fs` when fixed Fs is given,
    otherwise spreads bursty TCP/USB recv() frames linearly across the chunk interval."""

    def __init__(self, sample_rate_hz: float, t0: float):
        self.sample_rate_hz = float(sample_rate_hz) if sample_rate_hz and sample_rate_hz > 0 else 0.0
        self.t0 = t0
        self._initialized = False
        self._prev_t = 0.0
        self._start_t = 0.0
        self._sample_idx = 0

    def stamp(self, frames: List[List[float]], gaps: List[int]) -> List[Tuple[float, List[float]]]:
        if not frames:
            return []
        now_t = max(0.0, time.perf_counter() - self.t0)
        if not self._initialized:
            self._initialized = True
            if self.sample_rate_hz > 0.0:
                self._start_t = max(0.0, now_t - len(frames) / self.sample_rate_hz)
            else:
                self._prev_t = max(0.0, now_t - 0.01)

        if self.sample_rate_hz > 0.0:
            inv_fs = 1.0 / self.sample_rate_hz
            out: List[Tuple[float, List[float]]] = []
            for vals, gap in zip(frames, gaps):
                if gap > 0:
                    self._sample_idx += gap
                out.append((self._start_t + self._sample_idx * inv_fs, vals))
                self._sample_idx += 1
            return out

        end_t = max(self._prev_t + 1e-6, now_t)
        n = len(frames)
        step = (end_t - self._prev_t) / n
        start_t = self._prev_t
        self._prev_t = end_t
        return [(start_t + (i + 1) * step, vals) for i, vals in enumerate(frames)]


class RTTStreamSource(BaseStreamSource):
    """Connects to OpenOCD's `rtt server start <port> <channel>` TCP endpoint."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9090,
        protocol: str = "justfloat",
        channel_count: int = 8,
        sample_rate_hz: float = 0.0,
        t0: Optional[float] = None,
    ):
        super().__init__(f"OpenOCD RTT ({host}:{port})")
        self.host = host
        self.port = port
        self.protocol = protocol
        self.channel_count = channel_count
        self.sample_rate_hz = float(sample_rate_hz) if sample_rate_hz else 0.0
        self.t0 = t0
        self.decoder: Optional[FrameStreamDecoder] = None
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def start(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None = None,
        on_batch: Optional[Callable[[List[Tuple[float, List[float]]]], None]] = None,
        on_stop: Optional[Callable[[str], None]] = None,
        on_diag: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_channels_detected: Optional[Callable[[int], None]] = None,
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
            args=(on_sample, on_text, on_batch, on_stop, on_diag, on_channels_detected),
            daemon=True,
            name="CortexScope-RTT",
        )
        self._thread.start()
        return True

    def _reader_loop(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None,
        on_batch: Optional[Callable[[List[Tuple[float, List[float]]]], None]],
        on_stop: Optional[Callable[[str], None]],
        on_diag: Optional[Callable[[Dict[str, Any]], None]],
        on_channels_detected: Optional[Callable[[int], None]],
    ) -> None:
        decoder = FrameStreamDecoder(
            self.protocol,
            self.channel_count,
            on_diag=on_diag,
            on_channels_detected=on_channels_detected,
        )
        self.decoder = decoder
        t0 = self.t0 if self.t0 is not None else time.perf_counter()
        stamper = _ChunkTimestamper(self.sample_rate_hz, t0)
        chunk_frames: List[List[float]] = []
        chunk_gaps: List[int] = []

        def collect_frame(vals: List[float]) -> None:
            chunk_frames.append(vals)
            chunk_gaps.append(decoder.pending_seq_gap)
            decoder.pending_seq_gap = 0

        try:
            while not self._stop_event.is_set() and self._sock is not None:
                try:
                    chunk = self._sock.recv(8192)
                except socket.timeout:
                    continue
                if not chunk:
                    self.last_error = "RTT stream closed by remote"
                    break
                chunk_frames.clear()
                chunk_gaps.clear()
                decoder.feed(chunk, collect_frame, on_text)
                if chunk_frames:
                    stamped = stamper.stamp(chunk_frames, chunk_gaps)
                    if on_batch is not None:
                        on_batch(stamped)
                    else:
                        for ts, vals in stamped:
                            on_sample(ts, vals)
        except OSError as exc:
            if not self._stop_event.is_set():
                self.last_error = str(exc)
        finally:
            self.running = False
            if on_stop is not None and not self._stop_event.is_set():
                on_stop(self.last_error or "RTT stream closed")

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
