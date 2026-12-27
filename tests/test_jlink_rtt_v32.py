"""Phase 3 (v3.2.0) J-Link RTT 19021 coexistence, Native DLL RTT & driver hardening tests."""

from __future__ import annotations

import ctypes
import socket
import struct
import threading
import time
import unittest
from unittest.mock import patch

from backend.drivers.gdb_rsp import GDBRSPClient
from backend.drivers.jlink_dll import (
    JLINKARM_RTTERMINAL_CMD_GETDESC,
    JLINKARM_RTTERMINAL_CMD_GETNUMBUF,
    JLINKARM_RTTERMINAL_CMD_START,
    JLINKARM_RTTERMINAL_CMD_STOP,
    JLINKARM_RTTERMINAL_DIR_UP,
    JLinkDLLClient,
)
from backend.drivers.jlink_rtt import build_segger_telnet_channel_cmd
from backend.drivers.openocd_telnet import OpenOCDTelnetClient
from backend.drivers.rtt_stream import CUSTOM_SYNC
from backend.server import CortexScopeServer
from backend.session import OWNERSHIP_STREAM_ONLY


class _FakeJLinkDLL:
    """Thread-checked fake SEGGER J-Link DLL verifying non-reentrant serialization."""

    def __init__(self) -> None:
        self._busy = False
        self._guard = threading.Lock()
        self.overlap_detected = False
        self.halted = False
        self.rtt_started = False
        self.rtt_stop_calls = 0
        self.reset_calls = 0
        self.go_calls = 0
        self.exec_cmds: list[str] = []
        self.scan_delay_calls = 0
        self._numbuf_calls = 0
        self.tx_log: list[tuple[int, bytes]] = []
        self._rx_chunks = [
            struct.pack("<2sBI4f", CUSTOM_SYNC, 4, i, float(i), -float(i), 1.5, 2.5)
            for i in range(60)
        ]

    def _enter(self) -> None:
        with self._guard:
            if self._busy:
                self.overlap_detected = True
            self._busy = True

    def _exit(self) -> None:
        with self._guard:
            self._busy = False

    def JLINKARM_Open(self):
        return None

    def JLINKARM_Close(self):
        pass

    def JLINKARM_ExecCommand(self, cmd, _err, _size):
        if isinstance(cmd, (bytes, bytearray)):
            self.exec_cmds.append(cmd.decode("ascii", errors="ignore"))
        return 0

    def JLINKARM_Reset(self):
        self._enter()
        try:
            self.reset_calls += 1
            self.halted = True
            return 0
        finally:
            self._exit()

    def JLINKARM_Go(self):
        self._enter()
        try:
            self.go_calls += 1
            self.halted = False
        finally:
            self._exit()

    def JLINKARM_TIF_Select(self, _tif):
        return 0

    def JLINKARM_SetSpeed(self, _speed):
        pass

    def JLINKARM_Connect(self):
        return 0

    def JLINKARM_IsHalted(self):
        self._enter()
        try:
            return 1 if self.halted else 0
        finally:
            self._exit()

    def JLINKARM_ReadReg(self, idx: int):
        return 0x10000000 + idx

    def JLINKARM_ReadMem(self, _addr: int, length: int, buf):
        self._enter()
        try:
            time.sleep(0.002)
            raw = struct.pack("<I", 0x40400000).ljust(length, b"\x00")[:length]
            ctypes.memmove(buf, raw, length)
            return 0
        finally:
            self._exit()

    def JLINKARM_WriteMem(self, _addr: int, length: int, _buf):
        return length

    def JLINK_RTTERMINAL_Control(self, cmd: int, p):
        self._enter()
        try:
            if cmd == JLINKARM_RTTERMINAL_CMD_START:
                self.rtt_started = True
                return 0
            if cmd == JLINKARM_RTTERMINAL_CMD_STOP:
                self.rtt_started = False
                self.rtt_stop_calls += 1
                return 0
            if cmd == JLINKARM_RTTERMINAL_CMD_GETNUMBUF:
                d = ctypes.cast(p._obj, ctypes.c_void_p) if False else p._obj.value
                if d == JLINKARM_RTTERMINAL_DIR_UP:
                    self._numbuf_calls += 1
                    if self._numbuf_calls <= self.scan_delay_calls:
                        return 0
                    return 2
                return 1
            if cmd == JLINKARM_RTTERMINAL_CMD_GETDESC:
                desc = p._obj
                if desc.Direction == JLINKARM_RTTERMINAL_DIR_UP:
                    if desc.BufferIndex == 0:
                        desc.acName = b"Terminal"
                        desc.SizeOfBuffer = 1024
                    else:
                        desc.acName = b"ia,ib,ic,theta_e"
                        desc.SizeOfBuffer = 4096
                else:
                    desc.acName = b"Terminal"
                    desc.SizeOfBuffer = 128
                return 0
            return -1
        finally:
            self._exit()

    def JLINK_RTTERMINAL_Read(self, _ch: int, buf, max_bytes: int):
        self._enter()
        try:
            time.sleep(0.001)
            if not self._rx_chunks:
                return 0
            data = b"".join(self._rx_chunks[:10])
            del self._rx_chunks[:10]
            n = min(len(data), max_bytes)
            ctypes.memmove(buf, data, n)
            return n
        finally:
            self._exit()

    def JLINK_RTTERMINAL_Write(self, ch: int, buf, length: int):
        self._enter()
        try:
            raw = ctypes.string_at(buf, length)
            self.tx_log.append((ch, raw))
            return length
        finally:
            self._exit()


class JLinkRTTV32Tests(unittest.TestCase):
    def test_jlink_rtt_tcp_19021_handshake_stream_and_tx(self) -> None:
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        port = srv_sock.getsockname()[1]

        got_cmd = bytearray()
        got_tx = bytearray()
        done_tx = threading.Event()

        def fake_segger_19021() -> None:
            try:
                conn, _ = srv_sock.accept()
                with conn:
                    conn.settimeout(0.5)
                    got_cmd.extend(conn.recv(128))
                    # Send 200 cortex_seq 4ch frames
                    payload = b"".join(
                        struct.pack("<2sBI4f", CUSTOM_SYNC, 4, seq, float(seq), -float(seq), 0.5, 1.0)
                        for seq in range(200)
                    )
                    conn.sendall(payload)
                    try:
                        tx = conn.recv(128)
                        if tx:
                            got_tx.extend(tx)
                            done_tx.set()
                    except socket.timeout:
                        pass
                    time.sleep(0.05)
            finally:
                srv_sock.close()

        t = threading.Thread(target=fake_segger_19021, daemon=True)
        t.start()
        srv = CortexScopeServer()
        try:
            # Works even in Stream Only mode with zero debugger attached
            srv.session.set_ownership_mode(OWNERSHIP_STREAM_ONLY)
            st = srv._start_stream_sync({
                "source": "jlink_rtt_tcp",
                "host": "127.0.0.1",
                "port": port,
                "rtt_channel": 1,
                "protocol": "cortex_seq",
                "channels": ["ia", "ib", "ic", "theta_e"],
                "sample_rate_hz": 10000,
            })
            self.assertTrue(st["running"])
            self.assertIn("J-Link RTT TCP", st["source"])

            deadline = time.perf_counter() + 2.0
            while len(srv.hub.stream_queue) < 200 and time.perf_counter() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(srv.hub.stream_queue), 200)
            self.assertEqual(bytes(got_cmd), build_segger_telnet_channel_cmd(1))
            self.assertEqual(srv.active_stream.decoder.dropped_frames, 0)  # type: ignore[union-attr]

            # Test down-channel TX via send_raw
            tx_res = srv._send_raw_sync({"target": "rtt_stream", "data": "PING", "is_hex": False, "append_crlf": False})
            self.assertTrue(tx_res["ok"])
            done_tx.wait(timeout=1.0)
            self.assertEqual(bytes(got_tx), b"PING")
        finally:
            srv.shutdown()
            t.join(timeout=1.0)

    def test_jlink_native_dll_scan_regs_stream_and_lock_serialization(self) -> None:
        fake_dll = _FakeJLinkDLL()
        client = JLinkDLLClient(device="STM32F407VG", speed_khz=4000, dll_override=fake_dll)
        self.assertTrue(client.connect())
        self.assertTrue(client.capabilities.rtt)
        self.assertTrue(client.capabilities.registers)

        srv = CortexScopeServer()
        try:
            srv.active_client = client
            srv.active_driver_id = "jlink"

            # Running target returns empty registers cleanly
            self.assertEqual(client.get_target_state(), "running")
            regs_run, warn_run = srv._read_registers_sync()
            self.assertEqual(regs_run, {})
            self.assertIn("正在运行", warn_run)

            # Halted target reads R0..R12/SP/LR/PC/xPSR
            fake_dll.halted = True
            self.assertEqual(client.get_target_state(), "halted")
            regs_halt, warn_halt = srv._read_registers_sync()
            self.assertEqual(warn_halt, "")
            self.assertEqual(regs_halt["R0"], "0x10000000")
            self.assertEqual(regs_halt["PC"], "0x1000000F")
            self.assertEqual(regs_halt["xPSR"], "0x10000010")
            fake_dll.halted = False

            # Scan channels via native DLL RTTERMINAL API
            scan = srv.streams.scan_rtt({})
            self.assertTrue(scan["found"])
            self.assertEqual(len(scan["up_channels"]), 2)
            self.assertEqual(scan["up_channels"][0]["role"], "console")
            self.assertEqual(scan["up_channels"][1]["suggested_labels"], ["ia", "ib", "ic", "theta_e"])

            # Start native RTT stream + concurrent Watch SWD reads -> verify zero DLL overlap!
            st = srv._start_stream_sync({
                "source": "jlink_rtt_native",
                "rtt_channel": 1,
                "protocol": "cortex_seq",
                "channels": ["ia", "ib", "ic", "theta_e"],
            })
            self.assertTrue(st["running"])

            def swd_hammer() -> None:
                for _ in range(15):
                    with srv.session.io_lock:
                        client.read_memory(0x20000000, 4)
                    time.sleep(0.001)

            hammer = threading.Thread(target=swd_hammer)
            hammer.start()
            deadline = time.perf_counter() + 2.0
            while len(srv.hub.stream_queue) < 60 and time.perf_counter() < deadline:
                time.sleep(0.01)
            hammer.join(timeout=2.0)

            self.assertEqual(len(srv.hub.stream_queue), 60)
            self.assertGreaterEqual(srv.active_stream.read_chunk_bytes, 16384)  # type: ignore[union-attr]
            self.assertFalse(fake_dll.overlap_detected, "Native RTT and SWD ReadMem overlapped!")

            tx = srv._send_raw_sync({"target": "rtt_stream", "data": "AA 55", "is_hex": True})
            self.assertEqual(tx["bytes"], 2)
            self.assertEqual(fake_dll.tx_log, [(1, b"\xAA\x55")])

            srv._stop_stream_sync()
            self.assertFalse(fake_dll.rtt_started)
            self.assertGreaterEqual(fake_dll.rtt_stop_calls, 1)
        finally:
            srv.shutdown()

    def test_jlink_native_scan_retries_async_discovery_and_stops_when_idle(self) -> None:
        fake_dll = _FakeJLinkDLL()
        fake_dll.scan_delay_calls = 2
        client = JLinkDLLClient(device="STM32F411CE", speed_khz=12000, dll_override=fake_dll)
        self.assertTrue(client.connect())
        try:
            res = client.scan_rtt(ram_start=0x20004B30, ram_size=96, keep_running=False, timeout_s=0.5)
            self.assertTrue(res["found"])
            self.assertEqual(len(res["up_channels"]), 2)
            self.assertEqual(res["cb_address"], "0x20004B30")
            self.assertIn("SetRTTAddr 0x20004b30", fake_dll.exec_cmds)
            self.assertGreaterEqual(fake_dll._numbuf_calls, 3)
            self.assertFalse(fake_dll.rtt_started)
            self.assertGreaterEqual(fake_dll.rtt_stop_calls, 1)
        finally:
            client.close()

    def test_jlink_reset_and_resume_target(self) -> None:
        fake_dll = _FakeJLinkDLL()
        client = JLinkDLLClient(device="STM32F411CE", speed_khz=12000, dll_override=fake_dll)
        self.assertTrue(client.connect())
        srv = CortexScopeServer()
        try:
            srv.active_client = client
            srv.active_driver_id = "jlink"
            r_res = srv.session.reset_target()
            self.assertTrue(r_res["ok"])
            self.assertEqual(fake_dll.reset_calls, 1)
            self.assertEqual(fake_dll.go_calls, 1)
            fake_dll.halted = True
            go_res = srv.session.resume_target()
            self.assertTrue(go_res["ok"])
            self.assertEqual(fake_dll.go_calls, 2)
            self.assertFalse(fake_dll.halted)
        finally:
            srv.shutdown()

    def test_missing_jlink_dll_does_not_affect_other_drivers(self) -> None:
        with patch("backend.drivers.jlink_dll.discover_jlink_dll", return_value=None):
            client = JLinkDLLClient()
            self.assertFalse(client.connect())
            self.assertIn("not found", client.last_error.lower())

    def test_telnet_malformed_hex_and_gdb_rsp_cursor(self) -> None:
        tel = OpenOCDTelnetClient()
        tel.connected = True
        tel._exec = lambda _cmd: "0x20000000: ZZZZ\n> "  # type: ignore[method-assign]
        self.assertEqual(tel.read_memory(0x20000000, 4), b"")

        # GDB RSP cursor with fragmented packet & RLE
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def gdb_server() -> None:
            try:
                conn, _ = srv.accept()
                with conn:
                    conn.recv(64)
                    # QStartNoAckMode -> OK
                    conn.sendall(b"+$OK#9a")
                    conn.recv(64)
                    # m20000000,4 -> "a*!000" (RLE: 'a' + 4*'a' + "000" -> "aaaaa000" = 4 bytes)
                    body = "a*!000"
                    ck = sum(body.encode("ascii")) & 0xFF
                    msg = f"${body}#{ck:02x}".encode("ascii")
                    conn.sendall(msg[:3])
                    time.sleep(0.01)
                    conn.sendall(msg[3:])
                    time.sleep(0.05)
            finally:
                srv.close()

        t = threading.Thread(target=gdb_server, daemon=True)
        t.start()
        gdb = GDBRSPClient("127.0.0.1", port)
        try:
            self.assertTrue(gdb.connect())
            self.assertTrue(gdb.no_ack_mode)
            raw = gdb.read_memory(0x20000000, 4)
            self.assertEqual(raw, bytes.fromhex("aaaaa000"))
        finally:
            gdb.close()
            t.join(timeout=1.0)


if __name__ == "__main__":
    unittest.main()
