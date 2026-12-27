"""Serialized debug probe lifecycle & ownership-mode session manager."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

from backend.drivers import (
    BaseDebuggerClient,
    CMSISDAPv2Client,
    GDBRSPClient,
    JLinkDLLClient,
    OpenOCDTCLClient,
    OpenOCDTelnetClient,
)
from backend.openocd_launcher import OpenOCDLauncher, _is_port_open
from backend.publisher import TelemetryHub

OWNERSHIP_AUTO = "auto"
OWNERSHIP_MANAGED = "managed"
OWNERSHIP_EXTERNAL = "external"
OWNERSHIP_STREAM_ONLY = "stream_only"
VALID_OWNERSHIP_MODES = frozenset({OWNERSHIP_MANAGED, OWNERSHIP_EXTERNAL, OWNERSHIP_STREAM_ONLY})

STATE_DISCONNECTED = "disconnected"
STATE_CONNECTING = "connecting"
STATE_READY = "ready"
STATE_RECOVERING = "recovering"
STATE_DISCONNECTING = "disconnecting"

_LOG = logging.getLogger("cortexscope.session")


class DebugSessionManager:
    """Enforces single-controller probe ownership and serialized lifecycle transitions.

    Modes:
    - `managed`     : CortexScope owns OpenOCD; reset/resume/auto-recovery allowed.
    - `external`    : Coexists with an external IDE OpenOCD (CLion/Keil); forbids automatic
                      reset, resume, SWD speed changes, and killing/relaunching OpenOCD.
    - `stream_only` : Telemetry-only mode (RTT TCP / Serial); blocks all SWD debugger control.
    """

    def __init__(
        self,
        hub: TelemetryHub,
        *,
        on_stop_sampling: Callable[[], None],
        on_start_sampling: Callable[[int], None],
        on_is_sampling: Callable[[], bool],
        on_get_sampling_desired: Callable[[], bool],
        on_set_sampling_desired: Callable[[bool], None],
        on_get_sample_rate: Callable[[], int],
        on_stop_rtt_consumers: Callable[[bool], None],
        on_restore_rtt_after_recover: Callable[[int, int], bool],
        on_restore_rtt_after_reset: Callable[[], Dict[str, Any]],
        on_restore_streams_on_reconnect: Callable[[Optional[Dict[str, Any]], Optional[Dict[str, Any]]], Dict[str, Any]],
        on_snapshot_stream_cfgs: Callable[[], tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]],
        on_has_active_rtt_consumer: Callable[[], bool],
        on_stream_status_payload: Callable[[], Dict[str, Any]],
        on_console_status_payload: Callable[[], Dict[str, Any]],
        on_clear_rtt_state: Callable[[], None],
    ) -> None:
        self.hub = hub
        self._on_stop_sampling = on_stop_sampling
        self._on_start_sampling = on_start_sampling
        self._on_is_sampling = on_is_sampling
        self._on_get_sampling_desired = on_get_sampling_desired
        self._on_set_sampling_desired = on_set_sampling_desired
        self._on_get_sample_rate = on_get_sample_rate
        self._on_stop_rtt_consumers = on_stop_rtt_consumers
        self._on_restore_rtt_after_recover = on_restore_rtt_after_recover
        self._on_restore_rtt_after_reset = on_restore_rtt_after_reset
        self._on_restore_streams_on_reconnect = on_restore_streams_on_reconnect
        self._on_snapshot_stream_cfgs = on_snapshot_stream_cfgs
        self._on_has_active_rtt_consumer = on_has_active_rtt_consumer
        self._on_stream_status_payload = on_stream_status_payload
        self._on_console_status_payload = on_console_status_payload
        self._on_clear_rtt_state = on_clear_rtt_state

        self.io_lock = threading.Lock()
        self.lifecycle_lock = threading.Lock()
        self.recovery_lock = threading.Lock()

        self.active_client: Optional[BaseDebuggerClient] = None
        self.active_driver_id: str = ""
        self.active_host: str = ""
        self.active_port: int = 0
        self.active_mode_label: str = "Disconnected"
        self.target_state: str = ""
        self.ownership_mode: str = OWNERSHIP_MANAGED
        self.requested_ownership: str = OWNERSHIP_AUTO
        self.session_state: str = STATE_DISCONNECTED

        self.ocd_session_gen: int = 0
        self.last_ocd_cfg: Optional[Dict[str, Any]] = None
        self.last_conn_cfg: Optional[Dict[str, Any]] = None
        self.was_sampling_before_drop: bool = False
        self.recovering: bool = False
        self.last_recovery_ts: float = 0.0
        self._last_ext_notice_ts: float = 0.0

        self.openocd = OpenOCDLauncher(on_log=self.on_openocd_log, on_exit=self.on_openocd_exit)

    def connection_status_payload(self) -> Dict[str, Any]:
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
            "ownership_mode": self.ownership_mode,
            "session_state": self.session_state,
            "capabilities": caps,
        }

    def on_openocd_log(self, level: str, text: str) -> None:
        if level == "error":
            _LOG.error("[OpenOCD] %s", text)
        elif level == "warn":
            _LOG.warning("[OpenOCD] %s", text)
        self.hub.push_event({"type": "openocd_log", "level": level, "text": text})
        low = text.lower()
        target_sig = any(sig in low for sig in (
            "polling failed",
            "target not examined",
            "halted due to undefined",
        ))
        rtt_sig = self._on_has_active_rtt_consumer() and any(sig in low for sig in (
            "rtt: failed",
            "rtt: polling stopped",
        ))
        if (
            isinstance(self.active_client, OpenOCDTCLClient)
            and not getattr(self.openocd, "_probe_lost", False)
            and (target_sig or rtt_sig)
        ):
            self.schedule_target_recovery("openocd_log")

    def on_openocd_exit(self, rc: int, reason: str = "exited") -> None:
        gen = self.ocd_session_gen
        t = threading.Thread(
            target=self.cleanup_after_openocd_exit,
            args=(gen, rc, reason),
            daemon=True,
            name="CortexScope-OCD-Cleanup",
        )
        t.start()

    def cleanup_after_openocd_exit(self, gen: int, rc: int, reason: str = "exited") -> None:
        if gen != self.ocd_session_gen:
            return
        _LOG.warning("OpenOCD exited unexpectedly: rc=%s reason=%s", rc, reason)
        self.was_sampling_before_drop = bool(self._on_is_sampling() or self._on_get_sampling_desired())
        self.disconnect(stop_rtt_stream=True)
        if reason == "probe_disconnected":
            msg = "调试器 USB 已断开，已自动清理 OpenOCD；重新插好后点击「一键重连」即可恢复。"
        else:
            msg = f"OpenOCD 异常退出 (code {rc})，已清理连接；点击「一键重连」可恢复。"
        self.hub.push_event({"type": "openocd_status", "running": False, "exit_code": rc})
        self.hub.push_event(self.connection_status_payload())
        self.hub.push_event({"type": "sampling_status", "running": False})
        self.hub.push_event(self._on_stream_status_payload())
        self.hub.push_event(self._on_console_status_payload())
        self.hub.push_event({"type": "error", "scope": "openocd", "message": msg})

    def set_ownership_mode(self, mode: str) -> Dict[str, Any]:
        req = str(mode or OWNERSHIP_AUTO).strip().lower()
        if req not in (OWNERSHIP_AUTO, OWNERSHIP_MANAGED, OWNERSHIP_EXTERNAL, OWNERSHIP_STREAM_ONLY):
            return {
                "ok": False,
                "error": f"不支持的会话模式：{mode}",
                "connection_status": self.connection_status_payload(),
            }
        with self.lifecycle_lock:
            self.requested_ownership = req
            if req == OWNERSHIP_STREAM_ONLY:
                self.ownership_mode = OWNERSHIP_STREAM_ONLY
                if self.active_client is not None:
                    self._disconnect_unlocked(stop_rtt_stream=False)
                _LOG.info("Switched ownership mode to stream_only")
            elif req == OWNERSHIP_EXTERNAL:
                self.ownership_mode = OWNERSHIP_EXTERNAL
                _LOG.info("Switched ownership mode to external")
            elif req == OWNERSHIP_MANAGED:
                self.ownership_mode = OWNERSHIP_MANAGED
                _LOG.info("Switched ownership mode to managed")
            else:
                # auto: reflect current managed OpenOCD endpoint if connected, else clear stale override
                if self.active_client is not None:
                    if self.active_driver_id in ("openocd_tcl", "openocd_telnet", "gdb_rsp"):
                        self.ownership_mode = (
                            OWNERSHIP_MANAGED
                            if self._is_managed_openocd_endpoint(self.active_driver_id, self.active_host, self.active_port)
                            else OWNERSHIP_EXTERNAL
                        )
                    else:
                        self.ownership_mode = OWNERSHIP_MANAGED
                else:
                    self.ownership_mode = OWNERSHIP_MANAGED
                _LOG.info("Switched requested ownership mode to auto (effective=%s)", self.ownership_mode)
            return {"ok": True, "connection_status": self.connection_status_payload()}

    def _is_managed_openocd_endpoint(self, driver: str, host: str, port: int) -> bool:
        if not self.openocd.running or driver not in ("openocd_tcl", "openocd_telnet", "gdb_rsp"):
            return False
        norm_host = str(host or "").strip().lower()
        if norm_host not in ("127.0.0.1", "localhost", "::1"):
            return False
        if driver == "openocd_tcl":
            managed_port = getattr(self.openocd, "_last_tcl_port", 0) or int((self.last_ocd_cfg or {}).get("tcl_port", 6666))
        elif driver == "openocd_telnet":
            managed_port = getattr(self.openocd, "_last_telnet_port", 0) or int((self.last_ocd_cfg or {}).get("telnet_port", 4444))
        else:
            managed_port = getattr(self.openocd, "_last_gdb_port", 0) or int((self.last_ocd_cfg or {}).get("gdb_port", 3333))
        return int(port) == int(managed_port)

    def openocd_launch(self, ocd_cfg: Dict[str, Any]) -> tuple[Dict[str, Any], bool]:
        with self.lifecycle_lock:
            if self.ownership_mode == OWNERSHIP_STREAM_ONLY or self.requested_ownership == OWNERSHIP_STREAM_ONLY:
                return ({"running": False, "error": "当前处于仅数据流模式 (Stream Only)，已禁止启动 OpenOCD。"}, False)
            self.ocd_session_gen += 1
            self.ownership_mode = OWNERSHIP_MANAGED
            self.last_ocd_cfg = dict(ocd_cfg)
            had_conn = bool(self.active_client is not None)
            if had_conn:
                self._disconnect_unlocked(stop_rtt_stream=True)
            res = self.openocd.start(**ocd_cfg)
            return res, had_conn

    def openocd_stop(self) -> None:
        with self.lifecycle_lock:
            self.ocd_session_gen += 1
            self._on_set_sampling_desired(False)
            self.was_sampling_before_drop = False
            self._disconnect_unlocked(stop_rtt_stream=True)
            if self.ownership_mode == OWNERSHIP_EXTERNAL and not self.openocd.running:
                return
            self.openocd.stop()

    def _resolve_effective_ownership(self, driver: str, host: str, port: int, ownership_mode: str) -> str:
        req = str(ownership_mode or OWNERSHIP_AUTO).strip().lower()
        if req == OWNERSHIP_STREAM_ONLY:
            return OWNERSHIP_STREAM_ONLY
        if req in VALID_OWNERSHIP_MODES:
            return req
        if self.requested_ownership == OWNERSHIP_STREAM_ONLY:
            return OWNERSHIP_STREAM_ONLY
        if self.requested_ownership in (OWNERSHIP_MANAGED, OWNERSHIP_EXTERNAL):
            return self.requested_ownership
        if driver in ("openocd_tcl", "openocd_telnet", "gdb_rsp"):
            return OWNERSHIP_MANAGED if self._is_managed_openocd_endpoint(driver, host, port) else OWNERSHIP_EXTERNAL
        return OWNERSHIP_MANAGED

    def connect(
        self,
        driver: str,
        host: str,
        port: int,
        device: str,
        speed_khz: int,
        ownership_mode: str = OWNERSHIP_AUTO,
    ) -> Dict[str, Any]:
        with self.lifecycle_lock:
            return self._connect_unlocked(driver, host, port, device, speed_khz, ownership_mode)

    def _connect_unlocked(
        self,
        driver: str,
        host: str,
        port: int,
        device: str,
        speed_khz: int,
        ownership_mode: str = OWNERSHIP_AUTO,
    ) -> Dict[str, Any]:
        eff_mode = self._resolve_effective_ownership(driver, host, port, ownership_mode)
        if eff_mode == OWNERSHIP_STREAM_ONLY:
            return {
                "type": "connection_status",
                "connected": False,
                "driver": "",
                "mode": "Disconnected",
                "target_state": "",
                "ownership_mode": OWNERSHIP_STREAM_ONLY,
                "session_state": STATE_DISCONNECTED,
                "error": "当前处于仅数据流模式 (Stream Only)，不占用调试器接口。",
                "capabilities": {"live_write": False, "rtt": False, "registers": False},
            }

        self.session_state = STATE_CONNECTING
        self._on_stop_sampling()
        with self.io_lock:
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
            elif driver == "cmsis_dap_native":
                client = CMSISDAPv2Client(device=device, speed_khz=speed_khz)
                label = "CMSIS-DAP v2"
            else:
                self.session_state = STATE_DISCONNECTED
                return {
                    "type": "connection_status",
                    "connected": False,
                    "driver": driver,
                    "mode": "Disconnected",
                    "target_state": "",
                    "ownership_mode": self.ownership_mode,
                    "session_state": STATE_DISCONNECTED,
                    "error": f"Unknown driver: {driver}",
                    "capabilities": {"live_write": False, "rtt": False, "registers": False},
                }

            ok = client.connect()
            if ok:
                if driver == "cmsis_dap_native":
                    label = client.name
                self.active_client = client
                self.active_driver_id = driver
                self.active_host = str(host)
                self.active_port = int(port)
                self.active_mode_label = label
                self.ownership_mode = eff_mode
                self.session_state = STATE_READY
                self.last_conn_cfg = {
                    "driver": driver,
                    "host": host,
                    "port": port,
                    "device": device,
                    "speed_khz": speed_khz,
                    "ownership_mode": ownership_mode,
                }
                state = client.get_target_state()
                # External mode NEVER calls recover_target/resume/adapter speed on attach!
                if eff_mode == OWNERSHIP_MANAGED and isinstance(client, OpenOCDTCLClient):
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
                _LOG.info(
                    "Debugger connected: driver=%s mode=%s ownership=%s state=%s",
                    driver,
                    label,
                    eff_mode,
                    state,
                )
                return self.connection_status_payload()

            self.active_driver_id = ""
            self.active_mode_label = "Disconnected"
            self.session_state = STATE_DISCONNECTED
            _LOG.warning("Debugger connect failed: driver=%s ownership=%s err=%s", driver, eff_mode, client.last_error)
            return {
                "type": "connection_status",
                "connected": False,
                "driver": driver,
                "mode": "Disconnected",
                "target_state": "",
                "ownership_mode": self.ownership_mode,
                "session_state": STATE_DISCONNECTED,
                "error": client.last_error or "Connection failed.",
                "capabilities": {"live_write": False, "rtt": False, "registers": False},
            }

    def disconnect(self, stop_rtt_stream: bool = True) -> None:
        with self.lifecycle_lock:
            self._disconnect_unlocked(stop_rtt_stream=stop_rtt_stream)

    def _disconnect_unlocked(self, stop_rtt_stream: bool = True) -> None:
        self.session_state = STATE_DISCONNECTING
        self._on_stop_sampling()
        self._on_stop_rtt_consumers(stop_rtt_stream)
        self._on_clear_rtt_state()
        with self.io_lock:
            if self.active_client is not None:
                self.active_client.close()
                self.active_client = None
            self.active_driver_id = ""
            self.active_host = ""
            self.active_port = 0
            self.active_mode_label = "Disconnected"
            self.target_state = ""
        self.session_state = STATE_DISCONNECTED

    def reset_target(self) -> Dict[str, Any]:
        with self.lifecycle_lock:
            if self.ownership_mode == OWNERSHIP_EXTERNAL:
                return {
                    "ok": False,
                    "error": "当前处于外部共存模式 (External)，已禁止复位/恢复目标以免干扰外部 IDE 调试会话；如需控制目标请切换为托管模式 (Managed)。",
                }
            if self.ownership_mode == OWNERSHIP_STREAM_ONLY:
                return {"ok": False, "error": "当前处于仅数据流模式 (Stream Only)，不支持目标复位/恢复。"}
            with self.io_lock:
                client = self.active_client
                if not isinstance(client, (OpenOCDTCLClient, JLinkDLLClient, CMSISDAPv2Client)) or not client.connected:
                    return {"ok": False, "error": "请先连接 OpenOCD TCL、CMSIS-DAP 原生或 J-Link 调试器。"}
                ok, state, logs = client.reset_run()
                for line in logs:
                    self.on_openocd_log("info" if ok else "warn", f"[Reset] {line}")
                if state:
                    self.target_state = state
            if not ok:
                return {"ok": False, "error": "目标复位失败，请检查调试器连接。"}
            out: Dict[str, Any] = {"ok": True, "message": "目标已复位运行"}
            restored = self._on_restore_rtt_after_reset()
            out.update(restored)
            return out

    def resume_target(self) -> Dict[str, Any]:
        with self.lifecycle_lock:
            if self.ownership_mode == OWNERSHIP_EXTERNAL:
                return {
                    "ok": False,
                    "error": "当前处于外部共存模式 (External)，已禁止复位/恢复目标以免干扰外部 IDE 调试会话；如需控制目标请切换为托管模式 (Managed)。",
                }
            if self.ownership_mode == OWNERSHIP_STREAM_ONLY:
                return {"ok": False, "error": "当前处于仅数据流模式 (Stream Only)，不支持目标复位/恢复。"}
            with self.io_lock:
                client = self.active_client
                if not isinstance(client, (OpenOCDTCLClient, JLinkDLLClient, CMSISDAPv2Client)) or not client.connected:
                    return {"ok": False, "error": "请先连接 OpenOCD TCL、CMSIS-DAP 原生或 J-Link 调试器。"}
                ok, state, logs = client.resume_target()
                for line in logs:
                    self.on_openocd_log("info" if ok else "warn", f"[Resume] {line}")
                if state:
                    self.target_state = state
            if not ok:
                return {"ok": False, "error": "恢复运行失败，请检查调试器连接。"}
            return {"ok": True, "message": f"目标已恢复运行 ({state or 'running'})"}

    def schedule_target_recovery(self, trigger: str) -> None:
        now = time.perf_counter()
        if self.ownership_mode != OWNERSHIP_MANAGED:
            if (now - self._last_ext_notice_ts) >= 3.0:
                self._last_ext_notice_ts = now
                self.hub.push_event({
                    "type": "notice",
                    "message": "外部共存模式：目标当前暂停或发生复位，已保持现场未自动恢复运行。",
                })
            return
        with self.recovery_lock:
            if self.recovering or (now - self.last_recovery_ts) < 1.5:
                return
            self.recovering = True
            self.last_recovery_ts = now
        snap_sgen, snap_cgen = self._on_snapshot_stream_gens() if hasattr(self, "_on_snapshot_stream_gens") else (0, 0)
        t = threading.Thread(
            target=self._recover_target_and_rtt_worker,
            args=(trigger, snap_sgen, snap_cgen),
            daemon=True,
            name="CortexScope-Target-Recovery",
        )
        t.start()

    def bind_stream_gen_snapshot(self, fn: Callable[[], tuple[int, int]]) -> None:
        self._on_snapshot_stream_gens = fn

    def _recover_target_and_rtt_worker(self, trigger: str, snap_sgen: int, snap_cgen: int) -> None:
        gen = self.ocd_session_gen
        prev_state = self.session_state
        self.session_state = STATE_RECOVERING
        _LOG.info("Starting target recovery (trigger=%s, gen=%d)", trigger, gen)
        try:
            time.sleep(0.35)
            for _attempt in range(12):
                if (
                    gen != self.ocd_session_gen
                    or self.ownership_mode != OWNERSHIP_MANAGED
                    or getattr(self.openocd, "_probe_lost", False)
                ):
                    return
                with self.io_lock:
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
                    self.session_state = STATE_READY
                    self.hub.push_event(self.connection_status_payload())
                    rtt_restored = self._on_restore_rtt_after_recover(snap_sgen, snap_cgen)
                    msg = "检测到目标复位，已自动恢复调试连接" + ("与 RTT 数据流" if rtt_restored else "")
                    _LOG.info("Target recovery succeeded (trigger=%s, rtt_restored=%s)", trigger, rtt_restored)
                    self.hub.push_event({"type": "notice", "message": msg})
                    return
                time.sleep(0.4)
            _LOG.warning("Target recovery exhausted attempts (trigger=%s)", trigger)
            self.session_state = STATE_READY if (self.active_client and self.active_client.connected) else STATE_DISCONNECTED
            self.hub.push_event({
                "type": "error",
                "scope": "recovery",
                "message": f"目标复位后自动恢复失败 ({trigger})，请点击「一键重连」。",
            })
        finally:
            if self.session_state == STATE_RECOVERING:
                self.session_state = prev_state if (self.active_client and self.active_client.connected) else STATE_DISCONNECTED
            with self.recovery_lock:
                self.recovering = False

    def reconnect_all(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self.lifecycle_lock:
            want_sampling = bool(self._on_is_sampling() or self.was_sampling_before_drop or data.get("was_sampling"))
            saved_stream, saved_console = self._on_snapshot_stream_cfgs()
            ocd_in = data.get("ocd") if isinstance(data.get("ocd"), dict) else None
            conn_in = data.get("conn") if isinstance(data.get("conn"), dict) else None
            ocd_cfg = dict(self.last_ocd_cfg) if self.last_ocd_cfg else (dict(ocd_in) if ocd_in else None)
            if ocd_in and ocd_cfg is not None:
                for k in ("interface", "target", "speed_khz"):
                    if k in ocd_in and ocd_in[k] not in (None, ""):
                        ocd_cfg[k] = ocd_in[k]
            conn_cfg = (
                dict(self.last_conn_cfg)
                if self.last_conn_cfg
                else (dict(conn_in) if conn_in else {"driver": "openocd_tcl", "host": "127.0.0.1", "port": 6666, "device": "STM32F407VG", "speed_khz": 4000})
            )
            if conn_in:
                for k in ("driver", "host", "port", "device", "speed_khz", "ownership_mode"):
                    if k in conn_in and conn_in[k] not in (None, ""):
                        conn_cfg[k] = conn_in[k]

            prev_mode = self.ownership_mode
            conn_driver = str(conn_cfg.get("driver", "openocd_tcl"))
            conn_host = str(conn_cfg.get("host", "127.0.0.1"))
            conn_port = int(conn_cfg.get("port", 6666))
            req_mode = str(conn_cfg.get("ownership_mode", prev_mode if prev_mode == OWNERSHIP_EXTERNAL else OWNERSHIP_AUTO))
            eff_mode = self._resolve_effective_ownership(conn_driver, conn_host, conn_port, req_mode)
            if eff_mode == OWNERSHIP_STREAM_ONLY:
                return {
                    "ok": False,
                    "error": "当前处于仅数据流模式 (Stream Only)，不启动 OpenOCD 或连接调试器。",
                    "openocd_status": {"type": "openocd_status", "running": self.openocd.running},
                    "connection_status": self.connection_status_payload(),
                    "sampling_status": {"type": "sampling_status", "running": False},
                    "stream_status": self._on_stream_status_payload(),
                    "console_status": self._on_console_status_payload(),
                }
            self.ocd_session_gen += 1
            self._disconnect_unlocked(stop_rtt_stream=True)

            ocd_status: Dict[str, Any] = {"type": "openocd_status", "running": self.openocd.running}
            # Never spawn or kill OpenOCD in external mode or when attaching to an already-open unmanaged port
            need_launch_ocd = (
                prev_mode != OWNERSHIP_EXTERNAL
                and req_mode != OWNERSHIP_EXTERNAL
                and eff_mode != OWNERSHIP_EXTERNAL
                and conn_driver in ("openocd_tcl", "openocd_telnet", "gdb_rsp")
                and ocd_cfg is not None
                and (self.last_ocd_cfg is not None or not _is_port_open(conn_port, conn_host))
            )
            if need_launch_ocd and ocd_cfg is not None:
                self.last_ocd_cfg = dict(ocd_cfg)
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
                        "connection_status": self.connection_status_payload(),
                        "sampling_status": {"type": "sampling_status", "running": False},
                        "stream_status": self._on_stream_status_payload(),
                        "console_status": self._on_console_status_payload(),
                    }

            conn_status = self._connect_unlocked(
                conn_driver,
                conn_host,
                conn_port,
                str(conn_cfg.get("device", "STM32F407VG")),
                int(conn_cfg.get("speed_khz", 4000)),
                ownership_mode=req_mode,
            )
            if not conn_status.get("connected"):
                return {
                    "ok": False,
                    "error": conn_status.get("error", "调试器重连失败"),
                    "openocd_status": ocd_status,
                    "connection_status": conn_status,
                    "sampling_status": {"type": "sampling_status", "running": False},
                    "stream_status": self._on_stream_status_payload(),
                    "console_status": self._on_console_status_payload(),
                }

            sampling_status: Dict[str, Any] = {"type": "sampling_status", "running": False}
            if want_sampling:
                rate_hz = self._on_get_sample_rate()
                started = self._on_start_sampling(rate_hz)
                if started is not False:
                    self._on_set_sampling_desired(True)
                    self.was_sampling_before_drop = False
                    sampling_status = {"type": "sampling_status", "running": True, "rate": rate_hz}

            restored = self._on_restore_streams_on_reconnect(saved_stream, saved_console)
            partial_errs = restored["errors"]
            stream_status = restored["stream_status"]
            console_status = restored["console_status"]

            if partial_errs:
                return {
                    "ok": False,
                    "error": "调试器已重连，但部分恢复失败：" + "；".join(partial_errs),
                    "openocd_status": ocd_status,
                    "connection_status": self.connection_status_payload(),
                    "sampling_status": sampling_status,
                    "stream_status": stream_status,
                    "console_status": console_status,
                }
            return {
                "ok": True,
                "message": "已完成一键重连",
                "openocd_status": ocd_status,
                "connection_status": self.connection_status_payload(),
                "sampling_status": sampling_status,
                "stream_status": stream_status,
                "console_status": console_status,
            }
