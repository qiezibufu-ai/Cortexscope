"""Comprehensive regression tests for all Codex audit v3.4.8 findings fixed in v3.4.10."""

from __future__ import annotations

import json
import math
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.drivers.cmsis_dap import CMSISDAPv2Client
from backend.drivers.rtt_stream import JUSTFLOAT_TAIL, FrameStreamDecoder, _ChunkTimestamper
from backend.memory_packer import MemoryPacker
from backend.publisher import TelemetryHub
from backend.recorder import (
    CHUNK_META,
    CHUNK_RTT,
    CHUNK_WATCH,
    SessionRecorder,
    encode_chunk,
    encode_file_header,
)
from backend.replay import (
    RecordingReplayer,
    bundled_demo_path,
    inspect_recording,
    iter_recording_chunks,
)
from backend.server import CortexScopeServer
from backend.watch_sampler import WatchSampler

REPO_ROOT = Path(__file__).resolve().parent.parent


class CodexAuditV3410Tests(unittest.TestCase):
    def test_p0_1_cross_session_isolation_watch_rtt_serial_slow_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: folder, batch_target_samples=16, batch_max_age_s=0.05)

            # Start session A and capture a stale sink snapshot from TelemetryHub
            st_a = rec.start(name="session_a")
            self.assertTrue(st_a["running"])
            old_path = Path(st_a["path"])
            stale_sink_snapshot = hub._sinks
            self.assertEqual(len(stale_sink_snapshot), 1)
            old_sess = rec._active_session
            assert old_sess is not None

            # Slow down disk write slightly on session A while producer posts RTT, Serial, and Watch
            orig_write = rec._write_encoded_chunk
            entered_write = threading.Event()
            release_write = threading.Event()

            def slow_write(fh, kind, ch_cnt, sample_cnt, payload):
                if fh is old_sess.fh:
                    entered_write.set()
                    release_write.wait(2.0)
                return orig_write(fh, kind, ch_cnt, sample_cnt, payload)

            rec._write_encoded_chunk = slow_write  # type: ignore[method-assign]

            batch_rtt = [(float(i) * 0.001, [123.0]) for i in range(16)]
            batch_ser = [(float(i) * 0.001, [456.0]) for i in range(16)]
            hub.ingest_stream_batch(batch_rtt)
            self.assertTrue(entered_write.wait(2.0))
            hub.ingest_serial_batch(batch_ser)
            hub.ingest_watch(1, 1, 0.01, [(789.0, 1)])

            # Stop session A from another thread and let disk finish
            t_stop = threading.Thread(target=rec.stop)
            t_stop.start()
            time.sleep(0.05)
            # While stopping, starting B must fail cleanly
            st_busy = rec.start(name="session_b")
            self.assertIn("error", st_busy)
            release_write.set()
            t_stop.join(timeout=3.0)

            # Start session B with zero new input
            st_b = rec.start(name="session_b")
            self.assertTrue(st_b["running"])
            new_path = Path(st_b["path"])

            # Fire stale sink snapshot from session A — must NEVER leak into session B or A
            for sink in stale_sink_snapshot:
                sink.on_stream_batch("rtt", [(99.0, [999.0])] * 16)
                sink.on_stream_batch("serial", [(99.0, [888.0])] * 16)
                sink.on_watch(99.0, [(777.0, 1)])

            rec.stop()

            self.assertEqual(inspect_recording(old_path)["total_samples"], 33)
            self.assertEqual(inspect_recording(new_path)["total_samples"], 0)

    def test_p0_2_multirate_interleaving_and_kway_legacy_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            # 1) New recording interleaves Watch (~50 ms) with continuous 20 kHz RTT
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: folder, batch_target_samples=2048, batch_max_age_s=0.05)
            st = rec.start(name="mixed_new")
            self.assertTrue(st["running"])
            for i in range(400):  # 2.0 s of 200 Hz Watch + 20 kHz RTT
                rec.on_watch(i / 200.0, [(float(i), i)])
                rec.on_stream_batch("rtt", [((i * 100 + j) / 20000.0, [1.0]) for j in range(100)])
            rec.stop()
            new_path = Path(st["path"])

            kinds_order = [k for k, _, _, _, _ in iter_recording_chunks(new_path)]
            self.assertIn(CHUNK_WATCH, kinds_order[:10])
            self.assertIn(CHUNK_RTT, kinds_order[:10])

            # 2) Legacy un-interleaved file: all RTT (0..10 s) written BEFORE Watch (0..10 s)
            legacy_path = folder / "legacy_uninterleaved.csrec"
            with open(legacy_path, "wb") as fh:
                fh.write(encode_file_header({"version": 1, "rtt_channels": ["ia"]}))
                rtt_payload = b"".join(struct.pack("<df", i / 2000.0, 1.0) for i in range(20000))
                fh.write(encode_chunk(CHUNK_RTT, 1, 20000, 1, rtt_payload))
                watch_payload = b"".join(struct.pack("<ddQ", i / 200.0, float(i), i) for i in range(2000))
                fh.write(encode_chunk(CHUNK_WATCH, 1, 2000, 2, watch_payload))

            replay_hub = TelemetryHub()
            player = RecordingReplayer(
                replay_hub,
                is_live_busy=lambda: None,
                get_watch_gen=lambda: 0,
                prepare_channels=lambda *_: None,
            )
            waits: list[float] = []
            rtt_ts_at_first_watch: list[float] = []
            orig_ingest = replay_hub.ingest_watch

            def trace_watch(*args, **kwargs):
                if not rtt_ts_at_first_watch:
                    rtt_ts_at_first_watch.append(replay_hub.stream_queue[-1][0] if replay_hub.stream_queue else 0.0)
                return orig_ingest(*args, **kwargs)

            replay_hub.ingest_watch = trace_watch  # type: ignore[method-assign]
            player._wait_until = lambda t: waits.append(t) or True  # type: ignore[method-assign]
            player._wait_queue_room = lambda q, limit: (q.clear() or True) if len(q) >= limit else True  # type: ignore[method-assign]
            player._replay_loop(legacy_path, 1.0)

            self.assertTrue(rtt_ts_at_first_watch)
            self.assertLessEqual(rtt_ts_at_first_watch[0], 0.06)
            max_reversal = max([a - b for a, b in zip(waits, waits[1:])], default=0.0)
            self.assertLessEqual(max_reversal, 0.05)

            # 3) Burst mode (speed=0) preserves every sample count and timestamp
            burst_hub = TelemetryHub()
            burst_player = RecordingReplayer(
                burst_hub,
                is_live_busy=lambda: None,
                get_watch_gen=lambda: 0,
                prepare_channels=lambda *_: None,
            )
            burst_player._replay_loop(new_path, 0.0)
            self.assertEqual(len(burst_hub.watch_queue), 400)
            self.assertEqual(len(burst_hub.stream_queue), 40000)

    def test_p0_3_fft_hann_harmonics_and_edge_cases(self) -> None:
        script = r"""
import {readFileSync} from 'node:fs'
import {stripTypeScriptTypes} from 'node:module'
import {join} from 'node:path'
const root = process.argv[1]
const src = readFileSync(join(root, 'frontend/src/plugins/fftSpectrum.ts'), 'utf8').replace(/^import .*$/gm, '')
const js = stripTypeScriptTypes(src, {mode: 'transform'})
const mock = `
const tau=2*Math.PI,themeColors={palette:[]},grid=()=>{},fmt=(x,n)=>x.toFixed(n)
export let labels=[],buf
export function set(b){buf=b;labels=[]}
const text=(c,s)=>labels.push(s),find=()=>({buf}),chart=()=>({life:(_,draw)=>draw})
`
const mod = await import('data:text/javascript;base64,' + Buffer.from(mock + js).toString('base64'))
const data = readFileSync(join(root, 'backend/demo_assets/demo_foc_20khz.csrec'))
let ts = [], ys = []
for (let pos = 16 + data.readUInt32LE(8); pos < data.length;) {
  const k = data.readUInt16LE(pos + 2), n = data.readUInt32LE(pos + 4)
  if (data[pos] === 2) for (let i = 0; i < n; i++) {
    const off = pos + 16 + i * (8 + 4 * k)
    ts.push(data.readDoubleLE(off)); ys.push(data.readFloatLE(off + 8))
  }
  pos += 20 + data.readUInt32LE(pos + 12)
}
const ctx = new Proxy({}, {get: () => () => {}})
const out = {demo: [], pure: null, strongH2: null, singleDrop: null}
for (const n of [1024, 4096, 8192]) {
  for (const start of [0, 137, 500]) {
    mod.set({count: n, time: (i = n - 1) => ts[start + i], at: i => ys[start + i], version: 1})
    const draw = mod.fft.create({}, {src: 'ST1', size: String(n), scale: 'dB'})
    draw(ctx, 800, 400)
    out.demo.push({n, start, labels: [...mod.labels]})
  }
}
// Pure single tone (50 Hz) -> no significant harmonics
const pureTs = Array.from({length: 4096}, (_, i) => i / 20000)
const pureYs = pureTs.map(t => 3 * Math.sin(2 * Math.PI * 50 * t))
mod.set({count: 4096, time: (i = 4095) => pureTs[i], at: i => pureYs[i], version: 2})
mod.fft.create({}, {src: 'ST1', size: '4096', scale: 'dB'})(ctx, 800, 400)
out.pure = [...mod.labels]

// Strong H2 with manual f0 = 50 Hz
const h2Ys = pureTs.map(t => 1.0 * Math.sin(2 * Math.PI * 50 * t) + 2.0 * Math.sin(2 * Math.PI * 100 * t))
mod.set({count: 4096, time: (i = 4095) => pureTs[i], at: i => h2Ys[i], version: 3})
mod.fft.create({}, {src: 'ST1', size: '4096', scale: 'dB', f0: '50'})(ctx, 800, 400)
out.strongH2 = [...mod.labels]

// Single dropped sample triggers skip
const dropTs = [...pureTs]; dropTs.splice(2000, 1)
const dropYs = [...pureYs]; dropYs.splice(2000, 1)
mod.set({count: 4096, time: (i = 4095) => dropTs[i] ?? dropTs[dropTs.length - 1], at: i => dropYs[i] ?? 0, version: 4})
mod.fft.create({}, {src: 'ST1', size: '4096', scale: 'dB'})(ctx, 800, 400)
out.singleDrop = [...mod.labels]

console.log(JSON.stringify(out))
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script, str(REPO_ROOT)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        res = json.loads(proc.stdout.strip().splitlines()[-1])

        import re
        for item in res["demo"]:
            h_line = item["labels"][1]
            m = re.search(r"H5\s+([\d.]+)Hz\s+\(([-+\d.]+)\s+dBc\)", h_line)
            self.assertIsNotNone(m, f"Missing H5 for N={item['n']} start={item['start']}: {item['labels']}")
            assert m is not None
            freq, dbc = float(m.group(1)), float(m.group(2))
            self.assertLess(abs(freq - 250.0), 1.0, f"N={item['n']} start={item['start']} freq={freq}")
            self.assertLess(abs(dbc - (-33.98)), 1.0, f"N={item['n']} start={item['start']} dbc={dbc}")

        self.assertIn("无显著谐波", res["pure"][1])
        self.assertIn("H2 100.0Hz", res["strongH2"][1])
        self.assertIn("6.0 dBc", res["strongH2"][1])
        self.assertIn("缺口", res["singleDrop"][0])

    def test_p1_4_write_var_strict_integer_and_bitfield_validation(self) -> None:
        class FakeClient:
            connected = True
            last_error = ""

            def __init__(self) -> None:
                self.mem = b"\x00" * 8
                self.writes = 0

            def write_memory(self, _addr: int, payload: bytes) -> bool:
                self.writes += 1
                self.mem = payload
                return True

            def read_memory(self, _addr: int, size: int) -> bytes:
                return self.mem[:size]

        fake = FakeClient()
        hub = TelemetryHub()
        w = WatchSampler(
            SimpleNamespace(ownership_mode="managed", io_lock=threading.Lock(), active_client=fake),
            hub,
            0.0,
        )

        # Invalid writes MUST fail with reqId preserved and NEVER call write_memory
        bad_cases = [
            (1, "uint8", 1, 256, None, None),
            (2, "uint8", 1, -1, None, None),
            (3, "int8", 1, 128, None, None),
            (4, "int8", 1, -129, None, None),
            (5, "uint64", 8, 9007199254740993.0, None, None),  # float outside safe range
            (6, "uint32", 4, 1.5, None, None),
            (7, "uint32", 4, True, None, None),
            (8, "uint32", 4, 16, 0, 4),  # bitfield value out of 0..15
            (9, "uint32", 4, 1, 30, 4),  # bitOffset + bitSize > 32
            (10, "uint16", 2, 70000, None, None),
        ]
        for req_id, ty, sz, val, bo, bs in bad_cases:
            payload = {"reqId": req_id, "address": 0x20000000, "type": ty, "size": sz, "value": val}
            if bo is not None:
                payload["bitOffset"] = bo
                payload["bitSize"] = bs
            ack = w.write_var(payload)
            self.assertFalse(ack["ok"], f"Expected failure for {payload}, got {ack}")
            self.assertEqual(ack["status"], "failed")
            self.assertEqual(ack["reqId"], req_id)
        self.assertEqual(fake.writes, 0)

        # Exact 64-bit integer via Python int AND decimal string succeed with exact readback
        for req_id, val in [(20, 2**53 + 1), (21, "9007199254740993"), (22, "0x20000000000001")]:
            ack = w.write_var({"reqId": req_id, "address": 0x20000000, "type": "uint64", "size": 8, "value": val})
            self.assertTrue(ack["ok"])
            self.assertEqual(ack["status"], "verified")
            self.assertEqual(int(ack["readback_raw"], 16), 2**53 + 1)

        # Signed boundary int8 -128..127 works
        ack_min = w.write_var({"reqId": 23, "address": 0x20000000, "type": "int8", "size": 1, "value": -128})
        self.assertTrue(ack_min["ok"])
        self.assertEqual(ack_min["readback_value"], -128.0)

        # MemoryPacker rejects out-of-range int directly
        with self.assertRaises(ValueError):
            MemoryPacker.pack_value(256, 1, "uint8")

    def test_p1_5_duplicate_and_sanitized_collision_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rec = SessionRecorder(TelemetryHub(), dir_provider=lambda: folder, batch_target_samples=16)

            st1 = rec.start(name="foo bar")
            self.assertTrue(st1["running"])
            rec.on_stream_batch("rtt", [(i * 0.001, [float(i)]) for i in range(32)])
            rec.stop()
            p1 = Path(st1["path"])
            self.assertEqual(inspect_recording(p1)["total_samples"], 32)

            # Exact duplicate name refused without truncating
            st_dup = rec.start(name="foo bar")
            self.assertFalse(st_dup["running"])
            self.assertIn("已存在", st_dup["error"])
            self.assertEqual(inspect_recording(p1)["total_samples"], 32)

            # Different raw name that sanitizes to the same filename refused without truncating
            st_col = rec.start(name="foo_bar")
            self.assertFalse(st_col["running"])
            self.assertIn("已存在", st_col["error"])
            self.assertEqual(inspect_recording(p1)["total_samples"], 32)

            # Explicit overwrite replaces cleanly
            st_ov = rec.start(name="foo_bar", overwrite=True)
            self.assertTrue(st_ov["running"])
            rec.on_stream_batch("rtt", [(0.0, [99.0])])
            rec.stop()
            self.assertEqual(inspect_recording(p1)["total_samples"], 1)

            # Auto-generated empty name increments cleanly without error
            with patch("backend.recorder.datetime") as fake_dt:
                fake_dt.now.return_value.strftime.return_value = "20261228_120000"
                fake_dt.now.return_value.isoformat.return_value = "2026-12-28T12:00:00"
                a1 = rec.start(name="")
                self.assertTrue(a1["running"])
                rec.stop()
                a2 = rec.start(name="")
                self.assertTrue(a2["running"])
                rec.stop()
                self.assertNotEqual(a1["filename"], a2["filename"])

    def test_p1_6_symmetric_recorder_replayer_mutex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo = bundled_demo_path()
            assert demo is not None
            srv = CortexScopeServer()
            try:
                # 1) record -> replay blocked
                st_rec = srv.recorder.start(path=str(Path(tmp) / "active.csrec"))
                self.assertTrue(st_rec["running"])
                st_rep = srv.replayer.start(demo, 1.0, loop=True, demo=True)
                self.assertFalse(st_rep["running"])
                self.assertIn("请先停止录制", st_rep["error"])
                srv.recorder.stop()

                # 2) replay -> record blocked
                st_rep2 = srv.replayer.start(demo, 1.0, loop=True, demo=True)
                self.assertTrue(st_rep2["running"])
                st_rec2 = srv.recorder.start(path=str(Path(tmp) / "blocked.csrec"))
                self.assertFalse(st_rec2["running"])
                self.assertIn("回放期间", st_rec2["error"])
                srv.replayer.stop()

                # 3) concurrent race lets at most one start
                results: dict[str, bool] = {}

                def run_rec():
                    r = srv.recorder.start(path=str(Path(tmp) / "race.csrec"))
                    results["rec"] = bool(r.get("running"))

                def run_rep():
                    r = srv.replayer.start(demo, 1.0, loop=True, demo=True)
                    results["rep"] = bool(r.get("running"))

                t1 = threading.Thread(target=run_rec)
                t2 = threading.Thread(target=run_rep)
                t1.start()
                t2.start()
                t1.join(timeout=3.0)
                t2.join(timeout=3.0)
                self.assertEqual(int(results["rec"]) + int(results["rep"]), 1)
            finally:
                srv.shutdown()

    def test_p1_7_drop_gap_chronological_and_trailing_with_replay_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rec = SessionRecorder(
                TelemetryHub(), dir_provider=lambda: folder, batch_target_samples=16, max_pending_chunks=8
            )
            entered, release = threading.Event(), threading.Event()
            orig_write = rec._write_encoded_chunk

            def pause_write(*args):
                entered.set()
                if release.wait(3.0):
                    orig_write(*args)

            rec._write_encoded_chunk = pause_write  # type: ignore[method-assign]
            rec.start(name="gap_pos")
            for i in range(10):
                rec.on_stream_batch("rtt", [((i * 16 + j) * 0.001, [1.0]) for j in range(16)])
                self.assertTrue(entered.wait(3.0))
            release.set()
            rec.stop()

            items = [
                ("GAP" if k == CHUNK_META else round(struct.unpack_from("<d", data)[0] * 1000))
                for k, _, _, _, data in iter_recording_chunks(Path(rec.file_path))  # type: ignore[arg-type]
            ]
            # Chunks 0..128 written first; missing 144..159 GAP MUST be at the end!
            self.assertEqual(items, [0, 16, 32, 48, 64, 80, 96, 112, 128, "GAP"])

            # Verify replay emits replay_gap event
            hub = TelemetryHub()
            player = RecordingReplayer(
                hub, is_live_busy=lambda: None, get_watch_gen=lambda: 0, prepare_channels=lambda *_: None
            )
            player._replay_loop(Path(rec.file_path), 0.0)  # type: ignore[arg-type]
            gaps = [ev for ev in hub.event_queue if ev.get("type") == "replay_gap"]
            self.assertEqual(len(gaps), 1)
            self.assertEqual(gaps[0]["dropped_samples"], 16)
            self.assertAlmostEqual(gaps[0]["first_ts"], 0.144, places=6)

    def test_p2_8_justfloat_first_frame_sync_confirmation(self) -> None:
        # 1) Single oversized 4ch frame into 2ch decoder MUST NOT emit tail (3, 4)
        dec = FrameStreamDecoder("justfloat", 2)
        out: list = []
        f4 = struct.pack("<4f", 1, 2, 3, 4) + JUSTFLOAT_TAIL
        dec.feed(f4, out.append)
        self.assertEqual(out, [])

        # 2) Second consecutive 4ch frame flags mismatch & emits diagnostic
        diags: list = []
        dec2 = FrameStreamDecoder("justfloat", 2, on_diag=diags.append)
        out2: list = []
        dec2.feed(f4 + f4, out2.append)
        self.assertEqual(out2, [])
        self.assertGreaterEqual(dec2.mismatch_count, 1)
        self.assertEqual(dec2.last_detected_channels, 4)
        self.assertTrue(diags)

        # 3) Mid-stream junk prefix before valid 3ch stream still locks cleanly with 0 mismatch
        dec3 = FrameStreamDecoder("justfloat", 3)
        out3: list = []
        f3 = struct.pack("<3f", 1.5, 2.5, 3.5) + JUSTFLOAT_TAIL
        dec3.feed(b"\x99\x88" + f3 + f3, out3.append)
        self.assertEqual(len(out3), 2)
        self.assertEqual(dec3.mismatch_count, 0)

    def test_p2_9_fixed_fs_drift_diagnostic(self) -> None:
        diags: list = []
        c = _ChunkTimestamper(20000, 0, on_diag=diags.append)
        for i in range(1, 6001):
            c.stamp([[1.0]] * 203, [0] * 203, now_t=i * 0.01)
        self.assertGreater(c.clock_drift_s, 0.25)
        self.assertTrue(diags)
        self.assertIn("时钟偏移", diags[0]["message"])

    def test_p2_10_list_recordings_uses_stat_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            hub = TelemetryHub()
            rec = SessionRecorder(hub, dir_provider=lambda: folder, batch_target_samples=16)
            rec.start(name="cached")
            rec.on_stream_batch("rtt", [(i * 0.001, [float(i)]) for i in range(16)])
            rec.stop()

            calls = 0
            orig_inspect = inspect_recording

            def counting_inspect(p):
                nonlocal calls
                calls += 1
                return orig_inspect(p)

            with patch("backend.replay.inspect_recording", side_effect=counting_inspect):
                l1 = rec.list_recordings()
                l2 = rec.list_recordings()
                self.assertEqual(len(l1["items"]), 1)
                self.assertEqual(len(l2["items"]), 1)
                self.assertEqual(calls, 1)

                # Modifying file invalidates cache entry
                p = Path(l1["items"][0]["path"])
                with open(p, "ab") as fh:
                    fh.write(b"\x00")
                rec.list_recordings()
                self.assertEqual(calls, 2)

    def test_p2_11_replay_infers_channels_when_header_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "no_header_ch.csrec"
            with open(p, "wb") as fh:
                fh.write(encode_file_header({"version": 1, "rtt_channels": []}))
                payload = b"".join(struct.pack("<d3f", i * 0.001, 1.0, 2.0, 3.0) for i in range(20))
                fh.write(encode_chunk(CHUNK_RTT, 3, 20, 1, payload))

            srv = CortexScopeServer()
            try:
                st = srv.replayer.start(p, speed=0.0)
                self.assertTrue(st["running"])
                self.assertEqual(srv.streams.stream_channels, ["ch1", "ch2", "ch3"])
                srv.replayer.stop()
            finally:
                srv.shutdown()

    def test_static_3_cmsis_dap_rtt_partial_read_resyncs_rdoff(self) -> None:
        client = CMSISDAPv2Client()
        client.connected = True
        client._rtt_cb = {
            "up": {1: {"p_buf": 0x20001000, "size": 256, "rd": 0, "next_wr": 64, "rdoff_addr": 0x20000100, "wroff_addr": 0x20000104}},
            "down": {},
        }
        synced = []
        client._build_aligned_seg_cmds = lambda _addr, _n: ([b"cmd"], 4, 0)  # type: ignore[method-assign]
        client._build_tail_commit_cmd = lambda *_a: b"tail"  # type: ignore[method-assign]
        client.pipeline_exchange = lambda _cmds: [b"bad", b"\x05\x00\x01\x40\x00\x00\x00"]  # type: ignore[method-assign]
        client._parse_block_responses = lambda *_a: (_ for _ in ()).throw(RuntimeError("block fail"))  # type: ignore[method-assign]
        client._clear_abort = lambda: None  # type: ignore[method-assign]
        client.rtt_sync_channel = lambda ch, discard_backlog=False: synced.append((ch, discard_backlog))  # type: ignore[method-assign]

        with self.assertRaises(RuntimeError) as ctx:
            client.rtt_read_channel(1, 64)
        self.assertIn("数据连续性未知", str(ctx.exception))
        self.assertEqual(synced, [(1, False)])

    def test_architecture_guards(self) -> None:
        server_lines = (REPO_ROOT / "backend" / "server.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(server_lines), 800, f"server.py exceeded 800 lines: {len(server_lines)}")

        linux_dir = REPO_ROOT / "packaging" / "linux"
        if linux_dir.is_dir():
            for p in linux_dir.rglob("*"):
                if p.is_file() and p.suffix in (".sh", ".desktop", ".rules", ".md", ".txt", ""):
                    raw = p.read_bytes()
                    self.assertNotIn(b"\r\n", raw, f"CRLF found in Linux file: {p}")


if __name__ == "__main__":
    unittest.main()
