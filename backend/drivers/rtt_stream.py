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

import codecs
import math
from collections import deque
import socket
import struct
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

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
        self._pending_sync_frame: Optional[Tuple[float, ...]] = None
        self._pending_auto_ch = 0
        self._last_seq: Optional[int] = None
        self._last_diag_ts = 0.0
        self.frame_count = 0
        self.mismatch_count = 0
        self.dropped_frames = 0
        self.last_detected_channels = 0
        self.pending_seq_gap = 0
        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")("replace")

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
                decoded = self._utf8_decoder.decode(chunk, final=False)
                if decoded:
                    on_text(decoded)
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
            self._pending_sync_frame = None

    def _decode_justfloat(self, on_frame: Callable[[Any], None]) -> None:
        buf = self._buf
        buf_len = len(buf)
        pos = 0
        tail = JUSTFLOAT_TAIL
        frames_added = 0

        if not self._auto_channels:
            expected = self._jf_payload_len
            stride = expected + 4
            unpack_from = self._jf_fmt.unpack_from  # type: ignore[union-attr]
            synced = self._synced
            while pos < buf_len:
                if synced and pos + stride <= buf_len and buf[pos + expected : pos + stride] == tail:
                    on_frame(unpack_from(buf, pos))
                    pos += stride
                    frames_added += 1
                    continue
                tail_idx = buf.find(tail, pos)
                if tail_idx == -1:
                    break
                frame_len = tail_idx - pos
                if frame_len == expected:
                    if self._pending_sync_frame is not None:
                        on_frame(self._pending_sync_frame)
                        self._pending_sync_frame = None
                        frames_added += 1
                    on_frame(unpack_from(buf, pos))
                    pos = tail_idx + 4
                    synced = True
                    frames_added += 1
                elif not synced and frame_len > expected:
                    if self._pending_sync_frame is None:
                        # Hold candidate tail until next exact-width frame confirms alignment.
                        self._pending_sync_frame = unpack_from(buf, tail_idx - expected)
                    else:
                        self._pending_sync_frame = None
                        self.mismatch_count += 1
                        if frame_len > 0 and (frame_len & 3) == 0:
                            self.last_detected_channels = frame_len >> 2
                            self._emit_diag(
                                f"JustFloat 通道数不匹配：检测到 {self.last_detected_channels} 路，当前配置 {self.channel_count} 路"
                            )
                        else:
                            self._emit_diag(
                                f"JustFloat 帧宽异常：{frame_len}B，预期 {expected}B（{self.channel_count} 路）"
                            )
                    pos = tail_idx + 4
                else:
                    self._pending_sync_frame = None
                    self.mismatch_count += 1
                    if frame_len > 0 and (frame_len & 3) == 0:
                        self.last_detected_channels = frame_len >> 2
                        self._emit_diag(
                            f"JustFloat 通道数不匹配：检测到 {self.last_detected_channels} 路，当前配置 {self.channel_count} 路"
                        )
                    else:
                        self._emit_diag(
                            f"JustFloat 帧宽异常：{frame_len}B，预期 {expected}B（{self.channel_count} 路）"
                        )
                    pos = tail_idx + 4
            self._synced = synced
            if frames_added:
                self.frame_count += frames_added
            if pos:
                del buf[:pos]
            return

        # Auto-channel lock path
        while pos < buf_len:
            tail_idx = buf.find(tail, pos)
            if tail_idx == -1:
                break
            frame_len = tail_idx - pos
            if 4 <= frame_len <= 256 and (frame_len & 3) == 0:
                cand = frame_len >> 2
                if cand == self._pending_auto_ch:
                    self._lock_channels(cand)
                    vals = self._jf_fmt.unpack_from(buf, pos)  # type: ignore[union-attr]
                    pos = tail_idx + 4
                    self._synced = True
                    self.frame_count += 1
                    on_frame(vals)
                    if pos:
                        del buf[:pos]
                    self._decode_justfloat(on_frame)
                    return
                self._pending_auto_ch = cand
            else:
                self._pending_auto_ch = 0
            pos = tail_idx + 4
        if pos:
            del buf[:pos]

    def _decode_cortex_seq(self, on_frame: Callable[[Any], None]) -> None:
        buf = self._buf
        buf_len = len(buf)
        pos = 0
        sync = CUSTOM_SYNC
        auto = self._auto_channels
        expected_ch = self.channel_count
        frame_len = 0 if auto else (7 + expected_ch * 4)
        unpack_from = self._seq_fmt.unpack_from if not auto and self._seq_fmt is not None else None
        last_seq = self._last_seq
        dropped = self.dropped_frames
        frames_added = 0

        while True:
            if not auto and unpack_from is not None:
                if pos + frame_len <= buf_len and buf[pos] == 0xAA and buf[pos + 1] == 0x55 and buf[pos + 2] == expected_ch:
                    unpacked = unpack_from(buf, pos + 3)
                    pos += frame_len
                    seq = unpacked[0]
                    if last_seq is not None:
                        delta = (seq - last_seq) & 0xFFFFFFFF
                        if 1 < delta < 1_000_000:
                            gap = delta - 1
                            dropped += gap
                            self.pending_seq_gap = gap
                    last_seq = seq
                    frames_added += 1
                    on_frame(unpacked[1:])
                    continue

            sync_idx = buf.find(sync, pos)
            if sync_idx == -1:
                keep_from = max(pos, buf_len - 1)
                if keep_from:
                    del buf[:keep_from]
                self._last_seq = last_seq
                self.dropped_frames = dropped
                if frames_added:
                    self.frame_count += frames_added
                return
            pos = sync_idx
            if buf_len - pos < 7:
                break
            count = buf[pos + 2]
            if count == 0 or count > 64:
                pos += 2
                continue
            cur_len = 7 + count * 4
            if buf_len - pos < cur_len:
                break
            if auto:
                self._lock_channels(count)
                auto = False
                expected_ch = count
                frame_len = cur_len
                unpack_from = self._seq_fmt.unpack_from  # type: ignore[union-attr]
            elif count != expected_ch:
                self.mismatch_count += 1
                self.last_detected_channels = count
                self._emit_diag(f"cortex_seq 通道数不匹配：收到 {count} 路，当前配置 {expected_ch} 路")
                pos += cur_len
                continue
            unpacked = unpack_from(buf, pos + 3)  # type: ignore[misc]
            pos += cur_len
            seq = unpacked[0]
            if last_seq is not None:
                delta = (seq - last_seq) & 0xFFFFFFFF
                if 1 < delta < 1_000_000:
                    gap = delta - 1
                    dropped += gap
                    self.pending_seq_gap = gap
            last_seq = seq
            frames_added += 1
            on_frame(unpacked[1:])

        self._last_seq = last_seq
        self.dropped_frames = dropped
        if frames_added:
            self.frame_count += frames_added
        if pos:
            del buf[:pos]

    def _decode_custom_bin(self, on_frame: Callable[[Any], None]) -> None:
        buf = self._buf
        buf_len = len(buf)
        pos = 0
        sync = CUSTOM_SYNC
        auto = self._auto_channels
        expected_ch = self.channel_count
        frame_len = 0 if auto else (3 + expected_ch * 4)
        unpack_from = self._custom_fmt.unpack_from if not auto and self._custom_fmt is not None else None
        frames_added = 0

        while True:
            if not auto and unpack_from is not None:
                if pos + frame_len <= buf_len and buf[pos] == 0xAA and buf[pos + 1] == 0x55 and buf[pos + 2] == expected_ch:
                    vals = unpack_from(buf, pos + 3)
                    pos += frame_len
                    frames_added += 1
                    on_frame(vals)
                    continue

            sync_idx = buf.find(sync, pos)
            if sync_idx == -1:
                keep_from = max(pos, buf_len - 1)
                if keep_from:
                    del buf[:keep_from]
                if frames_added:
                    self.frame_count += frames_added
                return
            pos = sync_idx
            if buf_len - pos < 3:
                break
            count = buf[pos + 2]
            if count == 0 or count > 64:
                pos += 2
                continue
            cur_len = 3 + count * 4
            if buf_len - pos < cur_len:
                break
            if auto:
                self._lock_channels(count)
                auto = False
                expected_ch = count
                frame_len = cur_len
                unpack_from = self._custom_fmt.unpack_from  # type: ignore[union-attr]
            elif count != expected_ch:
                self.mismatch_count += 1
                self.last_detected_channels = count
                self._emit_diag(f"custom_bin 通道数不匹配：收到 {count} 路，当前配置 {expected_ch} 路")
                pos += cur_len
                continue
            vals = unpack_from(buf, pos + 3)  # type: ignore[misc]
            pos += cur_len
            frames_added += 1
            on_frame(vals)

        if frames_added:
            self.frame_count += frames_added
        if pos:
            del buf[:pos]

    def _decode_firewater(
        self,
        on_frame: Callable[[List[float]], None],
        on_text: Callable[[str], None] | None,
    ) -> None:
        buf = self._buf
        pos = 0
        frames_added = 0
        while True:
            nl = buf.find(b"\n", pos)
            if nl == -1:
                break
            raw_line = bytes(buf[pos:nl]).decode("utf-8", errors="replace").strip()
            pos = nl + 1
            if not raw_line:
                continue
            payload = raw_line.split(":", 1)[1] if ":" in raw_line else raw_line
            raw_parts = [p.strip() for p in payload.split(",")]
            if raw_parts and any(raw_parts):
                try:
                    vals: List[float] = []
                    valid_count = 0
                    for p in raw_parts:
                        if not p:
                            vals.append(math.nan)
                        else:
                            vals.append(float(p))
                            valid_count += 1
                    if valid_count > 0:
                        if self._auto_channels:
                            self._lock_channels(len(vals))
                        frames_added += 1
                        on_frame(vals)
                        continue
                except ValueError:
                    pass
            if on_text is not None:
                on_text(raw_line + "\n")
        if frames_added:
            self.frame_count += frames_added
        if pos:
            del buf[:pos]


class _ChunkTimestamper:
    """Assigns strictly monotonic timestamps:
    - Fixed Fs mode: `1 / Fs` step with gentle startup-backlog pull-back and
      +/-0.15% crystal-ppm trim so fixed-Fs streams stay locked to wall time.
    - Auto clock mode: dual-window (3.0 s steady / 0.35 s step-detect) rate
      estimator + low-pass damped DPLL so OpenOCD RTT bursts never wobble."""

    def __init__(
        self,
        sample_rate_hz: float,
        t0: float,
        on_diag: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.sample_rate_hz = float(sample_rate_hz) if sample_rate_hz and sample_rate_hz > 0 else 0.0
        self.t0 = t0
        self._on_diag = on_diag
        self._initialized = False
        self._fixed_init_t = 0.0
        self._fixed_win_t = 0.0
        self._fixed_win_slots = 0
        self._last_drift_diag_t = -1e9
        self.clock_drift_s = 0.0
        self.measured_fs_hz = 0.0
        self._cursor_t = 0.0
        self._last_recv_t = 0.0
        self._est_dt = 0.0
        self._last_step = 0.0
        self._err_lpf = 0.0
        self._hist: Deque[Tuple[float, int]] = deque()
        self._short_hist: Deque[Tuple[float, int]] = deque()
        self._hist_frames = 0

    def stamp(
        self,
        frames: List[List[float]],
        gaps: List[int],
        now_t: Optional[float] = None,
    ) -> List[Tuple[float, List[float]]]:
        if not frames:
            return []
        if now_t is None:
            now_t = max(0.0, time.perf_counter() - self.t0)
        n = len(frames)
        has_gaps = any(gaps)
        total_slots = n + sum(g for g in gaps if g > 0) if has_gaps else n

        if self.sample_rate_hz > 0.0:
            inv_fs = 1.0 / self.sample_rate_hz
            if not self._initialized:
                self._initialized = True
                self._fixed_init_t = now_t
                self._fixed_win_t = now_t
                self._fixed_win_slots = total_slots
                self._cursor_t = max(0.0, now_t - total_slots * inv_fs)
                self._last_recv_t = now_t
                self._err_lpf = 0.0
                step = inv_fs
            else:
                chunk_elapsed = now_t - self._last_recv_t
                if chunk_elapsed > 0.45:
                    self._cursor_t = max(self._cursor_t, now_t - total_slots * inv_fs)
                    self._fixed_win_t = now_t
                    self._fixed_win_slots = total_slots
                    self._err_lpf = 0.0
                    step = inv_fs
                else:
                    self._fixed_win_slots += total_slots
                    err = now_t - (self._cursor_t + total_slots * inv_fs)
                    ce = max(0.001, min(0.2, chunk_elapsed))
                    alpha = min(0.25, ce / (0.5 + ce))
                    self._err_lpf = (1.0 - alpha) * self._err_lpf + alpha * err
                    if err > 0.25:
                        self._cursor_t = max(self._cursor_t, now_t - total_slots * inv_fs)
                        self._err_lpf = 0.0
                        step = inv_fs
                    elif (now_t - self._fixed_init_t) <= 3.0 and self._err_lpf < -0.012:
                        adj = max(-0.025 * inv_fs, self._err_lpf * 0.04 / max(total_slots, 1))
                        step = inv_fs + adj
                    else:
                        adj = max(-0.0015 * inv_fs, min(0.0015 * inv_fs, self._err_lpf * 0.015 / max(total_slots, 1)))
                        step = inv_fs + adj

            cursor = self._cursor_t
            self._last_recv_t = now_t
            if not has_gaps:
                self._cursor_t = cursor + n * step
                out_pts = [(cursor + (i + 1) * step, frames[i]) for i in range(n)]
            else:
                out_pts = []
                for vals, gap in zip(frames, gaps):
                    if gap > 0:
                        cursor += gap * step
                    cursor += step
                    out_pts.append((cursor, vals))
                self._cursor_t = cursor

            self.clock_drift_s = self._cursor_t - now_t
            win_elapsed = now_t - self._fixed_win_t
            if win_elapsed >= 5.0 and self._fixed_win_slots > 0:
                measured_fs = self._fixed_win_slots / win_elapsed
                self.measured_fs_hz = measured_fs
                rel_err = abs(measured_fs - self.sample_rate_hz) / self.sample_rate_hz
                if rel_err > 0.005 and abs(self.clock_drift_s) > 0.25 and (now_t - self._last_drift_diag_t) >= 15.0:
                    self._last_drift_diag_t = now_t
                    if self._on_diag is not None:
                        self._on_diag({
                            "protocol": "clock",
                            "configured_fs_hz": self.sample_rate_hz,
                            "measured_fs_hz": round(measured_fs, 1),
                            "clock_drift_s": round(self.clock_drift_s, 3),
                            "message": (
                                f"固定采样率时钟偏移：配置 {self.sample_rate_hz:.0f} Hz，"
                                f"主机实测 {measured_fs:.1f} Hz，累计偏移 {self.clock_drift_s:+.3f} s；"
                                "建议将固定 Fs Hz 设为 0（自动 DPLL）或修正配置值。"
                            ),
                        })
            return out_pts

        if not self._initialized:
            self._initialized = True
            step = max(1e-5, min(0.01, 0.01 / max(total_slots, 1)))
            start_t = max(0.0, now_t - total_slots * step)
            cursor = start_t
            if not has_gaps:
                self._cursor_t = cursor + n * step
                out = [(cursor + (i + 1) * step, frames[i]) for i in range(n)]
            else:
                out = []
                for vals, gap in zip(frames, gaps):
                    if gap > 0:
                        cursor += gap * step
                    cursor += step
                    out.append((cursor, vals))
                self._cursor_t = cursor
            self._last_step = step
            self._last_recv_t = now_t
            self._err_lpf = 0.0
            self._hist.append((now_t, total_slots))
            self._short_hist.append((now_t, total_slots))
            self._hist_frames = total_slots
            return out

        if (now_t - self._last_recv_t) > 0.45:
            # Stream paused and resumed: reset windows and jump cursor forward cleanly
            fallback_dt = self._est_dt if self._est_dt > 0.0 else (self._last_step or 0.001)
            self._hist.clear()
            self._short_hist.clear()
            self._hist_frames = total_slots
            self._err_lpf = 0.0
            self._cursor_t = max(self._cursor_t, now_t - total_slots * fallback_dt)
            self._hist.append((now_t, total_slots))
            self._short_hist.append((now_t, total_slots))
            step = fallback_dt
        else:
            self._hist_frames += total_slots
            self._hist.append((now_t, self._hist_frames))
            self._short_hist.append((now_t, self._hist_frames))
            while len(self._hist) > 2 and (now_t - self._hist[0][0]) > 3.0:
                self._hist.popleft()
            while len(self._short_hist) > 2 and (now_t - self._short_hist[0][0]) > 0.35:
                self._short_hist.popleft()

            s_dt = now_t - self._short_hist[0][0]
            s_slots = self._hist_frames - self._short_hist[0][1]
            step_jumped = False
            if s_dt >= 0.15 and s_slots > 0 and self._est_dt > 0.0:
                short_meas = max(1e-6, min(1.0, s_dt / s_slots))
                if abs(short_meas - self._est_dt) / self._est_dt > 0.18:
                    self._est_dt = 0.5 * self._est_dt + 0.5 * short_meas
                    self._hist = deque(self._short_hist)
                    self._err_lpf = 0.0
                    step_jumped = True

            if not step_jumped:
                win_dt = now_t - self._hist[0][0]
                win_slots = self._hist_frames - self._hist[0][1]
                if win_dt >= 0.04 and win_slots > 0:
                    measured_dt = max(1e-6, min(1.0, win_dt / win_slots))
                    if self._est_dt <= 0.0:
                        self._est_dt = measured_dt
                    elif win_dt < 0.6:
                        self._est_dt = 0.85 * self._est_dt + 0.15 * measured_dt
                    else:
                        self._est_dt = 0.96 * self._est_dt + 0.04 * measured_dt

            if self._est_dt > 0.0:
                dt = self._est_dt
            else:
                # Cold start: bound chunk span to actual elapsed time so small->large burst never jumps
                span_est = min(0.02, max(0.001, now_t - self._last_recv_t))
                dt = max(1e-6, span_est / max(total_slots, 1))

            err = now_t - (self._cursor_t + total_slots * dt)
            ce = max(0.001, min(0.2, now_t - self._last_recv_t))
            alpha = min(0.25, ce / (0.6 + ce))
            self._err_lpf = (1.0 - alpha) * self._err_lpf + alpha * err

            if err > 0.25:
                self._cursor_t = max(self._cursor_t, now_t - total_slots * dt)
                self._err_lpf = 0.0
                step = dt
            elif err < -0.25:
                step = dt * 0.85
            elif abs(self._err_lpf) > 0.08:
                adj = max(-0.025 * dt, min(0.025 * dt, self._err_lpf * 0.05 / max(total_slots, 1)))
                step = dt + adj
            else:
                adj = max(-0.0015 * dt, min(0.0015 * dt, self._err_lpf * 0.015 / max(total_slots, 1)))
                step = dt + adj

        cursor = self._cursor_t
        self._last_step = step
        self._last_recv_t = now_t
        if not has_gaps:
            self._cursor_t = cursor + n * step
            return [(cursor + (i + 1) * step, frames[i]) for i in range(n)]
        out = []
        for vals, gap in zip(frames, gaps):
            if gap > 0:
                cursor += gap * step
            cursor += step
            out.append((cursor, vals))
        self._cursor_t = cursor
        return out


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
        self._write_lock = threading.Lock()

    def write_bytes(self, data: bytes) -> int:
        with self._write_lock:
            sock = self._sock
            if sock is None or not self.running:
                raise RuntimeError("RTT TCP stream is not connected")
            sock.sendall(data)
            return len(data)

    def start(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None = None,
        on_batch: Optional[Callable[[List[Tuple[float, List[float]]]], None]] = None,
        on_stop: Optional[Callable[[str], None]] = None,
        on_diag: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_channels_detected: Optional[Callable[[int], None]] = None,
        on_raw: Optional[Callable[[bytes], None]] = None,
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
            args=(on_sample, on_text, on_batch, on_stop, on_diag, on_channels_detected, on_raw),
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
        on_raw: Optional[Callable[[bytes], None]],
    ) -> None:
        decoder = FrameStreamDecoder(
            self.protocol,
            self.channel_count,
            on_diag=on_diag,
            on_channels_detected=on_channels_detected,
        )
        self.decoder = decoder
        t0 = self.t0 if self.t0 is not None else time.perf_counter()
        stamper = _ChunkTimestamper(self.sample_rate_hz, t0, on_diag=on_diag)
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
                if on_raw is not None:
                    on_raw(chunk)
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
