"""Continuous chunked binary `.csrec` disk recorder with CRC32 crash safety."""

from __future__ import annotations

import json
import logging
import os
import queue
import struct
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.protocol import HEADER_SIZE, encode_stream_batch, encode_watch_batch
from backend.publisher import TelemetryHub
from backend.workspace_service import WIN_RESERVED_NAMES

CSREC_MAGIC = b"CSREC001"
CHUNK_WATCH = 0x01
CHUNK_RTT = 0x02
CHUNK_SERIAL = 0x03
CHUNK_META = 0x10

_KIND_NAMES: Dict[int, str] = {
    CHUNK_WATCH: "watch",
    CHUNK_RTT: "rtt",
    CHUNK_SERIAL: "serial",
}

HEADER_LEN_STRUCT = struct.Struct("<I")
CHUNK_HEADER_STRUCT = struct.Struct("<BBHIII")  # kind, flags, ch_count, sample_count, chunk_seq, payload_len
CRC_STRUCT = struct.Struct("<I")
RECORDINGS_DIR_DEFAULT = Path.home() / ".cortexscope" / "recordings"

_LOG = logging.getLogger("cortexscope.recorder")

_ChunkItem = Tuple[int, int, List[Any], Optional[Dict[str, Any]]]


def safe_recording_filename(raw: str) -> str:
    base = str(raw or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".csrec"):
        stem_raw = base[:-6]
    else:
        stem_raw = base
    stem = "".join(c for c in stem_raw.replace(" ", "_") if c.isalnum() or c in ("-", "_")).strip("._-")
    if not stem:
        stem = f"rec_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if stem.upper() in WIN_RESERVED_NAMES:
        stem = f"rec_{stem}"
    return f"{stem}.csrec"


def recording_path(root_dir: Path, filename: str) -> Path:
    root_dir.mkdir(parents=True, exist_ok=True)
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or filename.startswith(".")
        or not filename.lower().endswith(".csrec")
    ):
        raise ValueError(f"无效的录制文件名：{filename}")
    root = root_dir.resolve()
    target = root / filename
    if target.parent != root:
        raise ValueError(f"无效的录制文件名：{filename}")
    return target


def encode_file_header(metadata: Dict[str, Any]) -> bytes:
    meta_bytes = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    prefix = CSREC_MAGIC + HEADER_LEN_STRUCT.pack(len(meta_bytes)) + meta_bytes
    return prefix + CRC_STRUCT.pack(zlib.crc32(prefix) & 0xFFFFFFFF)


def encode_chunk(kind: int, ch_count: int, sample_count: int, chunk_seq: int, payload: bytes) -> bytes:
    hdr = CHUNK_HEADER_STRUCT.pack(
        kind & 0xFF, 0, ch_count & 0xFFFF, sample_count & 0xFFFFFFFF, chunk_seq & 0xFFFFFFFF, len(payload)
    )
    crc = CRC_STRUCT.pack(zlib.crc32(hdr + payload) & 0xFFFFFFFF)
    return hdr + payload + crc


class _SessionSink:
    """Immutable per-session sink wrapper so stale TelemetryHub snapshots cannot leak across runs."""

    def __init__(self, session: "_RecordingSession") -> None:
        self._session = session

    def accepts_source(self, src: str) -> bool:
        return self._session.accepts_source(src)

    def on_watch(self, ts: float, row: List[Tuple[float, int]]) -> None:
        self._session.on_watch(ts, row)

    def on_stream_batch(self, source: str, batch: List[Tuple[float, List[float]]]) -> None:
        self._session.on_stream_batch(source, batch)


class _RecordingSession:
    """Isolated state container for a single recording run."""

    def __init__(
        self,
        session_id: int,
        recorder: "SessionRecorder",
        source_filter: str,
        file_path: Path,
        filename: str,
        fh: Any,
        max_pending_chunks: int,
        batch_target: int,
        batch_max_age_s: float,
        header_bytes_len: int,
    ) -> None:
        self.session_id = session_id
        self.recorder = recorder
        self.source_filter = source_filter
        self.file_path = file_path
        self.filename = filename
        self.fh = fh
        self.max_pending_chunks = max_pending_chunks
        self.batch_target = batch_target
        self.batch_max_age_s = batch_max_age_s

        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.queue: queue.Queue[Optional[_ChunkItem]] = queue.Queue(maxsize=max_pending_chunks)
        self.sink = _SessionSink(self)
        self.writer_thread: Optional[threading.Thread] = None

        self.accepting: bool = True
        self.started_at: float = time.perf_counter()
        self.samples_written: int = 0
        self.bytes_written: int = header_bytes_len
        self.chunks_written: int = 0
        self.dropped_samples: int = 0
        self.chunk_seq: int = 0

        self._accum: Dict[int, List[Any]] = {
            CHUNK_WATCH: [],
            CHUNK_RTT: [],
            CHUNK_SERIAL: [],
        }
        self._accum_ch: Dict[int, int] = {
            CHUNK_WATCH: 0,
            CHUNK_RTT: 0,
            CHUNK_SERIAL: 0,
        }
        self._accum_first_ts: Dict[int, float] = {}
        self._accum_first_mono: Dict[int, float] = {}
        self._pending_gaps: Dict[int, Dict[str, Any]] = {}
        self.final_chunks: List[_ChunkItem] = []

    def accepts_source(self, src: str) -> bool:
        return self.source_filter == "all" or self.source_filter == src

    def _record_drop_locked(
        self,
        kind: int,
        samples: List[Any],
        prev_gap: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not samples:
            return
        first_ts = float(samples[0][0])
        last_ts = float(samples[-1][0])
        existing = self._pending_gaps.get(kind)
        src_name = _KIND_NAMES.get(kind, "rtt")

        if prev_gap is not None:
            base_first = float(prev_gap.get("first_ts", first_ts))
            base_last = float(prev_gap.get("last_ts", last_ts))
            base_samples = int(prev_gap.get("dropped_samples", 0))
            base_chunks = int(prev_gap.get("dropped_chunks", 0))
        else:
            base_first = first_ts
            base_last = last_ts
            base_samples = 0
            base_chunks = 0

        if existing is not None:
            self._pending_gaps[kind] = {
                "source": src_name,
                "dropped_samples": int(existing["dropped_samples"]) + base_samples + len(samples),
                "dropped_chunks": int(existing["dropped_chunks"]) + base_chunks + 1,
                "first_ts": min(float(existing["first_ts"]), base_first, first_ts),
                "last_ts": max(float(existing["last_ts"]), base_last, last_ts),
            }
        else:
            self._pending_gaps[kind] = {
                "source": src_name,
                "dropped_samples": base_samples + len(samples),
                "dropped_chunks": base_chunks + 1,
                "first_ts": min(base_first, first_ts),
                "last_ts": max(base_last, last_ts),
            }
        self.dropped_samples += len(samples)
        if self.recorder._stats_session is self:
            self.recorder.dropped_samples = self.dropped_samples

    def _enqueue_locked(self, kind: int, ch_count: int, samples: List[Any]) -> None:
        if not samples:
            return
        gap_meta = self._pending_gaps.pop(kind, None)
        try:
            self.queue.put_nowait((kind, ch_count, samples, gap_meta))
        except queue.Full:
            self._record_drop_locked(kind, samples, prev_gap=gap_meta)

    def _seal_kind_locked(self, kind: int) -> None:
        items = self._accum[kind]
        if not items:
            return
        ch_cnt = self._accum_ch[kind]
        self._accum[kind] = []
        self._accum_first_ts.pop(kind, None)
        self._accum_first_mono.pop(kind, None)
        self._enqueue_locked(kind, ch_cnt, items)

    def on_watch(self, ts: float, row: List[Tuple[float, int]]) -> None:
        if not row or not self.accepts_source("watch"):
            return
        now_mono = time.perf_counter()
        with self.lock:
            if not self.accepting:
                return
            accum = self._accum[CHUNK_WATCH]
            ch = len(row)
            if accum and self._accum_ch[CHUNK_WATCH] != ch:
                self._seal_kind_locked(CHUNK_WATCH)
                accum = self._accum[CHUNK_WATCH]
            if not accum:
                self._accum_ch[CHUNK_WATCH] = ch
                self._accum_first_ts[CHUNK_WATCH] = ts
                self._accum_first_mono[CHUNK_WATCH] = now_mono
            accum.append((ts, row))
            first_ts = self._accum_first_ts[CHUNK_WATCH]
            first_mono = self._accum_first_mono[CHUNK_WATCH]
            if (
                len(accum) >= self.batch_target
                or (self.batch_max_age_s > 0.0 and (ts - first_ts) >= self.batch_max_age_s)
                or (self.batch_max_age_s > 0.0 and (now_mono - first_mono) >= self.batch_max_age_s)
            ):
                self._seal_kind_locked(CHUNK_WATCH)

    def on_stream_batch(self, source: str, batch: List[Tuple[float, List[float]]]) -> None:
        if not batch or not self.accepts_source(source):
            return
        kind = CHUNK_SERIAL if source == "serial" else CHUNK_RTT
        now_mono = time.perf_counter()
        with self.lock:
            if not self.accepting:
                return
            for ts, vals in batch:
                accum = self._accum[kind]
                ch = len(vals)
                if accum and self._accum_ch[kind] != ch:
                    self._seal_kind_locked(kind)
                    accum = self._accum[kind]
                if not accum:
                    self._accum_ch[kind] = ch
                    self._accum_first_ts[kind] = ts
                    self._accum_first_mono[kind] = now_mono
                accum.append((ts, vals))
                first_ts = self._accum_first_ts[kind]
                first_mono = self._accum_first_mono[kind]
                if (
                    len(accum) >= self.batch_target
                    or (self.batch_max_age_s > 0.0 and (ts - first_ts) >= self.batch_max_age_s)
                    or (self.batch_max_age_s > 0.0 and (now_mono - first_mono) >= self.batch_max_age_s)
                ):
                    self._seal_kind_locked(kind)

    def flush_aged_accumulators(self, now_mono: float, *, force: bool = False) -> None:
        """Flush non-empty accumulators that reached batch_max_age_s without risking drop on full queue."""
        with self.lock:
            if not self.accepting or self.stop_event.is_set():
                return
            if not force and self.queue.qsize() >= max(1, self.max_pending_chunks - 1):
                return
            for kind in (CHUNK_WATCH, CHUNK_RTT, CHUNK_SERIAL):
                accum = self._accum[kind]
                if not accum:
                    continue
                first_mono = self._accum_first_mono.get(kind, now_mono)
                if not force and (now_mono - first_mono) < self.batch_max_age_s:
                    continue
                if not force and self.queue.qsize() >= max(1, self.max_pending_chunks - 1):
                    return
                self._seal_kind_locked(kind)

    def close_accepting_and_drain_to_final(self) -> None:
        """Atomically stop accepting new samples and preserve already-accepted tails for the writer."""
        with self.lock:
            self.accepting = False
            for kind in (CHUNK_WATCH, CHUNK_RTT, CHUNK_SERIAL):
                items = self._accum[kind]
                if not items:
                    continue
                ch_cnt = self._accum_ch[kind]
                self._accum[kind] = []
                self._accum_first_ts.pop(kind, None)
                self._accum_first_mono.pop(kind, None)
                gap_meta = self._pending_gaps.pop(kind, None)
                self.final_chunks.append((kind, ch_cnt, items, gap_meta))
            self.stop_event.set()
            try:
                self.queue.put_nowait(None)
            except queue.Full:
                pass

    def pop_final_chunks(self) -> List[_ChunkItem]:
        with self.lock:
            items = self.final_chunks
            self.final_chunks = []
            return items

    def pop_all_pending_gaps(self) -> List[Dict[str, Any]]:
        with self.lock:
            if not self._pending_gaps:
                return []
            gaps = list(self._pending_gaps.values())
            self._pending_gaps.clear()
        gaps.sort(key=lambda g: float(g.get("first_ts", 0.0)))
        return gaps


class SessionRecorder:
    """Thread-safe TelemetryHub sink writing CRC32-framed `.csrec` chunks on a dedicated thread."""

    def __init__(
        self,
        hub: TelemetryHub,
        dir_provider: Callable[[], Path],
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_pending_chunks: int = 512,
        batch_target_samples: int = 2048,
        batch_max_age_s: float = 0.05,
        is_replay_active: Callable[[], bool] = lambda: False,
        activity_lock: Optional[threading.RLock] = None,
    ) -> None:
        self.hub = hub
        self._dir_provider = dir_provider
        self._on_event = on_event
        self._is_replay_active = is_replay_active
        self._activity_lock = activity_lock or threading.RLock()
        self._max_pending_chunks = max(8, int(max_pending_chunks))
        self._batch_target = max(16, int(batch_target_samples))
        self._batch_max_age_s = max(0.0, float(batch_max_age_s))

        self._lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._inspect_cache: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}

        self._session_counter: int = 0
        self._active_session: Optional[_RecordingSession] = None
        self._stats_session: Optional[_RecordingSession] = None
        self._stopping: bool = False

        self.recording: bool = False
        self.file_path: Optional[Path] = None
        self.filename: str = ""
        self.source_filter: str = "all"
        self.started_at: float = 0.0
        self.samples_written: int = 0
        self.bytes_written: int = 0
        self.chunks_written: int = 0
        self.dropped_samples: int = 0
        self.last_error: str = ""

    @property
    def _queue(self) -> Optional[queue.Queue[Optional[_ChunkItem]]]:
        sess = self._active_session
        return sess.queue if sess is not None else None

    def is_busy(self) -> bool:
        """Return True while actively recording, stopping, or flushing the writer thread."""
        with self._lock:
            if self.recording or self._stopping:
                return True
            sess = self._active_session
            return bool(sess is not None and sess.writer_thread is not None and sess.writer_thread.is_alive())

    def _emit(self, payload: Dict[str, Any]) -> None:
        if self._on_event is not None:
            self._on_event(payload)

    def _invalidate_cache(self, path: Optional[Path]) -> None:
        if path is None:
            return
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        with self._cache_lock:
            self._inspect_cache.pop(key, None)

    def accepts_source(self, src: str) -> bool:
        sess = self._active_session
        if sess is not None:
            return sess.accepts_source(src)
        return self.source_filter == "all" or self.source_filter == src

    def on_watch(self, ts: float, row: List[Tuple[float, int]]) -> None:
        sess = self._active_session
        if sess is not None and self.recording:
            sess.on_watch(ts, row)

    def on_stream_batch(self, source: str, batch: List[Tuple[float, List[float]]]) -> None:
        sess = self._active_session
        if sess is not None and self.recording:
            sess.on_stream_batch(source, batch)

    def start(
        self,
        name: str = "",
        path: str = "",
        source: str = "all",
        metadata: Optional[Dict[str, Any]] = None,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        with self._activity_lock:
            with self._lock:
                if self._is_replay_active():
                    return {**self.status_payload(), "error": "离线回放期间无法启动录制，请先停止回放。"}
                if (
                    self.recording
                    or self._stopping
                    or (
                        self._active_session is not None
                        and self._active_session.writer_thread is not None
                        and self._active_session.writer_thread.is_alive()
                    )
                ):
                    return {**self.status_payload(), "error": "当前已有正在进行或正在结束的录制任务，请稍候。"}

                src_filter = str(source or "all").strip().lower()
                if src_filter not in ("all", "rtt", "serial", "watch"):
                    src_filter = "all"

                meta = {
                    "version": 1,
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "source": src_filter,
                    **(metadata or {}),
                }
                hdr_bytes = encode_file_header(meta)
                explicit_target = bool(str(path or "").strip() or str(name or "").strip())

                fh: Any = None
                target: Optional[Path] = None
                fname = ""
                try:
                    if path:
                        target = Path(path)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        fname = target.name
                        mode = "wb" if overwrite else "xb"
                        fh = open(target, mode, buffering=256 * 1024)
                    else:
                        root = self._dir_provider()
                        fname = safe_recording_filename(name)
                        target = recording_path(root, fname)
                        if overwrite:
                            fh = open(target, "wb", buffering=256 * 1024)
                        elif explicit_target:
                            fh = open(target, "xb", buffering=256 * 1024)
                        else:
                            stem = fname[:-6]
                            idx = 1
                            while True:
                                cand_name = f"{stem}.csrec" if idx == 1 else f"{stem}_{idx}.csrec"
                                cand_path = recording_path(root, cand_name)
                                try:
                                    fh = open(cand_path, "xb", buffering=256 * 1024)
                                    fname = cand_name
                                    target = cand_path
                                    break
                                except FileExistsError:
                                    idx += 1
                    fh.write(hdr_bytes)
                    fh.flush()
                except FileExistsError:
                    self.last_error = (
                        f"录制文件 '{fname}' 已存在（可能与其他名称清洗后重名），请更换名称或显式开启覆盖。"
                    )
                    return {**self.status_payload(), "error": self.last_error}
                except OSError as exc:
                    if fh is not None:
                        try:
                            fh.close()
                        except OSError:
                            pass
                    self.last_error = f"创建录制文件失败：{exc}"
                    return {**self.status_payload(), "error": self.last_error}

                assert target is not None
                self._session_counter += 1
                session = _RecordingSession(
                    session_id=self._session_counter,
                    recorder=self,
                    source_filter=src_filter,
                    file_path=target,
                    filename=fname,
                    fh=fh,
                    max_pending_chunks=self._max_pending_chunks,
                    batch_target=self._batch_target,
                    batch_max_age_s=self._batch_max_age_s,
                    header_bytes_len=len(hdr_bytes),
                )

                self._active_session = session
                self._stats_session = session
                self.file_path = target
                self.filename = fname
                self.source_filter = src_filter
                self.started_at = session.started_at
                self.samples_written = 0
                self.bytes_written = len(hdr_bytes)
                self.chunks_written = 0
                self.dropped_samples = 0
                self.last_error = ""
                self._stopping = False
                self.recording = True
                self._invalidate_cache(target)

                self.hub.add_sink(session.sink)
                t = threading.Thread(
                    target=self._writer_loop,
                    args=(session,),
                    daemon=True,
                    name=f"CortexScope-Recorder-{session.session_id}",
                )
                session.writer_thread = t
                t.start()
                _LOG.info("Recording started: id=%d path=%s source=%s", session.session_id, target, src_filter)
                return self.status_payload()

    def _write_encoded_chunk(self, fh: Any, kind: int, ch_count: int, sample_count: int, payload: bytes) -> None:
        sess = self._stats_session
        if sess is not None and sess.fh is fh:
            sess.chunk_seq += 1
            seq = sess.chunk_seq
        else:
            self.chunks_written += 1
            seq = self.chunks_written
        blob = encode_chunk(kind, ch_count, sample_count, seq, payload)
        fh.write(blob)
        if sess is not None and sess.fh is fh:
            sess.bytes_written += len(blob)
            sess.chunks_written += 1
            if kind != CHUNK_META:
                sess.samples_written += sample_count
            self.bytes_written = sess.bytes_written
            self.chunks_written = sess.chunks_written
            self.samples_written = sess.samples_written
        else:
            self.bytes_written += len(blob)
            if kind != CHUNK_META:
                self.samples_written += sample_count

    def _flush_gap_meta(self, fh: Any, gap_meta: Dict[str, Any]) -> None:
        meta_payload = json.dumps({"event": "drop_gap", **gap_meta}, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        self._write_encoded_chunk(fh, CHUNK_META, 0, 0, meta_payload)

    def _flush_one_chunk(
        self,
        fh: Any,
        kind: int,
        ch_cnt: int,
        samples: List[Any],
        gap_meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        if gap_meta:
            self._flush_gap_meta(fh, gap_meta)
        if kind == CHUNK_WATCH:
            payload = encode_watch_batch(0, ch_cnt, samples)[HEADER_SIZE:]
        else:
            payload = encode_stream_batch(0, ch_cnt, samples)[HEADER_SIZE:]
        self._write_encoded_chunk(fh, kind, ch_cnt, len(samples), payload)

    def _writer_loop(self, session: _RecordingSession) -> None:
        q = session.queue
        fh = session.fh
        last_flush = time.perf_counter()
        last_age_flush = last_flush
        age_interval = min(0.05, self._batch_max_age_s) if self._batch_max_age_s > 0.0 else 0.05
        io_failed = False
        err_msg = ""
        try:
            while True:
                now = time.perf_counter()
                if self._batch_max_age_s > 0.0 and (now - last_age_flush) >= age_interval:
                    session.flush_aged_accumulators(now)
                    last_age_flush = now

                try:
                    item = q.get(timeout=age_interval)
                except queue.Empty:
                    if session.stop_event.is_set():
                        break
                    now = time.perf_counter()
                    if self._batch_max_age_s > 0.0:
                        session.flush_aged_accumulators(now)
                        last_age_flush = now
                    if (now - last_flush) >= 0.25:
                        fh.flush()
                        last_flush = now
                    continue

                if item is None:
                    break
                kind, ch_cnt, samples, gap_meta = item
                self._flush_one_chunk(fh, kind, ch_cnt, samples, gap_meta)
                now = time.perf_counter()
                if (now - last_flush) >= 0.25:
                    fh.flush()
                    last_flush = now

            # Drain any items remaining in the queue if stop_event tripped early
            while True:
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    continue
                kind, ch_cnt, samples, gap_meta = item
                self._flush_one_chunk(fh, kind, ch_cnt, samples, gap_meta)

            # Drain accepted accumulator tails captured atomically by stop()
            for kind, ch_cnt, samples, gap_meta in session.pop_final_chunks():
                self._flush_one_chunk(fh, kind, ch_cnt, samples, gap_meta)

            # Emit trailing drop_gap metadata when the final chunk(s) overflowed the queue
            for gap_meta in session.pop_all_pending_gaps():
                self._flush_gap_meta(fh, gap_meta)

            fh.flush()
        except OSError as exc:
            io_failed = True
            err_msg = f"磁盘写入失败：{exc}"
            _LOG.error("Recorder I/O error (session=%d): %s", session.session_id, exc)
        finally:
            self.hub.remove_sink(session.sink)
            with session.lock:
                session.accepting = False
                session.stop_event.set()
            try:
                fh.close()
            except OSError:
                pass
            self._invalidate_cache(session.file_path)
            with self._lock:
                if self._stats_session is session:
                    self.samples_written = session.samples_written
                    self.bytes_written = session.bytes_written
                    self.chunks_written = session.chunks_written
                    self.dropped_samples = session.dropped_samples
                if self._active_session is session:
                    self._active_session = None
                    self.recording = False
                    self._stopping = False
                    if io_failed:
                        self.last_error = err_msg
            if io_failed:
                self._emit({"type": "error", "scope": "recorder", "message": err_msg})
                self._emit(self.status_payload())

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            session = self._active_session
            if session is None:
                self.recording = False
                self._stopping = False
                return self.status_payload()
            self._stopping = True
            self.recording = False
            t = session.writer_thread

        # Remove sink outside session.lock, then atomically close intake and seal remaining tails.
        self.hub.remove_sink(session.sink)
        session.close_accepting_and_drain_to_final()

        if t is not None and t.is_alive():
            t.join(timeout=10.0)

        self._invalidate_cache(session.file_path)
        with self._lock:
            if self._stats_session is session:
                self.samples_written = session.samples_written
                self.bytes_written = session.bytes_written
                self.chunks_written = session.chunks_written
                self.dropped_samples = session.dropped_samples
            if self._active_session is session and (t is None or not t.is_alive()):
                self._active_session = None
                self._stopping = False

        _LOG.info(
            "Recording stopped: id=%d file=%s samples=%d bytes=%d chunks=%d dropped=%d",
            session.session_id,
            session.filename,
            session.samples_written,
            session.bytes_written,
            session.chunks_written,
            session.dropped_samples,
        )
        return self.status_payload()

    def status_payload(self) -> Dict[str, Any]:
        elapsed = (time.perf_counter() - self.started_at) if (self.recording and self.started_at > 0) else 0.0
        return {
            "type": "recording_status",
            "running": self.recording,
            "filename": self.filename,
            "path": str(self.file_path) if self.file_path else "",
            "source": self.source_filter,
            "elapsed_s": round(elapsed, 2),
            "samples_written": self.samples_written,
            "bytes_written": self.bytes_written,
            "chunks_written": self.chunks_written,
            "dropped_samples": self.dropped_samples,
            "error": self.last_error,
        }

    def list_recordings(self) -> Dict[str, Any]:
        from backend.replay import inspect_recording

        root = self._dir_provider()
        root.mkdir(parents=True, exist_ok=True)
        items: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for p in root.glob("*.csrec"):
            if p.name.startswith(".") or not p.is_file():
                continue
            try:
                st = p.stat()
                key = str(p.resolve())
            except OSError:
                continue
            seen_keys.add(key)
            with self._cache_lock:
                cached = self._inspect_cache.get(key)
            if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
                items.append(dict(cached[2]))
                continue
            info = inspect_recording(p)
            with self._cache_lock:
                self._inspect_cache[key] = (st.st_size, st.st_mtime_ns, dict(info))
            items.append(info)

        with self._cache_lock:
            for stale_key in [k for k in self._inspect_cache if k not in seen_keys]:
                self._inspect_cache.pop(stale_key, None)

        items.sort(key=lambda it: (-it["mtime"], it["filename"].lower()))
        return {"type": "recordings_list", "dir": str(root), "items": items}

    def delete_recording(self, filename: str) -> Dict[str, Any]:
        target = recording_path(self._dir_provider(), str(filename or "").strip())
        if self.recording and self.file_path is not None and target.resolve() == self.file_path.resolve():
            return {"type": "error", "scope": "recorder", "message": "无法删除正在录制中的文件，请先停止录制。"}
        if not target.is_file():
            return {"type": "error", "scope": "recorder", "message": f"录制文件 '{target.name}' 不存在。"}
        target.unlink()
        self._invalidate_cache(target)
        return {"type": "recording_deleted", "filename": target.name}

    def open_recordings_dir(self) -> str:
        root = self._dir_provider()
        root.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(root))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(root)])
        else:
            subprocess.Popen(["xdg-open", str(root)])
        return str(root)
