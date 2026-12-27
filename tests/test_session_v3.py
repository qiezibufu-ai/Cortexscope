"""Phase 1 (v3.0.0) session engine, ownership mode, and decoupled publisher tests."""

from __future__ import annotations

import asyncio
import socket
import struct
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.drivers.rtt_stream import JUSTFLOAT_TAIL
from backend.publisher import TelemetryHub, WebSocketPublisher
from backend.server import CortexScopeServer
from backend.session import (
    OWNERSHIP_EXTERNAL,
    OWNERSHIP_MANAGED,
    OWNERSHIP_STREAM_ONLY,
    STATE_DISCONNECTED,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeTCLServer:
    """Minimal loopback OpenOCD TCL server recording every command received."""

    def __init__(self, target_state: str = "running", poll_text: str = "target state: running"):
        self.target_state = target_state
        self.poll_text = poll_text
        self.commands: list[str] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.1)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True, name="FakeTCL-Accept")
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._serve_client, args=(conn,), daemon=True)
            t.start()

    def _serve_client(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            conn.settimeout(0.2)
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf.extend(chunk)
                while b"\x1a" in buf:
                    idx = buf.find(b"\x1a")
                    cmd = bytes(buf[:idx]).decode("utf-8", errors="ignore")
                    del buf[: idx + 1]
                    with self._lock:
                        self.commands.append(cmd)
                    resp = self._reply(cmd)
                    conn.sendall(resp.encode("utf-8") + b"\x1a")
        except OSError:
            pass
        finally:
            conn.close()

    def _reply(self, cmd: str) -> str:
        low = cmd.lower()
        if "version" in low:
            return "Open On-Chip Debugger 0.12.0"
        if "curstate" in low:
            return f"0|{self.target_state}"
        if "capture { poll }" in low:
            return f"0|{self.poll_text}"
        if "adapter speed" in low:
            return "0|4000"
        if "read_memory" in low:
            return "0|0x12345678"
        if "reset run" in low or "resume" in low:
            self.target_state = "running"
            return "0|ok"
        return "0|ok"

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)


class SessionV3Tests(unittest.TestCase):
    def test_100_connect_disconnect_cycles_no_thread_leak(self) -> None:
        fake = _FakeTCLServer(target_state="running")
        srv = CortexScopeServer()
        try:
            baseline_threads = threading.active_count()
            for _ in range(100):
                st = srv._connect_sync("openocd_tcl", "127.0.0.1", fake.port, "", 4000)
                self.assertTrue(st["connected"])
                self.assertEqual(st["ownership_mode"], OWNERSHIP_EXTERNAL)
                srv._disconnect_sync(stop_rtt_stream=True)
                self.assertEqual(srv.session.session_state, STATE_DISCONNECTED)
                self.assertIsNone(srv.active_client)
            time.sleep(0.05)
            self.assertLessEqual(threading.active_count() - baseline_threads, 1)
        finally:
            srv.shutdown()
            fake.close()

    def test_external_mode_never_resumes_or_alters_speed_on_ide_breakpoint(self) -> None:
        fake = _FakeTCLServer(
            target_state="halted",
            poll_text="target halted due to undefined, current mode: Thread",
        )
        srv = CortexScopeServer()
        try:
            st = srv._connect_sync("openocd_tcl", "127.0.0.1", fake.port, "", 4000, ownership_mode="auto")
            self.assertTrue(st["connected"])
            self.assertEqual(st["ownership_mode"], OWNERSHIP_EXTERNAL)
            self.assertEqual(st["target_state"], "halted")

            # Verify no resume, reset, arp_examine, or adapter speed mutation was sent!
            for cmd in fake.commands:
                low = cmd.lower()
                self.assertNotIn("resume", low, f"External mode sent resume: {cmd}")
                self.assertNotIn("adapter speed", low, f"External mode altered SWD speed: {cmd}")
                self.assertNotIn("arp_examine", low, f"External mode called arp_examine: {cmd}")
                self.assertNotIn("reset run", low, f"External mode reset target: {cmd}")

            # Reset/resume RPCs must be cleanly refused
            r_rst = srv._reset_target_sync()
            r_res = srv._resume_target_sync()
            self.assertFalse(r_rst["ok"])
            self.assertIn("外部共存模式", r_rst["error"])
            self.assertFalse(r_res["ok"])
            self.assertIn("外部共存模式", r_res["error"])

            # Recovery trigger must NOT spawn recovery thread or resume target
            srv.session.schedule_target_recovery("openocd_log")
            time.sleep(0.1)
            self.assertFalse(any("resume" in c.lower() for c in fake.commands))

            # reconnect_all must NOT launch managed OpenOCD
            with patch.object(srv.openocd, "start") as mock_start:
                rec = srv._reconnect_all_sync({
                    "ocd": {"interface": "cmsis-dap", "target": "stm32f4x", "speed_khz": 4000},
                    "conn": {"driver": "openocd_tcl", "host": "127.0.0.1", "port": fake.port},
                })
                mock_start.assert_not_called()
            self.assertTrue(rec["ok"])
            self.assertEqual(rec["connection_status"]["ownership_mode"], OWNERSHIP_EXTERNAL)
        finally:
            srv.shutdown()
            fake.close()

    def test_stream_only_mode_blocks_swd_but_allows_rtt_tcp(self) -> None:
        srv = CortexScopeServer()
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        tcp_port = srv_sock.getsockname()[1]
        stop_ev = threading.Event()

        def stream_once() -> None:
            try:
                conn, _ = srv_sock.accept()
                with conn:
                    while not stop_ev.is_set():
                        conn.sendall(struct.pack("<2f", 1.25, -2.5) + JUSTFLOAT_TAIL)
                        time.sleep(0.02)
            except OSError:
                pass
            finally:
                srv_sock.close()

        t = threading.Thread(target=stream_once, daemon=True)
        t.start()
        try:
            res = srv.session.set_ownership_mode(OWNERSHIP_STREAM_ONLY)
            self.assertTrue(res["ok"])
            self.assertEqual(res["connection_status"]["ownership_mode"], OWNERSHIP_STREAM_ONLY)

            conn_res = srv._connect_sync("openocd_tcl", "127.0.0.1", 6666, "", 4000)
            self.assertFalse(conn_res["connected"])
            self.assertIn("仅数据流模式", conn_res["error"])

            w_res = srv._write_var_sync({"address": "0x20000000", "size": 4, "type": "float", "value": 1.0})
            self.assertFalse(w_res["ok"])
            self.assertIn("仅数据流模式", w_res["error"])

            st = srv._start_stream_sync({
                "source": "rtt_tcp",
                "host": "127.0.0.1",
                "port": tcp_port,
                "protocol": "justfloat",
                "channels": ["ia", "ib"],
            })
            self.assertTrue(st["running"])
            time.sleep(0.08)
            self.assertGreater(len(srv.hub.stream_queue), 0)
        finally:
            stop_ev.set()
            srv.shutdown()
            t.join(timeout=1.0)

    def test_telemetry_hub_sink_receives_all_with_zero_ws_clients(self) -> None:
        hub = TelemetryHub()
        got_watch = []
        got_stream = []

        class RecorderSink:
            def on_watch(self, ts, row):
                got_watch.append((ts, row))

            def on_stream_batch(self, source, batch):
                got_stream.append((source, len(batch)))

        sink = RecorderSink()
        hub.add_sink(sink)
        hub.ingest_watch(1, 2, 0.01, [(1.0, 0x3F800000), (2.0, 0x40000000)])
        hub.ingest_stream_batch([(0.02, [1.0, 2.0]), (0.03, [3.0, 4.0])])
        hub.ingest_serial_batch([(0.04, [5.0])])

        self.assertEqual(len(got_watch), 1)
        self.assertEqual(got_stream, [("rtt", 2), ("serial", 1)])

        # Failing sink must never crash acquisition
        class BrokenSink:
            def on_watch(self, ts, row):
                raise RuntimeError("boom")

            def on_stream_batch(self, source, batch):
                raise RuntimeError("boom")

        hub.add_sink(BrokenSink())
        hub.ingest_stream_sample(0.05, [9.0])
        self.assertEqual(got_stream[-1], ("rtt", 1))

    def test_publisher_isolates_slow_client_from_healthy_client(self) -> None:
        pub = WebSocketPublisher(send_timeout_s=0.12)
        fast_msgs: list = []

        class FastWS:
            async def send(self, data):
                fast_msgs.append(data)

        class HungWS:
            async def send(self, data):
                await asyncio.sleep(5.0)

        async def _run():
            fast = FastWS()
            hung = HungWS()
            pub.clients.add(fast)  # type: ignore[arg-type]
            pub.clients.add(hung)  # type: ignore[arg-type]
            t0 = time.perf_counter()
            await pub.broadcast_json({"type": "notice", "message": "hi"})
            await pub.broadcast_bytes(b"\xC5\x02\x00\x00")
            elapsed = time.perf_counter() - t0
            return elapsed, fast, hung

        elapsed, fast, hung = asyncio.run(_run())
        self.assertLess(elapsed, 0.8)
        self.assertEqual(len(fast_msgs), 2)
        self.assertIn(fast, pub.clients)
        self.assertNotIn(hung, pub.clients)

    def test_concurrent_lifecycle_operations_serialized(self) -> None:
        fake = _FakeTCLServer(target_state="running")
        srv = CortexScopeServer()
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                for _ in range(10):
                    if idx % 2 == 0:
                        srv._connect_sync("openocd_tcl", "127.0.0.1", fake.port, "", 4000, ownership_mode=OWNERSHIP_MANAGED)
                    else:
                        srv._disconnect_sync(stop_rtt_stream=False)
            except Exception as exc:
                errors.append(exc)

        try:
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
            self.assertEqual(errors, [])
            srv._disconnect_sync(stop_rtt_stream=True)
            self.assertEqual(srv.session.session_state, STATE_DISCONNECTED)
        finally:
            srv.shutdown()
            fake.close()

    def test_server_py_modular_line_budget(self) -> None:
        lines = (REPO_ROOT / "backend" / "server.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 800, f"backend/server.py grew to {len(lines)} lines")


if __name__ == "__main__":
    unittest.main()
