"""Async WebSocket server + dedicated blocking-I/O worker + 60Hz binary batch flusher."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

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
from backend.elf_parser import ELFDwarfParser
from backend.memory_packer import MemoryBlock, MemoryPacker, WatchItemSpec
from backend.openocd_launcher import OpenOCDLauncher, discover_openocd, list_stm32_targets
from backend.protocol import encode_stream_batch, encode_watch_batch
from backend.svd_parser import SVDParser, discover_svd_files

WORKSPACE_DIR = Path.home() / ".cortexscope" / "workspaces"


class CortexScopeServer:
    """Core backend orchestrator serving one or more WebSocket UI connections."""

    def __init__(self, flush_interval_s: float = 0.016):
        self.flush_interval_s = flush_interval_s
        self.packer = MemoryPacker(max_gap=16, max_block_size=256, align_ram=True)

        self._io_lock = threading.Lock()
        self.active_client: Optional[BaseDebuggerClient] = None
        self.active_driver_id: str = ""
        self.active_mode_label: str = "Disconnected"

        self.watched_vars: List[Dict[str, Any]] = []
        self.packed_blocks: List[MemoryBlock] = []
        self.watch_specs: List[WatchItemSpec] = []

        self.sample_rate_hz: int = 50
        self.is_sampling: bool = False
        self._sample_stop_event = threading.Event()
        self._sample_thread: Optional[threading.Thread] = None
        self._sample_t0: float = time.perf_counter()

        self._watch_queue: Deque[Tuple[float, List[Tuple[float, int]]]] = deque(maxlen=20000)
        self._stream_queue: Deque[Tuple[float, List[float]]] = deque(maxlen=200000)
        self._rtt_text_queue: Deque[str] = deque(maxlen=2000)
        self._event_queue: Deque[Dict[str, Any]] = deque(maxlen=1000)
        self._queue_lock = threading.Lock()

        self._watch_seq = 0
        self._stream_seq = 0

        self.active_stream: Optional[BaseStreamSource] = None
        self.stream_channels: List[str] = []
        self.stream_protocol: str = "justfloat"

        self.openocd = OpenOCDLauncher(on_log=self._on_openocd_log)
        self._clients: set[ServerConnection] = set()
        self._flusher_task: Optional[asyncio.Task[None]] = None

    def _on_openocd_log(self, level: str, text: str) -> None:
        with self._queue_lock:
            self._event_queue.append({"type": "openocd_log", "level": level, "text": text})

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
        self._clients.add(websocket)
        if self._flusher_task is None or self._flusher_task.done():
            self._flusher_task = asyncio.create_task(self._flusher_loop())

        # Immediately share current debugger/stream status with freshly attached UI
        await self._send_json(websocket, self._connection_status_payload())
        await self._send_json(websocket, self._stream_status_payload())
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
                await self._dispatch(websocket, data)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self._clients.discard(websocket)

    @staticmethod
    async def _send_json(ws: ServerConnection, payload: Dict[str, Any]) -> None:
        await ws.send(json.dumps(payload))

    def _connection_status_payload(self) -> Dict[str, Any]:
        connected = bool(self.active_client and self.active_client.connected)
        caps = self.active_client.capabilities.to_dict() if self.active_client else {"live_write": False, "rtt": False, "registers": False}
        return {
            "type": "connection_status",
            "connected": connected,
            "driver": self.active_driver_id if connected else "",
            "mode": self.active_mode_label if connected else "Disconnected",
            "capabilities": caps,
        }

    def _stream_status_payload(self) -> Dict[str, Any]:
        running = bool(self.active_stream and self.active_stream.running)
        return {
            "type": "stream_status",
            "running": running,
            "source": self.active_stream.name if running and self.active_stream else "",
            "protocol": self.stream_protocol,
            "channels": [
                {"chId": f"ST{i + 1}", "name": name}
                for i, name in enumerate(self.stream_channels)
            ] if running else [],
        }

    async def _flusher_loop(self) -> None:
        """Flush queued watch samples, high-speed stream samples, and async logs at ~60 Hz."""
        while self._clients:
            watch_batch: List[Tuple[float, List[Tuple[float, int]]]] = []
            stream_batch: List[Tuple[float, List[float]]] = []
            rtt_chunks: List[str] = []
            events: List[Dict[str, Any]] = []

            with self._queue_lock:
                if self._watch_queue:
                    while self._watch_queue and len(watch_batch) < 512:
                        watch_batch.append(self._watch_queue.popleft())
                if self._stream_queue:
                    while self._stream_queue and len(stream_batch) < 4096:
                        stream_batch.append(self._stream_queue.popleft())
                if self._rtt_text_queue:
                    while self._rtt_text_queue:
                        rtt_chunks.append(self._rtt_text_queue.popleft())
                if self._event_queue:
                    while self._event_queue:
                        events.append(self._event_queue.popleft())

            if watch_batch and self.watched_vars:
                self._watch_seq += 1
                frame = encode_watch_batch(self._watch_seq, len(self.watched_vars), watch_batch)
                await self.broadcast_bytes(frame)

            if stream_batch and self.stream_channels:
                self._stream_seq += 1
                frame = encode_stream_batch(self._stream_seq, len(self.stream_channels), stream_batch)
                await self.broadcast_bytes(frame)

            if rtt_chunks:
                await self.broadcast_json({"type": "rtt_text", "text": "".join(rtt_chunks)})

            for ev in events:
                await self.broadcast_json(ev)

            await asyncio.sleep(self.flush_interval_s)

    async def _dispatch(self, ws: ServerConnection, data: Dict[str, Any]) -> None:
        cmd = data.get("cmd")
        loop = asyncio.get_running_loop()

        if cmd == "get_env":
            ocd = discover_openocd()
            payload = await loop.run_in_executor(None, lambda: {
                "type": "env_info",
                "openocd_path": ocd,
                "stm32_targets": list_stm32_targets(ocd),
                "svd_files": discover_svd_files(),
                "serial_ports": list_serial_ports(),
                "jlink_dll": discover_jlink_dll(),
            })
            await self._send_json(ws, payload)

        elif cmd == "openocd_launch":
            res = await loop.run_in_executor(None, lambda: self.openocd.start(
                interface=str(data.get("interface", "cmsis-dap")),
                target=str(data.get("target", "stm32f4x")),
                speed_khz=int(data.get("speed_khz", 4000)),
                tcl_port=int(data.get("tcl_port", 6666)),
                telnet_port=int(data.get("telnet_port", 4444)),
                gdb_port=int(data.get("gdb_port", 3333)),
                enable_rtt=bool(data.get("enable_rtt", False)),
                rtt_port=int(data.get("rtt_port", 9090)),
                rtt_ram_start=str(data.get("rtt_ram_start", "0x20000000")),
                rtt_ram_size=str(data.get("rtt_ram_size", "0x20000")),
                rtt_channel=int(data.get("rtt_channel", 0)),
            ))
            await self.broadcast_json({"type": "openocd_status", **res})

        elif cmd == "openocd_stop":
            await loop.run_in_executor(None, self.openocd.stop)
            await self.broadcast_json({"type": "openocd_status", "running": False})

        elif cmd == "connect_debugger":
            driver = str(data.get("driver", "openocd_tcl"))
            host = str(data.get("host", "127.0.0.1"))
            port = int(data.get("port", 6666))
            device = str(data.get("device", "STM32F407VG"))
            speed_khz = int(data.get("speed_khz", 4000))

            status = await loop.run_in_executor(None, self._connect_sync, driver, host, port, device, speed_khz)
            await self.broadcast_json(status)

        elif cmd == "disconnect_debugger":
            await loop.run_in_executor(None, self._disconnect_sync)
            await self.broadcast_json(self._connection_status_payload())
            await self.broadcast_json({"type": "sampling_status", "running": False})

        elif cmd == "set_watch":
            vars_list = list(data.get("vars", []))
            with self._io_lock:
                self.watched_vars = vars_list
                self.packed_blocks, self.watch_specs = self.packer.pack_watch_items(vars_list)
                mmio_count = sum(1 for b in self.packed_blocks if b.is_mmio)
            with self._queue_lock:
                self._watch_queue.clear()
            await self._send_json(ws, {
                "type": "watch_ack",
                "count": len(self.watched_vars),
                "blocks": len(self.packed_blocks),
                "mmio_blocks": mmio_count,
            })

        elif cmd == "start_sampling":
            rate = max(1, min(1000, int(data.get("rate", 50))))
            self._start_sampling(rate)
            await self.broadcast_json({"type": "sampling_status", "running": True, "rate": rate})

        elif cmd == "stop_sampling":
            await loop.run_in_executor(None, self._stop_sampling)
            await self.broadcast_json({"type": "sampling_status", "running": False})

        elif cmd == "write_var":
            res = await loop.run_in_executor(None, self._write_var_sync, data)
            await self._send_json(ws, res)

        elif cmd == "read_registers":
            regs, warning = await loop.run_in_executor(None, self._read_registers_sync)
            payload: Dict[str, Any] = {"type": "cpu_registers", "registers": regs}
            if warning:
                payload["warning"] = warning
            await self._send_json(ws, payload)

        elif cmd == "start_stream":
            status = await loop.run_in_executor(None, self._start_stream_sync, data)
            await self.broadcast_json(status)

        elif cmd == "stop_stream":
            await loop.run_in_executor(None, self._stop_stream_sync)
            await self.broadcast_json(self._stream_status_payload())

        elif cmd == "parse_elf":
            await self._handle_parse_elf(ws, data, loop)

        elif cmd == "parse_svd":
            path = str(data.get("path", ""))
            try:
                parsed = await loop.run_in_executor(None, lambda: SVDParser(path).parse())
                await self._send_json(ws, {"type": "svd_peripherals", **parsed})
            except Exception as exc:
                await self._send_json(ws, {"type": "error", "scope": "svd", "message": f"SVD parse failed: {exc}"})

        elif cmd == "save_workspace":
            name = str(data.get("name", "default")).strip() or "default"
            safe_name = "".join(c for c in name if c.isalnum() or c in ("-", "_", ".")) or "default"
            WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
            out_path = WORKSPACE_DIR / f"{safe_name}.json"
            out_path.write_text(json.dumps(data.get("payload", {}), indent=2, ensure_ascii=False), encoding="utf-8")
            await self._send_json(ws, {"type": "workspace_saved", "name": safe_name, "path": str(out_path)})

        elif cmd == "load_workspace":
            name = str(data.get("name", "default")).strip() or "default"
            safe_name = "".join(c for c in name if c.isalnum() or c in ("-", "_", ".")) or "default"
            target_path = WORKSPACE_DIR / f"{safe_name}.json"
            if target_path.is_file():
                payload_obj = json.loads(target_path.read_text(encoding="utf-8"))
                await self._send_json(ws, {"type": "workspace_data", "name": safe_name, "payload": payload_obj})
            else:
                await self._send_json(ws, {"type": "error", "scope": "workspace", "message": f"Workspace '{safe_name}' not found."})

        else:
            await self._send_json(ws, {"type": "error", "scope": "rpc", "message": f"Unknown command: {cmd}"})

    async def _handle_parse_elf(self, ws: ServerConnection, data: Dict[str, Any], loop: asyncio.AbstractEventLoop) -> None:
        path = str(data.get("path", ""))
        b64data = str(data.get("b64data", ""))
        filename = str(data.get("filename", "firmware.elf"))
        try:
            if b64data:
                raw = base64.b64decode(b64data)
                meta = await loop.run_in_executor(None, lambda: ELFDwarfParser(raw).parse_with_metadata())
                source = filename
            elif path:
                meta = await loop.run_in_executor(None, lambda: ELFDwarfParser(path).parse_with_metadata())
                source = path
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
                    "error": f"Unknown driver: {driver}",
                    "capabilities": {"live_write": False, "rtt": False, "registers": False},
                }

            ok = client.connect()
            if ok:
                self.active_client = client
                self.active_driver_id = driver
                self.active_mode_label = label
                return self._connection_status_payload()

            self.active_driver_id = ""
            self.active_mode_label = "Disconnected"
            return {
                "type": "connection_status",
                "connected": False,
                "driver": driver,
                "mode": "Disconnected",
                "error": client.last_error or "Connection failed.",
                "capabilities": {"live_write": False, "rtt": False, "registers": False},
            }

    def _disconnect_sync(self) -> None:
        self._stop_sampling()
        with self._io_lock:
            if self.active_client is not None:
                self.active_client.close()
                self.active_client = None
            self.active_driver_id = ""
            self.active_mode_label = "Disconnected"

    def _start_sampling(self, rate_hz: int) -> None:
        self._stop_sampling()
        self.sample_rate_hz = rate_hz
        self._sample_stop_event.clear()
        self._sample_t0 = time.perf_counter()
        self.is_sampling = True
        self._sample_thread = threading.Thread(
            target=self._sampling_worker,
            daemon=True,
            name="CortexScope-SWD-Sampler",
        )
        self._sample_thread.start()

    def _stop_sampling(self) -> None:
        self.is_sampling = False
        self._sample_stop_event.set()
        if self._sample_thread is not None and self._sample_thread.is_alive():
            self._sample_thread.join(timeout=1.5)
        self._sample_thread = None

    def _sampling_worker(self) -> None:
        period = 1.0 / self.sample_rate_hz
        next_tick = time.perf_counter()
        while not self._sample_stop_event.is_set():
            with self._io_lock:
                client = self.active_client
                blocks = list(self.packed_blocks)
                count = len(self.watched_vars)
                if client is None or not client.connected:
                    break
                if blocks and count > 0:
                    row = client.read_memory_blocks(blocks, count)
                    ts = time.perf_counter() - self._sample_t0
                    with self._queue_lock:
                        self._watch_queue.append((ts, row))
                if not client.connected:
                    with self._queue_lock:
                        self._event_queue.append(self._connection_status_payload())
                        self._event_queue.append({"type": "sampling_status", "running": False})
                    break

            next_tick += period
            delay = next_tick - time.perf_counter()
            if delay > 0:
                self._sample_stop_event.wait(delay)
            else:
                # Re-sync schedule if target SWD read took longer than requested period
                next_tick = time.perf_counter()

        self.is_sampling = False

    def _write_var_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        addr_raw = data.get("address", 0)
        addr = int(addr_raw, 0) if isinstance(addr_raw, str) else int(addr_raw)
        size = int(data.get("size", 4))
        var_type = str(data.get("type", "float"))
        value = float(data.get("value", 0.0))
        bit_offset = data.get("bitOffset")
        bit_size = data.get("bitSize")

        with self._io_lock:
            client = self.active_client
            if client is None or not client.connected:
                return {"type": "write_ack", "ok": False, "address": f"0x{addr:08X}", "error": "Debugger not connected."}

            if bit_offset is not None and bit_size is not None:
                existing = client.read_memory(addr, size)
                if len(existing) < size:
                    return {"type": "write_ack", "ok": False, "address": f"0x{addr:08X}", "error": "Read-modify-write failed: could not read register."}
                payload = MemoryPacker.apply_bitfield_write(existing, int(round(value)), int(bit_offset), int(bit_size))
            else:
                payload = MemoryPacker.pack_value(value, size, var_type)

            ok = client.write_memory(addr, payload)
            if not ok:
                return {"type": "write_ack", "ok": False, "address": f"0x{addr:08X}", "error": client.last_error or "Write failed."}

            # Immediate readback verification
            rb = client.read_memory(addr, len(payload))
            if len(rb) == len(payload):
                rb_val, rb_raw = MemoryPacker.unpack_variable(
                    rb, 0, size, var_type,
                    int(bit_offset) if bit_offset is not None else None,
                    int(bit_size) if bit_size is not None else None,
                )
                return {
                    "type": "write_ack",
                    "ok": True,
                    "address": f"0x{addr:08X}",
                    "readback_value": None if math.isnan(rb_val) else rb_val,
                    "readback_raw": f"0x{rb_raw:0{size * 2}X}",
                }
            return {"type": "write_ack", "ok": True, "address": f"0x{addr:08X}"}

    def _read_registers_sync(self) -> Tuple[Dict[str, str], str]:
        with self._io_lock:
            client = self.active_client
            if client is None or not client.connected:
                return {}, "Debugger not connected."
            if not client.capabilities.registers:
                return {}, f"{client.name} does not support live CPU register reads."
            return client.read_registers(), ""

    def _start_stream_sync(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self._stop_stream_sync()
        source_type = str(data.get("source", "rtt_tcp"))
        protocol = str(data.get("protocol", "justfloat"))
        channels = list(data.get("channels") or [])
        if not channels:
            channels = [f"CH{i + 1}" for i in range(6)]

        self.stream_protocol = protocol
        self.stream_channels = channels
        with self._queue_lock:
            self._stream_queue.clear()

        src: BaseStreamSource
        if source_type == "rtt_tcp":
            host = str(data.get("host", "127.0.0.1"))
            port = int(data.get("port", 9090))
            rtt_cfg = data.get("rtt_auto_config")
            if rtt_cfg and isinstance(self.active_client, OpenOCDTCLClient) and self.active_client.connected:
                with self._io_lock:
                    logs = self.active_client.configure_rtt(
                        ram_start=int(str(rtt_cfg.get("ram_start", "0x20000000")), 0),
                        ram_size=int(str(rtt_cfg.get("ram_size", "0x20000")), 0),
                        rtt_port=port,
                        channel=int(rtt_cfg.get("channel", 0)),
                    )
                    for line in logs:
                        self._on_openocd_log("info", f"[RTT Setup] {line}")
            src = RTTStreamSource(host=host, port=port, protocol=protocol, channel_count=len(channels))
        elif source_type == "serial":
            src = SerialStreamSource(
                port=str(data.get("serial_port", "")),
                baudrate=int(data.get("baudrate", 921600)),
                protocol=protocol,
                channel_count=len(channels),
            )
        else:
            return {"type": "stream_status", "running": False, "source": "", "protocol": protocol, "channels": [], "error": f"Unknown stream source: {source_type}"}

        def on_sample(ts: float, vals: List[float]) -> None:
            with self._queue_lock:
                self._stream_queue.append((ts, vals))

        def on_text(txt: str) -> None:
            with self._queue_lock:
                self._rtt_text_queue.append(txt)

        ok = src.start(on_sample=on_sample, on_text=on_text)
        if not ok:
            return {
                "type": "stream_status",
                "running": False,
                "source": "",
                "protocol": protocol,
                "channels": [],
                "error": src.last_error or "Failed to start stream.",
            }
        self.active_stream = src
        return self._stream_status_payload()

    def _stop_stream_sync(self) -> None:
        if self.active_stream is not None:
            self.active_stream.stop()
            self.active_stream = None

    def shutdown(self) -> None:
        self._stop_stream_sync()
        self._disconnect_sync()
        self.openocd.stop()
