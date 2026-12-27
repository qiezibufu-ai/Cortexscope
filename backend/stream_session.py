"""RTT console, high-speed RTT/legacy stream, independent Serial COM, and raw TX manager."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.drivers import (
    BaseStreamSource,
    CMSISDAPNativeRTTStreamSource,
    CMSISDAPv2Client,
    JLinkDLLClient,
    JLinkNativeRTTStreamSource,
    JLinkRttTcpStreamSource,
    OpenOCDTCLClient,
)
from backend.drivers.openocd_tcl import estimate_stream_frame_bytes
from backend.publisher import TelemetryHub
from backend.session import DebugSessionManager

_LOG = logging.getLogger("cortexscope.streams")


class StreamSessionManager:
    """Manages RTT scanning/console/streaming, independent Serial COM, and raw TX."""

    def __init__(
        self,
        session: DebugSessionManager,
        hub: TelemetryHub,
        session_t0: float,
        *,
        rtt_source_cls_provider: Callable[[], type],
        serial_source_cls_provider: Callable[[], type],
        is_sampling_provider: Callable[[], bool],
        check_stream_allowed: Callable[[str], Optional[str]] = lambda _src: None,
        activity_lock: Optional[threading.RLock] = None,
    ) -> None:
        self.session = session
        self.hub = hub
        self._session_t0 = session_t0
        self._rtt_cls = rtt_source_cls_provider
        self._serial_cls = serial_source_cls_provider
        self._is_sampling = is_sampling_provider
        self._check_stream_allowed = check_stream_allowed
        self._activity_lock = activity_lock or threading.RLock()

        self.active_stream: Optional[BaseStreamSource] = None
        self.stream_channels: List[str] = []
        self.stream_protocol: str = "justfloat"
        self.stream_sample_rate_req: float = 0.0
        self.stream_gen: int = 0
        self.last_stream_cfg: Optional[Dict[str, Any]] = None
        self.last_stats_emit: float = 0.0

        self.active_console: Optional[Any] = None
        self.console_channel: Optional[int] = None
        self.console_port: int = 9091
        self.console_server_owned: bool = False
        self.console_gen: int = 0
        self.last_console_cfg: Optional[Dict[str, Any]] = None
        self.rtt_scan_result: Optional[Dict[str, Any]] = None
        self.rtt_running: bool = False
        self.stream_rtt_port: Optional[int] = None

        self.active_serial: Optional[Any] = None
        self.serial_port: str = ""
        self.serial_baudrate: int = 115200
        self.serial_protocol: str = "raw_text"
        self.serial_channels: List[str] = []
        self.serial_sample_rate_req: float = 0.0
        self.serial_gen: int = 0
        self.last_serial_stats_emit: float = 0.0

    def stream_status_payload(self) -> Dict[str, Any]:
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

    def rtt_console_status_payload(self) -> Dict[str, Any]:
        running = bool(self.active_console and self.active_console.running)
        return {
            "type": "rtt_console_status",
            "running": running,
            "channel": self.console_channel if running and self.console_channel is not None else 0,
            "port": self.console_port,
        }

    def serial_status_payload(self) -> Dict[str, Any]:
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

    def has_active_rtt_consumer(self) -> bool:
        rtt_cls = self._rtt_cls()
        return bool(
            (self.active_console is not None and self.active_console.running)
            or (
                isinstance(
                    self.active_stream,
                    (rtt_cls, JLinkRttTcpStreamSource, JLinkNativeRTTStreamSource, CMSISDAPNativeRTTStreamSource),
                )
                and self.active_stream.running
            )
        )

    def clear_rtt_state(self) -> None:
        self.rtt_scan_result = None
        self.rtt_running = False
        self.stream_rtt_port = None

    def stop_rtt_consumers(self, stop_rtt_stream: bool = True) -> None:
        self.stop_rtt_console()
        if stop_rtt_stream and isinstance(
            self.active_stream,
            (self._rtt_cls(), JLinkRttTcpStreamSource, JLinkNativeRTTStreamSource, CMSISDAPNativeRTTStreamSource),
        ):
            self.stop_stream()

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

    def _release_rtt_port_async(self, port: int, stream_gen: int) -> None:
        def _cleanup() -> None:
            with self.session.io_lock:
                if stream_gen != self.stream_gen:
                    return
                if isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                    self.session.active_client.stop_rtt_server(port)
                    if not self.has_active_rtt_consumer():
                        self.session.active_client.stop_rtt()
                        self.rtt_running = False

        threading.Thread(target=_cleanup, daemon=True, name="CortexScope-RTT-Cleanup").start()

    def scan_rtt(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ram_start = int(str(data.get("ram_start", "0x20000000")), 0)
        ram_size = int(str(data.get("ram_size", "0x20000")), 0)
        poll_ms = max(0, int(data.get("polling_interval_ms", 0)))
        with self.session.io_lock:
            client = self.session.active_client
            if isinstance(client, CMSISDAPv2Client) and client.connected:
                res = client.scan_rtt(ram_start=ram_start, ram_size=ram_size)
                self.rtt_running = bool(self.has_active_rtt_consumer() and res.get("found"))
                self.rtt_scan_result = dict(res)
                return self.rtt_scan_result
            if isinstance(client, JLinkDLLClient) and client.connected:
                keep_running = self.has_active_rtt_consumer()
                res = client.scan_rtt(ram_start=ram_start, ram_size=ram_size, keep_running=keep_running)
                self.rtt_running = bool(keep_running and res.get("found"))
                self.rtt_scan_result = dict(res)
                return self.rtt_scan_result
            if not isinstance(client, OpenOCDTCLClient) or not client.connected:
                return {
                    "found": False,
                    "cb_address": "",
                    "ram_start": f"0x{ram_start:08X}",
                    "ram_size": f"0x{ram_size:X}",
                    "polling_interval_ms": poll_ms,
                    "up_channels": [],
                    "down_channels": [],
                    "error": "请先连接 OpenOCD TCL、CMSIS-DAP 原生或 J-Link 调试器。",
                }
            keep_running = self.has_active_rtt_consumer()
            res = client.scan_rtt(
                ram_start=ram_start,
                ram_size=ram_size,
                polling_interval_ms=poll_ms,
                keep_running=keep_running,
            )
            self.rtt_running = bool(keep_running and res.get("found"))
            for line in res.get("logs", []):
                self.session.on_openocd_log("info" if res.get("found") else "warn", f"[RTT Scan] {line}")
            self.rtt_scan_result = {k: v for k, v in res.items() if k != "logs"}
            return self.rtt_scan_result

    def start_rtt_console(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self.stop_rtt_console()
        self.console_gen += 1
        my_gen = self.console_gen
        source_type = str(data.get("source", ""))
        host = str(data.get("host", "127.0.0.1"))
        port = int(data.get("port", 19021 if source_type == "jlink_rtt_tcp" else 9091))
        channel = int(data.get("channel", 0))
        poll_req = max(0, int(data.get("polling_interval_ms", 0)))
        self.console_port = port
        self.console_channel = channel

        src: Any
        if source_type == "jlink_rtt_tcp":
            src = JLinkRttTcpStreamSource(
                host=host,
                port=port,
                channel=channel,
                protocol="raw_text",
                channel_count=1,
                sample_rate_hz=0,
                t0=self._session_t0,
            )
        elif source_type == "jlink_rtt_native":
            client = self.session.active_client
            if not isinstance(client, JLinkDLLClient) or not client.connected:
                return {**self.rtt_console_status_payload(), "error": "请先使用 jlink 驱动连接 J-Link 调试器。"}
            src = JLinkNativeRTTStreamSource(
                client,
                self.session.io_lock,
                channel=channel,
                protocol="raw_text",
                channel_count=1,
                sample_rate_hz=0,
                t0=self._session_t0,
            )
        elif source_type == "dap_rtt_native":
            client = self.session.active_client
            if not isinstance(client, CMSISDAPv2Client) or not client.connected:
                return {**self.rtt_console_status_payload(), "error": "请先使用 cmsis_dap_native 驱动连接 CMSIS-DAP v2 探针。"}
            ram_start, ram_size = self._resolve_rtt_range(data)
            src = CMSISDAPNativeRTTStreamSource(
                client,
                self.session.io_lock,
                channel=channel,
                protocol="raw_text",
                channel_count=1,
                sample_rate_hz=0,
                t0=self._session_t0,
                ram_start=ram_start,
                ram_size=ram_size,
                discard_backlog=False,
            )
        elif isinstance(self.session.active_client, CMSISDAPv2Client) and self.session.active_client.connected:
            ram_start, ram_size = self._resolve_rtt_range(data)
            src = CMSISDAPNativeRTTStreamSource(
                self.session.active_client,
                self.session.io_lock,
                channel=channel,
                protocol="raw_text",
                channel_count=1,
                sample_rate_hz=0,
                t0=self._session_t0,
                ram_start=ram_start,
                ram_size=ram_size,
                discard_backlog=False,
            )
        elif isinstance(self.session.active_client, JLinkDLLClient) and self.session.active_client.connected:
            src = JLinkNativeRTTStreamSource(
                self.session.active_client,
                self.session.io_lock,
                channel=channel,
                protocol="raw_text",
                channel_count=1,
                sample_rate_hz=0,
                t0=self._session_t0,
            )
        else:
            with self.session.io_lock:
                client = self.session.active_client
                if not isinstance(client, OpenOCDTCLClient) or not client.connected:
                    return {**self.rtt_console_status_payload(), "error": "请先连接 OpenOCD TCL 或 J-Link 调试器。"}
                if not self.rtt_scan_result or not self.rtt_scan_result.get("found"):
                    ram_start = int(str(data.get("ram_start", "0x20000000")), 0)
                    ram_size = int(str(data.get("ram_size", "0x20000")), 0)
                    scan = client.scan_rtt(ram_start=ram_start, ram_size=ram_size, polling_interval_ms=poll_req, keep_running=False)
                    self.rtt_running = False
                    self.rtt_scan_result = {k: v for k, v in scan.items() if k != "logs"}
                    self.hub.push_event({"type": "rtt_channels", **self.rtt_scan_result})
                    if not scan.get("found"):
                        return {**self.rtt_console_status_payload(), "error": scan.get("error", "未检测到 RTT 控制块。")}
                ram_start, ram_size = self._resolve_rtt_range(data)
                fb_start = int(str(data.get("ram_start", "0x20000000")), 0)
                fb_size = int(str(data.get("ram_size", "0x20000")), 0)
                buf_size = self._lookup_rtt_buf_size(channel, 512)
                ok_run, chosen_ms, run_logs = client.ensure_rtt_running(
                    ram_start=ram_start,
                    ram_size=ram_size,
                    polling_interval_ms=poll_req,
                    buffer_size=buf_size,
                    already_running=self.rtt_running,
                    fallback_ram=(fb_start, fb_size),
                    watch_active=self._is_sampling(),
                )
                for line in run_logs:
                    self.session.on_openocd_log("info" if ok_run else "error", f"[RTT] {line}")
                if not ok_run:
                    return {**self.rtt_console_status_payload(), "error": "启动 RTT 轮询失败"}
                self.rtt_running = True
                self.session.on_openocd_log("info", f"[RTT] polling_interval={chosen_ms}ms (console ch={channel})")
                ok, out = client.start_rtt_server(port=port, channel=channel)
                if not ok:
                    if not self.has_active_rtt_consumer():
                        client.stop_rtt()
                        self.rtt_running = False
                    return {**self.rtt_console_status_payload(), "error": out or f"启动 RTT Console 端口 {port} 失败"}
                self.console_server_owned = True

            src = self._rtt_cls()(
                host=host,
                port=port,
                protocol="raw_text",
                channel_count=1,
                sample_rate_hz=0,
                t0=self._session_t0,
            )

        def on_stop(reason: str) -> None:
            if self.active_console is src:
                self.hub.push_event({
                    "type": "rtt_console_status",
                    "running": False,
                    "channel": channel,
                    "port": port,
                    "error": reason,
                })

        if not src.start(
            on_sample=lambda _t, _v: None,
            on_text=self.hub.push_rtt_text,
            on_stop=on_stop,
            on_raw=lambda b: self.hub.tap_raw_rx("rtt_console", b),
        ):
            with self.session.io_lock:
                if self.console_server_owned and isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                    self.session.active_client.stop_rtt_server(port)
                self.console_server_owned = False
                if self.rtt_running and isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected and not self.has_active_rtt_consumer():
                    self.session.active_client.stop_rtt()
                    self.rtt_running = False
            return {**self.rtt_console_status_payload(), "error": src.last_error or "RTT Console TCP 连接失败"}
        if my_gen != self.console_gen:
            src.stop()
            with self.session.io_lock:
                if self.console_server_owned and isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                    self.session.active_client.stop_rtt_server(port)
                self.console_server_owned = False
                if self.rtt_running and isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected and not self.has_active_rtt_consumer():
                    self.session.active_client.stop_rtt()
                    self.rtt_running = False
            return self.rtt_console_status_payload()
        self.active_console = src
        if isinstance(src, (JLinkNativeRTTStreamSource, CMSISDAPNativeRTTStreamSource)):
            self.rtt_running = True
        self.last_console_cfg = dict(data)
        return self.rtt_console_status_payload()

    def stop_rtt_console(self) -> None:
        src = self.active_console
        self.active_console = None
        port = self.console_port
        owned = self.console_server_owned
        self.console_server_owned = False
        if src is not None:
            src.stop()
        with self.session.io_lock:
            if isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                if owned:
                    self.session.active_client.stop_rtt_server(port)
                if self.rtt_running and not self.has_active_rtt_consumer():
                    self.session.active_client.stop_rtt()
                    self.rtt_running = False
            elif isinstance(self.session.active_client, JLinkDLLClient) and self.session.active_client.connected:
                if self.rtt_running and not self.has_active_rtt_consumer():
                    self.session.active_client.rtt_stop()
                    self.rtt_running = False
            elif isinstance(src, CMSISDAPNativeRTTStreamSource) and not self.has_active_rtt_consumer():
                self.rtt_running = False

    def start_stream(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._activity_lock:
            source_type = str(data.get("source", "rtt_tcp"))
            protocol = str(data.get("protocol", "justfloat"))
            block_err = self._check_stream_allowed("serial" if source_type == "serial" else "rtt")
            if block_err:
                return {
                    "type": "stream_status",
                    "running": False,
                    "source": "",
                    "protocol": protocol,
                    "sample_rate_hz": 0,
                    "channels": [],
                    "error": block_err,
                }
            return self._start_stream_unlocked(data, source_type, protocol)

    def _start_stream_unlocked(self, data: Dict[str, Any], source_type: str, protocol: str) -> Dict[str, Any]:
        self.stop_stream()
        raw_channels = data.get("channels")
        channels = [str(c).strip() for c in raw_channels if str(c).strip()] if isinstance(raw_channels, list) else []
        auto_channels = len(channels) == 0 and protocol != "raw_text"
        sample_rate_hz = float(data.get("sample_rate_hz", 0) or 0)

        self.stream_protocol = protocol
        self.stream_channels = channels
        self.stream_sample_rate_req = sample_rate_hz
        self.hub.stream_dropped_queue = 0
        self.last_stats_emit = 0.0
        with self.hub.queue_lock:
            self.hub.stream_queue.clear()

        src: BaseStreamSource
        if source_type == "rtt_tcp":
            host = str(data.get("host", "127.0.0.1"))
            port = int(data.get("port", 9090))
            rtt_cfg = data.get("rtt_auto_config")
            rtt_scan_cfg = data.get("rtt_scan_config")
            rtt_ch_arg = data.get("rtt_channel")
            if (
                (rtt_scan_cfg or rtt_ch_arg is not None)
                and isinstance(self.session.active_client, OpenOCDTCLClient)
                and self.session.active_client.connected
            ):
                cfg = rtt_scan_cfg or {}
                poll_req = max(0, int(cfg.get("polling_interval_ms", 0)))
                ch_num = int(rtt_ch_arg if rtt_ch_arg is not None else cfg.get("channel", 1))
                with self.session.io_lock:
                    if not self.rtt_scan_result or not self.rtt_scan_result.get("found"):
                        scan = self.session.active_client.scan_rtt(
                            ram_start=int(str(cfg.get("ram_start", "0x20000000")), 0),
                            ram_size=int(str(cfg.get("ram_size", "0x20000")), 0),
                            polling_interval_ms=poll_req,
                            keep_running=False,
                        )
                        self.rtt_running = False
                        for line in scan.get("logs", []):
                            self.session.on_openocd_log("info" if scan.get("found") else "warn", f"[RTT Scan] {line}")
                        self.rtt_scan_result = {k: v for k, v in scan.items() if k != "logs"}
                        self.hub.push_event({"type": "rtt_channels", **self.rtt_scan_result})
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
                    ok_run, chosen_ms, run_logs = self.session.active_client.ensure_rtt_running(
                        ram_start=ram_start,
                        ram_size=ram_size,
                        polling_interval_ms=poll_req,
                        buffer_size=buf_size,
                        already_running=self.rtt_running,
                        fallback_ram=(fb_start, fb_size),
                        target_fs_hz=sample_rate_hz,
                        frame_bytes=frame_bytes,
                        watch_active=self._is_sampling(),
                    )
                    for line in run_logs:
                        self.session.on_openocd_log("info" if ok_run else "error", f"[RTT] {line}")
                    rtt_warn = getattr(self.session.active_client, "last_rtt_warning", "")
                    if ok_run and rtt_warn:
                        _LOG.warning(rtt_warn)
                        self.hub.push_event({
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
                    self.rtt_running = True
                    self.session.on_openocd_log("info", f"[RTT] polling_interval={chosen_ms}ms (stream ch={ch_num}, buf={buf_size}B)")
                    ok_srv, out_srv = self.session.active_client.start_rtt_server(port=port, channel=ch_num)
                    self.session.on_openocd_log("info" if ok_srv else "error", f"[RTT Server] port={port} ch={ch_num} {out_srv}".strip())
                    if not ok_srv:
                        if not self.has_active_rtt_consumer():
                            self.session.active_client.stop_rtt()
                            self.rtt_running = False
                        return {
                            "type": "stream_status",
                            "running": False,
                            "source": "",
                            "protocol": protocol,
                            "sample_rate_hz": 0,
                            "channels": [],
                            "error": out_srv or f"启动 RTT 数据流端口 {port} 失败",
                        }
                    self.stream_rtt_port = port
            elif rtt_cfg and isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                with self.session.io_lock:
                    rtt_ok, logs = self.session.active_client.configure_rtt(
                        ram_start=int(str(rtt_cfg.get("ram_start", "0x20000000")), 0),
                        ram_size=int(str(rtt_cfg.get("ram_size", "0x20000")), 0),
                        rtt_port=port,
                        channel=int(rtt_cfg.get("channel", 0)),
                        polling_interval_ms=int(rtt_cfg.get("polling_interval_ms", 2)),
                    )
                    for line in logs:
                        self.session.on_openocd_log("info" if rtt_ok else "error", f"[RTT Setup] {line}")
                    if rtt_ok:
                        self.rtt_running = True
                        self.stream_rtt_port = port
                    else:
                        self.session.on_openocd_log("warn", "RTT auto-setup reported an error; still attempting TCP connect.")
            src = self._rtt_cls()(
                host=host,
                port=port,
                protocol=protocol,
                channel_count=0 if auto_channels else len(channels),
                sample_rate_hz=sample_rate_hz,
                t0=self._session_t0,
            )
        elif source_type == "jlink_rtt_tcp":
            src = JLinkRttTcpStreamSource(
                host=str(data.get("host", "127.0.0.1")),
                port=int(data.get("port", 19021)),
                channel=int(data.get("rtt_channel", 1)),
                protocol=protocol,
                channel_count=0 if auto_channels else len(channels),
                sample_rate_hz=sample_rate_hz,
                t0=self._session_t0,
            )
        elif source_type == "jlink_rtt_native":
            client = self.session.active_client
            if not isinstance(client, JLinkDLLClient) or not client.connected:
                return {
                    "type": "stream_status",
                    "running": False,
                    "source": "",
                    "protocol": protocol,
                    "sample_rate_hz": 0,
                    "channels": [],
                    "error": "请先使用 jlink 驱动连接 J-Link 调试器。",
                }
            src = JLinkNativeRTTStreamSource(
                client,
                self.session.io_lock,
                channel=int(data.get("rtt_channel", 1)),
                protocol=protocol,
                channel_count=0 if auto_channels else len(channels),
                sample_rate_hz=sample_rate_hz,
                t0=self._session_t0,
            )
        elif source_type == "dap_rtt_native":
            client = self.session.active_client
            if not isinstance(client, CMSISDAPv2Client) or not client.connected:
                return {
                    "type": "stream_status",
                    "running": False,
                    "source": "",
                    "protocol": protocol,
                    "sample_rate_hz": 0,
                    "channels": [],
                    "error": "请先使用 cmsis_dap_native 驱动连接 CMSIS-DAP v2 探针。",
                }
            rtt_scan_cfg = data.get("rtt_scan_config") if isinstance(data.get("rtt_scan_config"), dict) else data
            ram_start, ram_size = self._resolve_rtt_range(rtt_scan_cfg)
            src = CMSISDAPNativeRTTStreamSource(
                client,
                self.session.io_lock,
                channel=int(data.get("rtt_channel", 1)),
                protocol=protocol,
                channel_count=0 if auto_channels else len(channels),
                sample_rate_hz=sample_rate_hz,
                t0=self._session_t0,
                ram_start=ram_start,
                ram_size=ram_size,
            )
        elif source_type == "serial":
            src = self._serial_cls()(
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

        def on_channels_detected(n: int) -> None:
            if self.active_stream is src:
                self.stream_channels = [f"ch{i + 1}" for i in range(n)]
                self.hub.push_event(self.stream_status_payload())

        def on_stop(reason: str) -> None:
            if self.active_stream is src:
                self.active_stream = None
                self.stream_sample_rate_req = 0.0
                rb_port = self.stream_rtt_port
                self.stream_rtt_port = None
                _LOG.warning("Stream stopped unexpectedly: %s", reason)
                self.hub.push_event({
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
            self.hub.push_event({"type": "stream_diag", "source": "serial" if source_type == "serial" else "rtt", **diag})

        self.stream_gen += 1
        my_stream_gen = self.stream_gen
        self.active_stream = src
        raw_tap_key = "serial" if source_type == "serial" else "rtt_stream"
        ok = src.start(
            on_sample=self.hub.ingest_stream_sample,
            on_text=self.hub.push_rtt_text,
            on_batch=self.hub.ingest_stream_batch,
            on_stop=on_stop,
            on_diag=on_diag,
            on_channels_detected=on_channels_detected if auto_channels else None,
            on_raw=lambda b, k=raw_tap_key: self.hub.tap_raw_rx(k, b),
        )
        if not ok:
            if self.active_stream is src:
                self.active_stream = None
            rb_port = self.stream_rtt_port
            self.stream_rtt_port = None
            if rb_port is not None:
                with self.session.io_lock:
                    if isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                        self.session.active_client.stop_rtt_server(rb_port)
                        if not self.has_active_rtt_consumer():
                            self.session.active_client.stop_rtt()
                            self.rtt_running = False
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
        if my_stream_gen != self.stream_gen:
            src.stop()
            if self.active_stream is src:
                self.active_stream = None
            rb_port = self.stream_rtt_port
            self.stream_rtt_port = None
            if rb_port is not None:
                with self.session.io_lock:
                    if isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                        self.session.active_client.stop_rtt_server(rb_port)
                        if not self.has_active_rtt_consumer():
                            self.session.active_client.stop_rtt()
                            self.rtt_running = False
            return self.stream_status_payload()
        if isinstance(src, (JLinkNativeRTTStreamSource, CMSISDAPNativeRTTStreamSource)):
            self.rtt_running = True
        self.last_stream_cfg = dict(data)
        _LOG.info("Stream started: source=%s protocol=%s fs=%.1f ch=%d", src.name, protocol, sample_rate_hz, len(channels))
        return self.stream_status_payload()

    def stop_stream(self) -> None:
        src = self.active_stream
        self.active_stream = None
        port = self.stream_rtt_port
        self.stream_rtt_port = None
        if src is not None:
            src.stop()
        self.stream_sample_rate_req = 0.0
        if port is not None:
            with self.session.io_lock:
                if isinstance(self.session.active_client, OpenOCDTCLClient) and self.session.active_client.connected:
                    self.session.active_client.stop_rtt_server(port)
                    if not self.has_active_rtt_consumer():
                        self.session.active_client.stop_rtt()
                        self.rtt_running = False
        elif isinstance(src, JLinkNativeRTTStreamSource):
            with self.session.io_lock:
                if isinstance(self.session.active_client, JLinkDLLClient) and self.session.active_client.connected:
                    if not self.has_active_rtt_consumer():
                        self.session.active_client.rtt_stop()
                        self.rtt_running = False
        elif isinstance(src, CMSISDAPNativeRTTStreamSource):
            if not self.has_active_rtt_consumer():
                self.rtt_running = False

    def start_serial(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._activity_lock:
            block_err = self._check_stream_allowed("serial")
            if block_err:
                return {**self.serial_status_payload(), "error": block_err}
            self.stop_serial()
            return self._start_serial_unlocked(data)

    def _start_serial_unlocked(self, data: Dict[str, Any]) -> Dict[str, Any]:
        port = str(data.get("serial_port", "")).strip()
        if not port:
            return {**self.serial_status_payload(), "error": "请选择串口设备。"}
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
        self.hub.serial_dropped_queue = 0
        self.last_serial_stats_emit = 0.0
        with self.hub.queue_lock:
            self.hub.serial_queue.clear()

        src = self._serial_cls()(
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
            self.hub.ingest_serial_sample(ts, vals)

        def on_batch(batch: List[Tuple[float, List[float]]]) -> None:
            if protocol == "raw_text":
                return
            self.hub.ingest_serial_batch(batch)

        def on_diag(diag: Dict[str, Any]) -> None:
            self.hub.push_event({"type": "stream_diag", "source": "serial", **diag, "_serial_gen": my_serial_gen})

        def on_channels_detected(n: int) -> None:
            if self.active_serial is src and protocol != "raw_text":
                self.serial_channels = [f"ch{i + 1}" for i in range(n)]
                self.hub.push_event({**self.serial_status_payload(), "_serial_gen": my_serial_gen})

        def on_stop(reason: str) -> None:
            if self.active_serial is src:
                self.active_serial = None
                self.serial_channels = []
                self.serial_sample_rate_req = 0.0
                _LOG.warning("Serial stopped unexpectedly: port=%s reason=%s", port, reason)
                self.hub.push_event({**self.serial_status_payload(), "error": reason, "_serial_gen": my_serial_gen})

        self.serial_gen += 1
        my_serial_gen = self.serial_gen
        self.active_serial = src
        ok = src.start(
            on_sample=on_sample,
            on_text=self.hub.push_serial_text,
            on_batch=on_batch,
            on_stop=on_stop,
            on_diag=on_diag,
            on_channels_detected=on_channels_detected if auto_channels else None,
            on_raw=lambda b: self.hub.tap_raw_rx("serial", b),
        )
        if not ok:
            if self.active_serial is src:
                self.active_serial = None
            self.serial_channels = []
            self.serial_sample_rate_req = 0.0
            _LOG.warning("Serial start failed: port=%s baud=%d err=%s", port, baudrate, src.last_error)
            return {**self.serial_status_payload(), "error": src.last_error or f"打开串口 {port} 失败"}
        _LOG.info("Serial started: port=%s baud=%d protocol=%s", port, baudrate, protocol)
        return self.serial_status_payload()

    def stop_serial(self) -> None:
        self.serial_gen += 1
        src = self.active_serial
        self.active_serial = None
        self.serial_channels = []
        self.serial_sample_rate_req = 0.0
        if src is not None:
            src.stop()

    def send_raw(self, data: Dict[str, Any]) -> Dict[str, Any]:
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

        written = src_obj.write_bytes(payload)
        self.hub.tap_raw_tx(target, payload, written, time.perf_counter() - self._session_t0)
        return {"type": "raw_sent", "ok": True, "target": target, "bytes": written}

    def restore_after_recover(self, snap_sgen: int, snap_cgen: int) -> bool:
        rtt_restored = False
        if (
            self.stream_gen == snap_sgen
            and self.last_stream_cfg
            and self.last_stream_cfg.get("source", "rtt_tcp") == "rtt_tcp"
        ):
            self.rtt_scan_result = None
            self.rtt_running = False
            st = self.start_stream(dict(self.last_stream_cfg))
            if self.stream_gen != snap_sgen + 1 or self.last_stream_cfg is None:
                self.stop_stream()
                st = self.stream_status_payload()
            self.hub.push_event(st)
            rtt_restored = bool(st.get("running"))
        if (
            self.console_gen == snap_cgen
            and self.last_console_cfg
            and self.active_console is not None
        ):
            cs = self.start_rtt_console(dict(self.last_console_cfg))
            if self.console_gen != snap_cgen + 1 or self.last_console_cfg is None:
                self.stop_rtt_console()
                cs = self.rtt_console_status_payload()
            self.hub.push_event(cs)
        return rtt_restored

    def restore_after_reset(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.last_stream_cfg and self.last_stream_cfg.get("source", "rtt_tcp") in ("rtt_tcp", "jlink_rtt_native", "dap_rtt_native"):
            self.rtt_scan_result = None
            self.rtt_running = False
            out["stream_status"] = self.start_stream(dict(self.last_stream_cfg))
        if self.last_console_cfg and self.active_console is not None:
            out["console_status"] = self.start_rtt_console(dict(self.last_console_cfg))
        return out

    def restore_on_reconnect(
        self,
        saved_stream: Optional[Dict[str, Any]],
        saved_console: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        partial_errs: List[str] = []
        stream_status = self.stream_status_payload()
        if saved_stream:
            stream_status = self.start_stream(saved_stream)
            if not stream_status.get("running"):
                partial_errs.append(stream_status.get("error") or "数据流恢复失败")
        console_status = self.rtt_console_status_payload()
        if saved_console:
            console_status = self.start_rtt_console(saved_console)
            if not console_status.get("running"):
                partial_errs.append(console_status.get("error") or "RTT 终端恢复失败")
        return {
            "stream_status": stream_status,
            "console_status": console_status,
            "errors": partial_errs,
        }
