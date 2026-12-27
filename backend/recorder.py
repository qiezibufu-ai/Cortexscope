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

HEADER_LEN_STRUCT = struct.Struct("<I")
CHUNK_HEADER_STRUCT = struct.Struct("<BBHIII")  # kind, flags, ch_count, sample_count, chunk_seq, payload_len
CRC_STRUCT = struct.Struct("<I")
RECORDINGS_DIR_DEFAULT = Path.home() / ".cortexscope" / "recordings"

_LOG = logging.getLogger("cortexscope.recorder")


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
    hdr = CHUNK_HEADER_STRUCT.pack(kind & 0xFF, 0, ch_count & 0xFFFF, sample_count & 0xFFFFFFFF, chunk_seq & 0xFFFFFFFF, len(payload))
    crc = CRC_STRUCT.pack(zlib.crc32(hdr + payload) & 0xFFFFFFFF)
    return hdr + payload + crc


class SessionRecorder:
    """Thread-safe TelemetryHub sink writing CRC32-framed `.csrec` chunks on a dedicated thread."""

    def __init__(
        self,
        hub: TelemetryHub,
        dir_provider: Callable[[], Path],
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_pending_chunks: int = 256,
        batch_target_samples: int = 2048,
        is_replay_active: Callable[[], bool] = lambda: False,
    ) -> None:
        self.hub = hub
        self._dir_provider = dir_provider
        self._on_event = on_event
        self._is_replay_active = is_replay_active
        self._max_pending_chunks = max(8, int(max_pending_chunks))
        self._batch_target = max(16, int(batch_target_samples))

        self._lock = threading.Lock()
        self._accum_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._writer_thread: Optional[threading.Thread] = None
        self._queue: Optional[queue.Queue[Optional[Tuple[int, int, Any]]]] = None
        self._fh: Any = None
        self._stopping: bool = False
        self._active_gen: int = 0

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
        self._chunk_seq: int = 0
        self._pending_gap_samples: int = 0

        self._watch_accum: List[Tuple[float, List[Tuple[float, int]]]] = []
        self._watch_ch: int = 0
        self._rtt_accum: List[Tuple[float, List[float]]] = []
        self._rtt_ch: int = 0
        self._serial_accum: List[Tuple[float, List[float]]] = []
        self._serial_ch: int = 0

    def _emit(self, payload: Dict[str, Any]) -> None:
        if self._on_event is not None:
            self._on_event(payload)

    def _enqueue_chunk(self, kind: int, ch_count: int, samples: List[Any]) -> None:
        q = self._queue
        if q is None or not samples:
            return
        try:
            q.put_nowait((kind, ch_count, samples))
        except queue.Full:
            with self._accum_lock:
                self.dropped_samples += len(samples)
                self._pending_gap_samples += len(samples)

    def _accept_source(self, src: str) -> bool:
        return self.source_filter == "all" or self.source_filter == src

    def accepts_source(self, src: str) -> bool:
        return self._accept_source(src)

    def on_watch(self, ts: float, row: List[Tuple[float, int]]) -> None:
        if not self.recording or not self._accept_source("watch") or not row:
            return
        flush_batch: Optional[Tuple[int, List[Any]]] = None
        with self._accum_lock:
            ch = len(row)
            if self._watch_accum and self._watch_ch != ch:
                flush_batch = (self._watch_ch, self._watch_accum)
                self._watch_accum = []
            self._watch_ch = ch
            self._watch_accum.append((ts, row))
            if len(self._watch_accum) >= self._batch_target:
                flush_batch = (self._watch_ch, self._watch_accum)
                self._watch_accum = []
        if flush_batch is not None:
            self._enqueue_chunk(CHUNK_WATCH, flush_batch[0], flush_batch[1])

    def on_stream_batch(self, source: str, batch: List[Tuple[float, List[float]]]) -> None:
        if not self.recording or not batch or not self._accept_source(source):
            return
        kind = CHUNK_SERIAL if source == "serial" else CHUNK_RTT
        flushes: List[Tuple[int, List[Any]]] = []
        with self._accum_lock:
            accum = self._serial_accum if kind == CHUNK_SERIAL else self._rtt_accum
            cur_ch = self._serial_ch if kind == CHUNK_SERIAL else self._rtt_ch
            for ts, vals in batch:
                ch = len(vals)
                if accum and cur_ch != ch:
                    flushes.append((cur_ch, accum))
                    accum = []
                cur_ch = ch
                accum.append((ts, vals))
                if len(accum) >= self._batch_target:
                    flushes.append((cur_ch, accum))
                    accum = []
            if kind == CHUNK_SERIAL:
                self._serial_accum = accum
                self._serial_ch = cur_ch
            else:
                self._rtt_accum = accum
                self._rtt_ch = cur_ch
        for ch_cnt, items in flushes:
            self._enqueue_chunk(kind, ch_cnt, items)

    def _drain_accumulators(self) -> List[Tuple[int, int, List[Any]]]:
        out: List[Tuple[int, int, List[Any]]] = []
        with self._accum_lock:
            if self._watch_accum:
                out.append((CHUNK_WATCH, self._watch_ch, self._watch_accum))
                self._watch_accum = []
            if self._rtt_accum:
                out.append((CHUNK_RTT, self._rtt_ch, self._rtt_accum))
                self._rtt_accum = []
            if self._serial_accum:
                out.append((CHUNK_SERIAL, self._serial_ch, self._serial_accum))
                self._serial_accum = []
        return out

    def start(
        self,
        name: str = "",
        path: str = "",
        source: str = "all",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if self._is_replay_active():
                return {**self.status_payload(), "error": "离线回放期间无法启动录制，请先停止回放。"}
            if self.recording or self._stopping or (self._writer_thread is not None and self._writer_thread.is_alive()):
                return {**self.status_payload(), "error": "当前已有正在进行或正在结束的录制任务，请稍候。"}
            src_filter = str(source or "all").strip().lower()
            if src_filter not in ("all", "rtt", "serial", "watch"):
                src_filter = "all"

            if path:
                target = Path(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                fname = target.name
            else:
                root = self._dir_provider()
                fname = safe_recording_filename(name)
                target = recording_path(root, fname)
                if not name and target.exists():
                    idx = 2
                    stem = fname[:-6]
                    while (root / f"{stem}_{idx}.csrec").exists():
                        idx += 1
                    fname = f"{stem}_{idx}.csrec"
                    target = recording_path(root, fname)

            meta = {
                "version": 1,
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "source": src_filter,
                **(metadata or {}),
            }
            hdr_bytes = encode_file_header(meta)
            try:
                fh = open(target, "wb", buffering=256 * 1024)
                fh.write(hdr_bytes)
                fh.flush()
            except OSError as exc:
                self.last_error = f"创建录制文件失败：{exc}"
                return {**self.status_payload(), "error": self.last_error}

            self._active_gen += 1
            my_gen = self._active_gen
            q: queue.Queue[Optional[Tuple[int, int, Any]]] = queue.Queue(maxsize=self._max_pending_chunks)
            self._fh = fh
            self.file_path = target
            self.filename = fname
            self.source_filter = src_filter
            self.started_at = time.perf_counter()
            self.samples_written = 0
            self.bytes_written = len(hdr_bytes)
            self.chunks_written = 0
            self.dropped_samples = 0
            self._chunk_seq = 0
            self._pending_gap_samples = 0
            self.last_error = ""
            with self._accum_lock:
                self._watch_accum = []
                self._rtt_accum = []
                self._serial_accum = []
            self._queue = q
            self._stop_event.clear()
            self._stopping = False
            self.recording = True
            self.hub.add_sink(self)

            t = threading.Thread(target=self._writer_loop, args=(my_gen, q, fh), daemon=True, name="CortexScope-Recorder")
            self._writer_thread = t
            t.start()
            _LOG.info("Recording started: path=%s source=%s", target, src_filter)
            return self.status_payload()

    def _write_encoded_chunk(self, fh: Any, kind: int, ch_count: int, sample_count: int, payload: bytes) -> None:
        self._chunk_seq += 1
        blob = encode_chunk(kind, ch_count, sample_count, self._chunk_seq, payload)
        fh.write(blob)
        self.bytes_written += len(blob)
        self.chunks_written += 1
        if kind != CHUNK_META:
            self.samples_written += sample_count

    def _writer_loop(
        self,
        my_gen: int,
        q: queue.Queue[Optional[Tuple[int, int, Any]]],
        fh: Any,
    ) -> None:
        last_flush = time.perf_counter()
        io_failed = False
        err_msg = ""
        try:
            while fh is not None and q is not None:
                try:
                    item = q.get(timeout=0.15)
                except queue.Empty:
                    if self._stop_event.is_set():
                        break
                    for kind, ch_cnt, samples in self._drain_accumulators():
                        self._flush_one_chunk(fh, kind, ch_cnt, samples)
                    now = time.perf_counter()
                    if (now - last_flush) >= 0.25:
                        fh.flush()
                        last_flush = now
                    continue

                if item is None:
                    break
                kind, ch_cnt, samples = item
                self._flush_one_chunk(fh, kind, ch_cnt, samples)
                now = time.perf_counter()
                if (now - last_flush) >= 0.25:
                    fh.flush()
                    last_flush = now

            # Final drain on clean stop
            if fh is not None:
                for kind, ch_cnt, samples in self._drain_accumulators():
                    self._flush_one_chunk(fh, kind, ch_cnt, samples)
                fh.flush()
        except OSError as exc:
            io_failed = True
            err_msg = f"磁盘写入失败：{exc}"
            _LOG.error("Recorder I/O error: %s", exc)
        finally:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            with self._lock:
                if self._active_gen == my_gen:
                    self.hub.remove_sink(self)
                    self.recording = False
                    self._stopping = False
                    self._writer_thread = None
                    self._queue = None
                    self._fh = None
                    if io_failed:
                        self.last_error = err_msg
            if io_failed:
                self._emit({"type": "error", "scope": "recorder", "message": err_msg})
                self._emit(self.status_payload())

    def _flush_one_chunk(self, fh: Any, kind: int, ch_cnt: int, samples: List[Any]) -> None:
        gap = 0
        with self._accum_lock:
            if self._pending_gap_samples > 0:
                gap = self._pending_gap_samples
                self._pending_gap_samples = 0
        if gap > 0:
            meta_payload = json.dumps({"event": "drop_gap", "dropped_samples": gap}).encode("utf-8")
            self._write_encoded_chunk(fh, CHUNK_META, 0, 0, meta_payload)
        if kind == CHUNK_WATCH:
            payload = encode_watch_batch(0, ch_cnt, samples)[HEADER_SIZE:]
        else:
            payload = encode_stream_batch(0, ch_cnt, samples)[HEADER_SIZE:]
        self._write_encoded_chunk(fh, kind, ch_cnt, len(samples), payload)

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            if not self.recording and self._writer_thread is None:
                return self.status_payload()
            my_gen = self._active_gen
            self._stopping = True
            self.recording = False
            self.hub.remove_sink(self)
            self._stop_event.set()
            q = self._queue
            if q is not None:
                for kind, ch_cnt, samples in self._drain_accumulators():
                    try:
                        q.put_nowait((kind, ch_cnt, samples))
                    except queue.Full:
                        with self._accum_lock:
                            self.dropped_samples += len(samples)
                            self._pending_gap_samples += len(samples)
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
            t = self._writer_thread
        if t is not None and t.is_alive():
            t.join(timeout=5.0)
        with self._lock:
            if self._active_gen == my_gen and (t is None or not t.is_alive()):
                self._writer_thread = None
                self._queue = None
                self._fh = None
                self._stopping = False
        _LOG.info(
            "Recording stopped: file=%s samples=%d bytes=%d chunks=%d dropped=%d",
            self.filename,
            self.samples_written,
            self.bytes_written,
            self.chunks_written,
            self.dropped_samples,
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
        for p in root.glob("*.csrec"):
            if p.name.startswith(".") or not p.is_file():
                continue
            items.append(inspect_recording(p))
        items.sort(key=lambda it: (-it["mtime"], it["filename"].lower()))
        return {"type": "recordings_list", "dir": str(root), "items": items}

    def delete_recording(self, filename: str) -> Dict[str, Any]:
        target = recording_path(self._dir_provider(), str(filename or "").strip())
        if self.recording and self.file_path is not None and target.resolve() == self.file_path.resolve():
            return {"type": "error", "scope": "recorder", "message": "无法删除正在录制中的文件，请先停止录制。"}
        if not target.is_file():
            return {"type": "error", "scope": "recorder", "message": f"录制文件 '{target.name}' 不存在。"}
        target.unlink()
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
