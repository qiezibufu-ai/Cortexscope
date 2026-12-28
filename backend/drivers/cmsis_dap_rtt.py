"""Native CMSIS-DAP v2 async RTT stream source serialized with SWD Watch reads."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import BaseStreamSource
from .cmsis_dap import CMSISDAPv2Client
from .rtt_stream import FrameStreamDecoder, _ChunkTimestamper


class CMSISDAPNativeRTTStreamSource(BaseStreamSource):
    """High-speed CMSIS-DAP v2 RTT stream sharing the probe via io_lock."""

    def __init__(
        self,
        client: CMSISDAPv2Client,
        io_lock: threading.Lock,
        channel: int = 1,
        protocol: str = "justfloat",
        channel_count: int = 8,
        sample_rate_hz: float = 0.0,
        t0: Optional[float] = None,
        ram_start: int = 0x20000000,
        ram_size: int = 0x20000,
        poll_idle_s: float = 0.0005,
        read_chunk_bytes: int = 4096,
        discard_backlog: bool = True,
    ):
        super().__init__(f"CMSIS-DAP Native RTT (Ch{int(channel)})")
        self.client = client
        self.io_lock = io_lock
        self.channel = int(channel)
        self.protocol = protocol
        self.channel_count = channel_count
        self.sample_rate_hz = float(sample_rate_hz) if sample_rate_hz else 0.0
        self.t0 = t0
        self.ram_start = int(ram_start)
        self.ram_size = int(ram_size)
        self.poll_idle_s = max(0.0002, float(poll_idle_s))
        self.read_chunk_bytes = max(1024, int(read_chunk_bytes))
        self.discard_backlog = bool(discard_backlog)
        self.decoder: Optional[FrameStreamDecoder] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def write_bytes(self, data: bytes) -> int:
        if not self.running:
            raise RuntimeError("CMSIS-DAP Native RTT is not running")
        with self.io_lock:
            return self.client.rtt_write_channel(self.channel, data)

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
        with self.io_lock:
            if not self.client.connected:
                self.last_error = "CMSIS-DAP v2 未连接。"
                return False
            if not self.client.has_rtt_channel(self.channel):
                scan = self.client.scan_rtt(self.ram_start, self.ram_size)
                if not scan.get("found") or not self.client.has_rtt_channel(self.channel):
                    self.last_error = scan.get("error") or f"未检测到 RTT 上行通道 Ch{self.channel}。"
                    return False
            self.client.rtt_sync_channel(
                self.channel,
                discard_backlog=(self.protocol != "raw_text" and self.discard_backlog),
            )

        self._stop_event.clear()
        self.running = True
        self.last_error = ""
        self._thread = threading.Thread(
            target=self._reader_loop,
            args=(on_sample, on_text, on_batch, on_stop, on_diag, on_channels_detected, on_raw),
            daemon=True,
            name=f"CortexScope-DAP-RTT-Ch{self.channel}",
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
            while not self._stop_event.is_set():
                with self.io_lock:
                    if not self.client.connected:
                        self.last_error = "CMSIS-DAP v2 disconnected"
                        break
                    chunk = self.client.rtt_read_channel(self.channel, self.read_chunk_bytes)
                if not chunk:
                    self._stop_event.wait(self.poll_idle_s)
                    continue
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
        except Exception as exc:
            if not self._stop_event.is_set():
                self.last_error = str(exc)
        finally:
            self.running = False
            if on_stop is not None and not self._stop_event.is_set():
                on_stop(self.last_error or "CMSIS-DAP Native RTT stopped")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self.running = False
