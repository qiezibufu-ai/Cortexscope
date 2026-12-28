"""High-speed UART / USB-CDC serial telemetry stream using shared FrameStreamDecoder."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import serial
from serial.tools import list_ports

from .base import BaseStreamSource
from .rtt_stream import FrameStreamDecoder, _ChunkTimestamper


def list_serial_ports() -> List[Dict[str, str]]:
    ports = []
    for p in list_ports.comports():
        ports.append({"device": p.device, "description": p.description or p.device})
    ports.sort(key=lambda item: item["device"])
    return ports


class SerialStreamSource(BaseStreamSource):
    """High-speed serial stream source supporting JustFloat / cortex_seq / FireWater / Custom Binary."""

    def __init__(
        self,
        port: str,
        baudrate: int = 921600,
        protocol: str = "justfloat",
        channel_count: int = 8,
        sample_rate_hz: float = 0.0,
        t0: Optional[float] = None,
    ):
        super().__init__(f"Serial ({port} @ {baudrate})")
        self.port = port
        self.baudrate = int(baudrate)
        self.protocol = protocol
        self.channel_count = channel_count
        self.sample_rate_hz = float(sample_rate_hz) if sample_rate_hz else 0.0
        self.t0 = t0
        self.decoder: Optional[FrameStreamDecoder] = None
        self._ser: Optional[serial.Serial] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._write_lock = threading.Lock()

    def write_bytes(self, data: bytes) -> int:
        with self._write_lock:
            ser = self._ser
            if ser is None or not ser.is_open:
                raise RuntimeError("Serial port is not open")
            written = ser.write(data)
            return int(written if written is not None else len(data))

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
            self._ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=0.05,
                write_timeout=1.0,
            )
        except Exception as exc:
            self.last_error = f"Serial open failed ({self.port}): {exc}"
            return False

        self._stop_event.clear()
        self.running = True
        self.last_error = ""
        self._thread = threading.Thread(
            target=self._reader_loop,
            args=(on_sample, on_text, on_batch, on_stop, on_diag, on_channels_detected, on_raw),
            daemon=True,
            name=f"CortexScope-Serial-{self.port}",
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
            while not self._stop_event.is_set() and self._ser is not None:
                waiting = self._ser.in_waiting
                chunk = self._ser.read(max(1, min(waiting or 64, 4096)))
                if chunk:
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
                on_stop(self.last_error or "Serial stream closed")

    def stop(self) -> None:
        self._stop_event.set()
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self.running = False
