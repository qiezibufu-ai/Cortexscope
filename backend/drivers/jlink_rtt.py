"""SEGGER J-Link RTT stream sources (TCP 19021 coexistence + serialized Native DLL)."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import BaseStreamSource
from .jlink_dll import JLinkDLLClient
from .rtt_stream import FrameStreamDecoder, RTTStreamSource, _ChunkTimestamper


def build_segger_telnet_channel_cmd(channel: int) -> bytes:
    """Build SEGGER J-Link RTT TELNET channel selection directive."""
    return f"$$SEGGER_TELNET_ConfigStr=RTTCh;{int(channel)}$$".encode("ascii")


class JLinkRttTcpStreamSource(RTTStreamSource):
    """Connects to SEGGER J-Link RTT TELNET TCP port (default 19021) and selects a channel.

    Coexists cleanly with Keil / CLion / Ozone debugging sessions sharing the same J-Link probe.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 19021,
        channel: int = 1,
        protocol: str = "justfloat",
        channel_count: int = 8,
        sample_rate_hz: float = 0.0,
        t0: Optional[float] = None,
    ):
        super().__init__(
            host=host,
            port=port,
            protocol=protocol,
            channel_count=channel_count,
            sample_rate_hz=sample_rate_hz,
            t0=t0,
        )
        self.channel = int(channel)
        self.name = f"J-Link RTT TCP ({host}:{port} Ch{self.channel})"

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
        import socket

        try:
            sock = socket.create_connection((self.host, self.port), timeout=2.0)
            sock.settimeout(0.25)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall(build_segger_telnet_channel_cmd(self.channel))
            self._sock = sock
        except OSError as exc:
            self.last_error = f"J-Link RTT TCP connect failed ({self.host}:{self.port}): {exc}"
            return False

        self._stop_event.clear()
        self.running = True
        self.last_error = ""
        self._thread = threading.Thread(
            target=self._reader_loop,
            args=(on_sample, on_text, on_batch, on_stop, on_diag, on_channels_detected, on_raw),
            daemon=True,
            name=f"CortexScope-JLink-TCP-Ch{self.channel}",
        )
        self._thread.start()
        return True


class JLinkNativeRTTStreamSource(BaseStreamSource):
    """High-speed SEGGER J-Link native DLL RTT stream serialized with Watch SWD reads."""

    def __init__(
        self,
        client: JLinkDLLClient,
        io_lock: threading.Lock,
        channel: int = 1,
        protocol: str = "justfloat",
        channel_count: int = 8,
        sample_rate_hz: float = 0.0,
        t0: Optional[float] = None,
        poll_idle_s: float = 0.001,
        read_chunk_bytes: int = 16384,
    ):
        super().__init__(f"J-Link Native RTT (Ch{int(channel)})")
        self.client = client
        self.io_lock = io_lock
        self.channel = int(channel)
        self.protocol = protocol
        self.channel_count = channel_count
        self.sample_rate_hz = float(sample_rate_hz) if sample_rate_hz else 0.0
        self.t0 = t0
        self.poll_idle_s = max(0.0002, float(poll_idle_s))
        self.read_chunk_bytes = max(1024, int(read_chunk_bytes))
        self.decoder: Optional[FrameStreamDecoder] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def write_bytes(self, data: bytes) -> int:
        if not self.running:
            raise RuntimeError("J-Link Native RTT is not running")
        with self.io_lock:
            return self.client.rtt_write(self.channel, data)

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
            if not self.client.connected or not self.client.rtt_start():
                self.last_error = "J-Link 原生 RTT 启动失败（请确认 DLL 支持 RTTERMINAL 接口）。"
                return False
        self._stop_event.clear()
        self.running = True
        self.last_error = ""
        self._thread = threading.Thread(
            target=self._reader_loop,
            args=(on_sample, on_text, on_batch, on_stop, on_diag, on_channels_detected, on_raw),
            daemon=True,
            name=f"CortexScope-JLink-RTT-Ch{self.channel}",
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
                        self.last_error = "J-Link disconnected"
                        break
                    chunk = self.client.rtt_read(self.channel, self.read_chunk_bytes)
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
                on_stop(self.last_error or "J-Link Native RTT stopped")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self.running = False
