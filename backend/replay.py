"""Crash-safe `.csrec` reader, inspector, and k-way time-merged offline WebSocket replay engine."""

from __future__ import annotations

import json
import logging
import math
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from backend.protocol import (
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
_KIND_ORDER: Dict[int, int] = {CHUNK_WATCH: 0, CHUNK_RTT: 1, CHUNK_SERIAL: 2}
_LOG = logging.getLogger("cortexscope.replay")

# (payload_offset, kind, ch_count, sample_count, payload_len, t_first, t_last)
_ChunkIndexEntry = Tuple[int, int, int, int, int, float, float]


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


def index_recording_streams(path: Path) -> Dict[str, Any]:
    """Single-pass CRC32-verified scan producing lightweight per-source chunk offset indexes."""
    streams: Dict[int, List[_ChunkIndexEntry]] = {
        CHUNK_WATCH: [],
        CHUNK_RTT: [],
        CHUNK_SERIAL: [],
    }
    meta_events: List[Tuple[float, Dict[str, Any]]] = []
    detected_channels: Dict[str, int] = {}
    t_min: Optional[float] = None
    t_max: Optional[float] = None
    truncated = False
    valid_chunks = 0
    watch_samples = 0
    rtt_samples = 0
    serial_samples = 0
    gap_events = 0
    last_seen_ts = 0.0

    with open(path, "rb") as fh:
        meta = read_recording_header(fh)
        while True:
            hdr_b = fh.read(CHUNK_HEADER_STRUCT.size)
            if not hdr_b:
                break
            if len(hdr_b) != CHUNK_HEADER_STRUCT.size:
                truncated = True
                break
            kind, _flags, ch_count, sample_count, _chunk_seq, payload_len = CHUNK_HEADER_STRUCT.unpack(hdr_b)
            if payload_len > MAX_CHUNK_BYTES:
                truncated = True
                break
            payload_off = fh.tell()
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

            valid_chunks += 1
            if kind == CHUNK_META:
                gap_events += 1
                try:
                    ev_obj = json.loads(payload.decode("utf-8"))
                except Exception:
                    ev_obj = {"event": "drop_gap"}
                if isinstance(ev_obj, dict):
                    anchor = ev_obj.get("first_ts")
                    try:
                        anchor_ts = float(anchor) if anchor is not None else last_seen_ts
                    except (TypeError, ValueError):
                        anchor_ts = last_seen_ts
                    meta_events.append((anchor_ts, ev_obj))
                continue

            if kind not in streams or sample_count <= 0 or ch_count <= 0:
                continue

            if kind == CHUNK_WATCH:
                watch_samples += sample_count
                row_size = 8 + ch_count * WATCH_CELL_SIZE
                detected_channels.setdefault("watch", ch_count)
            else:
                if kind == CHUNK_RTT:
                    rtt_samples += sample_count
                    detected_channels.setdefault("rtt", ch_count)
                elif kind == CHUNK_SERIAL:
                    serial_samples += sample_count
                    detected_channels.setdefault("serial", ch_count)
                row_size = 8 + ch_count * 4

            if len(payload) < 8:
                continue
            (t0,) = TS_STRUCT.unpack_from(payload, 0)
            last_off = (sample_count - 1) * row_size
            (t1,) = TS_STRUCT.unpack_from(payload, last_off) if last_off + 8 <= len(payload) else (t0,)
            last_seen_ts = max(last_seen_ts, t1)
            t_min = t0 if t_min is None else min(t_min, t0)
            t_max = t1 if t_max is None else max(t_max, t1)
            streams[kind].append((payload_off, kind, ch_count, sample_count, payload_len, t0, t1))

    meta_events.sort(key=lambda item: item[0])
    return {
        "metadata": meta,
        "truncated_tail": truncated,
        "valid_chunks": valid_chunks,
        "watch_samples": watch_samples,
        "rtt_samples": rtt_samples,
        "serial_samples": serial_samples,
        "total_samples": watch_samples + rtt_samples + serial_samples,
        "gap_events": gap_events,
        "global_first_ts": t_min,
        "global_last_ts": t_max,
        "duration_s": round(t_max - t_min, 3) if (t_min is not None and t_max is not None and t_max >= t_min) else 0.0,
        "detected_channels": detected_channels,
        "streams": streams,
        "meta_events": meta_events,
    }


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
        "detected_channels": {},
        "valid": False,
    }
    try:
        idx = index_recording_streams(path)
        for key in (
            "metadata",
            "valid_chunks",
            "truncated_tail",
            "watch_samples",
            "rtt_samples",
            "serial_samples",
            "total_samples",
            "gap_events",
            "duration_s",
            "detected_channels",
        ):
            base[key] = idx[key]
        base["valid"] = True
    except Exception as exc:
        base["error"] = str(exc)
    return base


class _SourceCursor:
    """Lazy per-source chunk reader keeping at most one decoded chunk per active source."""

    def __init__(self, fh: Any, kind: int, entries: List[_ChunkIndexEntry]) -> None:
        self._fh = fh
        self.kind = kind
        self._entries = entries
        self._entry_idx = 0
        self.rows: List[Any] = []
        self.row_idx = 0
        self.ch_count = 0
        self._load_next()

    def _load_next(self) -> bool:
        while self._entry_idx < len(self._entries):
            payload_off, _kind, ch_count, sample_count, payload_len, _t0, _t1 = self._entries[self._entry_idx]
            self._entry_idx += 1
            self._fh.seek(payload_off)
            payload = self._fh.read(payload_len)
            if len(payload) != payload_len:
                continue
            rows = (
                decode_watch_payload(ch_count, sample_count, payload)
                if self.kind == CHUNK_WATCH
                else decode_stream_payload(ch_count, sample_count, payload)
            )
            if rows:
                self.rows = rows
                self.row_idx = 0
                self.ch_count = ch_count
                return True
        self.rows = []
        self.row_idx = 0
        return False

    def has_next(self) -> bool:
        if self.row_idx < len(self.rows):
            return True
        return self._load_next()

    def next_ts(self) -> float:
        return float(self.rows[self.row_idx][0])

    def advance(self, new_idx: int) -> None:
        self.row_idx = new_idx
        if self.row_idx >= len(self.rows):
            self._load_next()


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
        meta = dict(info.get("metadata") or {})
        det = info.get("detected_channels") or {}
        det_rtt = int(det.get("rtt") or 0)
        if det_rtt > 0 and (not isinstance(meta.get("rtt_channels"), list) or len(meta["rtt_channels"]) != det_rtt):
            meta["rtt_channels"] = [f"ch{i + 1}" for i in range(det_rtt)]
        det_ser = int(det.get("serial") or 0)
        if det_ser > 0 and (not isinstance(meta.get("serial_channels"), list) or len(meta["serial_channels"]) != det_ser):
            meta["serial_channels"] = [f"ch{i + 1}" for i in range(det_ser)]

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

    def _emit_gap_event(self, ev_obj: Dict[str, Any]) -> None:
        self.hub.push_event({
            "type": "replay_gap",
            "filename": self.filename,
            "source": ev_obj.get("source", ""),
            "dropped_samples": int(ev_obj.get("dropped_samples", 0)),
            "dropped_chunks": int(ev_obj.get("dropped_chunks", 0)),
            "first_ts": ev_obj.get("first_ts"),
            "last_ts": ev_obj.get("last_ts"),
        })

    def _replay_loop(
        self,
        path: Path,
        speed: float,
        *,
        loop: bool = False,
        cycle_span: float = 1.0,
    ) -> None:
        wall_t0 = time.perf_counter()
        last_status = 0.0
        watch_hw = max(1024, WATCH_QUEUE_MAX - 2048)
        stream_hw = max(4096, STREAM_QUEUE_MAX - 8192)
        pass_idx = 0
        try:
            idx = index_recording_streams(path)
            self.truncated_tail = bool(idx.get("truncated_tail", self.truncated_tail))
            if self.total_samples <= 0:
                self.total_samples = int(idx.get("total_samples", 0))
            first_ts_opt = idx.get("global_first_ts")
            streams_map: Dict[int, List[_ChunkIndexEntry]] = idx["streams"]
            meta_events: List[Tuple[float, Dict[str, Any]]] = idx["meta_events"]

            with open(path, "rb") as fh:
                while not self._stop_event.is_set():
                    pass_sent = 0
                    meta_idx = 0
                    active: Dict[int, _SourceCursor] = {}
                    for kind in (CHUNK_WATCH, CHUNK_RTT, CHUNK_SERIAL):
                        entries = streams_map.get(kind)
                        if not entries:
                            continue
                        cur = _SourceCursor(fh, kind, entries)
                        if cur.has_next():
                            active[kind] = cur

                    if first_ts_opt is None or not active:
                        # Still emit any meta events present in a metadata-only file
                        while meta_idx < len(meta_events) and not self._stop_event.is_set():
                            self._emit_gap_event(meta_events[meta_idx][1])
                            meta_idx += 1
                        break

                    first_ts = float(first_ts_opt)
                    ts_shift = (-first_ts + pass_idx * cycle_span) if loop else 0.0
                    slice_span = min(0.02 * speed, 0.05) if speed > 0 else 0.05

                    while active and not self._stop_event.is_set():
                        # Select source with minimum next timestamp (deterministic tie-break)
                        best_kind = min(active, key=lambda k: (active[k].next_ts(), _KIND_ORDER.get(k, 9)))
                        best_cur = active[best_kind]
                        t_start = best_cur.next_ts()

                        while meta_idx < len(meta_events) and meta_events[meta_idx][0] <= t_start:
                            self._emit_gap_event(meta_events[meta_idx][1])
                            meta_idx += 1

                        other_min_ts = math.inf
                        for k, other in active.items():
                            if k != best_kind:
                                ot = other.next_ts()
                                if ot < other_min_ts:
                                    other_min_ts = ot
                        cutoff = min(t_start + slice_span, other_min_ts)

                        if best_kind == CHUNK_WATCH:
                            wgen = self._get_watch_gen()
                            rows = best_cur.rows
                            r_idx = best_cur.row_idx
                            n_rows = len(rows)
                            sent_any = False
                            while r_idx < n_rows and not self._stop_event.is_set():
                                ts, row = rows[r_idx]
                                if sent_any and ts > cutoff:
                                    break
                                rel_t = (ts - first_ts) + pass_idx * cycle_span
                                if speed > 0:
                                    if not self._wait_until(wall_t0 + rel_t / speed):
                                        break
                                if len(self.hub.watch_queue) >= watch_hw:
                                    if not self._wait_queue_room(self.hub.watch_queue, watch_hw):
                                        break
                                self.hub.ingest_watch(
                                    wgen, best_cur.ch_count, rel_t if loop else ts, row, notify_sinks=False
                                )
                                self.samples_sent += 1
                                pass_sent += 1
                                r_idx += 1
                                sent_any = True
                            best_cur.advance(r_idx)
                        else:
                            rows = best_cur.rows
                            r_idx = best_cur.row_idx
                            n_rows = len(rows)
                            max_batch = 256 if speed > 0 else 4096
                            end_idx = r_idx + 1
                            while (
                                end_idx < n_rows
                                and (end_idx - r_idx) < max_batch
                                and rows[end_idx][0] <= cutoff
                            ):
                                end_idx += 1
                            sub_raw = rows[r_idx:end_idx]
                            last_rel_t = (sub_raw[-1][0] - first_ts) + pass_idx * cycle_span
                            if speed > 0:
                                if not self._wait_until(wall_t0 + last_rel_t / speed):
                                    break
                            target_q = self.hub.serial_queue if best_kind == CHUNK_SERIAL else self.hub.stream_queue
                            if not self._wait_queue_room(target_q, stream_hw):
                                break
                            sub = [(t + ts_shift, vals) for t, vals in sub_raw] if loop else sub_raw
                            with self.hub.queue_lock:
                                target_q.extend(sub)
                            self.samples_sent += len(sub)
                            pass_sent += len(sub)
                            best_cur.advance(end_idx)

                        if not best_cur.has_next():
                            active.pop(best_kind, None)

                        if self.total_samples > 0:
                            self.progress = min(1.0, pass_sent / self.total_samples)
                        now = time.perf_counter()
                        if (now - last_status) >= 0.25:
                            last_status = now
                            self.hub.push_event(self.status_payload())

                    # Emit trailing meta events (e.g. drop_gap when final chunk overflowed)
                    while meta_idx < len(meta_events) and not self._stop_event.is_set():
                        self._emit_gap_event(meta_events[meta_idx][1])
                        meta_idx += 1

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
