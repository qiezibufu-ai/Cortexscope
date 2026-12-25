"""High-speed UART / USB-CDC serial telemetry stream using shared FrameStreamDecoder."""

from __future__ import annotations

import threading
import time
from typing import Callable, Dict, List, Optional

import serial
from serial.tools import list_ports

from .base import BaseStreamSource
from .rtt_stream import FrameStreamDecoder


def list_serial_ports() -> List[Dict[str, str]]:
    ports = []
    for p in list_ports.comports():
        ports.append({"device": p.device, "description": p.description or p.device})
    ports.sort(key=lambda item: item["device"])
    return ports


class SerialStreamSource(BaseStreamSource):
    """High-speed serial stream source supporting JustFloat / FireWater / Custom Binary."""

    def __init__(
        self,
        port: str,
        baudrate: int = 921600,
        protocol: str = "justfloat",
        channel_count: int = 6,
    ):
        super().__init__(f"Serial ({port} @ {baudrate})")
        self.port = port
        self.baudrate = int(baudrate)
        self.protocol = protocol
        self.channel_count = channel_count
        self._ser: Optional[serial.Serial] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def start(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None = None,
    ) -> bool:
        self.stop()
        try:
            self._ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=0.05,
            )
        except Exception as exc:
            self.last_error = f"Serial open failed ({self.port}): {exc}"
            return False

        self._stop_event.clear()
        self.running = True
        self.last_error = ""
        self._thread = threading.Thread(
            target=self._reader_loop,
            args=(on_sample, on_text),
            daemon=True,
            name=f"CortexScope-Serial-{self.port}",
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
            while not self._stop_event.is_set() and self._ser is not None:
                waiting = self._ser.in_waiting
                chunk = self._ser.read(max(1, min(waiting or 64, 4096)))
                if chunk:
                    decoder.feed(chunk, emit_frame, on_text)
        except Exception as exc:
            if not self._stop_event.is_set():
                self.last_error = str(exc)
        finally:
            self.running = False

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
