"""Crash-safe `.csrec` reader, inspector, and offline WebSocket replay engine."""

from __future__ import annotations

import json
import logging
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from backend.protocol import (
    FRAME_TYPE_SERIAL_STREAM,
    FRAME_TYPE_STREAM,
    FRAME_TYPE_WATCH,
    HEADER_SIZE,
    TS_STRUCT,
    WATCH_CELL_SIZE,
    WATCH_CELL_STRUCT,
)
from backend.publisher import STREAM_QUEUE_MAX, WATCH_QUEUE_MAX, TelemetryHub
from backend.recorder import (
    CHUNK_HEADER_STRUCT,
    CHUNK_META,
    CHUNK_RTT,
    CHUNK_SERIAL,
    CHUNK_WATCH,
    CRC_STRUCT,
    CSREC_MAGIC,
    HEADER_LEN_STRUCT,
)

MAX_HEADER_BYTES = 4 * 1024 * 1024
MAX_CHUNK_BYTES = 64 * 1024 * 1024
DEMO_FILENAME = "demo_foc_20khz.csrec"
_LOG = logging.getLogger("cortexscope.replay")


def bundled_demo_path() -> Optional[Path]:
    """Return path to the bundled zero-hardware FOC Demo `.csrec` asset if present."""
    candidates: List[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "demo_assets" / DEMO_FILENAME)  # type: ignore[attr-defined]
    candidates.append(Path(__file__).resolve().parent / "demo_assets" / DEMO_FILENAME)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def read_recording_header(fh: Any) -> Dict[str, Any]:
    magic = fh.read(len(CSREC_MAGIC))
    if magic != CSREC_MAGIC:
        raise ValueError("不是有效的 .csrec 录制文件（魔数不匹配）")
    len_b = fh.read(HEADER_LEN_STRUCT.size)
    if len(len_b) != HEADER_LEN_STRUCT.size:
        raise ValueError("录制文件头损坏（长度缺失）")
    (meta_len,) = HEADER_LEN_STRUCT.unpack(len_b)
    if meta_len > MAX_HEADER_BYTES:
        raise ValueError("录制文件头过大")
    meta_bytes = fh.read(meta_len)
    if len(meta_bytes) != meta_len:
        raise ValueError("录制文件头截断")
    crc_b = fh.read(CRC_STRUCT.size)
    if len(crc_b) != CRC_STRUCT.size:
        raise ValueError("录制文件头 CRC 缺失")
    (stored_crc,) = CRC_STRUCT.unpack(crc_b)
    computed_crc = zlib.crc32(magic + len_b + meta_bytes) & 0xFFFFFFFF
    if stored_crc != computed_crc:
        raise ValueError("录制文件头 CRC32 校验失败")
    obj = json.loads(meta_bytes.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("录制文件头元数据格式错误")
    return obj


def scan_recording_chunks(path: Path) -> Tuple[Dict[str, Any], List[Tuple[int, int, int, int, bytes]], bool]:
    """Read header and all CRC-valid chunks, stopping cleanly on truncated/corrupt tail."""
    chunks: List[Tuple[int, int, int, int, bytes]] = []
    truncated = False
    with open(path, "rb") as fh:
        meta = read_recording_header(fh)
        while True:
            hdr_b = fh.read(CHUNK_HEADER_STRUCT.size)
            if not hdr_b:
                break
            if len(hdr_b) != CHUNK_HEADER_STRUCT.size:
                truncated = True
                break
            kind, _flags, ch_count, sample_count, chunk_seq, payload_len = CHUNK_HEADER_STRUCT.unpack(hdr_b)
            if payload_len > MAX_CHUNK_BYTES:
                truncated = True
                break
            payload = fh.read(payload_len)
            if len(payload) != payload_len:
                truncated = True
                break
            crc_b = fh.read(CRC_STRUCT.size)
            if len(crc_b) != CRC_STRUCT.size:
                truncated = True
                break
            (stored_crc,) = CRC_STRUCT.unpack(crc_b)
            computed = zlib.crc32(hdr_b + payload) & 0xFFFFFFFF
            if stored_crc != computed:
                truncated = True
                break
            chunks.append((kind, ch_count, sample_count, chunk_seq, payload))
    return meta, chunks, truncated


def iter_recording_chunks(path: Path, state_out: Optional[Dict[str, Any]] = None) -> Iterator[Tuple[int, int, int, int, bytes]]:
    """Streaming CRC32-verified chunk iterator (constant memory even for multi-GB files)."""
    truncated = False
    with open(path, "rb") as fh:
        meta = read_recording_header(fh)
        if state_out is not None:
            state_out["metadata"] = meta
            state_out["truncated_tail"] = False
        while True:
            hdr_b = fh.read(CHUNK_HEADER_STRUCT.size)
            if not hdr_b:
                break
            if len(hdr_b) != CHUNK_HEADER_STRUCT.size:
                truncated = True
                break
            kind, _flags, ch_count, sample_count, chunk_seq, payload_len = CHUNK_HEADER_STRUCT.unpack(hdr_b)
            if payload_len > MAX_CHUNK_BYTES:
                truncated = True
                break
            payload = fh.read(payload_len)
            if len(payload) != payload_len:
                truncated = True
                break
            crc_b = fh.read(CRC_STRUCT.size)
            if len(crc_b) != CRC_STRUCT.size:
                truncated = True
                break
            (stored_crc,) = CRC_STRUCT.unpack(crc_b)
            if stored_crc != (zlib.crc32(hdr_b + payload) & 0xFFFFFFFF):
                truncated = True
                break
            yield (kind, ch_count, sample_count, chunk_seq, payload)
    if state_out is not None:
        state_out["truncated_tail"] = truncated


def decode_watch_payload(ch_count: int, sample_count: int, payload: bytes) -> List[Tuple[float, List[Tuple[float, int]]]]:
    row_size = 8 + ch_count * WATCH_CELL_SIZE
    out: List[Tuple[float, List[Tuple[float, int]]]] = []
    off = 0
    for _ in range(sample_count):
        if off + row_size > len(payload):
            break
        (ts,) = TS_STRUCT.unpack_from(payload, off)
        off += 8
        row: List[Tuple[float, int]] = []
        for _ in range(ch_count):
            val, rbits = WATCH_CELL_STRUCT.unpack_from(payload, off)
            off += WATCH_CELL_SIZE
            row.append((val, rbits))
        out.append((ts, row))
    return out


def decode_stream_payload(ch_count: int, sample_count: int, payload: bytes) -> List[Tuple[float, List[float]]]:
    row_fmt = struct.Struct(f"<d{ch_count}f")
    row_size = row_fmt.size
    out: List[Tuple[float, List[float]]] = []
    off = 0
    for _ in range(sample_count):
        if off + row_size > len(payload):
            break
        unpacked = row_fmt.unpack_from(payload, off)
        off += row_size
        out.append((unpacked[0], list(unpacked[1:])))
    return out


def inspect_recording(path: Path) -> Dict[str, Any]:
    st = path.stat()
    base: Dict[str, Any] = {
        "filename": path.name,
        "path": str(path),
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
        "metadata": {},
        "valid_chunks": 0,
        "truncated_tail": False,
        "watch_samples": 0,
        "rtt_samples": 0,
        "serial_samples": 0,
        "total_samples": 0,
        "gap_events": 0,
        "duration_s": 0.0,
        "valid": False,
    }
    try:
        state: Dict[str, Any] = {}
        t_min: Optional[float] = None
        t_max: Optional[float] = None
        for kind, ch_count, sample_count, _seq, payload in iter_recording_chunks(path, state):
            base["valid_chunks"] += 1
            if kind == CHUNK_META:
                base["gap_events"] += 1
                continue
            if kind == CHUNK_WATCH:
                base["watch_samples"] += sample_count
                row_size = 8 + ch_count * WATCH_CELL_SIZE
            else:
                if kind == CHUNK_RTT:
                    base["rtt_samples"] += sample_count
                elif kind == CHUNK_SERIAL:
                    base["serial_samples"] += sample_count
                row_size = 8 + ch_count * 4
            if sample_count > 0 and len(payload) >= 8:
                (t0,) = TS_STRUCT.unpack_from(payload, 0)
                last_off = (sample_count - 1) * row_size
                (t1,) = TS_STRUCT.unpack_from(payload, last_off) if last_off + 8 <= len(payload) else (t0,)
                t_min = t0 if t_min is None else min(t_min, t0)
                t_max = t1 if t_max is None else max(t_max, t1)
        base["metadata"] = state.get("metadata", {})
        base["truncated_tail"] = bool(state.get("truncated_tail", False))
        base["total_samples"] = base["watch_samples"] + base["rtt_samples"] + base["serial_samples"]
        if t_min is not None and t_max is not None and t_max >= t_min:
            base["duration_s"] = round(t_max - t_min, 3)
        base["valid"] = True
    except Exception as exc:
        base["error"] = str(exc)
    return base


class RecordingReplayer:
    """Streams recorded `.csrec` chunks back through TelemetryHub (with notify_sinks=False)."""

    def __init__(
        self,
        hub: TelemetryHub,
        *,
        is_live_busy: Callable[[], Optional[str]],
        get_watch_gen: Callable[[], int],
        prepare_channels: Callable[[Dict[str, Any], str], None],
        on_finish: Optional[Callable[[], None]] = None,
        has_consumers: Callable[[], bool] = lambda: False,
        activity_lock: Optional[threading.RLock] = None,
    ) -> None:
        self.hub = hub
        self._is_live_busy = is_live_busy
        self._get_watch_gen = get_watch_gen
        self._prepare_channels = prepare_channels
        self._on_finish = on_finish
        self._has_consumers = has_consumers
        self._activity_lock = activity_lock or threading.RLock()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self.running: bool = False
        self.filename: str = ""
        self.path: str = ""
        self.speed: float = 1.0
        self.loop: bool = False
        self.is_demo: bool = False
        self.progress: float = 0.0
        self.samples_sent: int = 0
        self.total_samples: int = 0
        self.truncated_tail: bool = False
        self.last_error: str = ""

    def status_payload(self) -> Dict[str, Any]:
        return {
            "type": "replay_status",
            "running": self.running,
            "filename": self.filename,
            "path": self.path,
            "speed": self.speed,
            "loop": self.loop,
            "demo": self.is_demo,
            "progress": round(self.progress, 4),
            "samples_sent": self.samples_sent,
            "total_samples": self.total_samples,
            "truncated_tail": self.truncated_tail,
            "error": self.last_error,
        }

    def _wait_until(self, target_wall: float) -> bool:
        while not self._stop_event.is_set():
            rem = target_wall - time.perf_counter()
            if rem <= 0.0005:
                return True
            if self._stop_event.wait(min(rem, 0.05)):
                return False
        return False

    def _wait_queue_room(self, q: Any, high_water: int) -> bool:
        while not self._stop_event.is_set() and len(q) >= high_water:
            if self._stop_event.wait(0.005):
                return False
        return not self._stop_event.is_set()

    def start(self, path: Path, speed: float = 1.0, *, loop: bool = False, demo: bool = False) -> Dict[str, Any]:
        if not path.is_file():
            return {**self.status_payload(), "error": f"找不到录制文件：{path}"}
        info = inspect_recording(path)
        if not info.get("valid"):
            return {**self.status_payload(), "error": info.get("error", "无效的录制文件")}
        meta = info.get("metadata") or {}
        cycle_span = float(meta.get("cycle_duration_s") or 0.0)
        if cycle_span <= 0.0:
            cycle_span = max(float(info.get("duration_s") or 0.0) + 5e-5, 0.05)
        with self._activity_lock:
            with self._lock:
                if self.running:
                    return {**self.status_payload(), "error": "当前已有正在进行的回放任务。"}
                busy_reason = self._is_live_busy()
                if busy_reason:
                    return {**self.status_payload(), "error": busy_reason}

                self.filename = path.name
                self.path = str(path)
                self.speed = max(0.0, float(speed))
                self.loop = bool(loop) and self.speed > 0.0
                self.is_demo = bool(demo)
                self.progress = 0.0
                self.samples_sent = 0
                self.total_samples = int(info["total_samples"])
                self.truncated_tail = bool(info["truncated_tail"])
                self.last_error = ""
                self._stop_event.clear()
                self.running = True

                try:
                    self._prepare_channels(meta, path.name)
                    t = threading.Thread(
                        target=self._replay_loop,
                        args=(path, self.speed),
                        kwargs={"loop": self.loop, "cycle_span": cycle_span},
                        daemon=True,
                        name="CortexScope-Replay",
                    )
                    self._thread = t
                    t.start()
                except Exception as exc:
                    self.running = False
                    self.loop = False
                    self.is_demo = False
                    self._thread = None
                    self.last_error = f"回放启动失败：{exc}"
                    if self._on_finish is not None:
                        try:
                            self._on_finish()
                        except Exception:
                            _LOG.exception("Replay cleanup after start failure failed")
                    return {**self.status_payload(), "error": self.last_error}
                _LOG.info(
                    "Replay started: file=%s samples=%d speed=%.2fx loop=%s demo=%s",
                    path.name, self.total_samples, self.speed, self.loop, self.is_demo,
                )
                return self.status_payload()

    def _replay_loop(
        self,
        path: Path,
        speed: float,
        *,
        loop: bool = False,
        cycle_span: float = 1.0,
    ) -> None:
        first_ts: Optional[float] = None
        wall_t0 = time.perf_counter()
        last_status = 0.0
        state: Dict[str, Any] = {}
        watch_hw = max(1024, WATCH_QUEUE_MAX - 2048)
        stream_hw = max(4096, STREAM_QUEUE_MAX - 8192)
        pass_idx = 0
        try:
            while not self._stop_event.is_set():
                pass_sent = 0
                for kind, ch_count, sample_count, _seq, payload in iter_recording_chunks(path, state):
                    if self._stop_event.is_set():
                        break
                    if kind == CHUNK_META:
                        continue
                    if kind == CHUNK_WATCH:
                        rows_w = decode_watch_payload(ch_count, sample_count, payload)
                        wgen = self._get_watch_gen()
                        for ts, row in rows_w:
                            if self._stop_event.is_set():
                                break
                            if first_ts is None:
                                first_ts = ts
                            rel_t = (ts - first_ts) + pass_idx * cycle_span
                            if speed > 0:
                                if not self._wait_until(wall_t0 + rel_t / speed):
                                    break
                            if len(self.hub.watch_queue) >= watch_hw:
                                if not self._wait_queue_room(self.hub.watch_queue, watch_hw):
                                    break
                            self.hub.ingest_watch(wgen, ch_count, rel_t if loop else ts, row, notify_sinks=False)
                            self.samples_sent += 1
                            pass_sent += 1
                    else:
                        rows_s = decode_stream_payload(ch_count, sample_count, payload)
                        if not rows_s:
                            continue
                        if first_ts is None:
                            first_ts = rows_s[0][0]
                        target_q = self.hub.serial_queue if kind == CHUNK_SERIAL else self.hub.stream_queue
                        ts_shift = (-first_ts + pass_idx * cycle_span) if loop else 0.0
                        if speed > 0:
                            max_span = 0.02 * speed
                            idx = 0
                            n_rows = len(rows_s)
                            while idx < n_rows and not self._stop_event.is_set():
                                t_start = rows_s[idx][0]
                                end_idx = idx + 1
                                while end_idx < n_rows and (end_idx - idx) < 256 and (rows_s[end_idx][0] - t_start) <= max_span:
                                    end_idx += 1
                                sub_raw = rows_s[idx:end_idx]
                                last_rel_t = (sub_raw[-1][0] - first_ts) + pass_idx * cycle_span
                                if not self._wait_until(wall_t0 + last_rel_t / speed):
                                    break
                                if not self._wait_queue_room(target_q, stream_hw):
                                    break
                                sub = [(t + ts_shift, vals) for t, vals in sub_raw] if loop else sub_raw
                                with self.hub.queue_lock:
                                    target_q.extend(sub)
                                self.samples_sent += len(sub)
                                pass_sent += len(sub)
                                idx = end_idx
                        else:
                            for off in range(0, len(rows_s), 4096):
                                if self._stop_event.is_set():
                                    break
                                sub = rows_s[off:off + 4096]
                                if not self._wait_queue_room(target_q, stream_hw):
                                    break
                                with self.hub.queue_lock:
                                    target_q.extend(sub)
                                self.samples_sent += len(sub)
                                pass_sent += len(sub)

                    if self.total_samples > 0:
                        self.progress = min(1.0, pass_sent / self.total_samples)
                    now = time.perf_counter()
                    if (now - last_status) >= 0.25:
                        last_status = now
                        self.hub.push_event(self.status_payload())
                if not loop or self._stop_event.is_set() or pass_sent == 0:
                    break
                pass_idx += 1
            if not self._stop_event.is_set() and self._has_consumers():
                drain_deadline = time.perf_counter() + 2.0
                while (
                    not self._stop_event.is_set()
                    and self._has_consumers()
                    and time.perf_counter() < drain_deadline
                    and (self.hub.watch_queue or self.hub.stream_queue or self.hub.serial_queue)
                ):
                    self._stop_event.wait(0.005)
            self.truncated_tail = bool(state.get("truncated_tail", self.truncated_tail))
            if not self._stop_event.is_set():
                self.progress = 1.0
        except Exception as exc:
            self.last_error = f"回放失败：{exc}"
            _LOG.exception("Replay failed")
            self.hub.push_event({"type": "error", "scope": "replay", "message": self.last_error})
        finally:
            with self._activity_lock:
                self.running = False
                self.loop = False
                self.is_demo = False
                if self._on_finish is not None:
                    try:
                        self._on_finish()
                    except Exception:
                        _LOG.exception("Replay restore callback failed")
            self.hub.push_event(self.status_payload())
            _LOG.info("Replay finished: file=%s sent=%d truncated=%s", self.filename, self.samples_sent, self.truncated_tail)

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            t = self._thread
            self._thread = None
            self.running = False
            self.loop = False
            self.is_demo = False
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        return self.status_payload()
