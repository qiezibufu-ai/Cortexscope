"""Phase 2 (v3.1.0) `.csrec` chunked binary disk recording & CRC32 replay tests."""

from __future__ import annotations

import asyncio
import errno
import json
import math
import tempfile
import threading
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

import websockets

from backend.protocol import FRAME_TYPE_STREAM, decode_frame
from backend.publisher import TelemetryHub
from backend.recorder import CHUNK_RTT, CHUNK_SERIAL, CHUNK_WATCH, SessionRecorder
from backend.replay import (
    decode_stream_payload,
    decode_watch_payload,
    inspect_recording,
    iter_recording_chunks,
)
from backend.server import CortexScopeServer


class RecorderV31Tests(unittest.TestCase):
    def test_csrec_roundtrip_watch_rtt_serial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: Path(tmp), batch_target_samples=16)
            st = rec.start(name="mixed_session", metadata={"rtt_channels": ["ia", "ib"], "serial_channels": ["vbus"]})
            self.assertTrue(st["running"])

            hub.ingest_watch(1, 2, 0.001, [(3.5, 0x40600000), (math.nan, 0x7FC00000)])
            hub.ingest_watch(1, 2, 0.002, [(0.0, 0), (123.0, 0xDEADBEEFCAFEBABE)])
            hub.ingest_stream_batch([(0.001 + i * 0.0001, [float(i), -float(i)]) for i in range(40)])
            hub.ingest_serial_batch([(0.01 + i * 0.001, [24.0 + i * 0.1]) for i in range(10)])

            end_st = rec.stop()
            self.assertFalse(end_st["running"])
            self.assertEqual(end_st["dropped_samples"], 0)
            self.assertEqual(end_st["samples_written"], 52)

            path = Path(end_st["path"])
            info = inspect_recording(path)
            self.assertTrue(info["valid"])
            self.assertFalse(info["truncated_tail"])
            self.assertEqual(info["watch_samples"], 2)
            self.assertEqual(info["rtt_samples"], 40)
            self.assertEqual(info["serial_samples"], 10)
            self.assertEqual(info["total_samples"], 52)

            watch_rows = []
            rtt_rows = []
            ser_rows = []
            for kind, ch_cnt, cnt, _seq, payload in iter_recording_chunks(path):
                if kind == CHUNK_WATCH:
                    watch_rows.extend(decode_watch_payload(ch_cnt, cnt, payload))
                elif kind == CHUNK_RTT:
                    rtt_rows.extend(decode_stream_payload(ch_cnt, cnt, payload))
                elif kind == CHUNK_SERIAL:
                    ser_rows.extend(decode_stream_payload(ch_cnt, cnt, payload))

            self.assertEqual(len(watch_rows), 2)
            self.assertAlmostEqual(watch_rows[0][1][0][0], 3.5)
            self.assertTrue(math.isnan(watch_rows[0][1][1][0]))
            self.assertEqual(watch_rows[0][1][1][1], 0x7FC00000)
            self.assertEqual(watch_rows[1][1][1][1], 0xDEADBEEFCAFEBABE)
            self.assertEqual(len(rtt_rows), 40)
            self.assertAlmostEqual(rtt_rows[-1][1][0], 39.0)
            self.assertEqual(len(ser_rows), 10)
            self.assertAlmostEqual(ser_rows[0][1][0], 24.0, places=4)

    def test_crash_truncated_tail_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: Path(tmp), batch_target_samples=16)
            st = rec.start(name="crash_test")
            hub.ingest_stream_batch([(i * 0.001, [float(i), 1.0]) for i in range(64)])
            end_st = rec.stop()
            path = Path(end_st["path"])

            # Simulate power loss mid-chunk (corrupt trailing header + partial bytes)
            with open(path, "ab") as fh:
                fh.write(b"\x02\x00\x02\x00\x10\x00\x00\x00\x99\x00\x00\x00\xff\x00\x00\x00PARTIAL")

            info = inspect_recording(path)
            self.assertTrue(info["valid"])
            self.assertTrue(info["truncated_tail"])
            self.assertEqual(info["rtt_samples"], 64)

    def test_recording_continues_with_zero_ws_clients(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer()
                try:
                    self.assertEqual(len(srv._clients), 0)
                    st = srv.recorder.start(name="headless_rec", source="rtt")
                    self.assertTrue(st["running"])
                    for off in range(0, 10000, 500):
                        srv.hub.ingest_stream_batch([(i * 0.0001, [float(i), 2.0, 3.0, 4.0]) for i in range(off, off + 500)])
                    end_st = srv.recorder.stop()
                    self.assertEqual(end_st["dropped_samples"], 0)
                    self.assertEqual(end_st["samples_written"], 10000)
                finally:
                    srv.shutdown()

    def test_disk_full_error_stops_cleanly_and_detaches_sink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            hub = TelemetryHub()
            rec2 = SessionRecorder(hub, dir_provider=lambda: Path(tmp), on_event=events.append, batch_target_samples=16)
            target_path = Path(tmp) / "enospc.csrec"

            class FailOnChunkFile:
                def __init__(self, real):
                    self._real = real
                    self._writes = 0

                def write(self, data):
                    self._writes += 1
                    if self._writes >= 2:
                        raise OSError(errno.ENOSPC, "No space left on device")
                    return self._real.write(data)

                def flush(self):
                    return self._real.flush()

                def close(self):
                    return self._real.close()

            real_open = open

            def fake_open(file, mode="r", *args, **kwargs):
                fh = real_open(file, mode, *args, **kwargs)
                if Path(file) == target_path and ("wb" in mode or "xb" in mode):
                    return FailOnChunkFile(fh)
                return fh

            with patch("builtins.open", side_effect=fake_open):
                rec2.start(path=str(target_path))
                hub.ingest_stream_batch([(i * 0.001, [float(i)]) for i in range(32)])
                deadline = time.perf_counter() + 2.0
                while rec2.recording and time.perf_counter() < deadline:
                    time.sleep(0.02)

            self.assertFalse(rec2.recording)
            self.assertEqual(len(hub._sinks), 0)
            self.assertTrue(any(e.get("type") == "error" and "磁盘写入失败" in e.get("message", "") for e in events))
            self.assertTrue(any(e.get("type") == "recording_status" and not e.get("running") for e in events))

    def test_high_rate_sustained_recording_bounded_memory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: Path(tmp), batch_target_samples=2048)
            tracemalloc.start()
            t0 = time.perf_counter()
            rec.start(name="sustained_200k")
            total = 200_000
            chunk_n = 1000
            template = [1.0, 2.0, 3.0, 4.0, -1.0, -2.0, -3.0, -4.0]
            for off in range(0, total, chunk_n):
                batch = [((off + i) * 5e-5, template) for i in range(chunk_n)]
                hub.ingest_stream_batch(batch)
            end_st = rec.stop()
            elapsed = time.perf_counter() - t0
            _cur, peak_bytes = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            self.assertEqual(end_st["dropped_samples"], 0)
            self.assertEqual(end_st["samples_written"], total)
            self.assertLess(peak_bytes / (1024 * 1024), 32.0)
            info = inspect_recording(Path(end_st["path"]))
            self.assertTrue(info["valid"])
            self.assertFalse(info["truncated_tail"])
            self.assertEqual(info["rtt_samples"], total)
            print(
                f"\n[bench-rec] 200k x 8ch -> {end_st['bytes_written'] / (1024*1024):.2f} MB "
                f"in {elapsed:.3f}s ({total / elapsed / 1000:.1f} kHz), peak={peak_bytes / (1024*1024):.2f} MiB",
                flush=True,
            )

    def test_replay_over_ws_and_live_stream_conflict_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("backend.server.RECORDINGS_DIR", Path(tmp)):
                srv = CortexScopeServer(flush_interval_s=0.02)
                st = srv.recorder.start(name="ws_replay", metadata={"rtt_channels": ["ia", "ib"]})
                srv.hub.ingest_stream_batch([(i * 0.001, [float(i), float(-i)]) for i in range(300)])
                end_st = srv.recorder.stop()
                self.assertEqual(end_st["samples_written"], 300)

                # Conflict guard when live stream is running
                class LiveDummy:
                    running = True

                    def stop(self):
                        self.running = False

                srv.active_stream = LiveDummy()  # type: ignore[assignment]
                busy = srv.replayer.start(Path(st["path"]), speed=0)
                self.assertFalse(busy["running"])
                self.assertIn("请先停止 RTT 实时数据流", busy["error"])
                srv.active_stream = None

                async def _run_ws_replay():
                    got_samples = 0
                    got_status = False
                    got_done = False
                    async with websockets.serve(srv.ws_handler, "127.0.0.1", 0) as ws_srv:
                        port = ws_srv.sockets[0].getsockname()[1]
                        async with websockets.connect(f"ws://127.0.0.1:{port}/") as ws:
                            for _ in range(6):
                                await asyncio.wait_for(ws.recv(), timeout=1.0)
                            await ws.send(json.dumps({"cmd": "start_replay", "filename": "ws_replay.csrec", "speed": 0}))
                            deadline = time.perf_counter() + 3.0
                            while time.perf_counter() < deadline and (got_samples < 300 or not got_done):
                                msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                                if isinstance(msg, bytes):
                                    f = decode_frame(msg)
                                    if f["frame_type"] == FRAME_TYPE_STREAM:
                                        got_samples += f["sample_count"]
                                else:
                                    ev = json.loads(msg)
                                    if ev.get("type") == "stream_status" and ev.get("running"):
                                        got_status = True
                                    if ev.get("type") == "replay_status" and not ev.get("running") and ev.get("progress") == 1.0:
                                        got_done = True
                    return got_status, got_samples, got_done

                try:
                    got_status, got_samples, got_done = asyncio.run(_run_ws_replay())
                    self.assertTrue(got_status)
                    self.assertEqual(got_samples, 300)
                    self.assertTrue(got_done)
                finally:
                    if srv._flusher_task and not srv._flusher_task.done():
                        srv._flusher_task.cancel()
                    srv.shutdown()


if __name__ == "__main__":
    unittest.main()
