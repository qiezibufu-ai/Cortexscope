"""End-to-end WebSocket protocol and binary frame tests."""

import asyncio
import json
import math
import re
import socket
import struct
import threading
import time
import unittest

import websockets

from backend.drivers.rtt_stream import JUSTFLOAT_TAIL
from backend.memory_packer import MemoryPacker
from backend.protocol import (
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
            "CSV Files (*.csv)",
            "CortexScope Workspace (*.json)",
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


if __name__ == "__main__":
    unittest.main()
