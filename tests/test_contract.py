"""Phase 0 (v2.11.0) contract freeze & regression tests.

Covers:
1. Cross-language binary wire contract: Python `backend/protocol.py` encoders
   decoded directly by the real TypeScript `frontend/src/core/wsClient.ts` via Node v24.
2. WebSocket handshake, auth (4401), Origin check (4403), initial event order, and `get_env`.
3. Bandwidth- and mode-aware RTT polling plan (`compute_rtt_poll_plan`).
4. Independent serial diagnostics (`on_diag`), queue-overflow accounting & `serial_stats`.
5. RTT stream unexpected-stop cleanup & post-start generation race rollback.
6. Persistent rolling black-box logging (`setup_logging` + `CORTEXSCOPE_LOG_DIR`).
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Optional, Tuple
from unittest.mock import MagicMock, patch

import websockets
from websockets.exceptions import ConnectionClosed

from backend.drivers.openocd_tcl import (
    OpenOCDTCLClient,
    compute_auto_rtt_poll_ms,
    compute_rtt_poll_plan,
    estimate_stream_frame_bytes,
)
from backend.drivers.rtt_stream import JUSTFLOAT_TAIL, RTTStreamSource
from backend.logging_setup import get_log_dir, setup_logging
from backend.protocol import (
    FRAME_TYPE_SERIAL_STREAM,
    FRAME_TYPE_STREAM,
    FRAME_TYPE_WATCH,
    encode_stream_batch,
    encode_watch_batch,
)
from backend.server import STREAM_QUEUE_MAX, CortexScopeServer

REPO_ROOT = Path(__file__).resolve().parent.parent
WS_CLIENT_TS = REPO_ROOT / "frontend" / "src" / "core" / "wsClient.ts"


def _node_version_tuple() -> Tuple[int, int]:
    proc = subprocess.run(
        ["node", "-v"],
        capture_output=True,
        text=True,
        check=True,
    )
    raw = proc.stdout.strip().lstrip("v")
    parts = raw.split(".")
    major = int(parts[0]) if parts and parts[0].isdigit() else 0
    minor = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    return major, minor


def _prepare_ts_for_node(ts_path: Path) -> Tuple[Path, Optional[Path]]:
    """Return (module_path, temp_file_to_unlink) importable by the active Node runtime.

    Node >= 22.6 supports native TypeScript type-stripping; older runtimes (e.g.
    Node 20 on Ubuntu 26.04) fall back to transpiling via frontend's esbuild or
    typescript compiler into a temporary .mjs module.
    """
    major, minor = _node_version_tuple()
    if (major, minor) >= (22, 6):
        return ts_path, None

    frontend_dir = REPO_ROOT / "frontend"
    fd, tmp_name = tempfile.mkstemp(prefix="cortexscope_ts_", suffix=".mjs")
    os.close(fd)
    tmp_path = Path(tmp_name)

    esbuild_bin = frontend_dir / "node_modules" / ".bin" / ("esbuild.cmd" if os.name == "nt" else "esbuild")
    if esbuild_bin.is_file():
        res = subprocess.run(
            [str(esbuild_bin), str(ts_path), "--format=esm", "--loader=ts", f"--outfile={tmp_path}"],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            return tmp_path, tmp_path

    ts_pkg = frontend_dir / "node_modules" / "typescript"
    if ts_pkg.is_dir():
        transpile_script = (
            "import fs from 'node:fs';"
            "import { createRequire } from 'node:module';"
            "const req = createRequire(process.argv[1]);"
            "const ts = req('typescript');"
            "const src = fs.readFileSync(process.argv[2], 'utf8');"
            "const out = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } });"
            "fs.writeFileSync(process.argv[3], out.outputText, 'utf8');"
        )
        res = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                transpile_script,
                str(frontend_dir / "package.json"),
                str(ts_path),
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            return tmp_path, tmp_path

    tmp_path.unlink(missing_ok=True)
    raise unittest.SkipTest(
        f"Node {major}.{minor} lacks native .ts import and neither frontend esbuild nor typescript is installed"
    )


class CrossLanguageContractTests(unittest.TestCase):
    def test_python_frames_decode_in_real_ts_wsclient(self) -> None:
        watch_frame = encode_watch_batch(
            seq_id=42,
            channel_count=4,
            samples=[
                (
                    1.25,
                    [
                        (3.141592653589793, 0x40490FDB),
                        (-123.0, 0xDEADBEEFCAFEBABE),
                        (math.nan, 0x7FC00000),  # genuine IEEE-754 NaN (non-zero raw_bits)
                        (math.nan, 0),           # SWD read failure (raw_bits == 0)
                    ],
                ),
                (
                    1.5,
                    [
                        (0.0, 0),
                        (65535.0, 0xFFFF),
                        (1.0, 0x3F800000),
                        (-1.0, 0xBF800000),
                    ],
                ),
            ],
        )
        rtt_frame = encode_stream_batch(
            seq_id=7,
            channel_count=3,
            samples=[
                (0.001, [1.5, -2.5, 1e50]),   # > float32 max clamps to +inf
                (0.002, [math.nan, -1e50, 0.25]),
            ],
            frame_type=FRAME_TYPE_STREAM,
        )
        serial_frame = encode_stream_batch(
            seq_id=9,
            channel_count=2,
            samples=[
                (0.1, [10.0, -20.0]),
            ],
            frame_type=FRAME_TYPE_SERIAL_STREAM,
        )

        mod_path, cleanup_path = _prepare_ts_for_node(WS_CLIENT_TS)
        try:
            payload = {
                "watch": base64.b64encode(watch_frame).decode("ascii"),
                "rtt": base64.b64encode(rtt_frame).decode("ascii"),
                "serial": base64.b64encode(serial_frame).decode("ascii"),
                "tsPath": str(mod_path),
            }

            node_script = """
import { pathToFileURL } from 'node:url';
const input = JSON.parse(process.argv[1]);
const mod = await import(pathToFileURL(input.tsPath).href);
function run(b64) {
  const buf = Buffer.from(b64, 'base64');
  const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength);
  const rows = [];
  const info = mod.decode(ab, (kind, t, vals, raws, k) => {
    rows.push({
      kind,
      t,
      k,
      values: Array.from(vals).map(v => Number.isNaN(v) ? 'NaN' : (v === Infinity ? 'Inf' : (v === -Infinity ? '-Inf' : v))),
      raws: raws ? Array.from(raws).map(x => '0x' + x.toString(16).toUpperCase()) : null,
    });
  });
  return { info, rows };
}
console.log(JSON.stringify({
  watch: run(input.watch),
  rtt: run(input.rtt),
  serial: run(input.serial),
}));
"""
            proc = subprocess.run(
                ["node", "--input-type=module", "-e", node_script, json.dumps(payload)],
                capture_output=True,
                text=True,
                check=True,
            )
            out = json.loads(proc.stdout)
        finally:
            if cleanup_path is not None:
                cleanup_path.unlink(missing_ok=True)

        w = out["watch"]
        self.assertEqual(w["info"], {"seqId": 42, "type": FRAME_TYPE_WATCH, "k": 4, "n": 2})
        self.assertEqual(w["rows"][0]["t"], 1.25)
        self.assertAlmostEqual(w["rows"][0]["values"][0], 3.141592653589793, places=12)
        self.assertEqual(w["rows"][0]["raws"][1], "0xDEADBEEFCAFEBABE")
        self.assertEqual(w["rows"][0]["values"][2], "NaN")
        self.assertEqual(w["rows"][0]["raws"][2], "0x7FC00000")
        self.assertEqual(w["rows"][0]["values"][3], "NaN")
        self.assertEqual(w["rows"][0]["raws"][3], "0x0")

        r = out["rtt"]
        self.assertEqual(r["info"], {"seqId": 7, "type": FRAME_TYPE_STREAM, "k": 3, "n": 2})
        self.assertEqual(r["rows"][0]["values"], [1.5, -2.5, "Inf"])
        self.assertEqual(r["rows"][1]["values"], ["NaN", "-Inf", 0.25])
        self.assertIsNone(r["rows"][0]["raws"])

        sr = out["serial"]
        self.assertEqual(sr["info"], {"seqId": 9, "type": FRAME_TYPE_SERIAL_STREAM, "k": 2, "n": 1})
        self.assertEqual(sr["rows"][0]["values"], [10.0, -20.0])

    def test_tuner_range_type_detection_and_sanitization(self) -> None:
        tuner_ts = REPO_ROOT / "frontend" / "src" / "core" / "tunerRange.ts"
        mod_path, cleanup_path = _prepare_ts_for_node(tuner_ts)
        try:
            node_script = """
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';
const mod = await import(pathToFileURL(process.argv[1]).href);

// uint32 default (test_rate_div = 17)
const u32 = mod.resolveTunerRange({ type: 'uint32', size: 4 }, 'test_rate_div', 17);
assert.equal(u32.min, 0);
assert.equal(u32.max, 100);
assert.equal(u32.step, 1);
assert.equal(u32.bounds.isInt, true);

// Legacy saved float range "0,100,0.1" on uint32 auto-heals to step=1
const healed = mod.resolveTunerRange({ type: 'uint32', size: 4 }, 'test_rate_div', 17, '0,100,0.1');
assert.equal(healed.step, 1);
assert.equal(mod.sanitizeTunerValue(17.3, healed), 17);

// uint8 / int8 / int16 / 4-bit bitfield
const u8 = mod.resolveTunerRange({ type: 'uint8', size: 1 }, 'mode', 1);
assert.deepEqual([u8.min, u8.max, u8.step], [0, 255, 1]);
const i8 = mod.resolveTunerRange({ type: 'int8', size: 1 }, 'bias', 0);
assert.deepEqual([i8.min, i8.max, i8.step], [-128, 127, 1]);
const i16 = mod.resolveTunerRange({ type: 'int16', size: 2 }, 'offset', 0);
assert.deepEqual([i16.min, i16.max, i16.step], [-100, 100, 1]);
const bf4 = mod.resolveTunerRange({ type: 'uint32', size: 4, bitSize: 4 }, 'prescaler', 2);
assert.deepEqual([bf4.min, bf4.max, bf4.step], [0, 15, 1]);

// float preset (g_foc.kp)
const kp = mod.resolveTunerRange({ type: 'float', size: 4 }, 'g_foc.kp', 1.5);
assert.deepEqual([kp.min, kp.max, kp.step], [0, 10, 0.01]);
assert.equal(kp.bounds.isInt, false);

// Validation rejects float step or negative min on uint32
assert.throws(() => mod.validateTunerSettings(0, 100, 0.1, u32.bounds, 'uint32'));
assert.throws(() => mod.validateTunerSettings(-1, 10, 1, u32.bounds, 'uint32'));
assert.deepEqual(mod.validateTunerSettings(0, 100, 1, u32.bounds, 'uint32'), [0, 100, 1]);

console.log('TUNER_RANGE_OK');
"""
            proc = subprocess.run(
                ["node", "--input-type=module", "-e", node_script, str(mod_path)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("TUNER_RANGE_OK", proc.stdout)
        finally:
            if cleanup_path is not None:
                cleanup_path.unlink(missing_ok=True)


class WebSocketContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_origin_initial_event_order_and_get_env(self) -> None:
        server = CortexScopeServer(flush_interval_s=0.05, auth_token="secret-v211")
        try:
            async with websockets.serve(server.ws_handler, "127.0.0.1", 0) as ws_srv:
                port = ws_srv.sockets[0].getsockname()[1]

                # Missing / wrong token -> close 4401
                for uri in (f"ws://127.0.0.1:{port}/", f"ws://127.0.0.1:{port}/?token=wrong"):
                    async with websockets.connect(uri) as ws:
                        with self.assertRaises(ConnectionClosed) as ctx:
                            await asyncio.wait_for(ws.recv(), timeout=1.0)
                        self.assertEqual(ctx.exception.rcvd.code, 4401)

                # Non-loopback Origin -> close 4403
                async with websockets.connect(
                    f"ws://127.0.0.1:{port}/?token=secret-v211",
                    origin="https://evil.example",
                ) as ws:
                    with self.assertRaises(ConnectionClosed) as ctx:
                        await asyncio.wait_for(ws.recv(), timeout=1.0)
                    self.assertEqual(ctx.exception.rcvd.code, 4403)

                # Valid loopback connection -> exact initial event sequence
                async with websockets.connect(
                    f"ws://127.0.0.1:{port}/?token=secret-v211",
                    origin="http://127.0.0.1:18080",
                ) as ws:
                    initial_types = []
                    for _ in range(6):
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=1.0))
                        initial_types.append(msg["type"])
                    self.assertEqual(
                        initial_types,
                        [
                            "connection_status",
                            "sampling_status",
                            "stream_status",
                            "serial_status",
                            "rtt_console_status",
                            "openocd_status",
                        ],
                    )
                    await ws.send(json.dumps({"cmd": "get_env"}))
                    env_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                    self.assertEqual(env_msg["type"], "env_info")
                    for key in ("targets", "targets_dir", "openocd_source", "log_dir"):
                        self.assertIn(key, env_msg)
        finally:
            if server._flusher_task and not server._flusher_task.done():
                server._flusher_task.cancel()
                try:
                    await server._flusher_task
                except asyncio.CancelledError:
                    pass
            server.shutdown()


class Phase0RegressionTests(unittest.TestCase):
    def test_compute_rtt_poll_plan_bandwidth_and_mode(self) -> None:
        # Legacy 2-arg behavior preserved identically
        self.assertEqual(compute_auto_rtt_poll_ms(2.0, 2048), 45)
        self.assertEqual(compute_auto_rtt_poll_ms(0.6, 2048), 25)
        self.assertEqual(compute_auto_rtt_poll_ms(0.1, 2048), 2)

        fb = estimate_stream_frame_bytes("cortex_seq", 8)
        self.assertEqual(fb, 39)
        self.assertEqual(estimate_stream_frame_bytes("justfloat", 4), 20)
        self.assertEqual(estimate_stream_frame_bytes("custom_bin", 4), 19)

        # 8ch cortex_seq @ 10 kHz with 4096 B buffer -> fill_ms ≈ 10.5 ms, safe_poll ≈ 4 ms
        poll_excl, warn_excl = compute_rtt_poll_plan(
            0.6, 4096, target_fs_hz=10000, frame_bytes=fb, watch_active=False
        )
        self.assertEqual(poll_excl, 4)
        self.assertIsNone(warn_excl)

        # Extreme oversubscription in exclusive mode triggers warning (30 kHz * 39 B -> 3.5 ms fill < 2.0 * 2.5 ms)
        poll_hi, warn_hi = compute_rtt_poll_plan(
            2.0, 4096, target_fs_hz=30000, frame_bytes=fb, watch_active=False
        )
        self.assertEqual(poll_hi, 1)
        self.assertIsNotNone(warn_hi)
        self.assertIn("RTT 带宽预警", warn_hi or "")

        # Coexist mode on HID probe protects SWD watch and emits conflict warning (15 kHz -> safe=2ms < coexist=4ms)
        poll_co, warn_co = compute_rtt_poll_plan(
            2.0, 4096, target_fs_hz=15000, frame_bytes=fb, watch_active=True
        )
        self.assertEqual(poll_co, 4)
        self.assertIsNotNone(warn_co)
        self.assertIn("带宽冲突预警", warn_co or "")

        # Coexist mode on USB-FS with 1 kHz (fill_ms ≈ 105 ms) stays smooth with no warning
        poll_ok, warn_ok = compute_rtt_poll_plan(
            0.6, 4096, target_fs_hz=1000, frame_bytes=fb, watch_active=True
        )
        self.assertEqual(poll_ok, 30)
        self.assertIsNone(warn_ok)

        # Exclusive mode with Fixed Fs must still cap at RTT-exclusive base (never degrade to 30/50 ms)
        self.assertEqual(
            compute_rtt_poll_plan(0.6, 4096, target_fs_hz=2000, frame_bytes=20, watch_active=False),
            (5, None),
        )
        self.assertEqual(
            compute_rtt_poll_plan(2.0, 4096, target_fs_hz=500, frame_bytes=20, watch_active=False),
            (15, None),
        )

    def test_serial_diag_and_queue_overflow_stats(self) -> None:
        server = CortexScopeServer(flush_interval_s=0.05)
        captured = {}

        class FakeSerial:
            def __init__(self, **kwargs):
                self.name = "FakeSerial"
                self.running = False
                self.last_error = ""
                self.decoder = MagicMock(dropped_frames=3, mismatch_count=2, last_detected_channels=4)

            def start(self, on_sample, on_text=None, on_batch=None, on_stop=None, on_diag=None, on_channels_detected=None, on_raw=None):
                captured["on_batch"] = on_batch
                captured["on_diag"] = on_diag
                self.running = True
                return True

            def stop(self):
                self.running = False

        try:
            with patch("backend.server.SerialStreamSource", FakeSerial):
                st = server._start_serial_sync({
                    "serial_port": "COM99",
                    "baudrate": 921600,
                    "protocol": "justfloat",
                    "channels": ["a", "b"],
                })
            self.assertTrue(st["running"])
            self.assertIn("on_diag", captured)
            captured["on_diag"]({
                "protocol": "justfloat",
                "expected_channels": 2,
                "detected_channels": 4,
                "mismatch_count": 1,
                "dropped_seq": 0,
                "message": "JustFloat 通道数不匹配",
            })
            # Push more than STREAM_QUEUE_MAX to verify overflow tracking
            captured["on_batch"]([(0.0, [1.0, 2.0])] * (STREAM_QUEUE_MAX + 5))
            self.assertEqual(server._serial_dropped_queue, 5)

            events = []
            while server._event_queue:
                events.append(server._event_queue.popleft())
            diag_ev = [e for e in events if e.get("type") == "stream_diag"]
            self.assertEqual(len(diag_ev), 1)
            self.assertEqual(diag_ev[0]["source"], "serial")

            async def _check_flush_emit():
                sent = []
                server._clients.add(object())  # type: ignore[arg-type]

                async def fake_broadcast_json(payload):
                    sent.append(payload)

                async def fake_broadcast_bytes(_data):
                    pass

                server.broadcast_json = fake_broadcast_json  # type: ignore[method-assign]
                server.broadcast_bytes = fake_broadcast_bytes  # type: ignore[method-assign]
                server._last_serial_stats_emit = 0.0
                task = asyncio.create_task(server._flusher_loop())
                await asyncio.sleep(0.08)
                server._clients.clear()
                await task
                return sent

            emitted = asyncio.run(_check_flush_emit())
            s_stats = [e for e in emitted if e.get("type") == "serial_stats"]
            self.assertTrue(s_stats, f"Expected serial_stats in {emitted}")
            self.assertEqual(s_stats[0]["source"], "serial")
            self.assertEqual(s_stats[0]["dropped_queue"], 5)
            self.assertEqual(s_stats[0]["dropped_seq"], 3)
            self.assertEqual(s_stats[0]["mismatch_count"], 2)
        finally:
            server.shutdown()

    def test_rtt_unexpected_eof_cleans_up_stream_and_rtt_server(self) -> None:
        server = CortexScopeServer()
        fake_client = MagicMock(spec=OpenOCDTCLClient)
        fake_client.connected = True
        fake_client.last_rtt_warning = ""
        fake_client.ensure_rtt_running.return_value = (True, 2, [])
        fake_client.start_rtt_server.return_value = (True, "")
        fake_client.stop_rtt_server.return_value = (True, "")
        fake_client.stop_rtt.return_value = (True, "")

        # Tiny TCP server that sends 1 JustFloat frame and closes immediately
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        tcp_port = srv_sock.getsockname()[1]

        def serve_once():
            try:
                conn, _ = srv_sock.accept()
                with conn:
                    conn.sendall(struct.pack("<2f", 1.0, 2.0) + JUSTFLOAT_TAIL)
                    time.sleep(0.05)
            finally:
                srv_sock.close()

        t = threading.Thread(target=serve_once, daemon=True)
        t.start()

        try:
            server.active_client = fake_client
            server.rtt_scan_result = {
                "found": True,
                "cb_address": "0x20000100",
                "up_channels": [{"index": 1, "size": 4096, "name": "ia,ib", "role": "stream", "flags": 0, "suggested_labels": ["ia", "ib"]}],
                "down_channels": [],
            }
            st = server._start_stream_sync({
                "source": "rtt_tcp",
                "host": "127.0.0.1",
                "port": tcp_port,
                "protocol": "justfloat",
                "channels": ["ia", "ib"],
                "sample_rate_hz": 1000,
                "rtt_channel": 1,
                "rtt_scan_config": {"ram_start": "0x20000000", "ram_size": "0x8000", "channel": 1, "polling_interval_ms": 0},
            })
            self.assertTrue(st["running"])

            # Wait for reader EOF + async cleanup thread
            deadline = time.perf_counter() + 2.0
            while time.perf_counter() < deadline:
                if server.active_stream is None and fake_client.stop_rtt_server.called and fake_client.stop_rtt.called:
                    break
                time.sleep(0.02)

            self.assertIsNone(server.active_stream)
            self.assertIsNone(server._stream_rtt_port)
            fake_client.stop_rtt_server.assert_called_with(tcp_port)
            fake_client.stop_rtt.assert_called_once()
            self.assertFalse(server._rtt_running)
        finally:
            t.join(timeout=1.0)
            server.shutdown()

    def test_rtt_post_start_gen_race_rolls_back(self) -> None:
        server = CortexScopeServer()
        fake_client = MagicMock(spec=OpenOCDTCLClient)
        fake_client.connected = True
        fake_client.last_rtt_warning = ""
        fake_client.ensure_rtt_running.return_value = (True, 2, [])
        fake_client.start_rtt_server.return_value = (True, "")
        fake_client.stop_rtt_server.return_value = (True, "")
        fake_client.stop_rtt.return_value = (True, "")
        stopped = []

        class RaceRTT:
            def __init__(self, **kwargs):
                self.name = "RaceRTT"
                self.running = False
                self.last_error = ""
                self.decoder = None

            def start(self, **kwargs):
                self.running = True
                # Simulate user calling stop_stream while TCP connect was in flight
                server._stream_gen += 1
                return True

            def stop(self):
                stopped.append(True)
                self.running = False

        try:
            server.active_client = fake_client
            server.rtt_scan_result = {
                "found": True,
                "cb_address": "0x20000100",
                "up_channels": [{"index": 1, "size": 4096, "name": "ia,ib", "role": "stream", "flags": 0, "suggested_labels": ["ia", "ib"]}],
                "down_channels": [],
            }
            with patch("backend.server.RTTStreamSource", RaceRTT):
                st = server._start_stream_sync({
                    "source": "rtt_tcp",
                    "host": "127.0.0.1",
                    "port": 9090,
                    "protocol": "justfloat",
                    "channels": ["ia", "ib"],
                    "rtt_channel": 1,
                    "rtt_scan_config": {"ram_start": "0x20000000", "ram_size": "0x8000", "channel": 1, "polling_interval_ms": 0},
                })
            self.assertFalse(st["running"])
            self.assertIsNone(server.active_stream)
            self.assertTrue(stopped)
            fake_client.stop_rtt_server.assert_called_with(9090)
            fake_client.stop_rtt.assert_called_once()
        finally:
            server.shutdown()

    def test_blackbox_logging_writes_to_env_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("CORTEXSCOPE_LOG_DIR")
            os.environ["CORTEXSCOPE_LOG_DIR"] = tmp
            try:
                self.assertEqual(get_log_dir(), Path(tmp))
                logger = setup_logging(version="2.11.0-test")
                logger.info("blackbox-sentinel-entry")
                for h in logger.handlers:
                    h.flush()
                log_file = Path(tmp) / "cortexscope.log"
                self.assertTrue(log_file.is_file())
                content = log_file.read_text(encoding="utf-8")
                self.assertIn("2.11.0-test", content)
                self.assertIn("blackbox-sentinel-entry", content)
                # Cleanup handlers so temp dir removes cleanly on Windows
                for h in list(logger.handlers):
                    logger.removeHandler(h)
                    h.close()
            finally:
                if old_env is None:
                    os.environ.pop("CORTEXSCOPE_LOG_DIR", None)
                else:
                    os.environ["CORTEXSCOPE_LOG_DIR"] = old_env


if __name__ == "__main__":
    unittest.main()
