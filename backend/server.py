"""Async WebSocket server + dedicated blocking-I/O worker + 60Hz binary batch flusher."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse

import websockets
from websockets.asyncio.server import ServerConnection

from backend.drivers import (
    BaseDebuggerClient,
    BaseStreamSource,
    GDBRSPClient,
    JLinkDLLClient,
    OpenOCDTCLClient,
    OpenOCDTelnetClient,
    RTTStreamSource,
    SerialStreamSource,
    discover_jlink_dll,
    list_serial_ports,
)
from backend.drivers.openocd_tcl import estimate_stream_frame_bytes
from backend.elf_parser import ELFDwarfParser
from backend.logging_setup import get_log_dir
from backend.memory_packer import (
    NON_RMW_WRITE_MODES,
    MemoryBlock,
    MemoryPacker,
    WatchItemSpec,
)
from backend.openocd_launcher import OpenOCDLauncher, USER_TARGETS_DIR, _is_port_open, discover_openocd_with_source, list_stm32_targets, list_targets
from backend.protocol import FRAME_TYPE_SERIAL_STREAM, encode_stream_batch, encode_watch_batch
from backend.svd_parser import SVDParser, discover_svd_files

WORKSPACE_DIR = Path.home() / ".cortexscope" / "workspaces"
_WORKSPACE_MAX_BYTES = 5 * 1024 * 1024
PLUGINS_DIR = Path.home() / ".cortexscope" / "plugins"
_PLUGIN_MAX_BYTES = 2 * 1024 * 1024
_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_WORKSPACE_KEYS = frozenset({"vars", "layout", "settings", "schemaVersion", "elfPath", "svdPath", "rate"})
DEFAULT_STREAM_CHANNELS = ["ia", "ib", "ic", "id", "iq", "theta_e", "ta", "tb"]


def _path_basename(raw_path: str) -> str:
    s = raw_path.strip().rstrip("/\\")
    if not s:
        return ""
    return s.replace("\\", "/").rsplit("/", 1)[-1]
WATCH_QUEUE_MAX = 20000
STREAM_QUEUE_MAX = 200000
_LOG = logging.getLogger("cortexscope.server")


class CortexScopeServer:
    """Core backend orchestrator serving one or more WebSocket UI connections."""

    def __init__(self, flush_interval_s: float = 0.016, auth_token: Optional[str] = None):
        self.flush_interval_s = flush_interval_s
        self.auth_token = auth_token
        self.packer = MemoryPacker(max_gap=16, max_block_size=256, align_ram=True)

        self._io_lock = threading.Lock()
        self.active_client: Optional[BaseDebuggerClient] = None
        self.active_driver_id: str = ""
        self.active_mode_label: str = "Disconnected"
        self.target_state: str = ""

        self._session_t0: float = time.perf_counter()

        self.watched_vars: List[Dict[str, Any]] = []
        self.packed_blocks: List[MemoryBlock] = []
        self.watch_specs: List[WatchItemSpec] = []
        self._watch_gen: int = 0

        self.sample_rate_hz: int = 50
        self.is_sampling: bool = False
        self._sample_stop_event: Optional[threading.Event] = None
        self._sample_thread: Optional[threading.Thread] = None

        # (watch_gen, channel_count, ts, row)
        self._watch_queue: Deque[Tuple[int, int, float, List[Tuple[float, int]]]] = deque(maxlen=WATCH_QUEUE_MAX)
        self._stream_queue: Deque[Tuple[float, List[float]]] = deque(maxlen=STREAM_QUEUE_MAX)
        self._stream_dropped_queue: int = 0
        self._rtt_text_queue: Deque[str] = deque(maxlen=2000)
        self._event_queue: Deque[Dict[str, Any]] = deque(maxlen=1000)
        self._queue_lock = threading.Lock()

        self._watch_seq = 0
        self._stream_seq = 0
        self._last_stats_emit = 0.0

        self.active_stream: Optional[BaseStreamSource] = None
        self.stream_channels: List[str] = []
        self.stream_protocol: str = "justfloat"
        self.stream_sample_rate_req: float = 0.0

        self.active_console: Optional[RTTStreamSource] = None
        self.console_channel: Optional[int] = None
        self.console_port: int = 9091
        self._console_server_owned: bool = False
        self.rtt_scan_result: Optional[Dict[str, Any]] = None
        self._rtt_running: bool = False
        self._stream_rtt_port: Optional[int] = None

        # Independent Serial (COM) subsystem
        self.active_serial: Optional[SerialStreamSource] = None
        self.serial_port: str = ""
        self.serial_baudrate: int = 115200
        self.serial_protocol: str = "raw_text"
        self.serial_channels: List[str] = []
        self.serial_sample_rate_req: float = 0.0
        self._serial_gen: int = 0
        self._serial_queue: Deque[Tuple[float, List[float]]] = deque(maxlen=STREAM_QUEUE_MAX)
        self._serial_dropped_queue: int = 0
        self._last_serial_stats_emit: float = 0.0
        self._serial_seq: int = 0
        self._serial_text_queue: Deque[str] = deque(maxlen=2000)

        # Throttled Raw-Data Tap for Raw Monitor dashboard
        self._raw_stats: Dict[str, Dict[str, int]] = {
            "rtt_console": {"rx_bytes": 0, "tx_bytes": 0, "dropped_preview": 0},
            "rtt_stream": {"rx_bytes": 0, "tx_bytes": 0, "dropped_preview": 0},
            "serial": {"rx_bytes": 0, "tx_bytes": 0, "dropped_preview": 0},
        }
        self._raw_rx_bufs: Dict[str, bytearray] = {
            "rtt_console": bytearray(),
            "rtt_stream": bytearray(),
            "serial": bytearray(),
        }
        self._raw_rx_caps: Dict[str, int] = {
            "rtt_console": 16384,
            "rtt_stream": 4096,
            "serial": 16384,
        }
        self._raw_events: Deque[Dict[str, Any]] = deque(maxlen=256)

        # Session memory & auto-recovery state
        self._ocd_session_gen: int = 0
        self._stream_gen: int = 0
        self._console_gen: int = 0
        self._sampling_desired: bool = False
        self._last_ocd_cfg: Optional[Dict[str, Any]] = None
        self._last_conn_cfg: Optional[Dict[str, Any]] = None
        self._last_stream_cfg: Optional[Dict[str, Any]] = None
        self._last_console_cfg: Optional[Dict[str, Any]] = None
        self._was_sampling_before_drop: bool = False
        self._recovery_lock = threading.Lock()
        self._recovering: bool = False
        self._last_recovery_ts: float = 0.0

        # ELF hot-reload watch state + generation counter to prevent stale parse races
        self._elf_path: Optional[str] = None
        self._elf_mtime_ns: int = 0
        self._elf_size: int = 0
        self._elf_pending_sig: Optional[Tuple[int, int]] = None
        self._elf_req_gen: int = 0
        self._last_elf_check: float = 0.0
        self._elf_reloading: bool = False

        self.openocd = OpenOCDLauncher(on_log=self._on_openocd_log, on_exit=self._on_openocd_exit)
        self._clients: set[ServerConnection] = set()
        self._flusher_task: Optional[asyncio.Task[None]] = None

    def _on_openocd_log(self, level: str, text: str) -> None:
        if level == "error":
            _LOG.error("[OpenOCD] %s", text)
        elif level == "warn":
            _LOG.warning("[OpenOCD] %s", text)
        with self._queue_lock:
            self._event_queue.append({"type": "openocd_log", "level": level, "text": text})
        low = text.lower()
        target_sig = any(sig in low for sig in (
            "polling failed",
            "target not examined",
            "halted due to undefined",
        ))
        rtt_sig = self._has_active_rtt_consumer() and any(sig in low for sig in (
            "rtt: failed",
            "rtt: polling stopped",
        ))
        if (
            isinstance(self.active_client, OpenOCDTCLClient)
            and not getattr(self.openocd, "_probe_lost", False)
            and (target_sig or rtt_sig)
        ):
            self._schedule_target_recovery("openocd_log")

    def _on_openocd_exit(self, rc: int, reason: str = "exited") -> None:
        gen = self._ocd_session_gen
        t = threading.Thread(
            target=self._cleanup_after_openocd_exit,
            args=(gen, rc, reason),
            daemon=True,
            name="CortexScope-OCD-Cleanup",
        )
        t.start()

    def _cleanup_after_openocd_exit(self, gen: int, rc: int, reason: str) -> None:
        if gen != self._ocd_session_gen:
            return
        _LOG.warning("OpenOCD exited unexpectedly: rc=%s reason=%s", rc, reason)
        self._was_sampling_before_drop = bool(self.is_sampling or self._sampling_desired)
        self._disconnect_sync(stop_rtt_stream=True)
        if reason == "probe_disconnected":
            msg = "调试器 USB 已断开，已自动清理 OpenOCD；重新插好后点击「一键重连」即可恢复。"
        else:
            msg = f"OpenOCD 异常退出 (code {rc})，已清理连接；点击「一键重连」可恢复。"
        with self._queue_lock:
            self._event_queue.append({"type": "openocd_status", "running": False, "exit_code": rc})
            self._event_queue.append(self._connection_status_payload())
            self._event_queue.append({"type": "sampling_status", "running": False})
            self._event_queue.append(self._stream_status_payload())
            self._event_queue.append(self._rtt_console_status_payload())
            self._event_queue.append({"type": "error", "scope": "openocd", "message": msg})

    def _schedule_target_recovery(self, trigger: str) -> None:
        now = time.perf_counter()
        with self._recovery_lock:
            if self._recovering or (now - self._last_recovery_ts) < 1.5:
                return
            self._recovering = True
            self._last_recovery_ts = now
        t = threading.Thread(
            target=self._recover_target_and_rtt_worker,
            args=(trigger,),
            daemon=True,
            name="CortexScope-Target-Recovery",
        )
        t.start()

    def _recover_target_and_rtt_worker(self, trigger: str) -> None:
        gen = self._ocd_session_gen
        snap_sgen = self._stream_gen
        snap_cgen = self._console_gen
        _LOG.info("Starting target recovery (trigger=%s, gen=%d)", trigger, gen)
        try:
            time.sleep(0.35)
            for _attempt in range(12):
                if gen != self._ocd_session_gen or getattr(self.openocd, "_probe_lost", False):
                    return
                with self._io_lock:
                    client = self.active_client
                    if not isinstance(client, OpenOCDTCLClient):
                        return
                    if not client.connected:
                        if not client.connect():
                            ok = False
                            state = ""
                        else:
                            ok, state, _logs = client.recover_target(resume_if_undefined=True)
                    else:
                        ok, state, _logs = client.recover_target(resume_if_undefined=True)
                if ok:
                    self.target_state = state
                    with self._queue_lock:
                        self._event_queue.append(self._connection_status_payload())
                    rtt_restored = False
                    if (
                        self._stream_gen == snap_sgen
                        and self._last_stream_cfg
                        and self._last_stream_cfg.get("source", "rtt_tcp") == "rtt_tcp"
                    ):
                        # Force fresh RTT scan/start after reset so OpenOCD re-finds _SEGGER_RTT
                        self.rtt_scan_result = None
                        self._rtt_running = False
                        st = self._start_stream_sync(dict(self._last_stream_cfg))
                        if self._stream_gen != snap_sgen + 1 or self._last_stream_cfg is None:
                            # User explicitly stopped stream while recovery was connecting
                            self._stop_stream_sync()
                            st = self._stream_status_payload()
                        with self._queue_lock:
                            self._event_queue.append(st)
                        rtt_restored = bool(st.get("running"))
                    if (
                        self._console_gen == snap_cgen
                        and self._last_console_cfg
                        and self.active_console is not None
                    ):
                        cs = self._start_rtt_console_sync(dict(self._last_console_cfg))
                        if self._console_gen != snap_cgen + 1 or self._last_console_cfg is None:
                            self._stop_rtt_console_sync()
                            cs = self._rtt_console_status_payload()
                        with self._queue_lock:
                            self._event_queue.append(cs)
                    msg = "检测到目标复位，已自动恢复调试连接" + ("与 RTT 数据流" if rtt_restored else "")
                    _LOG.info("Target recovery succeeded (trigger=%s, rtt_restored=%s)", trigger, rtt_restored)
                    with self._queue_lock:
                        self._event_queue.append({"type": "notice", "message": msg})
                    return
                time.sleep(0.4)
            _LOG.warning("Target recovery exhausted attempts (trigger=%s)", trigger)
            with self._queue_lock:
                self._event_queue.append({
                    "type": "error",
                    "scope": "recovery",
                    "message": f"目标复位后自动恢复失败 ({trigger})，请点击「一键重连」。",
                })
        finally:
            with self._recovery_lock:
                self._recovering = False

    async def broadcast_json(self, payload: Dict[str, Any]) -> None:
        if not self._clients:
            return
        raw = json.dumps(payload, allow_nan=False)
        dead: List[ServerConnection] = []
        for ws in list(self._clients):
            try:
                await ws.send(raw)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def broadcast_bytes(self, payload: bytes) -> None:
        if not self._clients:
            return
        dead: List[ServerConnection] = []
        for ws in list(self._clients):
            try:
                await ws.send(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def ws_handler(self, websocket: ServerConnection) -> None:
        req = getattr(websocket, "request", None)
        headers = getattr(req, "headers", None)
        origin = ""
        if headers is not None:
            origin = headers.get("Origin", "") or headers.get("origin", "")
        if origin:
            origin_host = (urlparse(origin).hostname or "").lower()
            if origin_host not in ("127.0.0.1", "localhost", "::1"):
                await websocket.close(code=4403, reason="Forbidden Origin")
                return
        if self.auth_token:
            path = getattr(req, "path", "") if req is not None else ""
            token = parse_qs(urlparse(path).query).get("token", [""])[0]
            if token != self.auth_token:
                await websocket.close(code=4401, reason="Unauthorized")
                return

        self._clients.add(websocket)
        if self._flusher_task is None or self._flusher_task.done():
            self._flusher_task = asyncio.create_task(self._flusher_loop())

        await self._send_json(websocket, self._connection_status_payload())
        await self._send_json(websocket, {
            "type": "sampling_status",
            "running": self.is_sampling,
            "rate": self.sample_rate_hz,
        })
        await self._send_json(websocket, self._stream_status_payload())
        await self._send_json(websocket, self._serial_status_payload())
        await self._send_json(websocket, self._rtt_console_status_payload())
        if self.rtt_scan_result is not None:
            await self._send_json(websocket, {"type": "rtt_channels", **self.rtt_scan_result})
        await self._send_json(websocket, {
            "type": "openocd_status",
            "running": self.openocd.running,
            "pid": self.openocd.pid,
            "command": self.openocd.last_command,
        })

        try:
            async for message in websocket:
                if not isinstance(message, str):
                    continue
                try:
                    data = json.loads(message)
                except json.JSONDecodeError as exc:
                    await self._send_json(websocket, {"type": "error", "scope": "protocol", "message": f"Invalid JSON: {exc}"})
                    continue
                try:
                    await self._dispatch(websocket, data)
                except Exception as exc:
                    _LOG.exception("RPC dispatch error for cmd=%s", data.get("cmd"))
                    await self._send_json(websocket, {"type": "error", "scope": "rpc", "message": f"RPC 错误: {exc}"})
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self._clients.discard(websocket)

    @staticmethod
    async def _send_json(ws: ServerConnection, payload: Dict[str, Any]) -> None:
        await ws.send(json.dumps(payload))

    def _connection_status_payload(self) -> Dict[str, Any]:
        connected = bool(self.active_client and self.active_client.connected)
        caps = (
            self.active_client.capabilities.to_dict()
            if self.active_client
            else {"live_write": False, "rtt": False, "registers": False}
        )
        return {
            "type": "connection_status",
            "connected": connected,
            "driver": self.active_driver_id if connected else "",
            "mode": self.active_mode_label if connected else "Disconnected",
            "target_state": self.target_state if connected else "",
            "capabilities": caps,
        }

    def _stream_status_payload(self) -> Dict[str, Any]:
        running = bool(self.active_stream and self.active_stream.running)
        return {
            "type": "stream_status",
            "running": running,
            "source": self.active_stream.name if running and self.active_stream else "",
            "protocol": self.stream_protocol,
            "sample_rate_hz": self.stream_sample_rate_req if running else 0,
            "channels": [
                {"chId": f"ST{i + 1}", "name": name}
                for i, name in enumerate(self.stream_channels)
            ] if running else [],
        }

    def _rtt_console_status_payload(self) -> Dict[str, Any]:
        running = bool(self.active_console and self.active_console.running)
        return {
            "type": "rtt_console_status",
            "running": running,
            "channel": self.console_channel if running and self.console_channel is not None else 0,
            "port": self.console_port,
        }

    def _tap_raw_rx(self, source: str, chunk: bytes) -> None:
        if not chunk:
            return
        cap = self._raw_rx_caps.get(source, 8192)
        with self._queue_lock:
            st = self._raw_stats[source]
            st["rx_bytes"] += len(chunk)
            buf = self._raw_rx_bufs[source]
            avail = cap - len(buf)
            if avail >= len(chunk):
                buf.extend(chunk)
            else:
                if avail > 0:
                    buf.extend(chunk[:avail])
                    st["dropped_preview"] += len(chunk) - avail
                else:
                    st["dropped_preview"] += len(chunk)

    def _serial_status_payload(self) -> Dict[str, Any]:
        running = bool(self.active_serial and self.active_serial.running)
        ch_list = [{"chId": f"COM{i + 1}", "name": ch} for i, ch in enumerate(self.serial_channels)] if running else []
        return {
            "type": "serial_status",
            "running": running,
            "port": self.serial_port if running else "",
            "baudrate": self.serial_baudrate,
            "protocol": self.serial_protocol,
            "sample_rate_hz": self.serial_sample_rate_req if running else 0,
            "channels": ch_list,
        }

    async def _flusher_loop(self) -> None:
        """Flush queued watch samples, high-speed stream samples, serial frames, raw monitor chunks, and ELF ticks."""
        loop = asyncio.get_running_loop()
        while self._clients:
            try:
                watch_batch: List[Tuple[float, List[Tuple[float, int]]]] = []
                watch_ch_count = 0
                stream_batch: List[Tuple[float, List[float]]] = []
                serial_batch: List[Tuple[float, List[float]]] = []
                rtt_chunks: List[str] = []
                serial_chunks: List[str] = []
                raw_chunks: List[Dict[str, Any]] = []
                events: List[Dict[str, Any]] = []

                cur_gen = self._watch_gen
                with self._queue_lock:
                    if self._watch_queue:
                        while self._watch_queue and len(watch_batch) < 512:
                            gen, ch_cnt, ts, row = self._watch_queue.popleft()
                            if gen != cur_gen:
                                continue
                            if watch_batch and ch_cnt != watch_ch_count:
                                # Put back for next flush so channel width stays uniform per batch
                                self._watch_queue.appendleft((gen, ch_cnt, ts, row))
                                break
                            watch_ch_count = ch_cnt
                            watch_batch.append((ts, row))
                    if self._stream_queue:
                        while self._stream_queue and len(stream_batch) < 4096:
                            stream_batch.append(self._stream_queue.popleft())
                    if self._serial_queue:
                        while self._serial_queue and len(serial_batch) < 4096:
                            serial_batch.append(self._serial_queue.popleft())
                    if self._rtt_text_queue:
                        while self._rtt_text_queue:
                            rtt_chunks.append(self._rtt_text_queue.popleft())
                    if self._serial_text_queue:
                        while self._serial_text_queue:
                            serial_chunks.append(self._serial_text_queue.popleft())
                    now_ts = time.perf_counter() - self._session_t0
                    for src_key in ("rtt_console", "rtt_stream", "serial"):
                        rbuf = self._raw_rx_bufs[src_key]
                        if rbuf:
                            st = self._raw_stats[src_key]
                            self._raw_events.append({
                                "source": src_key,
                                "dir": "rx",
                                "ts": round(now_ts, 4),
                                "b64": base64.b64encode(bytes(rbuf)).decode("ascii"),
                                "total_rx": st["rx_bytes"],
                                "total_tx": st["tx_bytes"],
                                "dropped": st["dropped_preview"],
                            })
                            rbuf.clear()
                    if self._raw_events:
                        while self._raw_events:
                            ev_item = self._raw_events.popleft()
                            st = self._raw_stats[ev_item["source"]]
                            ev_item["total_rx"] = st["rx_bytes"]
                            ev_item["total_tx"] = st["tx_bytes"]
                            ev_item["dropped"] = st["dropped_preview"]
                            raw_chunks.append(ev_item)
                    if self._event_queue:
                        while self._event_queue:
                            ev_obj = self._event_queue.popleft()
                            ev_gen = ev_obj.pop("_serial_gen", None)
                            if ev_gen is not None and ev_gen != self._serial_gen:
                                continue
                            events.append(ev_obj)

                for ev in events:
                    await self.broadcast_json(ev)

                if watch_batch and watch_ch_count > 0:
                    self._watch_seq += 1
                    frame = encode_watch_batch(self._watch_seq, watch_ch_count, watch_batch)
                    await self.broadcast_bytes(frame)

                if stream_batch and self.stream_channels:
                    self._stream_seq += 1
                    frame = encode_stream_batch(self._stream_seq, len(self.stream_channels), stream_batch)
                    await self.broadcast_bytes(frame)

                if serial_batch and self.serial_channels:
                    self._serial_seq += 1
                    frame = encode_stream_batch(
                        self._serial_seq,
                        len(self.serial_channels),
                        serial_batch,
                        frame_type=FRAME_TYPE_SERIAL_STREAM,
                    )
                    await self.broadcast_bytes(frame)

                if rtt_chunks:
                    await self.broadcast_json({"type": "rtt_text", "text": "".join(rtt_chunks)})

                if serial_chunks:
                    await self.broadcast_json({"type": "serial_text", "text": "".join(serial_chunks)})

                if raw_chunks:
                    await self.broadcast_json({"type": "raw_data", "chunks": raw_chunks})

                now = time.perf_counter()
                if self.active_stream and self.active_stream.running and (now - self._last_stats_emit) >= 0.5:
                    self._last_stats_emit = now
                    dec = getattr(self.active_stream, "decoder", None)
                    await self.broadcast_json({
                        "type": "stream_stats",
                        "source": "rtt",
                        "dropped_queue": self._stream_dropped_queue,
                        "dropped_seq": getattr(dec, "dropped_frames", 0) if dec else 0,
                        "mismatch_count": getattr(dec, "mismatch_count", 0) if dec else 0,
                        "detected_channels": getattr(dec, "last_detected_channels", 0) if dec else 0,
                    })

                if (
                    self.active_serial
                    and self.active_serial.running
                    and self.serial_protocol != "raw_text"
                    and (now - self._last_serial_stats_emit) >= 0.5
                ):
                    self._last_serial_stats_emit = now
                    sdec = getattr(self.active_serial, "decoder", None)
                    await self.broadcast_json({
                        "type": "serial_stats",
                        "source": "serial",
                        "dropped_queue": self._serial_dropped_queue,
                        "dropped_seq": getattr(sdec, "dropped_frames", 0) if sdec else 0,
                        "mismatch_count": getattr(sdec, "mismatch_count", 0) if sdec else 0,
                        "detected_channels": getattr(sdec, "last_detected_channels", 0) if sdec else 0,
                    })

                if self._elf_path and not self._elf_reloading and (now - self._last_elf_check) >= 0.5:
                    self._last_elf_check = now
                    self._check_elf_changed(loop)
            except Exception as exc:
                _LOG.exception("Flusher loop error")
                self._on_openocd_log("error", f"[Flusher] {exc}")

            await asyncio.sleep(self.flush_interval_s)

    def _check_elf_changed(self, loop: asyncio.AbstractEventLoop) -> None:
        path = self._elf_path
        if not path:
            return
        try:
            st = os.stat(path)
        except OSError:
            return
        sig = (st.st_mtime_ns, st.st_size)
        if sig == (self._elf_mtime_ns, self._elf_size):
            self._elf_pending_sig = None
            return
        # Wait one check interval (debounce ~0.5s) so linker finishes writing the ELF
        if self._elf_pending_sig != sig:
            self._elf_pending_sig = sig
            return
        self._elf_pending_sig = None
        self._elf_reloading = True
        gen = self._elf_req_gen
        loop.create_task(self._reload_elf_task(path, sig, gen, loop))

    async def _reload_elf_task(
        self,
        path: str,
        sig: Tuple[int, int],
        gen: int,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        try:
            meta = await loop.run_in_executor(None, lambda: ELFDwarfParser(path).parse_with_metadata())
            # Ignore stale auto-reload result if user switched/parsed another ELF in the meantime
            if gen != self._elf_req_gen or path != self._elf_path:
                return
            self._elf_mtime_ns, self._elf_size = sig
            await self.broadcast_json({"type": "elf_reloaded", "path": path, **meta})
        except Exception as exc:
            if gen == self._elf_req_gen and path == self._elf_path:
                await self.broadcast_json({"type": "elf_error", "message": f"ELF auto-reload failed: {exc}"})
        finally:
            self._elf_reloading = False

    def _set_watch_sync(self, vars_list: List[Dict[str, Any]]) -> Dict[str, Any]:
        try:
            next_blocks, next_specs = self.packer.pack_watch_items(vars_list)
        except Exception as exc:
            return {
                "type": "watch_ack",
                "ok": False,
                "error": f"Watch 配置无效：{exc}",
                "count": len(self.watched_vars),
                "blocks": len(self.packed_blocks),
                "mmio_blocks": sum(1 for b in self.packed_blocks if b.is_mmio),
                "skipped_unsafe": sum(1 for s in self.watch_specs if not s.pollable),
            }
        with self._io_lock:
            self.watched_vars = vars_list
            self.packed_blocks = next_blocks
            self.watch_specs = next_specs
            self._watch_gen += 1
            mmio_count = sum(1 for b in next_blocks if b.is_mmio)
            skipped_unsafe = sum(1 for s in next_specs if not s.pollable)
            block_count = len(next_blocks)
        with self._queue_lock:
            self._watch_queue.clear()
        return {
            "type": "watch_ack",
            "ok": True,
            "count": len(vars_list),
            "blocks": block_count,
            "mmio_blocks": mmio_count,
            "skipped_unsafe": skipped_unsafe,
        }

    @staticmethod
    def _safe_workspace_name(raw: str) -> str:
        name = str(raw or "").strip().replace(" ", "_")
        cleaned = "".join(c for c in name if c.isalnum() or c in ("-", "_", ".")).strip(".")
        if not cleaned:
            return "default"
        stem_upper = cleaned.split(".", 1)[0].upper()
        if stem_upper in _WIN_RESERVED_NAMES:
            cleaned = f"ws_{cleaned}"
        return cleaned

    @staticmethod
    def _workspace_path(safe_name: str) -> Path:
        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        if not safe_name or "/" in safe_name or "\\" in safe_name:
            raise ValueError(f"Invalid workspace name: {safe_name}")
        root = WORKSPACE_DIR.resolve()
        # Do NOT call target.resolve(): on Windows NTFS, resolve() lower/normalizes to existing on-disk case
        target = root / f"{safe_name}.json"
        if target.parent != root:
            raise ValueError(f"Invalid workspace name: {safe_name}")
        return target

    @staticmethod
    def _validate_workspace_payload(raw_obj: Any) -> Tuple[Dict[str, Any], Optional[str]]:
        if not isinstance(raw_obj, dict):
            raise ValueError("无效的工作区文件：根节点必须是 JSON 对象")
        env_name: Optional[str] = None
        payload = raw_obj
        if (
            not any(k in raw_obj for k in ("vars", "layout", "settings"))
            and isinstance(raw_obj.get("payload"), dict)
        ):
            payload = raw_obj["payload"]
            if isinstance(raw_obj.get("name"), str) and raw_obj["name"].strip():
                env_name = raw_obj["name"].strip()
        if not any(k in payload for k in _WORKSPACE_KEYS):
            raise ValueError("无效的工作区文件：缺少 vars / layout / settings 结构")
        if "vars" in payload:
            if not isinstance(payload["vars"], list):
                raise ValueError("无效的工作区文件：vars 必须是数组")
            for idx, v in enumerate(payload["vars"]):
                if not isinstance(v, dict):
                    raise ValueError(f"无效的工作区文件：vars[{idx}] 必须是对象")
                if not isinstance(v.get("name"), str) or not v["name"].strip():
                    raise ValueError(f"无效的工作区文件：vars[{idx}].name 缺失")
                addr_raw = v.get("address")
                try:
                    if isinstance(addr_raw, str):
                        int(addr_raw, 0)
                    elif isinstance(addr_raw, int) and not isinstance(addr_raw, bool):
                        int(addr_raw)
                    else:
                        raise ValueError("not int/str")
                except ValueError:
                    raise ValueError(f"无效的工作区文件：vars[{idx}].address 格式非法 ({addr_raw!r})")
                if "size" in v and v["size"] not in (1, 2, 4, 8):
                    raise ValueError(f"无效的工作区文件：vars[{idx}].size 必须为 1/2/4/8")
                if "bitOffset" in v and v["bitOffset"] is not None:
                    bo = v["bitOffset"]
                    if isinstance(bo, bool) or not isinstance(bo, int) or not (0 <= bo <= 63):
                        raise ValueError(f"无效的工作区文件：vars[{idx}].bitOffset 必须为 0..63 整数")
                if "bitSize" in v and v["bitSize"] is not None:
                    bs = v["bitSize"]
                    if isinstance(bs, bool) or not isinstance(bs, int) or not (1 <= bs <= 64):
                        raise ValueError(f"无效的工作区文件：vars[{idx}].bitSize 必须为 1..64 整数")
        if "layout" in payload and not isinstance(payload["layout"], list):
            raise ValueError("无效的工作区文件：layout 必须是数组")
        if "settings" in payload and not isinstance(payload["settings"], dict):
            raise ValueError("无效的工作区文件：settings 必须是对象")
        if "rate" in payload and not isinstance(payload["rate"], (int, float)):
            raise ValueError("无效的工作区文件：rate 必须是数字")
        return payload, env_name

    @staticmethod
    def _safe_plugin_filename(raw: str) -> str:
        base = _path_basename(str(raw or ""))
        if not base or base.startswith("."):
            raise ValueError("插件文件名无效")
        lower = base.lower()
        if lower.endswith(".mjs"):
            ext = ".mjs"
            stem_raw = base[:-4]
        elif lower.endswith(".js"):
            ext = ".js"
            stem_raw = base[:-3]
        else:
            raise ValueError("仅支持 .js 或 .mjs 插件文件")
        stem = "".join(c for c in stem_raw.replace(" ", "_") if c.isalnum() or c in ("-", "_")).strip("._-")
        if not stem:
            raise ValueError("插件文件名无效")
        if stem.upper() in _WIN_RESERVED_NAMES:
            stem = f"plugin_{stem}"
        return f"{stem}{ext}"

    @staticmethod
    def _plugin_path(filename: str) -> Path:
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        if not filename or "/" in filename or "\\" in filename or filename.startswith("."):
            raise ValueError(f"Invalid plugin filename: {filename}")
        root = PLUGINS_DIR.resolve()
        target = root / filename
        if target.parent != root:
            raise ValueError(f"Invalid plugin filename: {filename}")
        return target

    def _list_plugins_payload(self) -> Dict[str, Any]:
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        items: List[Dict[str, Any]] = []
        for p in sorted(PLUGINS_DIR.iterdir(), key=lambda x: x.name.lower()):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.suffix.lower() not in (".js", ".mjs"):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            items.append({
                "filename": p.name,
                "url": f"/user-plugins/{quote(p.name)}?v={st.st_mtime_ns}",
                "mtime": int(st.st_mtime),
                "size": int(st.st_size),
            })
        return {"type": "plugins_list", "dir": str(PLUGINS_DIR), "items": items}

    @staticmethod
    def _open_plugins_dir() -> str:
        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(PLUGINS_DIR))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(PLUGINS_DIR)])
        else:
            subprocess.Popen(["xdg-open", str(PLUGINS_DIR)])
        return str(PLUGINS_DIR)

    def _list_workspaces_payload(self) -> Dict[str, Any]:
        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        items: List[Dict[str, Any]] = []
        for p in WORKSPACE_DIR.glob("*.json"):
            if p.name.startswith("."):
                continue
            try:
                st = p.stat()
                mtime = int(st.st_mtime)
                size = int(st.st_size)
            except OSError:
                continue
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("not an object")
                vars_list = obj.get("vars")
                layout_list = obj.get("layout")
                settings = obj.get("settings")
                rate = obj.get("rate")
                elf = obj.get("elfPath")
                items.append({
                    "name": p.stem,
                    "mtime": mtime,
                    "size": size,
                    "var_count": len(vars_list) if isinstance(vars_list, list) else 0,
                    "panel_count": len(layout_list) if isinstance(layout_list, list) else 0,
                    "rate": int(rate) if isinstance(rate, (int, float)) else 50,
                    "elf_name": _path_basename(elf) if isinstance(elf, str) and elf else "",
                    "target": str(settings.get("target", "")) if isinstance(settings, dict) else "",
                    "valid": True,
                })
            except Exception:
                items.append({
                    "name": p.stem,
                    "mtime": mtime,
                    "size": size,
                    "var_count": 0,
                    "panel_count": 0,
                    "rate": 50,
                    "elf_name": "",
                    "target": "",
                    "valid": False,
                })
        items.sort(key=lambda it: (-it["mtime"], it["name"].lower()))
        return {"type": "workspaces_list", "names": [it["name"] for it in items], "items": items}

    async def _dispatch(self, ws: ServerConnection, data: Dict[str, Any]) -> None:
        cmd = data.get("cmd")
        loop = asyncio.get_running_loop()

        if cmd == "get_env":
            ocd, ocd_source = discover_openocd_with_source()
            payload = await loop.run_in_executor(None, lambda: {
                "type": "env_info",
                "openocd_path": ocd,
                "openocd_source": ocd_source,
                "log_dir": str(get_log_dir()),
                "stm32_targets": list_stm32_targets(ocd),
                "targets": list_targets(ocd),
                "targets_dir": str(USER_TARGETS_DIR),
                "svd_files": discover_svd_files(),
                "serial_ports": list_serial_ports(),
                "jlink_dll": discover_jlink_dll(),
            })
            await self._send_json(ws, payload)

        elif cmd == "openocd_launch":
            self._ocd_session_gen += 1
            ocd_cfg = {
                "interface": str(data.get("interface", "cmsis-dap")),
                "target": str(data.get("target", "stm32f4x")),
                "speed_khz": int(data.get("speed_khz", 4000)),
                "tcl_port": int(data.get("tcl_port", 6666)),
                "telnet_port": int(data.get("telnet_port", 4444)),
                "gdb_port": int(data.get("gdb_port", 3333)),
                "enable_rtt": bool(data.get("enable_rtt", False)),
                "rtt_port": int(data.get("rtt_port", 9090)),
                "rtt_ram_start": str(data.get("rtt_ram_start", "0x20000000")),
                "rtt_ram_size": str(data.get("rtt_ram_size", "0x20000")),
                "rtt_channel": int(data.get("rtt_channel", 0)),
                "rtt_polling_interval_ms": int(data.get("rtt_polling_interval_ms", 2)),
            }
            self._last_ocd_cfg = dict(ocd_cfg)
            had_conn = bool(self.active_client is not None)
            if had_conn:
                await loop.run_in_executor(None, lambda: self._disconnect_sync(stop_rtt_stream=True))
            res = await loop.run_in_executor(None, lambda: self.openocd.start(**ocd_cfg))
            await self.broadcast_json({"type": "openocd_status", **res})
            if had_conn:
                await self.broadcast_json(self._connection_status_payload())
                await self.broadcast_json({"type": "sampling_status", "running": False})
                await self.broadcast_json(self._stream_status_payload())
                await self.broadcast_json(self._rtt_console_status_payload())

        elif cmd == "openocd_stop":
            self._ocd_session_gen += 1
            self._stream_gen += 1
            self._console_gen += 1
            self._sampling_desired = False
            self._was_sampling_before_drop = False
            self._last_stream_cfg = None
            self._last_console_cfg = None
            await loop.run_in_executor(None, lambda: self._disconnect_sync(stop_rtt_stream=True))
            await loop.run_in_executor(None, self.openocd.stop)
            await self.broadcast_json({"type": "openocd_status", "running": False})
            await self.broadcast_json(self._connection_status_payload())
            await self.broadcast_json({"type": "sampling_status", "running": False})
            await self.broadcast_json(self._stream_status_payload())
            await self.broadcast_json(self._rtt_console_status_payload())

        elif cmd == "connect_debugger":
            driver = str(data.get("driver", "openocd_tcl"))
            host = str(data.get("host", "127.0.0.1"))
            port = int(data.get("port", 6666))
            device = str(data.get("device", "STM32F407VG"))
            speed_khz = int(data.get("speed_khz", 4000))

            status = await loop.run_in_executor(None, self._connect_sync, driver, host, port, device, speed_khz)
            await self.broadcast_json(status)

        elif cmd == "disconnect_debugger":
            self._stream_gen += 1
            self._console_gen += 1
            self._sampling_desired = False
            self._was_sampling_before_drop = False
            self._last_stream_cfg = None
            self._last_console_cfg = None
            await loop.run_in_executor(None, lambda: self._disconnect_sync(stop_rtt_stream=True))
            await self.broadcast_json(self._connection_status_payload())
            await self.broadcast_json({"type": "sampling_status", "running": False})
            await self.broadcast_json(self._stream_status_payload())
            await self.broadcast_json(self._rtt_console_status_payload())

        elif cmd == "reset_target":
            res = await loop.run_in_executor(None, self._reset_target_sync)
            await self.broadcast_json(self._connection_status_payload())
            if res.get("stream_status") is not None:
                await self.broadcast_json(res["stream_status"])
            if res.get("console_status") is not None:
                await self.broadcast_json(res["console_status"])
            if res.get("ok"):
                await self.broadcast_json({"type": "notice", "message": res.get("message", "目标已复位运行")})
            else:
                await self.broadcast_json({"type": "error", "scope": "target", "message": res.get("error", "复位失败")})

        elif cmd == "resume_target":
            res = await loop.run_in_executor(None, self._resume_target_sync)
            await self.broadcast_json(self._connection_status_payload())
            if res.get("ok"):
                await self.broadcast_json({"type": "notice", "message": res.get("message", "目标已恢复运行")})
            else:
                await self.broadcast_json({"type": "error", "scope": "target", "message": res.get("error", "恢复运行失败")})

        elif cmd == "reconnect_all":
            res = await loop.run_in_executor(None, self._reconnect_all_sync, data)
            await self.broadcast_json(res["openocd_status"])
            await self.broadcast_json(res["connection_status"])
            await self.broadcast_json(res["sampling_status"])
            await self.broadcast_json(res["stream_status"])
            await self.broadcast_json(res["console_status"])
            if res.get("ok"):
                await self.broadcast_json({"type": "notice", "message": res.get("message", "已完成一键重连")})
            else:
                await self.broadcast_json({"type": "error", "scope": "reconnect", "message": res.get("error", "一键重连失败")})

        elif cmd == "set_watch":
            vars_list = list(data.get("vars", []))
            ack = await loop.run_in_executor(None, self._set_watch_sync, vars_list)
            await self._send_json(ws, ack)
            if ack.get("ok", True) and len(self._clients) > 1:
                sync_msg = json.dumps({"type": "watch_synced", "vars": vars_list}, allow_nan=False)
                for peer in list(self._clients):
                    if peer is ws:
                        continue
                    try:
                        await peer.send(sync_msg)
                    except Exception:
                        self._clients.discard(peer)

        elif cmd == "start_sampling":
            rate = max(1, min(1000, int(data.get("rate", 50))))
            self._sampling_desired = True
            await loop.run_in_executor(None, self._start_sampling, rate)
            await self.broadcast_json({"type": "sampling_status", "running": True, "rate": rate})

        elif cmd == "stop_sampling":
            self._sampling_desired = False
            await loop.run_in_executor(None, self._stop_sampling)
            await self.broadcast_json({"type": "sampling_status", "running": False})

        elif cmd == "write_var":
            res = await loop.run_in_executor(None, self._write_var_sync, data)
            await self._send_json(ws, res)

        elif cmd == "read_registers":
            regs, warning = await loop.run_in_executor(None, self._read_registers_sync)
            payload = {"type": "cpu_registers", "registers": regs}
            if warning:
                payload["warning"] = warning
            await self._send_json(ws, payload)

        elif cmd == "start_stream":
            status = await loop.run_in_executor(None, self._start_stream_sync, data)
            await self.broadcast_json(status)

        elif cmd == "stop_stream":
            self._stream_gen += 1
            self._last_stream_cfg = None
            await loop.run_in_executor(None, self._stop_stream_sync)
            await self.broadcast_json(self._stream_status_payload())

        elif cmd == "scan_rtt":
            res = await loop.run_in_executor(None, self._scan_rtt_sync, data)
            await self.broadcast_json({"type": "rtt_channels", **res})

        elif cmd == "start_rtt_console":
            res = await loop.run_in_executor(None, self._start_rtt_console_sync, data)
            await self.broadcast_json(res)

        elif cmd == "stop_rtt_console":
            self._console_gen += 1
            self._last_console_cfg = None
            await loop.run_in_executor(None, self._stop_rtt_console_sync)
            await self.broadcast_json(self._rtt_console_status_payload())

        elif cmd == "clear_elf":
            self._elf_req_gen += 1
            self._elf_path = None
            self._elf_mtime_ns = 0
            self._elf_size = 0
            self._elf_pending_sig = None

        elif cmd == "parse_elf":
            await self._handle_parse_elf(ws, data, loop)

        elif cmd == "parse_svd":
            path = str(data.get("path", ""))
            try:
                parsed = await loop.run_in_executor(None, lambda: SVDParser(path).parse())
                await self._send_json(ws, {"type": "svd_peripherals", **parsed})
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "svd", "message": f"SVD parse failed: {exc}"})

        elif cmd == "list_workspaces":
            await self._send_json(ws, self._list_workspaces_payload())

        elif cmd == "save_workspace":
            safe_name = self._safe_workspace_name(data.get("name", "default"))
            out_path = self._workspace_path(safe_name)
            tmp_path = WORKSPACE_DIR / f".{safe_name}.json.tmp"
            tmp_path.write_text(json.dumps(data.get("payload", {}), indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, out_path)
            await self._send_json(ws, {"type": "workspace_saved", "name": safe_name, "path": str(out_path)})
            await self._send_json(ws, self._list_workspaces_payload())

        elif cmd == "load_workspace":
            safe_name = self._safe_workspace_name(data.get("name", "default"))
            target_path = self._workspace_path(safe_name)
            if target_path.is_file():
                try:
                    payload_obj = json.loads(target_path.read_text(encoding="utf-8"))
                    await self._send_json(ws, {"type": "workspace_data", "name": safe_name, "payload": payload_obj})
                except Exception as exc:
                    await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 解析失败: {exc}"})
            else:
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 不存在。"})

        elif cmd == "delete_workspace":
            safe_name = self._safe_workspace_name(data.get("name", ""))
            target_path = self._workspace_path(safe_name)
            if not target_path.is_file():
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 不存在。"})
            else:
                target_path.unlink()
                await self._send_json(ws, {"type": "workspace_deleted", "name": safe_name})
                await self._send_json(ws, self._list_workspaces_payload())

        elif cmd == "rename_workspace":
            raw_old = str(data.get("old_name", "")).strip()
            raw_new = str(data.get("new_name", "")).strip()
            if not raw_new:
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": "新工作区名称不能为空。"})
            else:
                old_safe = self._safe_workspace_name(raw_old)
                new_safe = self._safe_workspace_name(raw_new)
                old_path = self._workspace_path(old_safe)
                new_path = self._workspace_path(new_safe)
                if not old_path.is_file():
                    await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{old_safe}' 不存在。"})
                elif old_safe == new_safe:
                    await self._send_json(ws, {"type": "workspace_renamed", "old_name": old_safe, "new_name": new_safe})
                    await self._send_json(ws, self._list_workspaces_payload())
                elif old_safe.lower() == new_safe.lower():
                    if os.name != "nt" and new_path.exists():
                        await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{new_safe}' 已存在。"})
                    else:
                        tmp_path = WORKSPACE_DIR / f".rename_{int(time.time() * 1000)}.json.tmp"
                        os.replace(old_path, tmp_path)
                        os.replace(tmp_path, new_path)
                        await self._send_json(ws, {"type": "workspace_renamed", "old_name": old_safe, "new_name": new_safe})
                        await self._send_json(ws, self._list_workspaces_payload())
                elif new_path.exists():
                    await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{new_safe}' 已存在。"})
                else:
                    os.replace(old_path, new_path)
                    await self._send_json(ws, {"type": "workspace_renamed", "old_name": old_safe, "new_name": new_safe})
                    await self._send_json(ws, self._list_workspaces_payload())

        elif cmd == "export_workspace":
            safe_name = self._safe_workspace_name(data.get("name", "default"))
            target_path = self._workspace_path(safe_name)
            if not target_path.is_file():
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"工作区 '{safe_name}' 不存在。"})
            else:
                try:
                    payload_obj = json.loads(target_path.read_text(encoding="utf-8"))
                    await self._send_json(ws, {"type": "workspace_export_data", "name": safe_name, "payload": payload_obj})
                except Exception as exc:
                    await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"导出失败：{exc}"})

        elif cmd == "import_workspace":
            try:
                src_path_raw = str(data.get("path", "")).strip()
                content_raw = data.get("content")
                filename_raw = str(data.get("filename", "")).strip()
                if src_path_raw:
                    src_path = Path(src_path_raw)
                    if not src_path.is_file():
                        raise ValueError(f"找不到文件：{src_path_raw}")
                    if src_path.stat().st_size > _WORKSPACE_MAX_BYTES:
                        raise ValueError("工作区文件过大（超过 5 MB）")
                    raw_text = src_path.read_text(encoding="utf-8")
                    fallback_name = src_path.stem
                elif isinstance(content_raw, str):
                    if len(content_raw.encode("utf-8")) > _WORKSPACE_MAX_BYTES:
                        raise ValueError("工作区文件过大（超过 5 MB）")
                    raw_text = content_raw
                    fallback_name = Path(_path_basename(filename_raw)).stem if filename_raw else "imported"
                else:
                    raise ValueError("未提供工作区文件路径或内容")

                raw_obj = json.loads(raw_text)
                payload_obj, env_name = self._validate_workspace_payload(raw_obj)
                name_hint = str(data.get("name") or "").strip() or env_name or fallback_name
                base_name = self._safe_workspace_name(name_hint)
                overwrite = bool(data.get("overwrite", False))
                final_name = base_name
                if not overwrite:
                    idx = 2
                    while self._workspace_path(final_name).exists():
                        final_name = f"{base_name}_{idx}"
                        idx += 1
                out_path = self._workspace_path(final_name)
                tmp_path = WORKSPACE_DIR / f".{final_name}.json.tmp"
                tmp_path.write_text(json.dumps(payload_obj, indent=2, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_path, out_path)
                await self._send_json(ws, {
                    "type": "workspace_imported",
                    "name": final_name,
                    "original_name": base_name,
                    "renamed": final_name != base_name,
                    "path": str(out_path),
                })
                await self._send_json(ws, self._list_workspaces_payload())
                if bool(data.get("auto_load", False)):
                    await self._send_json(ws, {"type": "workspace_data", "name": final_name, "payload": payload_obj})
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"导入工作区失败：{exc}"})

        elif cmd == "list_plugins":
            await self._send_json(ws, self._list_plugins_payload())

        elif cmd == "import_plugin":
            try:
                src_path_raw = str(data.get("path", "")).strip()
                content_raw = data.get("content")
                filename_raw = str(data.get("filename", "")).strip()
                if src_path_raw:
                    src_path = Path(src_path_raw)
                    if not src_path.is_file():
                        raise ValueError(f"找不到文件：{src_path_raw}")
                    if src_path.stat().st_size > _PLUGIN_MAX_BYTES:
                        raise ValueError("插件文件过大（超过 2 MB）")
                    safe_name = self._safe_plugin_filename(filename_raw or src_path.name)
                    raw_text = src_path.read_text(encoding="utf-8")
                elif isinstance(content_raw, str):
                    encoded = content_raw.encode("utf-8")
                    if len(encoded) > _PLUGIN_MAX_BYTES:
                        raise ValueError("插件文件过大（超过 2 MB）")
                    safe_name = self._safe_plugin_filename(filename_raw)
                    raw_text = content_raw
                else:
                    raise ValueError("未提供插件文件路径或内容")
                if not raw_text.strip():
                    raise ValueError("插件文件内容为空")
                out_path = self._plugin_path(safe_name)
                tmp_path = PLUGINS_DIR / f".{safe_name}.tmp"
                tmp_path.write_text(raw_text, encoding="utf-8", newline="\n")
                os.replace(tmp_path, out_path)
                await self._send_json(ws, {"type": "plugin_imported", "filename": safe_name, "path": str(out_path)})
                await self._send_json(ws, self._list_plugins_payload())
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"导入插件失败：{exc}"})

        elif cmd == "delete_plugin":
            try:
                raw_name = str(data.get("filename", "")).strip()
                if (
                    not raw_name
                    or "/" in raw_name
                    or "\\" in raw_name
                    or ".." in raw_name
                    or raw_name.startswith(".")
                    or not raw_name.lower().endswith((".js", ".mjs"))
                ):
                    raise ValueError("插件文件名无效")
                target_path = self._plugin_path(raw_name)
                if not target_path.is_file():
                    await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"插件 '{raw_name}' 不存在。"})
                else:
                    target_path.unlink()
                    await self._send_json(ws, {"type": "plugin_deleted", "filename": raw_name})
                    await self._send_json(ws, self._list_plugins_payload())
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"删除插件失败：{exc}"})

        elif cmd == "open_plugins_dir":
            try:
                pdir = await loop.run_in_executor(None, self._open_plugins_dir)
                await self._send_json(ws, {"type": "notice", "message": f"已打开插件目录：{pdir}"})
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"打开插件目录失败：{exc}"})

        elif cmd == "start_serial":
            res = await loop.run_in_executor(None, lambda: self._start_serial_sync(data))
            await self.broadcast_json(res)

        elif cmd == "stop_serial":
            await loop.run_in_executor(None, self._stop_serial_sync)
            await self.broadcast_json(self._serial_status_payload())

        elif cmd == "send_raw":
            try:
                res = await loop.run_in_executor(None, lambda: self._send_raw_sync(data))
                await self._send_json(ws, res)
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "raw", "message": f"发送失败：{exc}"})

        else:
            await self._send_json(ws, {"type": "error", "scope": "rpc", "message": f"Unknown command: {cmd}"})

    async def _handle_parse_elf(self, ws: ServerConnection, data: Dict[str, Any], loop: asyncio.AbstractEventLoop) -> None:
        path = str(data.get("path", "")).strip()
        b64data = str(data.get("b64data", ""))
        filename = str(data.get("filename", "firmware.elf"))
        self._elf_req_gen += 1
        gen = self._elf_req_gen
        try:
            if b64data:
                raw = base64.b64decode(b64data)
                meta = await loop.run_in_executor(None, lambda: ELFDwarfParser(raw).parse_with_metadata())
                if gen != self._elf_req_gen:
                    return
                source = filename
                self._elf_path = None
            elif path:
                meta = await loop.run_in_executor(None, lambda: ELFDwarfParser(path).parse_with_metadata())
                if gen != self._elf_req_gen:
                    return
                source = path
                try:
                    st = os.stat(path)
                    self._elf_path = path
                    self._elf_mtime_ns = st.st_mtime_ns
                    self._elf_size = st.st_size
                    self._elf_pending_sig = None
                except OSError:
                    self._elf_path = None
            else:
                await self._send_json(ws, {"type": "elf_error", "message": "Missing ELF path or data."})
                return
            await self._send_json(ws, {"type": "elf_symbols", "path": source, **meta})
        except Exception as exc:
            await self._send_json(ws, {"type": "elf_error", "message": f"ELF parse error: {exc}"})

    def _connect_sync(self, driver: str, host: str, port: int, device: str, speed_khz: int) -> Dict[str, Any]:
        self._stop_sampling()
        with self._io_lock:
            if self.active_client is not None:
                self.active_client.close()
                self.active_client = None
            self.target_state = ""

            client: BaseDebuggerClient
            if driver == "openocd_tcl":
                client = OpenOCDTCLClient(host=host, port=port)
                label = f"OpenOCD TCL ({host}:{port})"
            elif driver == "openocd_telnet":
                client = OpenOCDTelnetClient(host=host, port=port)
                label = f"OpenOCD Telnet ({host}:{port})"
            elif driver == "gdb_rsp":
                client = GDBRSPClient(host=host, port=port)
                label = f"GDB RSP ({host}:{port})"
            elif driver == "jlink":
                client = JLinkDLLClient(device=device, speed_khz=speed_khz)
                label = f"J-Link DLL ({device})"
            else:
                return {
                    "type": "connection_status",
                    "connected": False,
                    "driver": driver,
                    "mode": "Disconnected",
                    "target_state": "",
                    "error": f"Unknown driver: {driver}",
                    "capabilities": {"live_write": False, "rtt": False, "registers": False},
                }

            ok = client.connect()
            if ok:
                self.active_client = client
                self.active_driver_id = driver
                self.active_mode_label = label
                self._last_conn_cfg = {
                    "driver": driver,
                    "host": host,
                    "port": port,
                    "device": device,
                    "speed_khz": speed_khz,
                }
                state = client.get_target_state()
                if isinstance(client, OpenOCDTCLClient):
                    need_rec = not state or state in ("unknown", "reset")
                    if not need_rec and state == "halted":
                        ok_p, poll_out = client._exec_checked("capture { poll }")
                        if ok_p and "halted due to undefined" in poll_out.lower():
                            need_rec = True
                    if need_rec:
                        _ok_rec, rec_state, _logs = client.recover_target(resume_if_undefined=True)
                        if rec_state:
                            state = rec_state
                self.target_state = state
                _LOG.info("Debugger connected: driver=%s mode=%s state=%s", driver, label, state)
                return self._connection_status_payload()

            self.active_driver_id = ""
            self.active_mode_label = "Disconnected"
            _LOG.warning("Debugger connect failed: driver=%s err=%s", driver, client.last_error)
            return {
                "type": "connection_status",
                "connected": False,
                "driver": driver,
                "mode": "Disconnected",
                "target_state": "",
                "error": client.last_error or "Connection failed.",
                "capabilities": {"live_write": False, "rtt": False, "registers": False},
            }

    def _disconnect_sync(self, stop_rtt_stream: bool = True) -> None:
        self._stop_sampling()
        self._stop_rtt_console_sync()
        if stop_rtt_stream and isinstance(self.active_stream, RTTStreamSource):
            self._stop_stream_sync()
        self.rtt_scan_result = None
        self._rtt_running = False
        self._stream_rtt_port = None
        with self._io_lock:
            if self.active_client is not None:
                self.active_client.close()
                self.active_client = None
            self.active_driver_id = ""
            self.active_mode_label = "Disconnected"
            self.target_state = ""

    def _reset_target_sync(self) -> Dict[str, Any]:
        with self._io_lock:
            client = self.active_client
            if not isinstance(client, OpenOCDTCLClient) or not client.connected:
                return {"ok": False, "error": "请先连接 OpenOCD TCL 调试器。"}
            ok, state, logs = client.reset_run()
            for line in logs:
                self._on_openocd_log("info" if ok else "warn", f"[Reset] {line}")
            if state:
                self.target_state = state
        if not ok:
            return {"ok": False, "error": "目标复位失败，请检查调试器连接。"}
        out: Dict[str, Any] = {"ok": True, "message": "目标已复位运行"}
        if self._last_stream_cfg and self._last_stream_cfg.get("source", "rtt_tcp") == "rtt_tcp":
            self.rtt_scan_result = None
            self._rtt_running = False
            out["stream_status"] = self._start_stream_sync(dict(self._last_stream_cfg))
        if self._last_console_cfg and self.active_console is not None:
            out["console_status"] = self._start_rtt_console_sync(dict(self._last_console_cfg))
        return out

    def _resume_target_sync(self) -> Dict[str, Any]:
        with self._io_lock:
            client = self.active_client
            if not isinstance(client, OpenOCDTCLClient) or not client.connected:
                return {"ok": False, "error": "请先连接 OpenOCD TCL 调试器。"}
            ok, state, logs = client.resume_target()
            for line in logs:
                self._on_openocd_log("info" if ok else "warn", f"[Resume] {line}")
            if state:
                self.target_state = state
        if not ok:
            return {"ok": False, "error": "恢复运行失败，请检查调试器连接。"}
        return {"ok": True, "message": f"目标已恢复运行 ({state or 'running'})"}

    def _reconnect_all_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        want_sampling = bool(self.is_sampling or self._was_sampling_before_drop or data.get("was_sampling"))
        saved_stream = dict(self._last_stream_cfg) if self._last_stream_cfg else None
        saved_console = dict(self._last_console_cfg) if self._last_console_cfg else None
        ocd_in = data.get("ocd") if isinstance(data.get("ocd"), dict) else None
        conn_in = data.get("conn") if isinstance(data.get("conn"), dict) else None
        ocd_cfg = dict(self._last_ocd_cfg) if self._last_ocd_cfg else (dict(ocd_in) if ocd_in else None)
        if ocd_in and ocd_cfg is not None:
            for k in ("interface", "target", "speed_khz"):
                if k in ocd_in and ocd_in[k] not in (None, ""):
                    ocd_cfg[k] = ocd_in[k]
        conn_cfg = dict(self._last_conn_cfg) if self._last_conn_cfg else (dict(conn_in) if conn_in else {"driver": "openocd_tcl", "host": "127.0.0.1", "port": 6666, "device": "STM32F407VG", "speed_khz": 4000})
        if conn_in:
            for k in ("driver", "host", "port", "device", "speed_khz"):
                if k in conn_in and conn_in[k] not in (None, ""):
                    conn_cfg[k] = conn_in[k]

        self._ocd_session_gen += 1
        self._disconnect_sync(stop_rtt_stream=True)

        ocd_status: Dict[str, Any] = {"type": "openocd_status", "running": self.openocd.running}
        conn_driver = str(conn_cfg.get("driver", "openocd_tcl"))
        conn_host = str(conn_cfg.get("host", "127.0.0.1"))
        conn_port = int(conn_cfg.get("port", 6666))
        need_launch_ocd = (
            conn_driver in ("openocd_tcl", "openocd_telnet", "gdb_rsp")
            and ocd_cfg is not None
            and (self._last_ocd_cfg is not None or not _is_port_open(conn_port, conn_host))
        )
        if need_launch_ocd and ocd_cfg is not None:
            self._last_ocd_cfg = dict(ocd_cfg)
            res = self.openocd.start(
                interface=str(ocd_cfg.get("interface", "cmsis-dap")),
                target=str(ocd_cfg.get("target", "stm32f4x")),
                speed_khz=int(ocd_cfg.get("speed_khz", 4000)),
                tcl_port=int(ocd_cfg.get("tcl_port", 6666)),
                telnet_port=int(ocd_cfg.get("telnet_port", 4444)),
                gdb_port=int(ocd_cfg.get("gdb_port", 3333)),
            )
            ocd_status = {"type": "openocd_status", **res}
            if not res.get("running"):
                return {
                    "ok": False,
                    "error": res.get("error", "OpenOCD 重启失败"),
                    "openocd_status": ocd_status,
                    "connection_status": self._connection_status_payload(),
                    "sampling_status": {"type": "sampling_status", "running": False},
                    "stream_status": self._stream_status_payload(),
                    "console_status": self._rtt_console_status_payload(),
                }

        conn_status = self._connect_sync(
            conn_driver,
            conn_host,
            conn_port,
            str(conn_cfg.get("device", "STM32F407VG")),
            int(conn_cfg.get("speed_khz", 4000)),
        )
        if not conn_status.get("connected"):
            return {
                "ok": False,
                "error": conn_status.get("error", "调试器重连失败"),
                "openocd_status": ocd_status,
                "connection_status": conn_status,
                "sampling_status": {"type": "sampling_status", "running": False},
                "stream_status": self._stream_status_payload(),
                "console_status": self._rtt_console_status_payload(),
            }

        sampling_status: Dict[str, Any] = {"type": "sampling_status", "running": False}
        if want_sampling:
            self._sampling_desired = True
            self._start_sampling(self.sample_rate_hz)
            self._was_sampling_before_drop = False
            sampling_status = {"type": "sampling_status", "running": True, "rate": self.sample_rate_hz}

        partial_errs: List[str] = []
        stream_status = self._stream_status_payload()
        if saved_stream:
            stream_status = self._start_stream_sync(saved_stream)
            if not stream_status.get("running"):
                partial_errs.append(stream_status.get("error") or "数据流恢复失败")

        console_status = self._rtt_console_status_payload()
        if saved_console:
            console_status = self._start_rtt_console_sync(saved_console)
            if not console_status.get("running"):
                partial_errs.append(console_status.get("error") or "RTT 终端恢复失败")

        if partial_errs:
            return {
                "ok": False,
                "error": "调试器已重连，但部分恢复失败：" + "；".join(partial_errs),
                "openocd_status": ocd_status,
                "connection_status": self._connection_status_payload(),
                "sampling_status": sampling_status,
                "stream_status": stream_status,
                "console_status": console_status,
            }

        return {
            "ok": True,
            "message": "已完成一键重连",
            "openocd_status": ocd_status,
            "connection_status": self._connection_status_payload(),
            "sampling_status": sampling_status,
            "stream_status": stream_status,
            "console_status": console_status,
        }

    def _start_sampling(self, rate_hz: int) -> None:
        self._stop_sampling()
        self.sample_rate_hz = rate_hz
        stop_ev = threading.Event()
        self._sample_stop_event = stop_ev
        self.is_sampling = True
        self._sample_thread = threading.Thread(
            target=self._sampling_worker,
            args=(stop_ev, rate_hz),
            daemon=True,
            name="CortexScope-SWD-Sampler",
        )
        self._sample_thread.start()

    def _stop_sampling(self) -> None:
        self.is_sampling = False
        stop_ev = self._sample_stop_event
        if stop_ev is not None:
            stop_ev.set()
        t = self._sample_thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._sample_thread = None

    def _sampling_worker(self, stop_ev: threading.Event, rate_hz: int) -> None:
        hi_res = False
        if sys.platform.startswith("win"):
            try:
                ctypes.windll.winmm.timeBeginPeriod(1)
                hi_res = True
            except Exception:
                hi_res = False
        period = 1.0 / max(1, rate_hz)
        next_tick = time.perf_counter()
        last_state_poll = 0.0
        consecutive_fails = 0
        try:
            while not stop_ev.is_set():
                need_backoff = False
                with self._io_lock:
                    client = self.active_client
                    blocks = list(self.packed_blocks)
                    count = len(self.watched_vars)
                    gen = self._watch_gen
                    if client is None or not client.connected:
                        break
                    if blocks and count > 0:
                        poll_indices = [sp.index for sp in self.watch_specs if sp.pollable and 0 <= sp.index < count]
                        row = client.read_memory_blocks(blocks, count)
                        ts = time.perf_counter() - self._session_t0
                        # Only treat as SWD failure when ALL pollable slots returned (NaN, raw_bits=0);
                        # genuine IEEE-754 NaN (e.g. 0x7FC00000) carries non-zero raw_bits!
                        all_failed = bool(poll_indices) and all(
                            math.isnan(row[i][0]) and row[i][1] == 0 for i in poll_indices
                        )
                        if all_failed:
                            consecutive_fails += 1
                            if consecutive_fails == 1 or (consecutive_fails % 10) == 0:
                                with self._queue_lock:
                                    self._watch_queue.append((gen, count, ts, row))
                            if consecutive_fails >= 3:
                                need_backoff = True
                        else:
                            consecutive_fails = 0
                            with self._queue_lock:
                                self._watch_queue.append((gen, count, ts, row))
                    now = time.perf_counter()
                    if (now - last_state_poll) >= 1.0:
                        last_state_poll = now
                        new_state = client.get_target_state()
                        if new_state and new_state != self.target_state:
                            self.target_state = new_state
                            with self._queue_lock:
                                self._event_queue.append(self._connection_status_payload())
                    if not client.connected:
                        with self._queue_lock:
                            self._event_queue.append(self._connection_status_payload())
                            self._event_queue.append({"type": "sampling_status", "running": False})
                        break

                if need_backoff:
                    stop_ev.wait(0.08)
                    self._schedule_target_recovery("swd_read_failed")
                    next_tick = time.perf_counter()
                    continue

                next_tick += period
                delay = next_tick - time.perf_counter()
                if delay > 0:
                    if delay > 0.002:
                        stop_ev.wait(delay - 0.0015)
                    while not stop_ev.is_set() and time.perf_counter() < next_tick:
                        time.sleep(0)
                else:
                    next_tick = time.perf_counter()
        finally:
            if hi_res:
                try:
                    ctypes.windll.winmm.timeEndPeriod(1)
                except Exception:
                    pass
            if self._sample_stop_event is stop_ev:
                self.is_sampling = False

    def _write_var_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        req_id = data.get("reqId")
        addr_raw = data.get("address", 0)
        addr = int(addr_raw, 0) if isinstance(addr_raw, str) else int(addr_raw)
        addr_str = f"0x{addr:08X}"
        size = int(data.get("size", 4))
        var_type = str(data.get("type", "float"))
        value = float(data.get("value", 0.0))
        bit_offset = data.get("bitOffset")
        bit_size = data.get("bitSize")
        access = str(data.get("access") or "read-write").strip().lower()
        read_action = str(data.get("readAction") or "").strip().lower()
        mod_write = str(data.get("modifiedWriteValues") or "").strip().lower()

        base_ack: Dict[str, Any] = {"type": "write_ack", "address": addr_str}
        if req_id is not None:
            base_ack["reqId"] = req_id

        if access == "read-only":
            return {**base_ack, "ok": False, "status": "failed", "error": "Variable is read-only."}

        is_bitfield = bit_offset is not None and bit_size is not None
        if is_bitfield and (
            access in ("write-only", "writeonce")
            or bool(read_action)
            or mod_write in NON_RMW_WRITE_MODES
        ):
            return {
                **base_ack,
                "ok": False,
                "status": "failed",
                "error": (
                    f"Bitfield RMW forbidden for access={access}, "
                    f"readAction={read_action or 'none'}, mode={mod_write or 'normal'}."
                ),
            }

        with self._io_lock:
            client = self.active_client
            if client is None or not client.connected:
                return {**base_ack, "ok": False, "status": "failed", "error": "Debugger not connected."}

            if is_bitfield:
                bo = int(bit_offset)
                bs = int(bit_size)
                existing = client.read_memory(addr, size)
                if len(existing) != size:
                    return {
                        **base_ack,
                        "ok": False,
                        "status": "failed",
                        "error": client.last_error or "Read-modify-write failed: could not read register.",
                    }
                payload = MemoryPacker.apply_bitfield_write(existing, int(round(value)), bo, bs)
            else:
                payload = MemoryPacker.pack_value(value, size, var_type)

            ok = client.write_memory(addr, payload)
            if not ok:
                return {
                    **base_ack,
                    "ok": False,
                    "status": "failed",
                    "error": client.last_error or "Write failed.",
                }

            # Skip readback on write-only or side-effect readAction registers
            if access in ("write-only", "writeonce") or bool(read_action):
                return {**base_ack, "ok": True, "status": "unverified"}

            rb = client.read_memory(addr, len(payload))
            if len(rb) != len(payload):
                return {
                    **base_ack,
                    "ok": False,
                    "status": "unverified",
                    "error": client.last_error or "Readback failed or returned short response.",
                }

            if is_bitfield:
                bo = int(bit_offset)
                bs = int(bit_size)
                mask = (1 << bs) - 1
                rb_int = int.from_bytes(rb, "little", signed=False)
                expected_bits = int(round(value)) & mask
                actual_bits = (rb_int >> bo) & mask
                matched = actual_bits == expected_bits
            else:
                matched = rb == payload

            rb_val, rb_raw = MemoryPacker.unpack_variable(
                rb,
                0,
                size,
                var_type,
                int(bit_offset) if bit_offset is not None else None,
                int(bit_size) if bit_size is not None else None,
            )
            res: Dict[str, Any] = {
                **base_ack,
                "ok": matched,
                "status": "verified" if matched else "mismatch",
                "readback_value": rb_val if math.isfinite(rb_val) else None,
                "readback_raw": f"0x{rb_raw:0{size * 2}X}",
            }
            if not matched:
                res["error"] = (
                    f"Readback mismatch at {addr_str}: wrote 0x{payload.hex().upper()}, "
                    f"got 0x{rb.hex().upper()}"
                )
            return res

    def _read_registers_sync(self) -> Tuple[Dict[str, str], str]:
        with self._io_lock:
            client = self.active_client
            if client is None or not client.connected:
                return {}, "Debugger not connected."
            if not client.capabilities.registers:
                return {}, f"{client.name} does not support live CPU register reads."
            regs = client.read_registers()
            if not regs:
                state = client.get_target_state()
                if state in ("running", "debug-running"):
                    return {}, "目标 MCU 正在运行 (running)，ARM CoreSight 需暂停 (halt) 后才能读取内核寄存器 R0–R15。"
                return {}, "未读取到内核寄存器（请确认目标已连接且处于暂停状态）。"
            return regs, ""

    def _has_active_rtt_consumer(self) -> bool:
        return bool(
            (self.active_console is not None and self.active_console.running)
            or (isinstance(self.active_stream, RTTStreamSource) and self.active_stream.running)
        )

    def _lookup_rtt_buf_size(self, channel: int, fallback: int = 2048) -> int:
        if not self.rtt_scan_result:
            return fallback
        for ch in self.rtt_scan_result.get("up_channels", []):
            if int(ch.get("index", -1)) == channel and int(ch.get("size", 0)) > 0:
                return int(ch["size"])
        return fallback

    def _resolve_rtt_range(self, cfg: Dict[str, Any]) -> Tuple[int, int]:
        if self.rtt_scan_result and self.rtt_scan_result.get("cb_address"):
            return int(str(self.rtt_scan_result["cb_address"]), 0), 96
        return (
            int(str(cfg.get("ram_start", "0x20000000")), 0),
            int(str(cfg.get("ram_size", "0x20000")), 0),
        )

    def _scan_rtt_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ram_start = int(str(data.get("ram_start", "0x20000000")), 0)
        ram_size = int(str(data.get("ram_size", "0x20000")), 0)
        poll_ms = max(0, int(data.get("polling_interval_ms", 0)))
        with self._io_lock:
            client = self.active_client
            if not isinstance(client, OpenOCDTCLClient) or not client.connected:
                return {
                    "found": False,
                    "cb_address": "",
                    "ram_start": f"0x{ram_start:08X}",
                    "ram_size": f"0x{ram_size:X}",
                    "polling_interval_ms": poll_ms,
                    "up_channels": [],
                    "down_channels": [],
                    "error": "请先连接 OpenOCD TCL 调试器。",
                }
            keep_running = self._has_active_rtt_consumer()
            res = client.scan_rtt(
                ram_start=ram_start,
                ram_size=ram_size,
                polling_interval_ms=poll_ms,
                keep_running=keep_running,
            )
            self._rtt_running = bool(keep_running and res.get("found"))
            for line in res.get("logs", []):
                self._on_openocd_log("info" if res.get("found") else "warn", f"[RTT Scan] {line}")
            self.rtt_scan_result = {k: v for k, v in res.items() if k != "logs"}
            return self.rtt_scan_result

    def _start_rtt_console_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self._stop_rtt_console_sync()
        self._console_gen += 1
        my_gen = self._console_gen
        host = str(data.get("host", "127.0.0.1"))
        port = int(data.get("port", 9091))
        channel = int(data.get("channel", 0))
        poll_req = max(0, int(data.get("polling_interval_ms", 0)))
        self.console_port = port
        self.console_channel = channel

        with self._io_lock:
            client = self.active_client
            if not isinstance(client, OpenOCDTCLClient) or not client.connected:
                return {**self._rtt_console_status_payload(), "error": "请先连接 OpenOCD TCL 调试器。"}
            if not self.rtt_scan_result or not self.rtt_scan_result.get("found"):
                ram_start = int(str(data.get("ram_start", "0x20000000")), 0)
                ram_size = int(str(data.get("ram_size", "0x20000")), 0)
                scan = client.scan_rtt(ram_start=ram_start, ram_size=ram_size, polling_interval_ms=poll_req, keep_running=False)
                self._rtt_running = False
                self.rtt_scan_result = {k: v for k, v in scan.items() if k != "logs"}
                with self._queue_lock:
                    self._event_queue.append({"type": "rtt_channels", **self.rtt_scan_result})
                if not scan.get("found"):
                    return {**self._rtt_console_status_payload(), "error": scan.get("error", "未检测到 RTT 控制块。")}
            ram_start, ram_size = self._resolve_rtt_range(data)
            fb_start = int(str(data.get("ram_start", "0x20000000")), 0)
            fb_size = int(str(data.get("ram_size", "0x20000")), 0)
            buf_size = self._lookup_rtt_buf_size(channel, 512)
            ok_run, chosen_ms, run_logs = client.ensure_rtt_running(
                ram_start=ram_start,
                ram_size=ram_size,
                polling_interval_ms=poll_req,
                buffer_size=buf_size,
                already_running=self._rtt_running,
                fallback_ram=(fb_start, fb_size),
                watch_active=self.is_sampling,
            )
            for line in run_logs:
                self._on_openocd_log("info" if ok_run else "error", f"[RTT] {line}")
            if not ok_run:
                return {**self._rtt_console_status_payload(), "error": "启动 RTT 轮询失败"}
            self._rtt_running = True
            self._on_openocd_log("info", f"[RTT] polling_interval={chosen_ms}ms (console ch={channel})")
            ok, out = client.start_rtt_server(port=port, channel=channel)
            if not ok:
                if not self._has_active_rtt_consumer():
                    client.stop_rtt()
                    self._rtt_running = False
                return {**self._rtt_console_status_payload(), "error": out or f"启动 RTT Console 端口 {port} 失败"}
            self._console_server_owned = True

        src = RTTStreamSource(
            host=host,
            port=port,
            protocol="raw_text",
            channel_count=1,
            sample_rate_hz=0,
            t0=self._session_t0,
        )

        def on_text(txt: str) -> None:
            with self._queue_lock:
                self._rtt_text_queue.append(txt)

        def on_stop(reason: str) -> None:
            if self.active_console is src:
                with self._queue_lock:
                    self._event_queue.append({
                        "type": "rtt_console_status",
                        "running": False,
                        "channel": channel,
                        "port": port,
                        "error": reason,
                    })

        if not src.start(
            on_sample=lambda _t, _v: None,
            on_text=on_text,
            on_stop=on_stop,
            on_raw=lambda b: self._tap_raw_rx("rtt_console", b),
        ):
            with self._io_lock:
                if self._console_server_owned and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                    self.active_client.stop_rtt_server(port)
                self._console_server_owned = False
                if self._rtt_running and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected and not self._has_active_rtt_consumer():
                    self.active_client.stop_rtt()
                    self._rtt_running = False
            return {**self._rtt_console_status_payload(), "error": src.last_error or "RTT Console TCP 连接失败"}
        if my_gen != self._console_gen:
            src.stop()
            with self._io_lock:
                if self._console_server_owned and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                    self.active_client.stop_rtt_server(port)
                self._console_server_owned = False
                if self._rtt_running and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected and not self._has_active_rtt_consumer():
                    self.active_client.stop_rtt()
                    self._rtt_running = False
            return self._rtt_console_status_payload()
        self.active_console = src
        self._last_console_cfg = dict(data)
        return self._rtt_console_status_payload()

    def _stop_rtt_console_sync(self) -> None:
        src = self.active_console
        self.active_console = None
        port = self.console_port
        owned = self._console_server_owned
        self._console_server_owned = False
        if src is not None:
            src.stop()
        with self._io_lock:
            if isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                if owned:
                    self.active_client.stop_rtt_server(port)
                if self._rtt_running and not self._has_active_rtt_consumer():
                    self.active_client.stop_rtt()
                    self._rtt_running = False

    def _release_rtt_port_async(self, port: int, stream_gen: int) -> None:
        def _cleanup() -> None:
            with self._io_lock:
                if stream_gen != self._stream_gen:
                    return
                if isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                    self.active_client.stop_rtt_server(port)
                    if not self._has_active_rtt_consumer():
                        self.active_client.stop_rtt()
                        self._rtt_running = False

        threading.Thread(target=_cleanup, daemon=True, name="CortexScope-RTT-Cleanup").start()

    def _start_stream_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self._stop_stream_sync()
        source_type = str(data.get("source", "rtt_tcp"))
        protocol = str(data.get("protocol", "justfloat"))
        raw_channels = data.get("channels")
        channels = [str(c).strip() for c in raw_channels if str(c).strip()] if isinstance(raw_channels, list) else []
        auto_channels = len(channels) == 0 and protocol != "raw_text"
        sample_rate_hz = float(data.get("sample_rate_hz", 0) or 0)

        self.stream_protocol = protocol
        self.stream_channels = channels
        self.stream_sample_rate_req = sample_rate_hz
        self._stream_dropped_queue = 0
        self._last_stats_emit = 0.0
        with self._queue_lock:
            self._stream_queue.clear()

        src: BaseStreamSource
        if source_type == "rtt_tcp":
            host = str(data.get("host", "127.0.0.1"))
            port = int(data.get("port", 9090))
            rtt_cfg = data.get("rtt_auto_config")
            rtt_scan_cfg = data.get("rtt_scan_config")
            rtt_ch_arg = data.get("rtt_channel")
            if (rtt_scan_cfg or rtt_ch_arg is not None) and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                cfg = rtt_scan_cfg or {}
                poll_req = max(0, int(cfg.get("polling_interval_ms", 0)))
                ch_num = int(rtt_ch_arg if rtt_ch_arg is not None else cfg.get("channel", 1))
                with self._io_lock:
                    if not self.rtt_scan_result or not self.rtt_scan_result.get("found"):
                        scan = self.active_client.scan_rtt(
                            ram_start=int(str(cfg.get("ram_start", "0x20000000")), 0),
                            ram_size=int(str(cfg.get("ram_size", "0x20000")), 0),
                            polling_interval_ms=poll_req,
                            keep_running=False,
                        )
                        self._rtt_running = False
                        for line in scan.get("logs", []):
                            self._on_openocd_log("info" if scan.get("found") else "warn", f"[RTT Scan] {line}")
                        self.rtt_scan_result = {k: v for k, v in scan.items() if k != "logs"}
                        with self._queue_lock:
                            self._event_queue.append({"type": "rtt_channels", **self.rtt_scan_result})
                        if not scan.get("found"):
                            return {
                                "type": "stream_status",
                                "running": False,
                                "source": "",
                                "protocol": protocol,
                                "sample_rate_hz": 0,
                                "channels": [],
                                "error": scan.get("error", "未检测到 RTT 控制块。"),
                            }
                    ram_start, ram_size = self._resolve_rtt_range(cfg)
                    fb_start = int(str(cfg.get("ram_start", "0x20000000")), 0)
                    fb_size = int(str(cfg.get("ram_size", "0x20000")), 0)
                    buf_size = self._lookup_rtt_buf_size(ch_num, 2048)
                    est_ch = len(channels) if channels else 4
                    frame_bytes = estimate_stream_frame_bytes(protocol, est_ch)
                    ok_run, chosen_ms, run_logs = self.active_client.ensure_rtt_running(
                        ram_start=ram_start,
                        ram_size=ram_size,
                        polling_interval_ms=poll_req,
                        buffer_size=buf_size,
                        already_running=self._rtt_running,
                        fallback_ram=(fb_start, fb_size),
                        target_fs_hz=sample_rate_hz,
                        frame_bytes=frame_bytes,
                        watch_active=self.is_sampling,
                    )
                    for line in run_logs:
                        self._on_openocd_log("info" if ok_run else "error", f"[RTT] {line}")
                    rtt_warn = getattr(self.active_client, "last_rtt_warning", "")
                    if ok_run and rtt_warn:
                        _LOG.warning(rtt_warn)
                        with self._queue_lock:
                            self._event_queue.append({
                                "type": "stream_diag",
                                "source": "rtt",
                                "protocol": protocol,
                                "expected_channels": len(channels),
                                "detected_channels": 0,
                                "mismatch_count": 0,
                                "dropped_seq": 0,
                                "message": rtt_warn,
                            })
                    if not ok_run:
                        return {
                            "type": "stream_status",
                            "running": False,
                            "source": "",
                            "protocol": protocol,
                            "sample_rate_hz": 0,
                            "channels": [],
                            "error": "启动 RTT 轮询失败",
                        }
                    self._rtt_running = True
                    self._on_openocd_log("info", f"[RTT] polling_interval={chosen_ms}ms (stream ch={ch_num}, buf={buf_size}B)")
                    ok_srv, out_srv = self.active_client.start_rtt_server(port=port, channel=ch_num)
                    self._on_openocd_log("info" if ok_srv else "error", f"[RTT Server] port={port} ch={ch_num} {out_srv}".strip())
                    if not ok_srv:
                        if not self._has_active_rtt_consumer():
                            self.active_client.stop_rtt()
                            self._rtt_running = False
                        return {
                            "type": "stream_status",
                            "running": False,
                            "source": "",
                            "protocol": protocol,
                            "sample_rate_hz": 0,
                            "channels": [],
                            "error": out_srv or f"启动 RTT 数据流端口 {port} 失败",
                        }
                    self._stream_rtt_port = port
            elif rtt_cfg and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                with self._io_lock:
                    rtt_ok, logs = self.active_client.configure_rtt(
                        ram_start=int(str(rtt_cfg.get("ram_start", "0x20000000")), 0),
                        ram_size=int(str(rtt_cfg.get("ram_size", "0x20000")), 0),
                        rtt_port=port,
                        channel=int(rtt_cfg.get("channel", 0)),
                        polling_interval_ms=int(rtt_cfg.get("polling_interval_ms", 2)),
                    )
                    for line in logs:
                        self._on_openocd_log("info" if rtt_ok else "error", f"[RTT Setup] {line}")
                    if rtt_ok:
                        self._rtt_running = True
                        self._stream_rtt_port = port
                    else:
                        self._on_openocd_log("warn", "RTT auto-setup reported an error; still attempting TCP connect.")
            src = RTTStreamSource(
                host=host,
                port=port,
                protocol=protocol,
                channel_count=0 if auto_channels else len(channels),
                sample_rate_hz=sample_rate_hz,
                t0=self._session_t0,
            )
        elif source_type == "serial":
            src = SerialStreamSource(
                port=str(data.get("serial_port", "")),
                baudrate=int(data.get("baudrate", 921600)),
                protocol=protocol,
                channel_count=0 if auto_channels else len(channels),
                sample_rate_hz=sample_rate_hz,
                t0=self._session_t0,
            )
        else:
            return {
                "type": "stream_status",
                "running": False,
                "source": "",
                "protocol": protocol,
                "sample_rate_hz": 0,
                "channels": [],
                "error": f"Unknown stream source: {source_type}",
            }

        def on_sample(ts: float, vals: List[float]) -> None:
            with self._queue_lock:
                if len(self._stream_queue) >= STREAM_QUEUE_MAX:
                    self._stream_dropped_queue += 1
                self._stream_queue.append((ts, vals))

        def on_batch(batch: List[Tuple[float, List[float]]]) -> None:
            with self._queue_lock:
                overflow = len(self._stream_queue) + len(batch) - STREAM_QUEUE_MAX
                if overflow > 0:
                    self._stream_dropped_queue += overflow
                self._stream_queue.extend(batch)

        def on_text(txt: str) -> None:
            with self._queue_lock:
                self._rtt_text_queue.append(txt)

        def on_channels_detected(n: int) -> None:
            if self.active_stream is src:
                self.stream_channels = [f"ch{i + 1}" for i in range(n)]
                with self._queue_lock:
                    self._event_queue.append(self._stream_status_payload())

        def on_stop(reason: str) -> None:
            if self.active_stream is src:
                self.active_stream = None
                self.stream_sample_rate_req = 0.0
                rb_port = self._stream_rtt_port
                self._stream_rtt_port = None
                _LOG.warning("Stream stopped unexpectedly: %s", reason)
                with self._queue_lock:
                    self._event_queue.append({
                        "type": "stream_status",
                        "running": False,
                        "source": "",
                        "protocol": self.stream_protocol,
                        "sample_rate_hz": 0,
                        "channels": [],
                        "error": reason,
                    })
                if rb_port is not None:
                    self._release_rtt_port_async(rb_port, my_stream_gen)

        def on_diag(diag: Dict[str, Any]) -> None:
            with self._queue_lock:
                self._event_queue.append({"type": "stream_diag", "source": "rtt" if source_type == "rtt_tcp" else "serial", **diag})

        self._stream_gen += 1
        my_stream_gen = self._stream_gen
        self.active_stream = src
        raw_tap_key = "serial" if source_type == "serial" else "rtt_stream"
        ok = src.start(
            on_sample=on_sample,
            on_text=on_text,
            on_batch=on_batch,
            on_stop=on_stop,
            on_diag=on_diag,
            on_channels_detected=on_channels_detected if auto_channels else None,
            on_raw=lambda b, k=raw_tap_key: self._tap_raw_rx(k, b),
        )
        if not ok:
            if self.active_stream is src:
                self.active_stream = None
            rb_port = self._stream_rtt_port
            self._stream_rtt_port = None
            if rb_port is not None:
                with self._io_lock:
                    if isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                        self.active_client.stop_rtt_server(rb_port)
                        if not self._has_active_rtt_consumer():
                            self.active_client.stop_rtt()
                            self._rtt_running = False
            _LOG.warning("Stream start failed: source=%s protocol=%s err=%s", source_type, protocol, src.last_error)
            return {
                "type": "stream_status",
                "running": False,
                "source": "",
                "protocol": protocol,
                "sample_rate_hz": 0,
                "channels": [],
                "error": src.last_error or "Failed to start stream.",
            }
        if my_stream_gen != self._stream_gen:
            src.stop()
            if self.active_stream is src:
                self.active_stream = None
            rb_port = self._stream_rtt_port
            self._stream_rtt_port = None
            if rb_port is not None:
                with self._io_lock:
                    if isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                        self.active_client.stop_rtt_server(rb_port)
                        if not self._has_active_rtt_consumer():
                            self.active_client.stop_rtt()
                            self._rtt_running = False
            return self._stream_status_payload()
        self._last_stream_cfg = dict(data)
        _LOG.info("Stream started: source=%s protocol=%s fs=%.1f ch=%d", src.name, protocol, sample_rate_hz, len(channels))
        return self._stream_status_payload()

    def _stop_stream_sync(self) -> None:
        src = self.active_stream
        self.active_stream = None
        port = self._stream_rtt_port
        self._stream_rtt_port = None
        if src is not None:
            src.stop()
        self.stream_sample_rate_req = 0.0
        if port is not None:
            with self._io_lock:
                if isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                    self.active_client.stop_rtt_server(port)
                    if not self._has_active_rtt_consumer():
                        self.active_client.stop_rtt()
                        self._rtt_running = False

    def _start_serial_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self._stop_serial_sync()
        port = str(data.get("serial_port", "")).strip()
        if not port:
            return {**self._serial_status_payload(), "error": "请选择串口设备。"}
        baudrate = max(300, int(data.get("baudrate", 115200)))
        protocol = str(data.get("protocol", "raw_text") or "raw_text")
        sample_rate_hz = float(data.get("sample_rate_hz", 0) or 0)
        raw_channels = data.get("channels")
        channels = [str(c).strip() for c in raw_channels if str(c).strip()] if isinstance(raw_channels, list) else []
        auto_channels = (protocol != "raw_text") and (len(channels) == 0)

        self.serial_port = port
        self.serial_baudrate = baudrate
        self.serial_protocol = protocol
        self.serial_sample_rate_req = sample_rate_hz if protocol != "raw_text" else 0.0
        self.serial_channels = [] if protocol == "raw_text" else list(channels)
        self._serial_dropped_queue = 0
        self._last_serial_stats_emit = 0.0

        with self._queue_lock:
            self._serial_queue.clear()

        src = SerialStreamSource(
            port=port,
            baudrate=baudrate,
            protocol=protocol,
            channel_count=0 if auto_channels else max(1, len(channels)),
            sample_rate_hz=sample_rate_hz,
            t0=self._session_t0,
        )

        def on_sample(ts: float, vals: List[float]) -> None:
            if protocol == "raw_text":
                return
            with self._queue_lock:
                if len(self._serial_queue) >= STREAM_QUEUE_MAX:
                    self._serial_dropped_queue += 1
                self._serial_queue.append((ts, vals))

        def on_batch(batch: List[Tuple[float, List[float]]]) -> None:
            if protocol == "raw_text":
                return
            with self._queue_lock:
                overflow = len(self._serial_queue) + len(batch) - STREAM_QUEUE_MAX
                if overflow > 0:
                    self._serial_dropped_queue += overflow
                self._serial_queue.extend(batch)

        def on_text(txt: str) -> None:
            with self._queue_lock:
                self._serial_text_queue.append(txt)

        def on_diag(diag: Dict[str, Any]) -> None:
            with self._queue_lock:
                self._event_queue.append({"type": "stream_diag", "source": "serial", **diag, "_serial_gen": my_serial_gen})

        def on_channels_detected(n: int) -> None:
            if self.active_serial is src and protocol != "raw_text":
                self.serial_channels = [f"ch{i + 1}" for i in range(n)]
                with self._queue_lock:
                    self._event_queue.append({**self._serial_status_payload(), "_serial_gen": my_serial_gen})

        def on_stop(reason: str) -> None:
            if self.active_serial is src:
                self.active_serial = None
                self.serial_channels = []
                self.serial_sample_rate_req = 0.0
                _LOG.warning("Serial stopped unexpectedly: port=%s reason=%s", port, reason)
                with self._queue_lock:
                    self._event_queue.append({**self._serial_status_payload(), "error": reason, "_serial_gen": my_serial_gen})

        self._serial_gen += 1
        my_serial_gen = self._serial_gen
        self.active_serial = src
        ok = src.start(
            on_sample=on_sample,
            on_text=on_text,
            on_batch=on_batch,
            on_stop=on_stop,
            on_diag=on_diag,
            on_channels_detected=on_channels_detected if auto_channels else None,
            on_raw=lambda b: self._tap_raw_rx("serial", b),
        )
        if not ok:
            if self.active_serial is src:
                self.active_serial = None
            self.serial_channels = []
            self.serial_sample_rate_req = 0.0
            _LOG.warning("Serial start failed: port=%s baud=%d err=%s", port, baudrate, src.last_error)
            return {**self._serial_status_payload(), "error": src.last_error or f"打开串口 {port} 失败"}
        _LOG.info("Serial started: port=%s baud=%d protocol=%s", port, baudrate, protocol)
        return self._serial_status_payload()

    def _stop_serial_sync(self) -> None:
        self._serial_gen += 1
        src = self.active_serial
        self.active_serial = None
        self.serial_channels = []
        self.serial_sample_rate_req = 0.0
        if src is not None:
            src.stop()

    def _send_raw_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        target = str(data.get("target", "")).strip()
        text = str(data.get("data", ""))
        is_hex = bool(data.get("is_hex", False))
        append_crlf = bool(data.get("append_crlf", False))

        if target not in ("serial", "rtt_console", "rtt_stream"):
            raise ValueError(f"不支持的发送目标: {target}")

        if is_hex:
            cleaned = "".join(ch for ch in text if not ch.isspace()).replace("0x", "").replace("0X", "")
            if not cleaned:
                raise ValueError("HEX 发送内容不能为空")
            if len(cleaned) % 2 != 0:
                raise ValueError("HEX 字节长度必须为偶数（例如: AA 55 01 02）")
            try:
                payload = bytes.fromhex(cleaned)
            except ValueError as exc:
                raise ValueError(f"HEX 格式非法: {exc}") from exc
        else:
            out_str = text + ("\r\n" if append_crlf else "")
            if not out_str:
                raise ValueError("发送内容不能为空")
            payload = out_str.encode("utf-8")

        if target == "serial":
            src_obj = self.active_serial
            if src_obj is None or not src_obj.running:
                raise RuntimeError("串口未打开")
        elif target == "rtt_console":
            src_obj = self.active_console
            if src_obj is None or not src_obj.running:
                raise RuntimeError("RTT 终端未连接")
        else:
            src_obj = self.active_stream
            if src_obj is None or not src_obj.running:
                raise RuntimeError("RTT 数据流未连接")

        if not hasattr(src_obj, "write_bytes"):
            raise RuntimeError("当前数据源不支持发送")

        written = src_obj.write_bytes(payload)  # type: ignore[union-attr]
        now_ts = time.perf_counter() - self._session_t0
        with self._queue_lock:
            st = self._raw_stats[target]
            # Preserve chronological ordering against buffered RX bytes captured before this TX
            rbuf = self._raw_rx_bufs[target]
            if rbuf:
                self._raw_events.append({
                    "source": target,
                    "dir": "rx",
                    "ts": round(now_ts, 4),
                    "b64": base64.b64encode(bytes(rbuf)).decode("ascii"),
                    "total_rx": st["rx_bytes"],
                    "total_tx": st["tx_bytes"],
                    "dropped": st["dropped_preview"],
                })
                rbuf.clear()
            st["tx_bytes"] += written
            self._raw_events.append({
                "source": target,
                "dir": "tx",
                "ts": round(now_ts, 4),
                "b64": base64.b64encode(payload).decode("ascii"),
                "total_rx": st["rx_bytes"],
                "total_tx": st["tx_bytes"],
                "dropped": st["dropped_preview"],
            })
        return {"type": "raw_sent", "ok": True, "target": target, "bytes": written}

    def shutdown(self) -> None:
        self._stop_stream_sync()
        self._stop_serial_sync()
        self._stop_rtt_console_sync()
        self._disconnect_sync()
        self.openocd.stop()
