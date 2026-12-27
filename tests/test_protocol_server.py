"""End-to-end WebSocket protocol and binary frame tests."""

import asyncio
import json
import math
import re
import socket
import struct
import sys
import threading
import time
import unittest

import websockets

from backend.drivers.rtt_stream import JUSTFLOAT_TAIL
from backend.memory_packer import MemoryPacker
from backend.protocol import (
    FRAME_TYPE_SERIAL_STREAM,
    FRAME_TYPE_STREAM,
    FRAME_TYPE_WATCH,
    decode_frame,
    encode_stream_batch,
    encode_watch_batch,
)
from backend.server import CortexScopeServer


def _unwrap_catch(cmd: str) -> str:
    m = re.match(r'^set __rc \[catch \{(.*)\} __res\]; format "%d\|%s" \$__rc \$__res$', cmd, re.S)
    return m.group(1) if m else cmd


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

        serial_bytes = encode_stream_batch(
            seq_id=12,
            channel_count=2,
            samples=[(0.01, [1.5, -2.5])],
            frame_type=FRAME_TYPE_SERIAL_STREAM,
        )
        srd = decode_frame(serial_bytes)
        self.assertEqual(srd["frame_type"], FRAME_TYPE_SERIAL_STREAM)
        self.assertEqual(srd["seq_id"], 12)
        self.assertAlmostEqual(srd["samples"][0][1][1], -2.5, places=5)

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
                    outer = raw_cmd.decode("utf-8").strip()
                    inner = _unwrap_catch(outer)
                    wrapped = outer != inner
                    if inner == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif inner.startswith("read_memory"):
                        _, addr_s, _w, cnt_s = inner.split()
                        off = int(addr_s, 16) - 0x20000100
                        cnt = int(cnt_s)
                        vals = struct.unpack_from(f"<{cnt}I", mem, off)
                        body = " ".join(f"0x{v:08x}" for v in vals)
                        conn.sendall(((f"0|{body}" if wrapped else body) + "\x1a").encode())
                    elif inner.startswith("write_memory"):
                        parts = inner.split()
                        off = int(parts[1], 16) - 0x20000100
                        val_hex = inner.split("{")[1].split("}")[0].strip()
                        struct.pack_into("<I", mem, off, int(val_hex, 16))
                        conn.sendall(((f"0|" if wrapped else "") + "\x1a").encode())
                    elif inner == "[target current] curstate":
                        conn.sendall(b"0|running\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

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
                        "reqId": 42,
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
                                self.assertEqual(obj.get("reqId"), 42)
                                self.assertEqual(obj.get("status"), "verified")
                                self.assertAlmostEqual(obj["readback_value"], 6.25, places=4)
                                got_write_ok = True

                    self.assertTrue(got_write_ok, "Expected live write readback OK")
                    self.assertTrue(got_watch, "Expected binary 0x01 watch frames")
                    self.assertTrue(got_stream, "Expected binary 0x02 stream frames")
            server.shutdown()

        asyncio.run(run())
        tcl_thread.join(timeout=2)
        rtt_thread.join(timeout=2)

    def test_write_var_mismatch_and_mmio_protections(self):
        class StubClient:
            connected = True
            last_error = ""
            def __init__(self, read_val: bytes):
                self._rv = read_val
            def write_memory(self, addr: int, data: bytes) -> bool:
                return True
            def read_memory(self, addr: int, length: int) -> bytes:
                return self._rv

        srv = CortexScopeServer()
        # Mismatch: wrote 6.25f, hardware returned 1.0f
        srv.active_client = StubClient(struct.pack("<f", 1.0))  # type: ignore[assignment]
        res = srv._write_var_sync({"reqId": 7, "address": "0x20000100", "size": 4, "type": "float", "value": 6.25})
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "mismatch")
        self.assertEqual(res["reqId"], 7)

        # Read-only rejected
        ro = srv._write_var_sync({"reqId": 8, "address": "0x40012C00", "size": 4, "type": "uint32", "value": 1, "access": "read-only"})
        self.assertFalse(ro["ok"])
        self.assertEqual(ro["status"], "failed")

        # W1C bitfield RMW rejected
        w1c = srv._write_var_sync({
            "reqId": 9, "address": "0x40012C10", "size": 4, "type": "uint32", "value": 1,
            "bitOffset": 0, "bitSize": 1, "modifiedWriteValues": "oneToClear",
        })
        self.assertFalse(w1c["ok"])
        self.assertEqual(w1c["status"], "failed")

        # Write-only skips readback and returns unverified
        wo = srv._write_var_sync({"reqId": 10, "address": "0x40020018", "size": 4, "type": "uint32", "value": 1, "access": "write-only"})
        self.assertTrue(wo["ok"])
        self.assertEqual(wo["status"], "unverified")

        # readAction=clear bitfield RMW rejected (never reads register!)
        rc_rmw = srv._write_var_sync({
            "reqId": 11, "address": "0x40011004", "size": 4, "type": "uint32", "value": 1,
            "bitOffset": 0, "bitSize": 1, "readAction": "clear",
        })
        self.assertFalse(rc_rmw["ok"])
        self.assertEqual(rc_rmw["status"], "failed")

        # +Inf float readback must be JSON-safe (None instead of Infinity)
        srv.active_client = StubClient(struct.pack("<f", math.inf))  # type: ignore[assignment]
        inf_res = srv._write_var_sync({"reqId": 12, "address": "0x20000100", "size": 4, "type": "float", "value": math.inf})
        self.assertIsNone(inf_res["readback_value"])
        json.dumps(inf_res, allow_nan=False)

        # Unsafe periodic MMIO skipped from memory_packer blocks
        packer = MemoryPacker()
        blocks, specs = packer.pack_watch_items([
            {"name": "GPIOA->BSRR", "address": "0x40020018", "size": 4, "type": "uint32", "access": "write-only"},
            {"name": "USART1->DR", "address": "0x40011004", "size": 4, "type": "uint32", "readAction": "clear"},
            {"name": "foc_iq", "address": "0x20000100", "size": 4, "type": "float"},
        ])
        self.assertEqual(len(blocks), 1)
        self.assertFalse(specs[0].pollable)
        self.assertFalse(specs[1].pollable)
        self.assertTrue(specs[2].pollable)

    def test_read_registers_warns_when_target_running(self):
        class RunningStub:
            connected = True
            name = "OpenOCD TCL RPC"
            class capabilities:
                registers = True
            def read_registers(self):
                return {}
            def get_target_state(self):
                return "running"

        srv = CortexScopeServer()
        srv.active_client = RunningStub()  # type: ignore[assignment]
        regs, warn = srv._read_registers_sync()
        self.assertEqual(regs, {})
        self.assertIn("running", warn)
        self.assertIn("halt", warn)

    def test_window_api_file_filters_valid_for_pywebview(self):
        from webview.util import parse_file_type
        from backend.main import WindowAPI

        filters = [
            *WindowAPI.ELF_FILE_TYPES,
            *WindowAPI.SVD_FILE_TYPES,
            *WindowAPI.WORKSPACE_FILE_TYPES,
            *WindowAPI.PLUGIN_FILE_TYPES,
            "CSV Files (*.csv)",
            "CortexScope Workspace (*.json)",
            "All files (*.*)",
        ]
        for f in filters:
            desc, exts = parse_file_type(f)
            self.assertTrue(desc)
            self.assertTrue(exts)

    @unittest.skipUnless(sys.platform.startswith("win"), "WinChrome.dll is Windows-only")
    def test_winchrome_dll_loads_and_exposes_api(self):
        from backend.main import _get_winchrome_dll, _load_winchrome
        if not _get_winchrome_dll().is_file():
            self.skipTest("WinChrome.dll not built in this environment")
        wc = _load_winchrome()
        for name in ("Attach", "IsMaximized", "ToggleMaximize", "Minimize", "StartDrag", "SetTheme"):
            self.assertTrue(hasattr(wc, name), f"Missing WinChrome.{name}")

    def test_cross_platform_discovery_and_window_api_safety(self):
        from types import SimpleNamespace
        from backend.main import WindowAPI
        from backend.openocd_launcher import discover_openocd, discover_openocd_scripts
        from backend.drivers.jlink_dll import discover_jlink_dll

        # Discovery functions must run cleanly without raising on any OS
        ocd = discover_openocd()
        _ = discover_openocd_scripts(ocd)
        _ = discover_jlink_dll()

        # WindowAPI must not crash when native handle is GTK/Qt (no .Handle attribute)
        api = WindowAPI()
        api.set_window(SimpleNamespace(native=SimpleNamespace(is_maximized=lambda: True)))
        self.assertEqual(api._get_hwnd(), 0)
        self.assertTrue(api.is_maximized())
        self.assertFalse(api.start_drag())

        api.set_window(SimpleNamespace(native=SimpleNamespace(isMaximized=lambda: False)))
        self.assertFalse(api.is_maximized())

        # Cross-platform basename extraction for Windows paths loaded on Linux/POSIX
        from backend.server import _path_basename
        self.assertEqual(_path_basename(r"F:\fw\PMW3901.elf"), "PMW3901.elf")
        self.assertEqual(_path_basename("/home/dev/fw/PMW3901.elf"), "PMW3901.elf")
        self.assertEqual(_path_basename(""), "")

    def test_bundled_openocd_priority_and_scripts_flag(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from backend.openocd_launcher import OpenOCDLauncher, discover_openocd_with_source

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            exe_name = "openocd.exe" if os.name == "nt" else "openocd"
            env_exe = root / "env_ocd" / exe_name
            bundled_exe = root / "bundled" / "bin" / exe_name
            sys_exe = root / "sys" / exe_name
            scripts_dir = root / "bundled" / "openocd" / "scripts"
            scripts_dir.mkdir(parents=True)
            for p in (env_exe, bundled_exe, sys_exe):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("#!/bin/sh\n", encoding="utf-8")
                if os.name != "nt":
                    p.chmod(0o755)

            # 1. env override beats bundled and system
            with patch.dict(os.environ, {"CORTEXSCOPE_OPENOCD_PATH": str(env_exe)}), \
                 patch("backend.openocd_launcher.discover_bundled_openocd", return_value=str(bundled_exe)), \
                 patch("backend.openocd_launcher.shutil.which", return_value=str(sys_exe)):
                self.assertEqual(discover_openocd_with_source(), (str(env_exe), "env"))

            # 2. bundled beats system when env is absent
            with patch.dict(os.environ, {}, clear=False) as env_map:
                env_map.pop("CORTEXSCOPE_OPENOCD_PATH", None)
                with patch("backend.openocd_launcher.discover_bundled_openocd", return_value=str(bundled_exe)), \
                     patch("backend.openocd_launcher.shutil.which", return_value=str(sys_exe)):
                    self.assertEqual(discover_openocd_with_source(), (str(bundled_exe), "bundled"))

            # 3. system used when neither env nor bundled exists
            with patch.dict(os.environ, {}, clear=False) as env_map:
                env_map.pop("CORTEXSCOPE_OPENOCD_PATH", None)
                with patch("backend.openocd_launcher.discover_bundled_openocd", return_value=None), \
                     patch("backend.openocd_launcher.shutil.which", return_value=str(sys_exe)):
                    self.assertEqual(discover_openocd_with_source(), (str(sys_exe), "system"))

            # 4. OpenOCDLauncher.start() passes -s <scripts> before -f
            captured_cmds = []

            class ImmediateExitProc:
                pid = 12345
                stdout = None
                def poll(self):
                    return 1
                def wait(self, timeout=None):
                    return 1
                def terminate(self):
                    pass
                def kill(self):
                    pass

            def fake_popen(cmd, **_kw):
                captured_cmds.append(list(cmd))
                return ImmediateExitProc()

            launcher = OpenOCDLauncher()
            with patch("backend.openocd_launcher._is_port_open", return_value=False), \
                 patch("backend.openocd_launcher.discover_openocd", return_value=str(bundled_exe)), \
                 patch("backend.openocd_launcher.discover_openocd_scripts", return_value=scripts_dir), \
                 patch("backend.openocd_launcher.subprocess.Popen", side_effect=fake_popen):
                launcher.start(interface="cmsis-dap", target="stm32f4x")

            self.assertEqual(len(captured_cmds), 1)
            cmd = captured_cmds[0]
            self.assertEqual(cmd[0], str(bundled_exe))
            self.assertEqual(cmd[1:3], ["-s", str(scripts_dir)])
            self.assertEqual(cmd[3:5], ["-f", "interface/cmsis-dap.cfg"])

    def test_user_plugins_rpc_and_http_serving(self):
        import tempfile
        import urllib.error
        import urllib.request
        from pathlib import Path
        from unittest.mock import patch
        from backend.main import _start_http_server

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            plugins_dir = tmp / "plugins"
            web_dir = tmp / "web_dist"
            web_dir.mkdir(parents=True)
            (web_dir / "index.html").write_text("<html></html>", encoding="utf-8")

            sample_js = "export default { kind: 'demo_ext', title: 'Demo', description: 'ok', create() { return {} } };\n"

            async def run():
                port = _free_port()
                server = CortexScopeServer(flush_interval_s=0.05)

                async def recv_until(ws, target_type, timeout=1.5):
                    deadline = asyncio.get_running_loop().time() + timeout
                    seen = []
                    while asyncio.get_running_loop().time() < deadline:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                        seen.append(msg)
                        if msg.get("type") == target_type:
                            return msg
                    raise AssertionError(f"Did not receive {target_type}; seen={seen}")

                with patch("backend.server.PLUGINS_DIR", plugins_dir):
                    httpd, http_port = _start_http_server(web_dir, 0)
                    try:
                        async with websockets.serve(server.ws_handler, "127.0.0.1", port):
                            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                                # 1. Initial list is empty
                                await ws.send(json.dumps({"cmd": "list_plugins"}))
                                lst0 = await recv_until(ws, "plugins_list")
                                self.assertEqual(lst0["items"], [])

                                # 2. Reject invalid extension
                                await ws.send(json.dumps({
                                    "cmd": "import_plugin",
                                    "filename": "bad.py",
                                    "content": "print(1)",
                                }))
                                err_ext = await recv_until(ws, "error")
                                self.assertIn(".js", err_ext["message"])

                                # 3. Import valid plugin (path traversal stripped safely to basename)
                                await ws.send(json.dumps({
                                    "cmd": "import_plugin",
                                    "filename": "../demo_ext.js",
                                    "content": sample_js,
                                }))
                                imp = await recv_until(ws, "plugin_imported")
                                self.assertEqual(imp["filename"], "demo_ext.js")
                                lst1 = await recv_until(ws, "plugins_list")
                                self.assertEqual(len(lst1["items"]), 1)
                                url_path = lst1["items"][0]["url"]
                                self.assertTrue(url_path.startswith("/user-plugins/demo_ext.js?v="))

                                # 4. HTTP serves ESM JS with no-store cache headers
                                with urllib.request.urlopen(f"http://127.0.0.1:{http_port}{url_path}") as resp:
                                    self.assertEqual(resp.status, 200)
                                    self.assertIn("javascript", resp.headers.get("Content-Type", ""))
                                    self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
                                    self.assertEqual(resp.read().decode("utf-8"), sample_js)

                                # 5. HTTP rejects traversal and missing/non-js paths
                                for bad_path in (
                                    "/user-plugins/%2e%2e/secret.js",
                                    "/user-plugins/.hidden.js",
                                    "/user-plugins/missing.js",
                                    "/user-plugins/demo_ext.txt",
                                ):
                                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                                        urllib.request.urlopen(f"http://127.0.0.1:{http_port}{bad_path}")
                                    self.assertEqual(ctx.exception.code, 404)

                                # 6. Delete plugin removes file and HTTP now returns 404
                                await ws.send(json.dumps({"cmd": "delete_plugin", "filename": "demo_ext.js"}))
                                del_msg = await recv_until(ws, "plugin_deleted")
                                self.assertEqual(del_msg["filename"], "demo_ext.js")
                                lst2 = await recv_until(ws, "plugins_list")
                                self.assertEqual(lst2["items"], [])
                    finally:
                        httpd.shutdown()
                        httpd.server_close()
                server.shutdown()

            asyncio.run(run())

    def test_independent_serial_and_raw_data_monitor(self):
        import base64
        from unittest.mock import patch
        from backend.drivers.serial_stream import SerialStreamSource

        rtt_rx = []

        def rtt_server(conn: socket.socket):
            try:
                conn.sendall(struct.pack("<2f", 1.25, -2.5) + JUSTFLOAT_TAIL)
                conn.settimeout(0.8)
                try:
                    data = conn.recv(128)
                    if data:
                        rtt_rx.append(data)
                except OSError:
                    pass
                time.sleep(0.25)
            except OSError:
                pass

        rtt_port, rtt_thread = _start_tcp_server(rtt_server)
        ser_tx = []

        def fake_serial_start(self, on_sample, on_text=None, on_batch=None, on_stop=None, on_diag=None, on_channels_detected=None, on_raw=None):
            self.running = True
            self._fake_write = lambda b: ser_tx.append(b) or len(b)
            if on_raw is not None:
                on_raw(b"1.0,2.5\n")
            if on_channels_detected is not None:
                on_channels_detected(2)
            if on_batch is not None:
                on_batch([(0.05, [1.0, 2.5])])
            if on_text is not None:
                on_text("hello com\n")
            return True

        def fake_serial_write(self, data: bytes) -> int:
            ser_tx.append(data)
            return len(data)

        def fake_serial_stop(self):
            self.running = False

        async def run():
            port = _free_port()
            server = CortexScopeServer(flush_interval_s=0.015)
            with patch.object(SerialStreamSource, "start", fake_serial_start), \
                 patch.object(SerialStreamSource, "write_bytes", fake_serial_write), \
                 patch.object(SerialStreamSource, "stop", fake_serial_stop):
                async with websockets.serve(server.ws_handler, "127.0.0.1", port):
                    async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                        await ws.send(json.dumps({
                            "cmd": "start_stream",
                            "source": "rtt_tcp",
                            "host": "127.0.0.1",
                            "port": rtt_port,
                            "protocol": "justfloat",
                            "channels": ["ia", "ib"],
                        }))
                        await ws.send(json.dumps({
                            "cmd": "start_serial",
                            "serial_port": "COM99",
                            "baudrate": 115200,
                            "protocol": "firewater",
                            "channels": [],
                        }))
                        await ws.send(json.dumps({
                            "cmd": "send_raw",
                            "target": "serial",
                            "data": "AT+INFO",
                            "is_hex": False,
                            "append_crlf": True,
                        }))
                        await ws.send(json.dumps({
                            "cmd": "send_raw",
                            "target": "serial",
                            "data": "AA 55",
                            "is_hex": True,
                        }))
                        await ws.send(json.dumps({
                            "cmd": "send_raw",
                            "target": "serial",
                            "data": "ZZ",
                            "is_hex": True,
                        }))

                        got_serial_frame = False
                        got_raw_rtt = False
                        got_raw_ser_rx = False
                        got_raw_ser_tx = False
                        got_bad_hex_err = False
                        deadline = asyncio.get_running_loop().time() + 2.5
                        while asyncio.get_running_loop().time() < deadline and not (
                            got_serial_frame and got_raw_rtt and got_raw_ser_rx and got_raw_ser_tx and got_bad_hex_err
                        ):
                            msg = await asyncio.wait_for(ws.recv(), timeout=1.5)
                            if isinstance(msg, bytes):
                                f = decode_frame(msg)
                                if f["frame_type"] == FRAME_TYPE_SERIAL_STREAM and f["sample_count"] > 0:
                                    got_serial_frame = True
                            else:
                                obj = json.loads(msg)
                                if obj.get("type") == "raw_data":
                                    for ch in obj.get("chunks", []):
                                        if ch["source"] == "rtt_stream" and ch["dir"] == "rx":
                                            got_raw_rtt = True
                                        if ch["source"] == "serial" and ch["dir"] == "rx":
                                            self.assertEqual(base64.b64decode(ch["b64"]), b"1.0,2.5\n")
                                            got_raw_ser_rx = True
                                        if ch["source"] == "serial" and ch["dir"] == "tx":
                                            got_raw_ser_tx = True
                                elif obj.get("type") == "error" and obj.get("scope") == "raw":
                                    got_bad_hex_err = True

                        self.assertTrue(got_serial_frame, "Expected binary 0x03 serial stream frame")
                        self.assertTrue(got_raw_rtt, "Expected raw_data RX from RTT stream")
                        self.assertTrue(got_raw_ser_rx, "Expected raw_data RX from Serial")
                        self.assertTrue(got_raw_ser_tx, "Expected raw_data TX echo from Serial")
                        self.assertTrue(got_bad_hex_err, "Expected invalid HEX error")
                        self.assertEqual(ser_tx, [b"AT+INFO\r\n", b"\xaa\x55"])

                        # Stopping RTT stream and disconnecting debugger must NOT stop independent Serial
                        server._stop_stream_sync()
                        server._disconnect_sync(stop_rtt_stream=True)
                        self.assertIsNotNone(server.active_serial)
                        self.assertTrue(server.active_serial.running)
            server.shutdown()

        asyncio.run(run())
        rtt_thread.join(timeout=2)

    def test_workspace_crud_import_export(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        self.assertEqual(CortexScopeServer._safe_workspace_name("../evil"), "evil")
        self.assertEqual(CortexScopeServer._safe_workspace_name(".."), "default")
        self.assertEqual(CortexScopeServer._safe_workspace_name("CON"), "ws_CON")
        self.assertEqual(CortexScopeServer._safe_workspace_name("蓝桥杯 G4"), "蓝桥杯_G4")

        with tempfile.TemporaryDirectory() as tmpdir:
            ws_dir = Path(tmpdir) / "workspaces"
            ext_file = Path(tmpdir) / "ext_foc.json"
            sample_payload = {
                "schemaVersion": 2,
                "elfPath": r"F:\fw\PMW3901.elf",
                "vars": [{"name": "ia", "address": "0x2000000C", "size": 4, "type": "float"}],
                "layout": [{"kind": "scope", "cfg": {}, "x": 0, "y": 0, "w": 100, "h": 100, "fold": False, "max": False}],
                "rate": 200,
                "settings": {"target": "stm32f1x"},
            }
            ext_file.write_text(json.dumps(sample_payload), encoding="utf-8")

            async def run():
                port = _free_port()
                server = CortexScopeServer(flush_interval_s=0.05)

                async def recv_until(ws, target_type, timeout=1.5):
                    deadline = asyncio.get_running_loop().time() + timeout
                    seen = []
                    while asyncio.get_running_loop().time() < deadline:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                        seen.append(msg)
                        if msg.get("type") == target_type:
                            return msg, seen
                    raise AssertionError(f"Did not receive {target_type}; seen={seen}")

                with patch("backend.server.WORKSPACE_DIR", ws_dir):
                    async with websockets.serve(server.ws_handler, "127.0.0.1", port):
                        async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                            # 1. Save + list metadata
                            await ws.send(json.dumps({"cmd": "save_workspace", "name": "foc_base", "payload": sample_payload}))
                            await recv_until(ws, "workspace_saved")
                            lst, _ = await recv_until(ws, "workspaces_list")
                            self.assertIn("foc_base", lst["names"])
                            it = lst["items"][0]
                            self.assertEqual(it["var_count"], 1)
                            self.assertEqual(it["panel_count"], 1)
                            self.assertEqual(it["rate"], 200)
                            self.assertEqual(it["elf_name"], "PMW3901.elf")
                            self.assertEqual(it["target"], "stm32f1x")
                            self.assertTrue(it["valid"])

                            # 2. Export returns workspace_export_data (NOT workspace_data)
                            await ws.send(json.dumps({"cmd": "export_workspace", "name": "foc_base"}))
                            exp_msg, seen = await recv_until(ws, "workspace_export_data")
                            self.assertEqual(exp_msg["name"], "foc_base")
                            self.assertEqual(exp_msg["payload"]["rate"], 200)
                            self.assertFalse(any(m.get("type") == "workspace_data" for m in seen))

                            # 3. Rename normal + case-only + collision rejection
                            await ws.send(json.dumps({"cmd": "rename_workspace", "old_name": "foc_base", "new_name": "foc_a"}))
                            ren, _ = await recv_until(ws, "workspace_renamed")
                            self.assertEqual(ren["new_name"], "foc_a")
                            await recv_until(ws, "workspaces_list")

                            await ws.send(json.dumps({"cmd": "rename_workspace", "old_name": "foc_a", "new_name": "FOC_A"}))
                            ren_case, _ = await recv_until(ws, "workspace_renamed")
                            self.assertEqual(ren_case["new_name"], "FOC_A")
                            await recv_until(ws, "workspaces_list")
                            self.assertIn("FOC_A", [p.stem for p in ws_dir.glob("*.json")])

                            await ws.send(json.dumps({"cmd": "save_workspace", "name": "other", "payload": sample_payload}))
                            await recv_until(ws, "workspace_saved")
                            await recv_until(ws, "workspaces_list")

                            await ws.send(json.dumps({"cmd": "rename_workspace", "old_name": "other", "new_name": "FOC_A"}))
                            err_col, _ = await recv_until(ws, "error")
                            self.assertIn("已存在", err_col["message"])

                            # 4. Import from content + auto-deduplicate + auto_load
                            await ws.send(json.dumps({
                                "cmd": "import_workspace",
                                "filename": "FOC_A.json",
                                "content": json.dumps(sample_payload),
                                "auto_load": True,
                            }))
                            imp1, _ = await recv_until(ws, "workspace_imported")
                            self.assertTrue(imp1["renamed"])
                            self.assertEqual(imp1["name"], "FOC_A_2")
                            await recv_until(ws, "workspaces_list")
                            loaded, _ = await recv_until(ws, "workspace_data")
                            self.assertEqual(loaded["name"], "FOC_A_2")

                            # 5. Import from path + envelope {name, payload}
                            await ws.send(json.dumps({"cmd": "import_workspace", "path": str(ext_file)}))
                            imp2, _ = await recv_until(ws, "workspace_imported")
                            self.assertEqual(imp2["name"], "ext_foc")
                            await recv_until(ws, "workspaces_list")

                            await ws.send(json.dumps({
                                "cmd": "import_workspace",
                                "filename": "ignored.json",
                                "content": json.dumps({"name": "wrapped_ws", "payload": sample_payload}),
                            }))
                            imp3, _ = await recv_until(ws, "workspace_imported")
                            self.assertEqual(imp3["name"], "wrapped_ws")
                            await recv_until(ws, "workspaces_list")

                            # 6. Invalid JSON import rejected
                            await ws.send(json.dumps({
                                "cmd": "import_workspace",
                                "filename": "bad.json",
                                "content": "{not json",
                            }))
                            bad_err, _ = await recv_until(ws, "error")
                            self.assertIn("导入工作区失败", bad_err["message"])

                            # 7. Corrupt file visible with valid=False and deletable
                            (ws_dir / "broken.json").write_text("{corrupt", encoding="utf-8")
                            await ws.send(json.dumps({"cmd": "list_workspaces"}))
                            lst2, _ = await recv_until(ws, "workspaces_list")
                            broken = next(x for x in lst2["items"] if x["name"] == "broken")
                            self.assertFalse(broken["valid"])

                            await ws.send(json.dumps({"cmd": "delete_workspace", "name": "broken"}))
                            dmsg, _ = await recv_until(ws, "workspace_deleted")
                            self.assertEqual(dmsg["name"], "broken")
                            lst3, _ = await recv_until(ws, "workspaces_list")
                            self.assertNotIn("broken", lst3["names"])

                            await ws.send(json.dumps({"cmd": "delete_workspace", "name": "no_such_ws"}))
                            derr, _ = await recv_until(ws, "error")
                            self.assertIn("不存在", derr["message"])
                server.shutdown()

            asyncio.run(run())

    def test_openocd_launcher_probe_lost_kills_zombie_and_cleans_server(self):
        import io
        from backend.openocd_launcher import OpenOCDLauncher

        # 1. Pre-occupied port check in OpenOCDLauncher.start()
        busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        busy_port = busy.getsockname()[1]
        try:
            launcher_busy = OpenOCDLauncher()
            res = launcher_busy.start(tcl_port=busy_port)
            self.assertFalse(res["running"])
            self.assertIn("占用", res["error"])
        finally:
            busy.close()

        # 2. Simulate USB probe disconnect line in _pump_output killing zombie & invoking callback
        exits = []
        srv = CortexScopeServer()

        class FakeProc:
            def __init__(self):
                self.pid = 99999
                self.killed = False
                self.stdout = io.StringIO("Error: LIBUSB_ERROR_NO_DEVICE\n")
            def poll(self):
                return -9 if self.killed else None
            def kill(self):
                self.killed = True
            def terminate(self):
                self.killed = True
            def wait(self, timeout=None):
                return -9 if self.killed else 0

        fake_proc = FakeProc()
        srv.openocd._proc = fake_proc  # type: ignore[assignment]
        srv.openocd._stopping = False
        srv.openocd._probe_lost = False
        srv.openocd.on_exit = lambda rc, reason="exited": (exits.append((rc, reason)), srv._on_openocd_exit(rc, reason))

        class StubClient:
            connected = True
            name = "OpenOCD TCL RPC"
            class capabilities:
                live_write = True
                rtt = True
                registers = True
            def close(self):
                self.connected = False

        srv.active_client = StubClient()  # type: ignore[assignment]
        srv.active_driver_id = "openocd_tcl"
        srv.is_sampling = False
        srv._last_stream_cfg = {"source": "rtt_tcp", "protocol": "justfloat"}

        srv.openocd._pump_output(fake_proc)  # type: ignore[arg-type]
        self.assertTrue(fake_proc.killed)
        self.assertEqual(exits, [(-9, "probe_disconnected")])

        # Wait for async cleanup thread to finish clearing active_client
        deadline = time.perf_counter() + 2.0
        while srv.active_client is not None and time.perf_counter() < deadline:
            time.sleep(0.02)
        self.assertIsNone(srv.active_client)
        self.assertEqual(srv.active_driver_id, "")
        self.assertIsNotNone(srv._last_stream_cfg)  # preserved for one-click reconnect
        self.assertTrue(any(ev.get("type") == "error" and "USB 已断开" in ev.get("message", "") for ev in srv._event_queue))

    def test_disconnect_and_reset_resume_commands(self):
        from backend.drivers.serial_stream import SerialStreamSource
        from backend.drivers.openocd_tcl import OpenOCDTCLClient

        srv = CortexScopeServer()

        class FakeTCL(OpenOCDTCLClient):
            def __init__(self):
                super().__init__()
                self.connected = True
            def close(self):
                self.connected = False
            def reset_run(self):
                return True, "running", ["reset ok"]
            def resume_target(self):
                return True, "running", ["resume ok"]

        fake_ser = SerialStreamSource("COM99", 921600)
        fake_ser.running = True
        fake_ser.stop = lambda: setattr(fake_ser, "running", False)  # type: ignore[method-assign]

        srv.active_client = FakeTCL()
        srv.active_driver_id = "openocd_tcl"
        srv.active_stream = fake_ser
        srv.stream_channels = ["ia", "ib"]

        # disconnect_debugger must NOT kill an unrelated Serial COM stream
        srv._disconnect_sync(stop_rtt_stream=True)
        self.assertIsNone(srv.active_client)
        self.assertTrue(fake_ser.running)

        # reset_target and resume_target RPCs work cleanly
        srv.active_client = FakeTCL()
        srv.active_driver_id = "openocd_tcl"
        r_rst = srv._reset_target_sync()
        self.assertTrue(r_rst["ok"])
        self.assertEqual(srv.target_state, "running")
        r_res = srv._resume_target_sync()
        self.assertTrue(r_res["ok"])
        self.assertEqual(srv.target_state, "running")

    def test_v250_audit_regressions(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from backend.drivers.rtt_stream import RTTStreamSource

        # 1. encode_stream_batch clamps >float32 values instead of OverflowError
        frame = encode_stream_batch(seq_id=1, channel_count=1, samples=[(0.1, [1e39])])
        decoded = decode_frame(frame)
        self.assertTrue(math.isinf(decoded["samples"][0][1][0]))

        # 2. import_workspace validates vars addresses
        with self.assertRaises(ValueError):
            CortexScopeServer._validate_workspace_payload({
                "vars": [{"name": "x", "address": "2000ABCD", "type": "uint32", "size": 4}]
            })

        # 3. Auto-channel race: callback firing synchronously inside src.start() must still update stream_channels
        def instant_start(self, on_sample, on_text=None, on_batch=None, on_stop=None, on_diag=None, on_channels_detected=None, on_raw=None):
            self.running = True
            if on_channels_detected is not None:
                on_channels_detected(3)
            return True

        srv = CortexScopeServer()
        with patch.object(RTTStreamSource, "start", instant_start):
            st = srv._start_stream_sync({"source": "rtt_tcp", "protocol": "justfloat", "channels": []})
        self.assertTrue(st["running"])
        self.assertEqual(len(st["channels"]), 3)
        srv.active_stream = None

        # 4. USB drop preserves _sampling_desired even if sampler exited first
        srv._sampling_desired = True
        srv.is_sampling = False
        srv._cleanup_after_openocd_exit(srv._ocd_session_gen, -9, "probe_disconnected")
        self.assertTrue(srv._was_sampling_before_drop)

        # 5. Genuine IEEE-754 NaN (raw_bits=0x7FC00000) does NOT trigger recovery
        srv_nan = CortexScopeServer()
        recovery_called = []
        srv_nan._schedule_target_recovery = lambda trig: recovery_called.append(trig)  # type: ignore[method-assign]

        class NanClient:
            connected = True
            class capabilities:
                @staticmethod
                def to_dict():
                    return {"live_write": True, "rtt": True, "registers": True}
            def read_memory_blocks(self, blocks, count):
                return [(math.nan, 0x7FC00000)]
            def get_target_state(self):
                return "running"

        srv_nan.active_client = NanClient()  # type: ignore[assignment]
        srv_nan._set_watch_sync([{"name": "f", "address": "0x20000000", "size": 4, "type": "float"}])
        stop_ev = threading.Event()
        t = threading.Thread(target=srv_nan._sampling_worker, args=(stop_ev, 200), daemon=True)
        t.start()
        time.sleep(0.15)
        stop_ev.set()
        t.join(timeout=1.0)
        self.assertEqual(recovery_called, [])

        # 6. External OpenOCD reconnect does NOT attempt openocd.start() when port is already listening
        ext_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ext_srv.bind(("127.0.0.1", 0))
        ext_srv.listen(1)
        ext_port = ext_srv.getsockname()[1]

        def accept_loop():
            try:
                ext_srv.settimeout(1.0)
                while True:
                    try:
                        conn, _ = ext_srv.accept()
                    except OSError:
                        break
                    with conn:
                        buf = b""
                        while True:
                            chunk = conn.recv(512)
                            if not chunk:
                                break
                            buf += chunk
                            while b"\x1a" in buf:
                                raw, buf = buf.split(b"\x1a", 1)
                                if b"curstate" in raw:
                                    conn.sendall(b"0|running\x1a")
                                elif b"version" in raw:
                                    conn.sendall(b"OpenOCD 0.12.0\x1a")
                                else:
                                    conn.sendall(b"0|\x1a")
            finally:
                ext_srv.close()

        at = threading.Thread(target=accept_loop, daemon=True)
        at.start()
        srv_ext = CortexScopeServer()
        started_ocd = []
        srv_ext.openocd.start = lambda **kw: (started_ocd.append(kw) or {"running": False})  # type: ignore[method-assign]
        res = srv_ext._reconnect_all_sync({
            "ocd": {"interface": "cmsis-dap", "target": "stm32f1x", "speed_khz": 4000},
            "conn": {"driver": "openocd_tcl", "host": "127.0.0.1", "port": ext_port},
        })
        self.assertTrue(res["ok"])
        self.assertEqual(started_ocd, [])
        srv_ext._disconnect_sync()
        ext_srv.close()
        at.join(timeout=2)

    def test_v291_codex_review_regressions(self):
        import base64
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from backend.drivers.rtt_stream import FrameStreamDecoder

        # 1) Atomic _set_watch_sync keeps previous valid config on failure and emits watch_ack ok=False
        srv = CortexScopeServer()
        ok_ack = srv._set_watch_sync([{"name": "ok_var", "address": "0x20000000", "type": "uint32", "size": 4}])
        self.assertTrue(ok_ack["ok"])
        bad_ack = srv._set_watch_sync([{"name": "bad", "address": "0x20000000", "type": "uint32", "size": 4, "bitSize": "<b>x</b>"}])
        self.assertFalse(bad_ack["ok"])
        self.assertEqual(bad_ack["type"], "watch_ack")
        self.assertEqual(srv.watched_vars[0]["name"], "ok_var")
        self.assertEqual(len(srv.watch_specs), 1)

        # 2) Workspace validation rejects non-integer / injected bitSize or bitOffset
        with self.assertRaises(ValueError):
            srv._validate_workspace_payload({
                "vars": [{"name": "x", "address": "0x20000000", "size": 4, "bitSize": "<img src=x>"}]
            })
        with self.assertRaises(ValueError):
            srv._validate_workspace_payload({
                "vars": [{"name": "x", "address": "0x20000000", "size": 4, "bitOffset": True}]
            })

        # 3) Incremental UTF-8 decoder handles split multibyte characters without corruption
        dec = FrameStreamDecoder("raw_text", 1)
        out = []
        raw_utf8 = "€中文".encode("utf-8")
        for b in raw_utf8:
            dec.feed(bytes([b]), lambda _v: None, on_text=out.append)
        self.assertEqual("".join(out), "€中文")

        # 4) Disconnecting without owning an RTT console does not stop external RTT servers
        called = []

        class MockTCL:
            connected = True
            def stop_rtt_server(self, port):
                called.append(("stop_rtt_server", port))
            def stop_rtt(self):
                called.append(("stop_rtt",))
            def close(self):
                called.append(("close",))

        srv.active_client = MockTCL()  # type: ignore[assignment]
        srv.active_console = None
        srv._rtt_running = False
        srv._console_server_owned = False
        srv._disconnect_sync(stop_rtt_stream=False)
        self.assertEqual(called, [("close",)])

        # 5) Raw TX flushes pending RX first so chronological order is preserved
        class MockSerial:
            running = True
            def write_bytes(self, data: bytes) -> int:
                return len(data)

        srv2 = CortexScopeServer()
        srv2.active_serial = MockSerial()  # type: ignore[assignment]
        srv2._tap_raw_rx("serial", b"RESP1:")
        srv2._send_raw_sync({"target": "serial", "data": "CMD", "is_hex": False, "append_crlf": False})
        srv2._tap_raw_rx("serial", b"OK")
        with srv2._queue_lock:
            evs = list(srv2._raw_events)
        self.assertEqual([(e["dir"], e["b64"]) for e in evs], [
            ("rx", base64.b64encode(b"RESP1:").decode("ascii")),
            ("tx", base64.b64encode(b"CMD").decode("ascii")),
        ])

        # 6) Exact plugin delete does not collide between a.b.js and ab.js
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch("backend.server.PLUGINS_DIR", Path(tmpdir)):
                p_ab = Path(tmpdir) / "ab.js"
                p_dot = Path(tmpdir) / "a.b.js"
                p_ab.write_text("export default {kind:'ab',title:'ab',create(){}}", encoding="utf-8")
                p_dot.write_text("export default {kind:'dot',title:'dot',create(){}}", encoding="utf-8")
                sent = []

                async def run_del():
                    async def fake_send(_ws, payload):
                        sent.append(payload)
                    srv_p = CortexScopeServer()
                    srv_p._send_json = fake_send  # type: ignore[method-assign]
                    await srv_p._dispatch(None, {"cmd": "delete_plugin", "filename": "a.b.js"})  # type: ignore[arg-type]

                asyncio.run(run_del())
                self.assertFalse(p_dot.exists())
                self.assertTrue(p_ab.exists())
                self.assertEqual(sent[0]["type"], "plugin_deleted")
                self.assertEqual(sent[0]["filename"], "a.b.js")

    def test_multivendor_targets_and_winchrome_theme(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from backend.openocd_launcher import list_targets, _resolve_target_args
        from backend.main import WindowAPI

        with tempfile.TemporaryDirectory() as tmpdir:
            user_dir = Path(tmpdir)
            (user_dir / "my_custom_m4.cfg").write_text("# custom cfg\n", encoding="utf-8")
            with patch("backend.openocd_launcher.USER_TARGETS_DIR", user_dir):
                targets = list_targets()
                ids = {t["id"] for t in targets}
                for expected in ("cortex_m_generic", "gd32f1x", "gd32f3x", "gd32f4x", "gd32e5x", "at32f4xx", "apm32_mm32", "user/my_custom_m4"):
                    self.assertIn(expected, ids, f"Missing target {expected}")
                self.assertNotIn("gd32vf103", ids)
                self.assertNotIn("at32ap7000", ids)

                # Resolve builtin / user / traversal guard
                args_b, err_b = _resolve_target_args("gd32f4x")
                self.assertIsNone(err_b)
                self.assertEqual(args_b[-2:], ["-f", "gd32f4x.cfg"])
                args_u, err_u = _resolve_target_args("user/my_custom_m4")
                self.assertIsNone(err_u)
                self.assertEqual(args_u[-2:], ["-f", "my_custom_m4.cfg"])
                _, err_bad = _resolve_target_args("../etc/passwd")
                self.assertIsNotNone(err_bad)

        # WindowAPI.set_theme safely returns False when no WinChrome attached, and forwards args when attached
        api = WindowAPI()
        self.assertFalse(api.set_theme(False, 0xF2F3F5, 0xD3D5DB, 0xE3E5EA, 0xD3D6DD, 0x2F333A, 0x8E9299))
        calls = []

        class MockChrome:
            def SetTheme(self, *args):
                calls.append(args)

        api.set_chrome(MockChrome())
        self.assertTrue(api.set_theme(False, 0xF2F3F5, 0xD3D5DB, 0xE3E5EA, 0xD3D6DD, 0x2F333A, 0x8E9299))
        self.assertEqual(calls, [(False, 0xF2F3F5, 0xD3D5DB, 0xE3E5EA, 0xD3D6DD, 0x2F333A, 0x8E9299)])


if __name__ == "__main__":
    unittest.main()
