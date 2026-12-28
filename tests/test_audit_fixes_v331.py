"""v3.3.1 audit regression tests covering C1, H1-H6, M1-M4, and Browser E2E U1."""

from __future__ import annotations

import asyncio
import ctypes
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from backend.drivers.jlink_dll import JLinkDLLClient, discover_jlink_dll
from backend.drivers.jlink_rtt import build_segger_telnet_channel_cmd
from backend.publisher import TelemetryHub, WebSocketPublisher
from backend.recorder import SessionRecorder
from backend.server import CortexScopeServer
from backend.session import OWNERSHIP_AUTO, OWNERSHIP_EXTERNAL, OWNERSHIP_MANAGED, OWNERSHIP_STREAM_ONLY
from tests.test_jlink_rtt_v32 import _FakeJLinkDLL
from tests.test_session_v3 import _FakeTCLServer


class _OldJLinkArmOnlyStub:
    def JLINKARM_RTTERMINAL_Control(self, *_a):
        return 0

    def JLINKARM_RTTERMINAL_Read(self, *_a):
        return 0

    def JLINKARM_RTTERMINAL_Write(self, *_a):
        return 0


class AuditFixesV331Tests(unittest.TestCase):
    def test_c1_replay_isolates_watch_blocks_write_and_restores_live_watch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer()
                try:
                    old_var = [{"name": "speed", "address": "0x20000200", "size": 4, "type": "float", "uid": "old1"}]
                    srv.recorder.start(name="old_rec", metadata={"watch_vars": old_var})
                    srv.hub.ingest_watch(0, 1, 0.0, [(1.0, 0x3F800000)])
                    srv.hub.ingest_watch(0, 1, 0.35, [(2.0, 0x40000000)])
                    rec_path = Path(srv.recorder.stop()["path"])

                    live_var = [{"name": "speed", "address": "0x20000100", "size": 4, "type": "float", "uid": "live1"}]
                    srv._set_watch_sync(live_var)

                    mock_client = MagicMock()
                    mock_client.connected = True
                    mock_client.write_memory.return_value = True
                    mock_client.read_memory.return_value = b"\x00\x00\x80\x3f"
                    srv.active_client = mock_client
                    srv.active_driver_id = "openocd_tcl"

                    st = srv.replayer.start(rec_path, speed=1.0)
                    self.assertTrue(st["running"])

                    # During replay: watch vars are read-only and write_var is blocked!
                    self.assertEqual(srv.sampler.watched_vars[0]["address"], "0x20000200")
                    self.assertEqual(srv.sampler.watched_vars[0]["access"], "read-only")
                    w_blocked = srv._write_var_sync({"address": "0x20000200", "size": 4, "type": "float", "value": 9.0})
                    self.assertFalse(w_blocked["ok"])
                    self.assertIn("离线回放期间禁止写入", w_blocked["error"])
                    mock_client.write_memory.assert_not_called()

                    # Wait for replay to complete and restore live watch
                    deadline = time.perf_counter() + 2.0
                    while srv.replayer.running and time.perf_counter() < deadline:
                        time.sleep(0.02)
                    self.assertFalse(srv.replayer.running)
                    self.assertEqual(srv.sampler.watched_vars[0]["address"], "0x20000100")

                    # Drain events and verify final watch_synced restores live address 0x20000100
                    batch = srv.hub.drain(srv.sampler.watch_gen, srv.streams.serial_gen, srv._session_t0)
                    synced = [e for e in batch["events"] if e.get("type") == "watch_synced"]
                    self.assertGreaterEqual(len(synced), 2)
                    self.assertEqual(synced[0]["vars"][0]["access"], "read-only")
                    self.assertEqual(synced[-1]["vars"][0]["address"], "0x20000100")

                    # Post-replay write targets the restored live address 0x20000100
                    w_ok = srv._write_var_sync({"address": "0x20000100", "size": 4, "type": "float", "value": 1.0})
                    self.assertTrue(w_ok["ok"])
                    self.assertEqual(mock_client.write_memory.call_args[0][0], 0x20000100)
                finally:
                    srv.shutdown()

    def test_h1_jlink_dll_binds_segger_jlink_rtterminal_symbols(self) -> None:
        # Reject DLL exposing only legacy/wrong JLINKARM_RTTERMINAL_* symbols
        c_old = JLinkDLLClient()
        c_old._configure_prototypes(_OldJLinkArmOnlyStub())
        self.assertFalse(c_old._has_rtt)

        # Accept real JLINK_RTTERMINAL_* exports
        fake = _FakeJLinkDLL()
        c_ok = JLinkDLLClient(dll_override=fake)
        self.assertTrue(c_ok.connect())
        self.assertTrue(c_ok.capabilities.rtt)

        # If SEGGER J-Link DLL is installed locally, confirm real CDLL export table binds RTT
        real_path = discover_jlink_dll()
        if real_path:
            c_real = JLinkDLLClient()
            c_real._configure_prototypes(ctypes.CDLL(real_path))
            self.assertTrue(c_real._has_rtt, f"Expected JLINK_RTTERMINAL_* in {real_path}")

        # Verify Native RTT console start+stop properly calls rtt_stop()
        srv = CortexScopeServer()
        try:
            srv.active_client = c_ok
            srv.active_driver_id = "jlink"
            cs = srv.streams.start_rtt_console({"source": "jlink_rtt_native", "channel": 0})
            self.assertTrue(cs["running"])
            self.assertTrue(fake.rtt_started)
            stops_before = fake.rtt_stop_calls
            srv.streams.stop_rtt_console()
            self.assertGreaterEqual(fake.rtt_stop_calls, stops_before + 1)
            self.assertFalse(fake.rtt_started)
        finally:
            srv.shutdown()

    def test_h2_recorder_stop_start_race_never_loses_sink_or_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: Path(tmp), batch_target_samples=16)
            real_open = open
            slow_close = threading.Event()

            class SlowCloseFile:
                def __init__(self, real):
                    self._real = real

                def write(self, data):
                    return self._real.write(data)

                def flush(self):
                    return self._real.flush()

                def close(self):
                    if not slow_close.is_set():
                        slow_close.set()
                        time.sleep(0.15)
                    return self._real.close()

            def fake_open(file, mode="r", *args, **kwargs):
                fh = real_open(file, mode, *args, **kwargs)
                if str(file).endswith(".csrec") and ("wb" in mode or "xb" in mode):
                    return SlowCloseFile(fh)
                return fh

            start_res: dict = {}
            with patch("builtins.open", side_effect=fake_open):
                st1 = rec.start(name="r1")
                self.assertTrue(st1["running"])
                t_stop = threading.Thread(target=rec.stop)
                t_stop.start()
                time.sleep(0.03)
                t_start = threading.Thread(target=lambda: start_res.update(rec.start(name="r2")))
                t_start.start()
                t_stop.join(timeout=2.0)
                t_start.join(timeout=2.0)

            if start_res.get("running"):
                self.assertEqual(len(hub._sinks), 1)
                self.assertIsNotNone(rec._queue)
                rec.stop()
            else:
                self.assertFalse(rec.recording)
                self.assertIn("error", start_res)
                # Starting fresh after stop completes works cleanly
                st3 = rec.start(name="r3")
                self.assertTrue(st3["running"])
                self.assertEqual(len(hub._sinks), 1)
                self.assertIsNotNone(rec._queue)
                rec.stop()

    def test_h3_recorder_locks_watch_and_stream_schema_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer()
                try:
                    var_a = [{"name": "a", "address": "0x20000010", "size": 4, "type": "float"}]
                    var_b = [{"name": "b", "address": "0x20000020", "size": 4, "type": "float"}]
                    self.assertTrue(srv._set_watch_sync(var_a)["ok"])
                    self.assertTrue(srv.recorder.start(name="schema_lock", source="all")["running"])

                    # Identical schema is allowed
                    self.assertTrue(srv._set_watch_sync(var_a)["ok"])
                    # Changing watch variable A -> B is rejected while recording
                    ack_b = srv._set_watch_sync(var_b)
                    self.assertFalse(ack_b["ok"])
                    self.assertIn("锁定", ack_b["error"])
                    self.assertEqual(srv.sampler.watched_vars[0]["name"], "a")

                    # Starting/switching RTT or Serial stream is blocked while recording all
                    st_res = srv._start_stream_sync({"source": "rtt_tcp", "host": "127.0.0.1", "port": 9090, "channels": ["x"]})
                    self.assertFalse(st_res["running"])
                    self.assertIn("锁定", st_res["error"])
                    sr_res = srv._start_serial_sync({"serial_port": "COM99", "baudrate": 115200, "protocol": "raw_text"})
                    self.assertFalse(sr_res["running"])
                    self.assertIn("锁定", sr_res["error"])

                    srv.recorder.stop()
                    # Unlocked after stop
                    self.assertTrue(srv._set_watch_sync(var_b)["ok"])
                finally:
                    srv.shutdown()

    def test_h4_burst_replay_watch_backpressure_zero_drops(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer()
                try:
                    total = 30_000
                    srv.recorder.start(name="watch_burst", source="watch")
                    for i in range(total):
                        srv.hub.ingest_watch(0, 1, i * 0.0001, [(float(i), i)])
                    end_st = srv.recorder.stop()
                    self.assertEqual(end_st["samples_written"], total)
                    # Clear stale samples queued during recording before measuring replay delivery
                    with srv.hub.queue_lock:
                        srv.hub.watch_queue.clear()

                    received = 0
                    stop_drain = threading.Event()

                    def drainer() -> None:
                        nonlocal received
                        while not stop_drain.is_set() or srv.hub.watch_queue:
                            b = srv.hub.drain(srv.sampler.watch_gen, srv.streams.serial_gen, srv._session_t0)
                            received += len(b["watch_batch"])
                            if not b["watch_batch"]:
                                time.sleep(0.005)

                    dt = threading.Thread(target=drainer, daemon=True)
                    dt.start()
                    st = srv.replayer.start(Path(end_st["path"]), speed=0)
                    self.assertTrue(st["running"])
                    deadline = time.perf_counter() + 10.0
                    while srv.replayer.running and time.perf_counter() < deadline:
                        time.sleep(0.02)
                    stop_drain.set()
                    dt.join(timeout=2.0)

                    self.assertFalse(srv.replayer.running)
                    self.assertEqual(srv.replayer.samples_sent, total)
                    self.assertEqual(received, total)
                finally:
                    srv.shutdown()

    def test_h5_and_u1_auto_ownership_checks_managed_port_and_clears_stream_badge(self) -> None:
        fake = _FakeTCLServer(target_state="halted", poll_text="target halted due to undefined")
        self.assertNotEqual(fake.port, 6666)
        srv = CortexScopeServer()
        try:
            # Pretend managed OpenOCD is running on port 6666; connecting auto to fake.port MUST be external!
            with patch.object(type(srv.openocd), "running", new=True):
                srv.openocd._last_tcl_port = 6666
                st = srv._connect_sync("openocd_tcl", "127.0.0.1", fake.port, "", 4000, ownership_mode=OWNERSHIP_AUTO)
                self.assertTrue(st["connected"])
                self.assertEqual(st["ownership_mode"], OWNERSHIP_EXTERNAL)
                srv.session.schedule_target_recovery("openocd_log")
                time.sleep(0.08)
                self.assertFalse(any("resume" in c.lower() for c in fake.commands))
                srv._disconnect_sync(stop_rtt_stream=True)

            # U1: Switching stream_only -> auto while disconnected clears STREAM badge (effective=managed)
            res_s = srv.session.set_ownership_mode(OWNERSHIP_STREAM_ONLY)
            self.assertEqual(res_s["connection_status"]["ownership_mode"], OWNERSHIP_STREAM_ONLY)
            res_a = srv.session.set_ownership_mode(OWNERSHIP_AUTO)
            self.assertEqual(res_a["connection_status"]["ownership_mode"], OWNERSHIP_MANAGED)
        finally:
            srv.shutdown()
            fake.close()

    def test_h6_bidirectional_replay_live_mutex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer()
                try:
                    srv.recorder.start(name="mutex_rec", source="watch")
                    srv.hub.ingest_watch(0, 1, 0.0, [(1.0, 1)])
                    srv.hub.ingest_watch(0, 1, 2.0, [(2.0, 2)])
                    rec_path = Path(srv.recorder.stop()["path"])

                    self.assertTrue(srv.replayer.start(rec_path, speed=1.0)["running"])
                    self.assertFalse(srv.sampler.start_sampling(50))
                    self.assertFalse(srv._start_stream_sync({"source": "rtt_tcp", "host": "127.0.0.1", "port": 9090})["running"])
                    self.assertFalse(srv._start_serial_sync({"serial_port": "COM99", "baudrate": 115200})["running"])
                    rec_err = srv.recorder.start(name="during_replay")
                    self.assertFalse(rec_err["running"])
                    self.assertIn("回放", rec_err["error"])
                    srv.replayer.stop()
                finally:
                    srv.shutdown()

    def test_m1_1x_replay_honors_multi_second_gap_and_is_interruptible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer()
                try:
                    # 0.45s gap must take ~0.45s at 1x (previously clamped to ~0.10s!)
                    srv.recorder.start(name="gap_045", source="watch")
                    srv.hub.ingest_watch(0, 1, 0.0, [(1.0, 1)])
                    srv.hub.ingest_watch(0, 1, 0.45, [(2.0, 2)])
                    p1 = Path(srv.recorder.stop()["path"])

                    t0 = time.perf_counter()
                    srv.replayer.start(p1, speed=1.0)
                    deadline = time.perf_counter() + 2.0
                    while srv.replayer.running and time.perf_counter() < deadline:
                        time.sleep(0.01)
                    elapsed = time.perf_counter() - t0
                    self.assertGreaterEqual(elapsed, 0.38)

                    # 5.0s gap must stop promptly on user cancel
                    srv.recorder.start(name="gap_5", source="watch")
                    srv.hub.ingest_watch(0, 1, 0.0, [(1.0, 1)])
                    srv.hub.ingest_watch(0, 1, 5.0, [(2.0, 2)])
                    p2 = Path(srv.recorder.stop()["path"])
                    srv.replayer.start(p2, speed=1.0)
                    time.sleep(0.1)
                    ts0 = time.perf_counter()
                    srv.replayer.stop()
                    self.assertLess(time.perf_counter() - ts0, 0.5)
                finally:
                    srv.shutdown()

    def test_m2_stream_only_reconnect_and_openocd_launch_never_spawn_openocd(self) -> None:
        srv = CortexScopeServer()
        try:
            srv.session.set_ownership_mode(OWNERSHIP_STREAM_ONLY)
            with patch.object(srv.openocd, "start") as mock_start:
                res_launch, _had = srv.session.openocd_launch({"interface": "cmsis-dap", "target": "stm32f4x", "speed_khz": 4000})
                self.assertFalse(res_launch["running"])
                self.assertIn("仅数据流模式", res_launch["error"])

                res_rec = srv.session.reconnect_all({
                    "ocd": {"interface": "cmsis-dap", "target": "stm32f4x", "speed_khz": 4000},
                    "conn": {"driver": "openocd_tcl", "host": "127.0.0.1", "port": 6666},
                })
                self.assertFalse(res_rec["ok"])
                self.assertIn("仅数据流模式", res_rec["error"])
                mock_start.assert_not_called()
        finally:
            srv.shutdown()

    def test_m3_slow_ws_client_closed_on_timeout(self) -> None:
        pub = WebSocketPublisher(send_timeout_s=0.08)
        closed = False

        class HungWS:
            async def send(self, _data):
                await asyncio.sleep(5.0)

            async def close(self, code=1000, reason=""):
                nonlocal closed
                closed = True

        async def _run():
            ws = HungWS()
            pub.clients.add(ws)  # type: ignore[arg-type]
            await pub.broadcast_json({"type": "notice", "message": "ping"})
            await asyncio.sleep(0.05)
            return ws

        ws = asyncio.run(_run())
        self.assertNotIn(ws, pub.clients)
        self.assertTrue(closed, "Timed-out WebSocket client was discarded without closing")

    def test_m4_jlink_tcp_console_19021_connects_ch0(self) -> None:
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        port = srv_sock.getsockname()[1]
        got_cmd = bytearray()

        def fake_19021() -> None:
            try:
                conn, _ = srv_sock.accept()
                with conn:
                    got_cmd.extend(conn.recv(128))
                    conn.sendall(b"Hello J-Link Ch0\r\n")
                    time.sleep(0.08)
            finally:
                srv_sock.close()

        t = threading.Thread(target=fake_19021, daemon=True)
        t.start()
        srv = CortexScopeServer()
        try:
            srv.session.set_ownership_mode(OWNERSHIP_STREAM_ONLY)
            cs = srv.streams.start_rtt_console({
                "source": "jlink_rtt_tcp",
                "host": "127.0.0.1",
                "port": port,
                "channel": 0,
            })
            self.assertTrue(cs["running"])
            deadline = time.perf_counter() + 1.5
            while not srv.hub.rtt_text_queue and time.perf_counter() < deadline:
                time.sleep(0.02)
            self.assertEqual(bytes(got_cmd), build_segger_telnet_channel_cmd(0))
            self.assertIn("Hello J-Link Ch0", "".join(srv.hub.rtt_text_queue))
        finally:
            srv.shutdown()
            t.join(timeout=1.0)

    def test_index_html_has_no_stray_text_before_header(self) -> None:
        from html.parser import HTMLParser

        html_text = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")

        class _HeadCheck(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.in_title = False
                self.seen_header = False
                self.title_text = ""
                self.stray_before_header: list[str] = []

            def handle_starttag(self, tag: str, attrs) -> None:
                if tag == "title":
                    self.in_title = True
                elif tag == "header":
                    self.seen_header = True

            def handle_endtag(self, tag: str) -> None:
                if tag == "title":
                    self.in_title = False

            def handle_data(self, data: str) -> None:
                if self.in_title:
                    self.title_text += data
                elif not self.seen_header and data.strip():
                    self.stray_before_header.append(data.strip())

        checker = _HeadCheck()
        checker.feed(html_text)
        self.assertTrue(checker.title_text.startswith("CortexScope Studio v"))
        self.assertEqual(
            checker.stray_before_header,
            [],
            f"Stray text before <header> shifts WinChrome titlebar alignment: {checker.stray_before_header}",
        )


if __name__ == "__main__":
    unittest.main()
