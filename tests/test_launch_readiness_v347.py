"""Unit tests for v3.4.7 launch readiness: licenses, bundled Demo, looping replay, security, and Easter eggs."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

from websockets.asyncio.client import connect

from backend.main import _redact_ui_url
from backend.publisher import TelemetryHub
from backend.replay import RecordingReplayer, bundled_demo_path, inspect_recording
from backend.server import CortexScopeServer

ROOT = Path(__file__).resolve().parent.parent


class TestLaunchReadinessV347(unittest.TestCase):
    def test_licenses_and_docs_present(self) -> None:
        root_lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("GNU GENERAL PUBLIC LICENSE", root_lic)
        self.assertIn("Version 3, 29 June 2007", root_lic)

        fw_lic = (ROOT / "firmware_snippets" / "LICENSE").read_text(encoding="utf-8")
        sdk_lic = (ROOT / "plugin_sdk" / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", fw_lic)
        self.assertIn("MIT License", sdk_lic)

        third = (ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
        self.assertIn("GPL-3.0-or-later", third)
        self.assertIn("Section 7", third)
        self.assertIn("CrowieHuang", third)
        self.assertIn("GPL-2.0-or-later", third)
        self.assertIn("libusb-1.0", third)
        self.assertIn("LGPL-2.1-or-later", third)
        self.assertIn("PyInstaller", third)
        self.assertIn("qiezibufu@gmail.com", third)

        self.assertTrue((ROOT / "CHANGELOG.md").is_file())
        self.assertTrue((ROOT / "docs" / "BENCHMARKS.md").is_file())

    def test_bundled_demo_csrec_valid_with_credits(self) -> None:
        demo_p = bundled_demo_path()
        self.assertIsNotNone(demo_p)
        assert demo_p is not None
        info = inspect_recording(demo_p)
        self.assertTrue(info["valid"], info)
        self.assertFalse(info["truncated_tail"])
        self.assertEqual(info["rtt_samples"], 20000)
        self.assertEqual(info["watch_samples"], 200)
        meta = info["metadata"]
        self.assertTrue(meta.get("demo"))
        self.assertIn("CrowieHuang", meta.get("crafted_by", ""))
        self.assertIn("Antigravity", meta.get("crafted_by", ""))
        self.assertEqual(meta.get("contact"), "qiezibufu@gmail.com")

    def test_replayer_loop_timestamps_strictly_monotonic(self) -> None:
        demo_p = bundled_demo_path()
        assert demo_p is not None
        hub = TelemetryHub()
        replayer = RecordingReplayer(
            hub,
            is_live_busy=lambda: None,
            get_watch_gen=lambda: 0,
            prepare_channels=lambda _m, _f: None,
        )
        try:
            st = replayer.start(demo_p, speed=10.0, loop=True, demo=True)
            self.assertTrue(st["running"])
            self.assertTrue(st["loop"])
            self.assertTrue(st["demo"])

            seen_rtt = []
            deadline = time.perf_counter() + 0.45
            while time.perf_counter() < deadline:
                batch = hub.drain(0, 0, 0.0)
                seen_rtt.extend(batch["stream_batch"])
                time.sleep(0.01)

            self.assertGreater(len(seen_rtt), 22000, f"Expected >1 full 20k loop, got {len(seen_rtt)}")
            ts_list = [t for t, _v in seen_rtt]
            for i in range(1, len(ts_list)):
                self.assertGreater(ts_list[i], ts_list[i - 1], f"Non-monotonic ts at idx={i}")
        finally:
            replayer.stop()
            self.assertFalse(replayer.running)

    def test_ws_start_demo_replay_and_stop(self) -> None:
        async def run_case() -> None:
            import websockets

            server = CortexScopeServer(flush_interval_s=0.02, auth_token="demo-tok")
            async with websockets.serve(server.ws_handler, "127.0.0.1", 0) as ws_srv:
                port = ws_srv.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}/?token=demo-tok") as ws:
                    for _ in range(6):
                        await asyncio.wait_for(ws.recv(), timeout=3.0)
                    await ws.send(json.dumps({"cmd": "start_replay", "demo": True, "speed": 1, "loop": True}))

                    got_replay = None
                    got_watch_ro = False
                    got_stream_ch = False
                    got_binary = False
                    deadline = time.time() + 4.0
                    while time.time() < deadline and not (got_replay and got_watch_ro and got_stream_ch and got_binary):
                        msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                        if isinstance(msg, (bytes, bytearray)) and len(msg) >= 12 and msg[0] == 0xC5 and msg[1] == 0x02:
                            got_binary = True
                        elif isinstance(msg, str):
                            obj = json.loads(msg)
                            if obj.get("type") == "replay_status" and obj.get("running"):
                                got_replay = obj
                            elif obj.get("type") == "watch_synced":
                                vars_list = obj.get("vars") or []
                                got_watch_ro = bool(vars_list) and all(v.get("access") == "read-only" for v in vars_list)
                            elif obj.get("type") == "stream_status" and obj.get("running"):
                                got_stream_ch = str(obj.get("source", "")).startswith("Replay:")

                    self.assertIsNotNone(got_replay)
                    assert got_replay is not None
                    self.assertTrue(got_replay.get("demo"))
                    self.assertTrue(got_replay.get("loop"))
                    self.assertTrue(got_watch_ro)
                    self.assertTrue(got_stream_ch)
                    self.assertTrue(got_binary)

                    await ws.send(json.dumps({"cmd": "stop_replay"}))
                    end_stop = time.time() + 3.0
                    stopped = False
                    while time.time() < end_stop:
                        msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
                        if isinstance(msg, str):
                            obj = json.loads(msg)
                            if obj.get("type") == "replay_status" and not obj.get("running"):
                                stopped = True
                                break
                    self.assertTrue(stopped)
            server.shutdown()

        asyncio.run(run_case())

    def test_security_and_packaging_guards(self) -> None:
        main_src = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn('Access-Control-Allow-Origin", "*"', main_src)
        self.assertEqual(
            _redact_ui_url("http://127.0.0.1:18080/?ws_port=18765&token=secret123&chrome=win"),
            "http://127.0.0.1:18080/?ws_port=18765&token=<redacted>&chrome=win",
        )

        install_sh = (ROOT / "packaging" / "linux" / "install.sh").read_bytes()
        self.assertNotIn(b"\r\n", install_sh)
        self.assertIn(b"Exec=${LAUNCHER}", install_sh)

        # CLI --version Easter egg
        res = subprocess.run(
            [sys.executable, str(ROOT / "backend" / "main.py"), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("CrowieHuang", res.stdout)
        self.assertIn("Antigravity", res.stdout)
        self.assertIn("qiezibufu@gmail.com", res.stdout)

        # Ensure server.py stays strictly <= 800 lines
        server_lines = len((ROOT / "backend" / "server.py").read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(server_lines, 800, f"backend/server.py grew to {server_lines} lines")

    def test_firmware_header_defaults_to_4ch_20khz(self) -> None:
        hdr = (ROOT / "firmware_snippets" / "cortexscope_foc_rtt.h").read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: MIT", hdr)
        self.assertIn("#define CORTEXSCOPE_CH_COUNT 4", hdr)
        self.assertIn("#define CORTEXSCOPE_RTT_BUF_SIZE 16384", hdr)
        self.assertIn("cortexscope_foc_send4", hdr)
        self.assertIn("CORTEXSCOPE_PRESET_8CH_10KHZ", hdr)


if __name__ == "__main__":
    unittest.main()
