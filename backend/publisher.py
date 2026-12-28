"""Decoupled acquisition hub (Sink fan-out + bounded queues) and isolated WS publisher."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Protocol, Tuple

from websockets.asyncio.server import ServerConnection

WATCH_QUEUE_MAX = 20000
STREAM_QUEUE_MAX = 200000
DEFAULT_SEND_TIMEOUT_S = 1.0
_LOG = logging.getLogger("cortexscope.publisher")


class SampleSink(Protocol):
    """Downstream acquisition consumer (e.g. disk recorder) independent of WebSocket clients."""

    def on_watch(self, ts: float, row: List[Tuple[float, int]]) -> None:
        ...

    def on_stream_batch(self, source: str, batch: List[Tuple[float, List[float]]]) -> None:
        ...


class TelemetryHub:
    """Thread-safe hub decoupling hardware acquisition from WebSocket publishing.

    Registered `SampleSink` instances receive every sample/batch synchronously BEFORE
    WebSocket queuing, so disk recording keeps running even when 0 UI clients are attached.
    """

    def __init__(self) -> None:
        self.queue_lock = threading.Lock()
        self._sinks_lock = threading.Lock()
        self._sinks: Tuple[Any, ...] = ()

        # (watch_gen, channel_count, ts, row)
        self.watch_queue: Deque[Tuple[int, int, float, List[Tuple[float, int]]]] = deque(maxlen=WATCH_QUEUE_MAX)
        self.stream_queue: Deque[Tuple[float, List[float]]] = deque(maxlen=STREAM_QUEUE_MAX)
        self.serial_queue: Deque[Tuple[float, List[float]]] = deque(maxlen=STREAM_QUEUE_MAX)
        self.rtt_text_queue: Deque[str] = deque(maxlen=2000)
        self.serial_text_queue: Deque[str] = deque(maxlen=2000)
        self.event_queue: Deque[Dict[str, Any]] = deque(maxlen=1000)

        self.stream_dropped_queue: int = 0
        self.serial_dropped_queue: int = 0
        self.watch_seq: int = 0
        self.stream_seq: int = 0
        self.serial_seq: int = 0

        # Throttled raw-data preview tap for Raw Monitor dashboard
        self.raw_stats: Dict[str, Dict[str, int]] = {
            "rtt_console": {"rx_bytes": 0, "tx_bytes": 0, "dropped_preview": 0},
            "rtt_stream": {"rx_bytes": 0, "tx_bytes": 0, "dropped_preview": 0},
            "serial": {"rx_bytes": 0, "tx_bytes": 0, "dropped_preview": 0},
        }
        self.raw_rx_bufs: Dict[str, bytearray] = {
            "rtt_console": bytearray(),
            "rtt_stream": bytearray(),
            "serial": bytearray(),
        }
        self.raw_rx_caps: Dict[str, int] = {
            "rtt_console": 4096,
            "rtt_stream": 512,
            "serial": 2048,
        }
        self._raw_flush_intervals: Dict[str, float] = {
            "rtt_console": 0.0,
            "rtt_stream": 0.10,   # 10 Hz preview cap (~5 KB/s max)
            "serial": 0.05,       # 20 Hz preview cap
        }
        self._raw_last_flush: Dict[str, float] = {
            "rtt_console": 0.0,
            "rtt_stream": 0.0,
            "serial": 0.0,
        }
        self.raw_events: Deque[Dict[str, Any]] = deque(maxlen=256)
        self.raw_preview_enabled: bool = True

    def add_sink(self, sink: Any) -> None:
        with self._sinks_lock:
            if sink not in self._sinks:
                self._sinks = (*self._sinks, sink)

    def remove_sink(self, sink: Any) -> None:
        with self._sinks_lock:
            if sink in self._sinks:
                self._sinks = tuple(s for s in self._sinks if s is not sink)

    def _fanout_watch(self, ts: float, row: List[Tuple[float, int]]) -> None:
        sinks = self._sinks
        if not sinks:
            return
        for sink in sinks:
            try:
                sink.on_watch(ts, row)
            except Exception:
                _LOG.exception("Watch sink failed: %r", sink)

    def _fanout_stream(self, source: str, batch: List[Tuple[float, List[float]]]) -> None:
        sinks = self._sinks
        if not sinks or not batch:
            return
        for sink in sinks:
            try:
                sink.on_stream_batch(source, batch)
            except Exception:
                _LOG.exception("Stream sink failed (source=%s): %r", source, sink)

    def ingest_watch(
        self,
        watch_gen: int,
        ch_count: int,
        ts: float,
        row: List[Tuple[float, int]],
        *,
        notify_sinks: bool = True,
    ) -> None:
        if notify_sinks:
            self._fanout_watch(ts, row)
        with self.queue_lock:
            self.watch_queue.append((watch_gen, ch_count, ts, row))

    def ingest_stream_sample(self, ts: float, vals: List[float]) -> None:
        self._fanout_stream("rtt", [(ts, vals)])
        with self.queue_lock:
            if len(self.stream_queue) >= STREAM_QUEUE_MAX:
                self.stream_dropped_queue += 1
            self.stream_queue.append((ts, vals))

    def ingest_stream_batch(self, batch: List[Tuple[float, List[float]]]) -> None:
        if not batch:
            return
        self._fanout_stream("rtt", batch)
        with self.queue_lock:
            overflow = len(self.stream_queue) + len(batch) - STREAM_QUEUE_MAX
            if overflow > 0:
                self.stream_dropped_queue += overflow
            self.stream_queue.extend(batch)

    def ingest_serial_sample(self, ts: float, vals: List[float]) -> None:
        self._fanout_stream("serial", [(ts, vals)])
        with self.queue_lock:
            if len(self.serial_queue) >= STREAM_QUEUE_MAX:
                self.serial_dropped_queue += 1
            self.serial_queue.append((ts, vals))

    def ingest_serial_batch(self, batch: List[Tuple[float, List[float]]]) -> None:
        if not batch:
            return
        self._fanout_stream("serial", batch)
        with self.queue_lock:
            overflow = len(self.serial_queue) + len(batch) - STREAM_QUEUE_MAX
            if overflow > 0:
                self.serial_dropped_queue += overflow
            self.serial_queue.extend(batch)

    def push_rtt_text(self, text: str) -> None:
        with self.queue_lock:
            self.rtt_text_queue.append(text)

    def push_serial_text(self, text: str) -> None:
        with self.queue_lock:
            self.serial_text_queue.append(text)

    def push_event(self, ev: Dict[str, Any]) -> None:
        with self.queue_lock:
            self.event_queue.append(ev)

    def set_raw_preview(self, enabled: bool) -> None:
        with self.queue_lock:
            self.raw_preview_enabled = bool(enabled)
            for k in self._raw_last_flush:
                self._raw_last_flush[k] = 0.0
            if not self.raw_preview_enabled:
                for buf in self.raw_rx_bufs.values():
                    buf.clear()
                self.raw_events.clear()

    def tap_raw_rx(self, source: str, chunk: bytes) -> None:
        if not chunk:
            return
        cap = self.raw_rx_caps.get(source, 8192)
        with self.queue_lock:
            st = self.raw_stats[source]
            st["rx_bytes"] += len(chunk)
            if not self.raw_preview_enabled:
                return
            buf = self.raw_rx_bufs[source]
            avail = cap - len(buf)
            if avail >= len(chunk):
                buf.extend(chunk)
            else:
                if avail > 0:
                    buf.extend(chunk[:avail])
                    st["dropped_preview"] += len(chunk) - avail
                else:
                    st["dropped_preview"] += len(chunk)

    def tap_raw_tx(self, source: str, payload: bytes, written: int, now_ts: float) -> None:
        with self.queue_lock:
            st = self.raw_stats[source]
            # Preserve chronological ordering against buffered RX bytes captured before this TX
            rbuf = self.raw_rx_bufs[source]
            if rbuf:
                self.raw_events.append({
                    "source": source,
                    "dir": "rx",
                    "ts": round(now_ts, 4),
                    "b64": base64.b64encode(bytes(rbuf)).decode("ascii"),
                    "total_rx": st["rx_bytes"],
                    "total_tx": st["tx_bytes"],
                    "dropped": st["dropped_preview"],
                })
                rbuf.clear()
                self._raw_last_flush[source] = time.perf_counter()
            st["tx_bytes"] += written
            self.raw_events.append({
                "source": source,
                "dir": "tx",
                "ts": round(now_ts, 4),
                "b64": base64.b64encode(payload).decode("ascii"),
                "total_rx": st["rx_bytes"],
                "total_tx": st["tx_bytes"],
                "dropped": st["dropped_preview"],
            })

    def drain(self, cur_watch_gen: int, cur_serial_gen: int, session_t0: float) -> Dict[str, Any]:
        watch_batch: List[Tuple[float, List[Tuple[float, int]]]] = []
        watch_ch_count = 0
        stream_batch: List[Tuple[float, List[float]]] = []
        serial_batch: List[Tuple[float, List[float]]] = []
        rtt_chunks: List[str] = []
        serial_chunks: List[str] = []
        raw_chunks: List[Dict[str, Any]] = []
        events: List[Dict[str, Any]] = []

        with self.queue_lock:
            if self.watch_queue:
                while self.watch_queue and len(watch_batch) < 2048:
                    gen, ch_cnt, ts, row = self.watch_queue.popleft()
                    if gen != cur_watch_gen:
                        continue
                    if watch_batch and ch_cnt != watch_ch_count:
                        self.watch_queue.appendleft((gen, ch_cnt, ts, row))
                        break
                    watch_ch_count = ch_cnt
                    watch_batch.append((ts, row))
            if self.stream_queue:
                while self.stream_queue and len(stream_batch) < 4096:
                    stream_batch.append(self.stream_queue.popleft())
            if self.serial_queue:
                while self.serial_queue and len(serial_batch) < 4096:
                    serial_batch.append(self.serial_queue.popleft())
            if self.rtt_text_queue:
                while self.rtt_text_queue:
                    rtt_chunks.append(self.rtt_text_queue.popleft())
            if self.serial_text_queue:
                while self.serial_text_queue:
                    serial_chunks.append(self.serial_text_queue.popleft())
            mono_now = time.perf_counter()
            now_ts = mono_now - session_t0
            for src_key in ("rtt_console", "rtt_stream", "serial"):
                rbuf = self.raw_rx_bufs[src_key]
                if not rbuf:
                    continue
                interval = self._raw_flush_intervals.get(src_key, 0.0)
                last_fl = self._raw_last_flush.get(src_key, 0.0)
                if interval > 0.0 and last_fl > 0.0 and (mono_now - last_fl) < interval:
                    continue
                st = self.raw_stats[src_key]
                self.raw_events.append({
                    "source": src_key,
                    "dir": "rx",
                    "ts": round(now_ts, 4),
                    "b64": base64.b64encode(bytes(rbuf)).decode("ascii"),
                    "total_rx": st["rx_bytes"],
                    "total_tx": st["tx_bytes"],
                    "dropped": st["dropped_preview"],
                })
                rbuf.clear()
                self._raw_last_flush[src_key] = mono_now
            if self.raw_events:
                while self.raw_events:
                    ev_item = self.raw_events.popleft()
                    st = self.raw_stats[ev_item["source"]]
                    ev_item["total_rx"] = st["rx_bytes"]
                    ev_item["total_tx"] = st["tx_bytes"]
                    ev_item["dropped"] = st["dropped_preview"]
                    raw_chunks.append(ev_item)
            if self.event_queue:
                while self.event_queue:
                    ev_obj = self.event_queue.popleft()
                    ev_gen = ev_obj.pop("_serial_gen", None)
                    if ev_gen is not None and ev_gen != cur_serial_gen:
                        continue
                    events.append(ev_obj)

        return {
            "watch_batch": watch_batch,
            "watch_ch_count": watch_ch_count,
            "stream_batch": stream_batch,
            "serial_batch": serial_batch,
            "rtt_chunks": rtt_chunks,
            "serial_chunks": serial_chunks,
            "raw_chunks": raw_chunks,
            "events": events,
        }


class WebSocketPublisher:
    """Broadcasts frames concurrently with per-client timeout isolation."""

    def __init__(self, send_timeout_s: float = DEFAULT_SEND_TIMEOUT_S) -> None:
        self.clients: set[ServerConnection] = set()
        self.send_timeout_s = float(send_timeout_s)

    async def _send_one(self, ws: ServerConnection, data: Any) -> bool:
        try:
            await asyncio.wait_for(ws.send(data), timeout=self.send_timeout_s)
            return True
        except Exception:
            return False

    async def _close_slow_client(self, ws: ServerConnection) -> None:
        close_fn = getattr(ws, "close", None)
        if callable(close_fn):
            try:
                await asyncio.wait_for(close_fn(code=1001, reason="Slow consumer"), timeout=0.5)
                return
            except Exception:
                pass
        transport = getattr(ws, "transport", None)
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass

    async def _broadcast_raw(self, data: Any) -> None:
        if not self.clients:
            return
        snapshot = list(self.clients)
        results = await asyncio.gather(*(self._send_one(ws, data) for ws in snapshot))
        for ws, ok in zip(snapshot, results):
            if not ok:
                self.clients.discard(ws)
                asyncio.create_task(self._close_slow_client(ws))

    async def broadcast_json(self, payload: Dict[str, Any]) -> None:
        if not self.clients:
            return
        raw = json.dumps(payload, allow_nan=False)
        await self._broadcast_raw(raw)

    async def broadcast_bytes(self, payload: bytes) -> None:
        if not self.clients:
            return
        await self._broadcast_raw(payload)
