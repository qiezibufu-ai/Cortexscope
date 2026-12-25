"""End-to-end WebSocket protocol and binary frame tests."""

import asyncio
import json
import math
import socket
import struct
import threading
import time
import unittest

import websockets

from backend.drivers.rtt_stream import JUSTFLOAT_TAIL
from backend.protocol import (
    FRAME_TYPE_STREAM,
    FRAME_TYPE_WATCH,
    decode_frame,
    encode_stream_batch,
    encode_watch_batch,
)
from backend.server import CortexScopeServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_tcp_server(handler):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def runner():
        try:
            conn, _ = srv.accept()
            with conn:
                handler(conn)
        finally:
            srv.close()

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    return port, t


class TestProtocolAndServer(unittest.TestCase):
    def test_binary_frame_roundtrip(self):
        watch_bytes = encode_watch_batch(
            seq_id=7,
            channel_count=2,
            samples=[
                (0.1, [(3.14159265, 0x40490FDB), (math.nan, 0)]),
                (0.2, [(1.0, 0x00000001), (42.0, 0x0000002A)]),
            ],
        )
        decoded = decode_frame(watch_bytes)
        self.assertEqual(decoded["frame_type"], FRAME_TYPE_WATCH)
        self.assertEqual(decoded["channel_count"], 2)
        self.assertEqual(decoded["sample_count"], 2)
        self.assertEqual(decoded["seq_id"], 7)
        self.assertAlmostEqual(decoded["samples"][0][1][0][0], 3.14159265, places=6)
        self.assertEqual(decoded["samples"][0][1][0][1], 0x40490FDB)
        self.assertTrue(math.isnan(decoded["samples"][0][1][1][0]))

        stream_bytes = encode_stream_batch(
            seq_id=9,
            channel_count=3,
            samples=[(0.001, [1.0, -0.5, -0.5]), (0.002, [0.8, -0.4, -0.4])],
        )
        sd = decode_frame(stream_bytes)
        self.assertEqual(sd["frame_type"], FRAME_TYPE_STREAM)
        self.assertEqual(sd["sample_count"], 2)
        self.assertAlmostEqual(sd["samples"][1][1][0], 0.8, places=5)

    def test_end_to_end_ws_openocd_tcl_rtt_and_live_write(self):
        mem = bytearray(struct.pack("<ff", 1.25, 2.50))

        def tcl_handler(conn: socket.socket):
            buf = b""
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buf += chunk
                while b"\x1a" in buf:
                    raw_cmd, buf = buf.split(b"\x1a", 1)
                    cmd = raw_cmd.decode("utf-8").strip()
                    if cmd == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif cmd.startswith("read_memory"):
                        _, addr_s, _w, cnt_s = cmd.split()
                        off = int(addr_s, 16) - 0x20000100
                        cnt = int(cnt_s)
                        vals = struct.unpack_from(f"<{cnt}I", mem, off)
                        conn.sendall((" ".join(f"0x{v:08x}" for v in vals) + "\x1a").encode())
                    elif cmd.startswith("write_memory"):
                        parts = cmd.split()
                        off = int(parts[1], 16) - 0x20000100
                        val_hex = cmd.split("{")[1].split("}")[0].strip()
                        struct.pack_into("<I", mem, off, int(val_hex, 16))
                        conn.sendall(b"\x1a")
                    else:
                        conn.sendall(b"\x1a")

        def rtt_handler(conn: socket.socket):
            try:
                for k in range(20):
                    pkt = struct.pack("<3f", float(k), -float(k) * 0.5, -float(k) * 0.5) + JUSTFLOAT_TAIL
                    conn.sendall(pkt)
                    time.sleep(0.01)
            except OSError:
                pass

        tcl_port, tcl_thread = _start_tcp_server(tcl_handler)
        rtt_port, rtt_thread = _start_tcp_server(rtt_handler)

        async def run():
            port = _free_port()
            server = CortexScopeServer(flush_interval_s=0.015)
            async with websockets.serve(server.ws_handler, "127.0.0.1", port):
                async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                    await ws.send(json.dumps({
                        "cmd": "connect_debugger",
                        "driver": "openocd_tcl",
                        "host": "127.0.0.1",
                        "port": tcl_port,
                    }))
                    await ws.send(json.dumps({
                        "cmd": "set_watch",
                        "vars": [
                            {"name": "iq_ref", "address": "0x20000100", "size": 4, "type": "float"},
                            {"name": "iq", "address": "0x20000104", "size": 4, "type": "float"},
                        ],
                    }))
                    await ws.send(json.dumps({"cmd": "start_sampling", "rate": 100}))
                    await ws.send(json.dumps({
                        "cmd": "start_stream",
                        "source": "rtt_tcp",
                        "host": "127.0.0.1",
                        "port": rtt_port,
                        "protocol": "justfloat",
                        "channels": ["ia", "ib", "ic"],
                    }))
                    await ws.send(json.dumps({
                        "cmd": "write_var",
                        "address": "0x20000100",
                        "size": 4,
                        "type": "float",
                        "value": 6.25,
                    }))

                    got_watch = False
                    got_stream = False
                    got_write_ok = False

                    deadline = asyncio.get_running_loop().time() + 2.5
                    while asyncio.get_running_loop().time() < deadline and not (got_watch and got_stream and got_write_ok):
                        msg = await asyncio.wait_for(ws.recv(), timeout=1.5)
                        if isinstance(msg, bytes):
                            frame = decode_frame(msg)
                            if frame["frame_type"] == FRAME_TYPE_WATCH and frame["sample_count"] > 0:
                                got_watch = True
                            elif frame["frame_type"] == FRAME_TYPE_STREAM and frame["sample_count"] > 0:
                                got_stream = True
                        else:
                            obj = json.loads(msg)
                            if obj.get("type") == "write_ack" and obj.get("ok"):
                                self.assertAlmostEqual(obj["readback_value"], 6.25, places=4)
                                got_write_ok = True

                    self.assertTrue(got_write_ok, "Expected live write readback OK")
                    self.assertTrue(got_watch, "Expected binary 0x01 watch frames")
                    self.assertTrue(got_stream, "Expected binary 0x02 stream frames")
            server.shutdown()

        asyncio.run(run())
        tcl_thread.join(timeout=2)
        rtt_thread.join(timeout=2)

    def test_window_api_file_filters_valid_for_pywebview(self):
        from webview.util import parse_file_type
        from backend.main import WindowAPI

        filters = [
            *WindowAPI.ELF_FILE_TYPES,
            *WindowAPI.SVD_FILE_TYPES,
            "CSV Files (*.csv)",
            "All files (*.*)",
        ]
        for f in filters:
            desc, exts = parse_file_type(f)
            self.assertTrue(desc)
            self.assertTrue(exts)

    def test_winchrome_dll_loads_and_exposes_api(self):
        from backend.main import _load_winchrome
        wc = _load_winchrome()
        for name in ("Attach", "IsMaximized", "ToggleMaximize", "Minimize", "StartDrag"):
            self.assertTrue(hasattr(wc, name), f"Missing WinChrome.{name}")


if __name__ == "__main__":
    unittest.main()
