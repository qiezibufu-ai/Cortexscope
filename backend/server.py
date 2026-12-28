"""Thin WebSocket facade composing CortexScope v3 modular backend services."""

from __future__ import annotations

import asyncio, base64, json, logging, os, threading, time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.server import ServerConnection
import websockets

from backend.drivers import (
    RTTStreamSource,
    SerialStreamSource,
    discover_jlink_dll,
    discover_libusb,
    list_cmsis_dap_v2_probes,
    list_serial_ports,
)
from backend.elf_parser import ELFDwarfParser, ELFParseCancelled, is_elf_cached, parse_elf_cached
from backend.logging_setup import get_log_dir
from backend.openocd_launcher import (
    USER_TARGETS_DIR,
    discover_openocd_with_source,
    list_stm32_targets,
    list_targets,
)
from backend.plugin_service import PluginService
from backend.protocol import FRAME_TYPE_SERIAL_STREAM, encode_stream_batch, encode_watch_batch
from backend.publisher import STREAM_QUEUE_MAX, WATCH_QUEUE_MAX, TelemetryHub, WebSocketPublisher
from backend.recorder import SessionRecorder, recording_path
from backend.replay import RecordingReplayer, bundled_demo_path
from backend.session import (
    OWNERSHIP_AUTO,
    OWNERSHIP_EXTERNAL,
    OWNERSHIP_MANAGED,
    OWNERSHIP_STREAM_ONLY,
    DebugSessionManager,
)
from backend.stream_session import StreamSessionManager
from backend.svd_parser import SVDParser, discover_svd_files
from backend.watch_sampler import WatchSampler
from backend.workspace_service import (
    WorkspaceService,
    path_basename as _path_basename,
    safe_workspace_name,
    validate_workspace_payload,
)

WORKSPACE_DIR = Path.home() / ".cortexscope" / "workspaces"
PLUGINS_DIR = Path.home() / ".cortexscope" / "plugins"
RECORDINGS_DIR = Path.home() / ".cortexscope" / "recordings"
DEFAULT_STREAM_CHANNELS = ["ia", "ib", "ic", "id", "iq", "theta_e", "ta", "tb"]
_LOG = logging.getLogger("cortexscope.server")

__all__ = [
    "CortexScopeServer",
    "WORKSPACE_DIR",
    "PLUGINS_DIR",
    "RECORDINGS_DIR",
    "WATCH_QUEUE_MAX",
    "STREAM_QUEUE_MAX",
    "RTTStreamSource",
    "SerialStreamSource",
    "_path_basename",
    "OWNERSHIP_AUTO",
    "OWNERSHIP_MANAGED",
    "OWNERSHIP_EXTERNAL",
    "OWNERSHIP_STREAM_ONLY",
]


class CortexScopeServer:
    """Thin WebSocket RPC facade orchestrating decoupled v3 backend services."""
    LARGE_ELF_QUICK_THRESHOLD_BYTES = 2 * 1024 * 1024

    def __init__(self, flush_interval_s: float = 0.016, auth_token: Optional[str] = None):
        self.flush_interval_s = flush_interval_s
        self.auth_token = auth_token
        self._session_t0: float = time.perf_counter()

        self.hub = TelemetryHub()
        self.publisher = WebSocketPublisher()
        self.workspaces = WorkspaceService(lambda: WORKSPACE_DIR)
        self.plugins = PluginService(lambda: PLUGINS_DIR)

        self.session = DebugSessionManager(
            self.hub,
            on_stop_sampling=lambda: self.sampler.stop_sampling(),
            on_start_sampling=lambda rate: self.sampler.start_sampling(rate),
            on_is_sampling=lambda: self.sampler.is_sampling,
            on_get_sampling_desired=lambda: self.sampler.sampling_desired,
            on_set_sampling_desired=lambda val: setattr(self.sampler, "sampling_desired", val),
            on_get_sample_rate=lambda: self.sampler.sample_rate_hz,
            on_stop_rtt_consumers=lambda stop_rtt: self.streams.stop_rtt_consumers(stop_rtt),
            on_restore_rtt_after_recover=lambda sgen, cgen: self.streams.restore_after_recover(sgen, cgen),
            on_restore_rtt_after_reset=lambda: self.streams.restore_after_reset(),
            on_restore_streams_on_reconnect=lambda st, con: self.streams.restore_on_reconnect(st, con),
            on_snapshot_stream_cfgs=lambda: (
                dict(self.streams.last_stream_cfg) if self.streams.last_stream_cfg else None,
                dict(self.streams.last_console_cfg) if self.streams.last_console_cfg else None,
            ),
            on_has_active_rtt_consumer=lambda: self.streams.has_active_rtt_consumer(),
            on_stream_status_payload=lambda: self.streams.stream_status_payload(),
            on_console_status_payload=lambda: self.streams.rtt_console_status_payload(),
            on_clear_rtt_state=lambda: self.streams.clear_rtt_state(),
        )
        self._activity_lock = threading.RLock()
        self._replay_snapshot: Optional[Dict[str, Any]] = None
        self.sampler = WatchSampler(self.session, self.hub, self._session_t0, is_replay_active=lambda: self.replayer.running, watch_lock_reason=self._watch_lock_reason, activity_lock=self._activity_lock)
        self.streams = StreamSessionManager(self.session, self.hub, self._session_t0, rtt_source_cls_provider=lambda: RTTStreamSource, serial_source_cls_provider=lambda: SerialStreamSource, is_sampling_provider=lambda: self.sampler.is_sampling, check_stream_allowed=self._check_stream_allowed, activity_lock=self._activity_lock)
        self.session.bind_stream_gen_snapshot(lambda: (self.streams.stream_gen, self.streams.console_gen))
        self.recorder = SessionRecorder(self.hub, dir_provider=lambda: RECORDINGS_DIR, on_event=self.hub.push_event, is_replay_active=lambda: self.replayer.running, activity_lock=self._activity_lock)
        self.replayer = RecordingReplayer(self.hub, is_live_busy=self._replay_live_busy, get_watch_gen=lambda: self.sampler.watch_gen, prepare_channels=self._prepare_replay_channels, on_finish=self._restore_replay_channels, has_consumers=lambda: bool(self.publisher.clients), activity_lock=self._activity_lock)
        self._last_rec_emit: float = 0.0

        # ELF hot-reload watch state + generation counter to prevent stale parse races
        self._elf_path: Optional[str] = None
        self._elf_mtime_ns: int = 0
        self._elf_size: int = 0
        self._elf_pending_sig: Optional[Tuple[int, int]] = None
        self._elf_req_gen: int = 0
        self._last_elf_check: float = 0.0
        self._elf_reloading: bool = False

        self._flusher_task: Optional[asyncio.Task[None]] = None

    # ---- Compatibility properties/forwarders for existing tests & diagnostics ----
    def _prop(owner: str, attr: str):  # type: ignore[misc]
        return property(lambda self: getattr(getattr(self, owner), attr), lambda self, v: setattr(getattr(self, owner), attr, v))

    _clients = property(lambda self: self.publisher.clients)
    _event_queue = property(lambda self: self.hub.event_queue)
    _queue_lock = property(lambda self: self.hub.queue_lock)
    _raw_events = property(lambda self: self.hub.raw_events)
    openocd = property(lambda self: self.session.openocd)
    watched_vars = property(lambda self: self.sampler.watched_vars)
    watch_specs = property(lambda self: self.sampler.watch_specs)

    active_client = _prop("session", "active_client")
    active_driver_id = _prop("session", "active_driver_id")
    target_state = _prop("session", "target_state")
    _ocd_session_gen = _prop("session", "ocd_session_gen")
    _was_sampling_before_drop = _prop("session", "was_sampling_before_drop")
    is_sampling = _prop("sampler", "is_sampling")
    _sampling_desired = _prop("sampler", "sampling_desired")
    active_stream = _prop("streams", "active_stream")
    stream_channels = _prop("streams", "stream_channels")
    _last_stream_cfg = _prop("streams", "last_stream_cfg")
    _stream_gen = _prop("streams", "stream_gen")
    _stream_rtt_port = _prop("streams", "stream_rtt_port")
    active_console = _prop("streams", "active_console")
    _console_server_owned = _prop("streams", "console_server_owned")
    rtt_scan_result = _prop("streams", "rtt_scan_result")
    _rtt_running = _prop("streams", "rtt_running")
    active_serial = _prop("streams", "active_serial")
    _serial_dropped_queue = _prop("hub", "serial_dropped_queue")
    _last_serial_stats_emit = _prop("streams", "last_serial_stats_emit")
    del _prop

    @staticmethod
    def _safe_workspace_name(raw: str) -> str: return safe_workspace_name(raw)
    @staticmethod
    def _validate_workspace_payload(raw_obj: Any) -> Tuple[Dict[str, Any], Optional[str]]: return validate_workspace_payload(raw_obj)
    def _on_openocd_exit(self, rc: int, reason: str = "exited") -> None: self.session.on_openocd_exit(rc, reason)
    def _cleanup_after_openocd_exit(self, gen: int, rc: int, reason: str = "exited") -> None: self.session.cleanup_after_openocd_exit(gen, rc, reason)
    def _connect_sync(self, driver: str, host: str, port: int, device: str, speed_khz: int, ownership_mode: str = OWNERSHIP_AUTO) -> Dict[str, Any]: return self.session.connect(driver, host, port, device, speed_khz, ownership_mode=ownership_mode)
    def _disconnect_sync(self, stop_rtt_stream: bool = True) -> None: self.session.disconnect(stop_rtt_stream=stop_rtt_stream)
    def _reset_target_sync(self) -> Dict[str, Any]: return self.session.reset_target()
    def _resume_target_sync(self) -> Dict[str, Any]: return self.session.resume_target()
    def _reconnect_all_sync(self, data: Dict[str, Any]) -> Dict[str, Any]: return self.session.reconnect_all(data)
    def _set_watch_sync(self, vars_list: List[Dict[str, Any]]) -> Dict[str, Any]: return self.sampler.set_watch(vars_list)
    def _sampling_worker(self, stop_ev, rate_hz: int) -> None: self.sampler._sampling_worker(stop_ev, rate_hz)
    def _write_var_sync(self, data: Dict[str, Any]) -> Dict[str, Any]: return self.sampler.write_var(data)
    def _read_registers_sync(self) -> Tuple[Dict[str, str], str]: return self.sampler.read_registers()
    def _start_stream_sync(self, data: Dict[str, Any]) -> Dict[str, Any]: return self.streams.start_stream(data)
    def _stop_stream_sync(self) -> None: self.streams.stop_stream()
    def _start_serial_sync(self, data: Dict[str, Any]) -> Dict[str, Any]: return self.streams.start_serial(data)
    def _stop_serial_sync(self) -> None: self.streams.stop_serial()
    def _tap_raw_rx(self, source: str, chunk: bytes) -> None: self.hub.tap_raw_rx(source, chunk)
    def _send_raw_sync(self, data: Dict[str, Any]) -> Dict[str, Any]: return self.streams.send_raw(data)

    def _watch_schema(self, vars_list: List[Dict[str, Any]]) -> List[Tuple[Any, ...]]:
        return [(v.get("name"), v.get("address"), v.get("size"), v.get("type"), v.get("bitOffset"), v.get("bitSize")) for v in vars_list if isinstance(v, dict)]
    def _watch_lock_reason(self, next_vars: List[Dict[str, Any]]) -> Optional[str]:
        if self.replayer.running:
            return "离线回放期间不可修改监视列表，请先停止回放。"
        if self.recorder.recording and self.recorder.accepts_source("watch") and self._watch_schema(next_vars) != self._watch_schema(self.sampler.watched_vars):
            return "录制期间已锁定监视通道配置，请先停止录制后再修改变量列表。"
        return None
    def _check_stream_allowed(self, src_kind: str) -> Optional[str]:
        if self.replayer.running:
            return "当前正在离线回放，请先停止回放后再启动实时数据流或串口。"
        if self.recorder.recording and self.recorder.accepts_source(src_kind):
            return "录制期间已锁定通道配置，请先停止录制后再切换数据流或串口。"
        return None
    def _replay_live_busy(self) -> Optional[str]:
        if self.recorder.is_busy(): return "请先停止录制后再回放录制文件。"
        if self.sampler.is_sampling: return "请先停止 SWD 变量采样后再回放录制文件。"
        if self.streams.active_stream and self.streams.active_stream.running: return "请先停止 RTT 实时数据流后再回放录制文件。"
        if self.streams.active_serial and self.streams.active_serial.running: return "请先关闭串口后再回放录制文件。"
        return None
    def _prepare_replay_channels(self, meta: Dict[str, Any], filename: str) -> None:
        if self._replay_snapshot is None:
            self._replay_snapshot = {"watch_vars": [dict(v) for v in self.sampler.watched_vars], "stream_channels": list(self.streams.stream_channels), "stream_protocol": self.streams.stream_protocol, "serial_channels": list(self.streams.serial_channels), "serial_protocol": self.streams.serial_protocol}
        rtt_ch = meta.get("rtt_channels")
        if isinstance(rtt_ch, list) and rtt_ch:
            self.streams.stream_channels, self.streams.stream_protocol = [str(c) for c in rtt_ch], str(meta.get("rtt_protocol") or "justfloat")
            self.hub.push_event({"type": "stream_status", "running": True, "source": f"Replay:{filename}", "protocol": self.streams.stream_protocol, "sample_rate_hz": float(meta.get("rtt_fs_hz") or 0), "channels": [{"chId": f"ST{i + 1}", "name": n} for i, n in enumerate(self.streams.stream_channels)]})
        ser_ch = meta.get("serial_channels")
        if isinstance(ser_ch, list) and ser_ch:
            self.streams.serial_channels, self.streams.serial_protocol = [str(c) for c in ser_ch], str(meta.get("serial_protocol") or "justfloat")
            self.hub.push_event({"type": "serial_status", "running": True, "port": f"Replay:{filename}", "baudrate": int(meta.get("serial_baudrate") or 115200), "protocol": self.streams.serial_protocol, "sample_rate_hz": float(meta.get("serial_fs_hz") or 0), "channels": [{"chId": f"COM{i + 1}", "name": n} for i, n in enumerate(self.streams.serial_channels)]})
        w_vars = meta.get("watch_vars")
        if isinstance(w_vars, list) and w_vars:
            ro_vars = [{**dict(v), "access": "read-only"} for v in w_vars if isinstance(v, dict)]
            self.sampler.set_watch(ro_vars, _bypass_lock=True)
            self.hub.push_event({"type": "watch_synced", "vars": ro_vars})
    def _restore_replay_channels(self) -> None:
        snap, self._replay_snapshot = self._replay_snapshot, None
        if snap is None: return
        if snap["watch_vars"] != self.sampler.watched_vars:
            self.sampler.set_watch(snap["watch_vars"], _bypass_lock=True)
            self.hub.push_event({"type": "watch_synced", "vars": snap["watch_vars"]})
        self.streams.stream_channels, self.streams.stream_protocol = snap["stream_channels"], snap["stream_protocol"]
        self.streams.serial_channels, self.streams.serial_protocol = snap["serial_channels"], snap["serial_protocol"]

    # ---- WebSocket transport ----
    async def broadcast_json(self, payload: Dict[str, Any]) -> None:
        await self.publisher.broadcast_json(payload)

    async def broadcast_bytes(self, payload: bytes) -> None:
        await self.publisher.broadcast_bytes(payload)

    @staticmethod
    async def _send_json(ws: ServerConnection, payload: Dict[str, Any]) -> None:
        await ws.send(json.dumps(payload))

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

        self.publisher.clients.add(websocket)
        if self._flusher_task is None or self._flusher_task.done():
            self._flusher_task = asyncio.create_task(self._flusher_loop())

        await self._send_json(websocket, self.session.connection_status_payload())
        await self._send_json(websocket, {
            "type": "sampling_status",
            "running": self.sampler.is_sampling,
            "rate": self.sampler.sample_rate_hz,
        })
        await self._send_json(websocket, self.streams.stream_status_payload())
        await self._send_json(websocket, self.streams.serial_status_payload())
        await self._send_json(websocket, self.streams.rtt_console_status_payload())
        if self.streams.rtt_scan_result is not None:
            await self._send_json(websocket, {"type": "rtt_channels", **self.streams.rtt_scan_result})
        await self._send_json(websocket, {
            "type": "openocd_status",
            "running": self.session.openocd.running,
            "pid": self.session.openocd.pid,
            "command": self.session.openocd.last_command,
        })
        if self.recorder.recording:
            await self._send_json(websocket, self.recorder.status_payload())
        if self.replayer.running:
            await self._send_json(websocket, self.replayer.status_payload())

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
            self.publisher.clients.discard(websocket)

    async def _flusher_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while self.publisher.clients:
            try:
                batch = self.hub.drain(self.sampler.watch_gen, self.streams.serial_gen, self._session_t0)
                stream_ch_n = len(self.streams.stream_channels)
                serial_ch_n = len(self.streams.serial_channels)
                for ev in batch["events"]:
                    await self.broadcast_json(ev)

                if batch["watch_batch"] and batch["watch_ch_count"] > 0:
                    self.hub.watch_seq += 1
                    frame = encode_watch_batch(self.hub.watch_seq, batch["watch_ch_count"], batch["watch_batch"])
                    await self.broadcast_bytes(frame)

                if batch["stream_batch"] and stream_ch_n > 0:
                    self.hub.stream_seq += 1
                    frame = encode_stream_batch(self.hub.stream_seq, stream_ch_n, batch["stream_batch"])
                    await self.broadcast_bytes(frame)

                if batch["serial_batch"] and serial_ch_n > 0:
                    self.hub.serial_seq += 1
                    frame = encode_stream_batch(
                        self.hub.serial_seq,
                        serial_ch_n,
                        batch["serial_batch"],
                        frame_type=FRAME_TYPE_SERIAL_STREAM,
                    )
                    await self.broadcast_bytes(frame)

                if batch["rtt_chunks"]:
                    await self.broadcast_json({"type": "rtt_text", "text": "".join(batch["rtt_chunks"])})
                if batch["serial_chunks"]:
                    await self.broadcast_json({"type": "serial_text", "text": "".join(batch["serial_chunks"])})
                if batch["raw_chunks"]:
                    await self.broadcast_json({"type": "raw_data", "chunks": batch["raw_chunks"]})

                now = time.perf_counter()
                if self.streams.active_stream and self.streams.active_stream.running and (now - self.streams.last_stats_emit) >= 0.5:
                    self.streams.last_stats_emit = now
                    dec = getattr(self.streams.active_stream, "decoder", None)
                    await self.broadcast_json({
                        "type": "stream_stats",
                        "source": "rtt",
                        "dropped_queue": self.hub.stream_dropped_queue,
                        "dropped_seq": getattr(dec, "dropped_frames", 0) if dec else 0,
                        "mismatch_count": getattr(dec, "mismatch_count", 0) if dec else 0,
                        "detected_channels": getattr(dec, "last_detected_channels", 0) if dec else 0,
                    })

                if (
                    self.streams.active_serial
                    and self.streams.active_serial.running
                    and self.streams.serial_protocol != "raw_text"
                    and (now - self.streams.last_serial_stats_emit) >= 0.5
                ):
                    self.streams.last_serial_stats_emit = now
                    sdec = getattr(self.streams.active_serial, "decoder", None)
                    await self.broadcast_json({
                        "type": "serial_stats",
                        "source": "serial",
                        "dropped_queue": self.hub.serial_dropped_queue,
                        "dropped_seq": getattr(sdec, "dropped_frames", 0) if sdec else 0,
                        "mismatch_count": getattr(sdec, "mismatch_count", 0) if sdec else 0,
                        "detected_channels": getattr(sdec, "last_detected_channels", 0) if sdec else 0,
                    })

                if self.recorder.recording and (now - self._last_rec_emit) >= 0.5:
                    self._last_rec_emit = now
                    await self.broadcast_json(self.recorder.status_payload())
                if self._elf_path and not self._elf_reloading and (now - self._last_elf_check) >= 0.5:
                    self._last_elf_check = now
                    self._check_elf_changed(loop)
            except Exception as exc:
                _LOG.exception("Flusher loop error")
                self.session.on_openocd_log("error", f"[Flusher] {exc}")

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
        if self._elf_pending_sig != sig:
            self._elf_pending_sig = sig
            return
        self._elf_pending_sig = None
        self._elf_reloading = True
        loop.create_task(self._reload_elf_task(path, sig, self._elf_req_gen, loop))

    async def _reload_elf_task(self, path: str, sig: Tuple[int, int], gen: int, loop: asyncio.AbstractEventLoop) -> None:
        try:
            cancel = lambda: gen != self._elf_req_gen or path != self._elf_path
            if sig[1] >= self.LARGE_ELF_QUICK_THRESHOLD_BYTES and not is_elf_cached(path):
                qmeta = await loop.run_in_executor(None, lambda: ELFDwarfParser(path).parse_quick_symtab())
                if not cancel():
                    await self.broadcast_json({"type": "elf_reloaded", "path": path, **qmeta})
            meta = await loop.run_in_executor(None, lambda: parse_elf_cached(path, cancel_cb=cancel))
            if cancel():
                return
            self._elf_mtime_ns, self._elf_size = sig
            await self.broadcast_json({"type": "elf_reloaded", "path": path, **meta})
        except ELFParseCancelled:
            return
        except Exception as exc:
            if gen == self._elf_req_gen and path == self._elf_path:
                await self.broadcast_json({"type": "elf_error", "message": f"ELF auto-reload failed: {exc}"})
        finally:
            self._elf_reloading = False

    async def _handle_parse_elf(self, ws: ServerConnection, data: Dict[str, Any], loop: asyncio.AbstractEventLoop) -> None:
        path = str(data.get("path", "")).strip()
        b64data = str(data.get("b64data", ""))
        filename = str(data.get("filename", "firmware.elf"))
        self._elf_req_gen += 1
        gen = self._elf_req_gen
        cancel = lambda: gen != self._elf_req_gen
        try:
            if b64data:
                raw = base64.b64decode(b64data)
                meta = await loop.run_in_executor(None, lambda: ELFDwarfParser(raw).parse_with_metadata(cancel_cb=cancel))
                if cancel():
                    return
                source, self._elf_path = filename, None
            elif path:
                st = os.stat(path)
                if st.st_size >= self.LARGE_ELF_QUICK_THRESHOLD_BYTES and not is_elf_cached(path):
                    qmeta = await loop.run_in_executor(None, lambda: ELFDwarfParser(path).parse_quick_symtab())
                    if not cancel():
                        await self._send_json(ws, {"type": "elf_symbols", "path": path, **qmeta})
                meta = await loop.run_in_executor(None, lambda: parse_elf_cached(path, cancel_cb=cancel))
                if cancel():
                    return
                source, self._elf_path, self._elf_mtime_ns, self._elf_size, self._elf_pending_sig = path, path, st.st_mtime_ns, st.st_size, None
            else:
                await self._send_json(ws, {"type": "elf_error", "message": "Missing ELF path or data."})
                return
            await self._send_json(ws, {"type": "elf_symbols", "path": source, **meta})
        except ELFParseCancelled:
            return
        except Exception as exc:
            await self._send_json(ws, {"type": "elf_error", "message": f"ELF parse error: {exc}"})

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
                "dap_probes": list_cmsis_dap_v2_probes(),
                "libusb_path": discover_libusb(),
            })
            await self._send_json(ws, payload)

        elif cmd == "set_ownership_mode":
            res = await loop.run_in_executor(None, self.session.set_ownership_mode, str(data.get("mode", OWNERSHIP_AUTO)))
            await self.broadcast_json(res["connection_status"])
            if not res.get("ok"):
                await self._send_json(ws, {"type": "error", "scope": "session", "message": res.get("error", "会话模式切换失败")})

        elif cmd == "openocd_launch":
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
            res, had_conn = await loop.run_in_executor(None, self.session.openocd_launch, ocd_cfg)
            await self.broadcast_json({"type": "openocd_status", **res})
            if had_conn:
                await self.broadcast_json(self.session.connection_status_payload())
                await self.broadcast_json({"type": "sampling_status", "running": False})
                await self.broadcast_json(self.streams.stream_status_payload())
                await self.broadcast_json(self.streams.rtt_console_status_payload())

        elif cmd == "openocd_stop":
            self.streams.stream_gen += 1
            self.streams.console_gen += 1
            self.streams.last_stream_cfg = None
            self.streams.last_console_cfg = None
            await loop.run_in_executor(None, self.session.openocd_stop)
            await self.broadcast_json({"type": "openocd_status", "running": False})
            await self.broadcast_json(self.session.connection_status_payload())
            await self.broadcast_json({"type": "sampling_status", "running": False})
            await self.broadcast_json(self.streams.stream_status_payload())
            await self.broadcast_json(self.streams.rtt_console_status_payload())

        elif cmd == "connect_debugger":
            status = await loop.run_in_executor(
                None,
                self.session.connect,
                str(data.get("driver", "openocd_tcl")),
                str(data.get("host", "127.0.0.1")),
                int(data.get("port", 6666)),
                str(data.get("device", "STM32F407VG")),
                int(data.get("speed_khz", 4000)),
                str(data.get("ownership_mode", OWNERSHIP_AUTO)),
            )
            await self.broadcast_json(status)

        elif cmd == "disconnect_debugger":
            self.streams.stream_gen += 1
            self.streams.console_gen += 1
            self.sampler.sampling_desired = False
            self.session.was_sampling_before_drop = False
            self.streams.last_stream_cfg = None
            self.streams.last_console_cfg = None
            await loop.run_in_executor(None, lambda: self.session.disconnect(stop_rtt_stream=True))
            await self.broadcast_json(self.session.connection_status_payload())
            await self.broadcast_json({"type": "sampling_status", "running": False})
            await self.broadcast_json(self.streams.stream_status_payload())
            await self.broadcast_json(self.streams.rtt_console_status_payload())

        elif cmd == "reset_target":
            res = await loop.run_in_executor(None, self.session.reset_target)
            await self.broadcast_json(self.session.connection_status_payload())
            if res.get("stream_status") is not None:
                await self.broadcast_json(res["stream_status"])
            if res.get("console_status") is not None:
                await self.broadcast_json(res["console_status"])
            await self.broadcast_json(
                {"type": "notice", "message": res.get("message", "目标已复位运行")}
                if res.get("ok")
                else {"type": "error", "scope": "target", "message": res.get("error", "复位失败")}
            )

        elif cmd == "resume_target":
            res = await loop.run_in_executor(None, self.session.resume_target)
            await self.broadcast_json(self.session.connection_status_payload())
            await self.broadcast_json(
                {"type": "notice", "message": res.get("message", "目标已恢复运行")}
                if res.get("ok")
                else {"type": "error", "scope": "target", "message": res.get("error", "恢复运行失败")}
            )

        elif cmd == "reconnect_all":
            res = await loop.run_in_executor(None, self.session.reconnect_all, data)
            for key in ("openocd_status", "connection_status", "sampling_status", "stream_status", "console_status"):
                await self.broadcast_json(res[key])
            await self.broadcast_json(
                {"type": "notice", "message": res.get("message", "已完成一键重连")}
                if res.get("ok")
                else {"type": "error", "scope": "reconnect", "message": res.get("error", "一键重连失败")}
            )

        elif cmd == "set_watch":
            vars_list = list(data.get("vars", []))
            ack = await loop.run_in_executor(None, self.sampler.set_watch, vars_list)
            await self._send_json(ws, ack)
            if ack.get("ok", True) and len(self.publisher.clients) > 1:
                sync_msg = json.dumps({"type": "watch_synced", "vars": vars_list}, allow_nan=False)
                for peer in list(self.publisher.clients):
                    if peer is ws:
                        continue
                    try:
                        await peer.send(sync_msg)
                    except Exception:
                        self.publisher.clients.discard(peer)

        elif cmd == "start_sampling":
            rate = max(1, min(1000, int(data.get("rate", 50))))
            started = await loop.run_in_executor(None, self.sampler.start_sampling, rate)
            if not started:
                self.sampler.sampling_desired = False
                await self._send_json(ws, {"type": "error", "scope": "sampling", "message": "当前正在离线回放，请先停止回放后再开始 SWD 采样。"})
                await self.broadcast_json({"type": "sampling_status", "running": False})
            else:
                self.sampler.sampling_desired = True
                await self.broadcast_json({"type": "sampling_status", "running": True, "rate": rate})

        elif cmd == "stop_sampling":
            self.sampler.sampling_desired = False
            await loop.run_in_executor(None, self.sampler.stop_sampling)
            await self.broadcast_json({"type": "sampling_status", "running": False})

        elif cmd == "write_var":
            await self._send_json(ws, await loop.run_in_executor(None, self.sampler.write_var, data))

        elif cmd == "read_registers":
            regs, warning = await loop.run_in_executor(None, self.sampler.read_registers)
            payload: Dict[str, Any] = {"type": "cpu_registers", "registers": regs}
            if warning:
                payload["warning"] = warning
            await self._send_json(ws, payload)

        elif cmd == "set_raw_preview":
            self.hub.set_raw_preview(bool(data.get("enabled", False)))

        elif cmd == "start_stream":
            await self.broadcast_json(await loop.run_in_executor(None, self.streams.start_stream, data))

        elif cmd == "stop_stream":
            self.streams.stream_gen += 1
            self.streams.last_stream_cfg = None
            await loop.run_in_executor(None, self.streams.stop_stream)
            await self.broadcast_json(self.streams.stream_status_payload())

        elif cmd == "scan_rtt":
            await self.broadcast_json({"type": "rtt_channels", **await loop.run_in_executor(None, self.streams.scan_rtt, data)})

        elif cmd == "start_rtt_console":
            await self.broadcast_json(await loop.run_in_executor(None, self.streams.start_rtt_console, data))

        elif cmd == "stop_rtt_console":
            self.streams.console_gen += 1
            self.streams.last_console_cfg = None
            await loop.run_in_executor(None, self.streams.stop_rtt_console)
            await self.broadcast_json(self.streams.rtt_console_status_payload())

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
            await self._send_json(ws, self.workspaces.list_workspaces())

        elif cmd == "save_workspace":
            saved_ev, list_ev = self.workspaces.save(data.get("name", "default"), data.get("payload", {}))
            await self._send_json(ws, saved_ev)
            await self._send_json(ws, list_ev)

        elif cmd == "load_workspace":
            await self._send_json(ws, self.workspaces.load(data.get("name", "default")))

        elif cmd == "delete_workspace":
            ev, list_ev = self.workspaces.delete(data.get("name", ""))
            await self._send_json(ws, ev)
            if list_ev is not None:
                await self._send_json(ws, list_ev)

        elif cmd == "rename_workspace":
            ev, list_ev = self.workspaces.rename(data.get("old_name", ""), data.get("new_name", ""))
            await self._send_json(ws, ev)
            if list_ev is not None:
                await self._send_json(ws, list_ev)

        elif cmd == "export_workspace":
            await self._send_json(ws, self.workspaces.export(data.get("name", "default")))

        elif cmd == "import_workspace":
            try:
                events, _name = self.workspaces.import_workspace(data)
                for ev in events:
                    await self._send_json(ws, ev)
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"导入工作区失败：{exc}"})

        elif cmd == "list_plugins":
            await self._send_json(ws, self.plugins.list_plugins())

        elif cmd == "import_plugin":
            try:
                for ev in self.plugins.import_plugin(data):
                    await self._send_json(ws, ev)
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"导入插件失败：{exc}"})

        elif cmd == "delete_plugin":
            try:
                for ev in self.plugins.delete_plugin(str(data.get("filename", ""))):
                    await self._send_json(ws, ev)
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"删除插件失败：{exc}"})

        elif cmd == "open_plugins_dir":
            try:
                pdir = await loop.run_in_executor(None, self.plugins.open_plugins_dir)
                await self._send_json(ws, {"type": "notice", "message": f"已打开插件目录：{pdir}"})
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "plugin", "message": f"打开插件目录失败：{exc}"})

        elif cmd == "start_serial":
            await self.broadcast_json(await loop.run_in_executor(None, self.streams.start_serial, data))

        elif cmd == "stop_serial":
            await loop.run_in_executor(None, self.streams.stop_serial)
            await self.broadcast_json(self.streams.serial_status_payload())

        elif cmd == "start_recording":
            meta = {"watch_vars": list(self.sampler.watched_vars), "rtt_channels": list(self.streams.stream_channels), "rtt_protocol": self.streams.stream_protocol, "rtt_fs_hz": self.streams.stream_sample_rate_req, "serial_channels": list(self.streams.serial_channels), "serial_protocol": self.streams.serial_protocol, "serial_fs_hz": self.streams.serial_sample_rate_req, "serial_baudrate": self.streams.serial_baudrate, "sample_rate_hz": self.sampler.sample_rate_hz}
            st = await loop.run_in_executor(None, lambda: self.recorder.start(name=str(data.get("name", "")), path=str(data.get("path", "")), source=str(data.get("source", "all")), metadata=meta, overwrite=bool(data.get("overwrite", False))))
            await self.broadcast_json(st)
            await self._send_json(ws, await loop.run_in_executor(None, self.recorder.list_recordings))

        elif cmd == "stop_recording":
            st = await loop.run_in_executor(None, self.recorder.stop)
            await self.broadcast_json(st)
            await self._send_json(ws, await loop.run_in_executor(None, self.recorder.list_recordings))

        elif cmd == "list_recordings":
            await self._send_json(ws, await loop.run_in_executor(None, self.recorder.list_recordings))

        elif cmd == "delete_recording":
            try:
                res = await loop.run_in_executor(None, self.recorder.delete_recording, str(data.get("filename", "")))
                await self._send_json(ws, res)
                if res.get("type") == "recording_deleted":
                    await self._send_json(ws, await loop.run_in_executor(None, self.recorder.list_recordings))
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "recorder", "message": f"删除录制文件失败：{exc}"})

        elif cmd == "open_recordings_dir":
            try:
                rdir = await loop.run_in_executor(None, self.recorder.open_recordings_dir)
                await self._send_json(ws, {"type": "notice", "message": f"已打开录制目录：{rdir}"})
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "recorder", "message": f"打开录制目录失败：{exc}"})

        elif cmd == "start_replay":
            try:
                is_demo = bool(data.get("demo", False))
                p_raw = str(data.get("path", "")).strip()
                if is_demo:
                    demo_p = bundled_demo_path()
                    if demo_p is None:
                        raise FileNotFoundError("未找到内置 Demo 录制文件")
                    target = demo_p
                else:
                    target = Path(p_raw) if p_raw else recording_path(RECORDINGS_DIR, str(data.get("filename", "")).strip())
                st = await loop.run_in_executor(None, lambda: self.replayer.start(target, float(data.get("speed", 1.0)), loop=bool(data.get("loop", is_demo)), demo=is_demo))
                await self.broadcast_json(st)
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "replay", "message": f"回放启动失败：{exc}"})

        elif cmd == "stop_replay":
            await self.broadcast_json(await loop.run_in_executor(None, self.replayer.stop))

        elif cmd == "send_raw":
            try:
                await self._send_json(ws, await loop.run_in_executor(None, self.streams.send_raw, data))
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "raw", "message": f"发送失败：{exc}"})

        else:
            await self._send_json(ws, {"type": "error", "scope": "rpc", "message": f"Unknown command: {cmd}"})

    def shutdown(self) -> None:
        self.replayer.stop()
        self.recorder.stop()
        self.streams.stop_stream()
        self.streams.stop_serial()
        self.streams.stop_rtt_console()
        self.session.disconnect(stop_rtt_stream=True)
        self.session.openocd.stop()
