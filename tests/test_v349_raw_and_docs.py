"""Unit tests for v3.4.9 Raw Monitor throttling, MIT SEGGER_RTT.c/.h, and /firmware-snippets/ HTTP route."""

from __future__ import annotations

import base64
import functools
import re
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from backend.main import _QuietHandler, _get_firmware_snippets_dir
from backend.publisher import TelemetryHub

ROOT = Path(__file__).resolve().parent.parent


class TestV349RawAndDocs(unittest.TestCase):
    def test_raw_preview_caps_and_throttles_rtt_stream_with_exact_counters(self) -> None:
        hub = TelemetryHub()
        hub.set_raw_preview(True)

        # Feed 2000 bytes -> capped at 512 B for preview, full 2000 B counted in rx_bytes
        hub.tap_raw_rx("rtt_stream", b"\xAA" * 2000)
        b1 = hub.drain(0, 0, 0.0)
        self.assertEqual(len(b1["raw_chunks"]), 1)
        self.assertEqual(b1["raw_chunks"][0]["total_rx"], 2000)
        self.assertEqual(b1["raw_chunks"][0]["dropped"], 1488)
        self.assertEqual(len(base64.b64decode(b1["raw_chunks"][0]["b64"])), 512)

        # Immediate follow-up within 100 ms should be throttled (buffered, not emitted yet)
        hub.tap_raw_rx("rtt_stream", b"\xBB" * 100)
        b2 = hub.drain(0, 0, 0.0)
        self.assertEqual(b2["raw_chunks"], [])
        self.assertEqual(hub.raw_stats["rtt_stream"]["rx_bytes"], 2100)

        # After >110 ms, throttled chunk flushes
        time.sleep(0.115)
        b3 = hub.drain(0, 0, 0.0)
        self.assertEqual(len(b3["raw_chunks"]), 1)
        self.assertEqual(b3["raw_chunks"][0]["total_rx"], 2100)

        # Re-enabling preview resets flush timer for immediate emit
        hub.set_raw_preview(False)
        hub.set_raw_preview(True)
        hub.tap_raw_rx("rtt_stream", b"\xCC" * 16)
        b4 = hub.drain(0, 0, 0.0)
        self.assertEqual(len(b4["raw_chunks"]), 1)

    def test_bundled_mit_segger_rtt_files_clean_and_portable(self) -> None:
        sdir = _get_firmware_snippets_dir()
        hdr = (sdir / "SEGGER_RTT.h").read_text(encoding="utf-8")
        src = (sdir / "SEGGER_RTT.c").read_text(encoding="utf-8")

        for content in (hdr, src):
            self.assertIn("SPDX-License-Identifier: MIT", content)
            self.assertIn("CrowieHuang", content)
            self.assertIsNone(re.search(r'^\s*#\s*include\s+"main\.h"', content, re.MULTILINE))

        for sym in (
            "SEGGER_RTT_CB",
            "_SEGGER_RTT",
            "SEGGER_RTT_Init",
            "SEGGER_RTT_ConfigUpBuffer",
            "SEGGER_RTT_ConfigDownBuffer",
            "SEGGER_RTT_WriteNoLock",
            "SEGGER_RTT_Read",
            "SEGGER_RTT_HasData",
        ):
            self.assertIn(sym, hdr)
        self.assertIn("_RTT_DMB()", src)

    def test_firmware_snippets_http_route_whitelist_and_no_cors_star(self) -> None:
        handler = functools.partial(_QuietHandler, directory=str(ROOT / "backend" / "web_dist"))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = int(httpd.server_address[1])
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/firmware-snippets/SEGGER_RTT.h", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))
                body = resp.read().decode("utf-8")
                self.assertIn("SPDX-License-Identifier: MIT", body)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/firmware-snippets/SEGGER_RTT.c", timeout=5) as resp2:
                self.assertEqual(resp2.status, 200)
                self.assertIn("SEGGER_RTT_Init", resp2.read().decode("utf-8"))

            for bad_name in ("../README.md", "unknown.txt", "%2e%2e/README.md"):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/firmware-snippets/{bad_name}", timeout=5)
                self.assertEqual(ctx.exception.code, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=2.0)

    def test_server_py_still_under_800_lines(self) -> None:
        lines = len((ROOT / "backend" / "server.py").read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(lines, 800)


if __name__ == "__main__":
    unittest.main()
