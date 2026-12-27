"""Unit & integration tests for v3.4.0 native CMSIS-DAP v2 (libusb-1.0) driver and RTT engine."""

from __future__ import annotations

import ctypes
import struct
import threading
import time
import unittest
from collections import deque
from typing import Dict, List, Optional

from backend.drivers.cmsis_dap import CMSISDAPv2Client, LibusbTransfer
from backend.drivers.cmsis_dap_rtt import CMSISDAPNativeRTTStreamSource
from backend.memory_packer import MemoryPacker
from backend.publisher import TelemetryHub
from backend.session import DebugSessionManager
from backend.stream_session import StreamSessionManager


class _FakeLibusb:
    """In-memory mock libusb-1.0 + ARM ADIv5 MEM-AP + Cortex-M4 debug + SEGGER RTT target."""

    def __init__(self, pkt_size: int = 64, pkt_cnt: int = 32, ram_base: int = 0x20000000, ram_size: int = 0x10000):
        self.pkt_size = pkt_size
        self.pkt_cnt = pkt_cnt
        self.ram_base = ram_base
        self.ram = bytearray(ram_size)
        self.mmio: Dict[int, int] = {
            0xE000ED00: 0x410FC241,  # CPUID Cortex-M4
            0xE000EDF0: 0x00000001,  # DHCSR (running)
            0xE000EDF4: 0x00000000,  # DCRSR
            0xE000EDF8: 0x00000000,  # DCRDR
            0xE000ED0C: 0x00000000,  # AIRCR
            0x40010000: 0x12345678,  # sample MMIO register
        }
        self.core_regs = [0x1000 + i for i in range(17)]
        self.csw = 0x23000052
        self.tar = 0
        self.select = 0
        self.ctrl_stat = 0xF0000000
        self.halted = False
        self.reset_count = 0
        self.disconnected = False

        # Track TAR writes and CSW transitions to verify 1 KB wrapping & lane steering
        self.tar_writes: List[int] = []
        self.csw_writes: List[int] = []
        self.max_block_seen = 0
        self.last_out_queue: deque[bytes] = deque()
        self.pending_in: deque = deque()
        self.pending_out: deque = deque()
        self._alloc_refs: List[object] = []

    def _read_bus(self, addr: int, size_bits: int) -> int:
        aligned = addr & ~3
        if aligned in self.mmio:
            if aligned == 0xE000EDF0:
                val = self.mmio[aligned] & ~0x00030000
                if self.halted:
                    val |= 0x00020000
                val |= 0x00010000  # S_REGRDY always ready
                return val
            return self.mmio[aligned]
        if self.ram_base <= aligned and (aligned + 4) <= (self.ram_base + len(self.ram)):
            word = struct.unpack_from("<I", self.ram, aligned - self.ram_base)[0]
            return word
        return 0

    def _write_bus(self, addr: int, raw_drw: int, size_bits: int) -> None:
        if addr == 0xE000ED0C and raw_drw == 0x05FA0004:
            self.reset_count += 1
            self.halted = False
            return
        if addr == 0xE000EDF0:
            if (raw_drw & 0xFFFF0000) == 0xA05F0000:
                self.halted = bool(raw_drw & 0x00000002)
            return
        if addr == 0xE000EDF4:
            idx = raw_drw & 0x1F
            self.mmio[0xE000EDF8] = self.core_regs[idx] if idx < len(self.core_regs) else 0
            return
        if addr in self.mmio:
            self.mmio[addr] = raw_drw & 0xFFFFFFFF
            return
        if self.ram_base <= addr and (addr + max(1, size_bits // 8)) <= (self.ram_base + len(self.ram)):
            off = addr - self.ram_base
            if size_bits == 32:
                struct.pack_into("<I", self.ram, off, raw_drw & 0xFFFFFFFF)
            elif size_bits == 16:
                lane = (addr & 2) * 8
                struct.pack_into("<H", self.ram, off, (raw_drw >> lane) & 0xFFFF)
            elif size_bits == 8:
                lane = (addr & 3) * 8
                self.ram[off] = (raw_drw >> lane) & 0xFF

    def _size_bits(self) -> int:
        sz = self.csw & 0x7
        return {0: 8, 1: 16, 2: 32}.get(sz, 32)

    def _auto_inc(self) -> None:
        if ((self.csw >> 4) & 0x3) == 1:
            step = self._size_bits() // 8
            # Simulate authentic CoreSight 1 KB (0x400) TAR wrapping bug!
            base = self.tar & ~0x3FF
            self.tar = base | ((self.tar + step) & 0x3FF)

    def _process_cmd(self, cmd: bytes) -> bytes:
        op = cmd[0]
        if op == 0x00:  # DAP_Info
            iid = cmd[1]
            if iid == 0x04:
                fw = b"MockDAP v2\x00"
                return bytes([0x00, len(fw)]) + fw
            if iid == 0xFE:
                return bytes([0x00, 1, self.pkt_cnt])
            if iid == 0xFF:
                return bytes([0x00, 2]) + struct.pack("<H", self.pkt_size)
            return bytes([0x00, 0])
        if op == 0x02:  # DAP_Connect
            return bytes([0x02, cmd[1]])
        if op == 0x03:  # DAP_Disconnect
            self.disconnected = True
            return bytes([0x03, 0x00])
        if op in (0x04, 0x11, 0x12, 0x13):
            return bytes([op, 0x00])
        if op == 0x05:  # DAP_Transfer
            cnt = cmd[2]
            pos = 3
            out = bytearray([0x05, cnt, 0x01])
            for _ in range(cnt):
                req = cmd[pos]
                pos += 1
                ap = req & 1
                rnw = (req >> 1) & 1
                a = req & 0x0C
                if rnw:
                    if not ap:
                        val = 0x2BA01477 if a == 0x00 else self.ctrl_stat
                    else:
                        if a == 0x00:
                            val = self.csw
                        elif a == 0x04:
                            val = self.tar
                        else:
                            val = self._read_bus(self.tar, self._size_bits())
                            self._auto_inc()
                    out.extend(struct.pack("<I", val & 0xFFFFFFFF))
                else:
                    w = struct.unpack_from("<I", cmd, pos)[0]
                    pos += 4
                    if not ap:
                        if a == 0x04:
                            self.ctrl_stat = (w & 0x50000000) | 0xA0000000
                        elif a == 0x08:
                            self.select = w
                    else:
                        if a == 0x00:
                            self.csw = w
                            self.csw_writes.append(w)
                        elif a == 0x04:
                            self.tar = w
                            self.tar_writes.append(w)
                        elif a == 0x0C:
                            self._write_bus(self.tar, w, self._size_bits())
                            self._auto_inc()
            return bytes(out)
        if op == 0x06:  # DAP_TransferBlock
            cnt = struct.unpack_from("<H", cmd, 2)[0]
            if cnt > self.max_block_seen:
                self.max_block_seen = cnt
            out = bytearray([0x06]) + struct.pack("<H", cnt) + bytes([0x01])
            for _ in range(cnt):
                out.extend(struct.pack("<I", self._read_bus(self.tar, self._size_bits())))
                self._auto_inc()
            return bytes(out)
        return bytes([0xFF])

    # libusb API surface
    def libusb_init(self, ctx_ptr):
        ctypes.cast(ctx_ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value = 123
        return 0

    def libusb_exit(self, ctx):
        pass

    def libusb_bulk_transfer(self, handle, ep, buf, length, transferred_ptr, timeout_ms):
        if (ep & 0x80) == 0:
            raw = ctypes.string_at(buf, length)
            self.last_out_queue.append(self._process_cmd(raw))
            ctypes.cast(transferred_ptr, ctypes.POINTER(ctypes.c_int)).contents.value = length
            return 0
        if not self.last_out_queue:
            return -7
        resp = self.last_out_queue.popleft()
        ctypes.memmove(buf, resp, len(resp))
        ctypes.cast(transferred_ptr, ctypes.POINTER(ctypes.c_int)).contents.value = len(resp)
        return 0

    def libusb_alloc_transfer(self, iso_packets):
        t = LibusbTransfer()
        self._alloc_refs.append(t)
        return ctypes.pointer(t)

    def libusb_free_transfer(self, tp):
        pass

    def libusb_submit_transfer(self, tp):
        t = tp.contents
        if (t.endpoint & 0x80) == 0:
            raw = ctypes.string_at(t.buffer, t.length)
            self.last_out_queue.append(self._process_cmd(raw))
            self.pending_out.append(tp)
        else:
            self.pending_in.append(tp)
        return 0

    def libusb_cancel_transfer(self, tp):
        return 0

    def libusb_handle_events_timeout_completed(self, ctx, tv, completed):
        while self.pending_out:
            tp = self.pending_out.popleft()
            tp.contents.status = 0
            tp.contents.actual_length = tp.contents.length
            tp.contents.callback(ctypes.cast(tp, ctypes.c_void_p))
        while self.pending_in and self.last_out_queue:
            tp = self.pending_in.popleft()
            resp = self.last_out_queue.popleft()
            ctypes.memmove(tp.contents.buffer, resp, len(resp))
            tp.contents.status = 0
            tp.contents.actual_length = len(resp)
            tp.contents.callback(ctypes.cast(tp, ctypes.c_void_p))
        return 0


def _install_fake_rtt(fake: _FakeLibusb, cb_addr: int = 0x20001000) -> dict:
    """Install a valid SEGGER RTT CB with Ch0 Terminal (up+down) and Ch1 stream."""
    ch0_name = 0x20000800
    ch1_name = 0x20000820
    dn0_name = 0x20000840
    ch0_buf = 0x20002000
    ch1_buf = 0x20003000
    dn0_buf = 0x20004000
    ch0_sz = 512
    ch1_sz = 4096
    dn0_sz = 128

    def put_str(addr: int, text: str) -> None:
        raw = text.encode("ascii") + b"\x00"
        off = addr - fake.ram_base
        fake.ram[off : off + len(raw)] = raw

    put_str(ch0_name, "Terminal")
    put_str(ch1_name, "ia,ib,ic,theta_e")
    put_str(dn0_name, "Terminal")

    cb_off = cb_addr - fake.ram_base
    fake.ram[cb_off : cb_off + 16] = b"SEGGER RTT\x00\x00\x00\x00\x00\x00"
    struct.pack_into("<II", fake.ram, cb_off + 16, 2, 1)
    # Up Ch0
    struct.pack_into("<IIIIII", fake.ram, cb_off + 24, ch0_name, ch0_buf, ch0_sz, 0, 0, 0)
    # Up Ch1
    struct.pack_into("<IIIIII", fake.ram, cb_off + 48, ch1_name, ch1_buf, ch1_sz, 0, 0, 0)
    # Down Ch0
    struct.pack_into("<IIIIII", fake.ram, cb_off + 72, dn0_name, dn0_buf, dn0_sz, 0, 0, 0)
    return {
        "cb_addr": cb_addr,
        "ch0_buf": ch0_buf, "ch0_sz": ch0_sz, "ch0_wr": cb_addr + 24 + 12, "ch0_rd": cb_addr + 24 + 16,
        "ch1_buf": ch1_buf, "ch1_sz": ch1_sz, "ch1_wr": cb_addr + 48 + 12, "ch1_rd": cb_addr + 48 + 16,
        "dn0_buf": dn0_buf, "dn0_sz": dn0_sz, "dn0_wr": cb_addr + 72 + 12, "dn0_rd": cb_addr + 72 + 16,
    }


def _push_rtt_bytes(fake: _FakeLibusb, buf_addr: int, buf_sz: int, wr_addr: int, payload: bytes) -> None:
    wr = struct.unpack_from("<I", fake.ram, wr_addr - fake.ram_base)[0] % buf_sz
    for b in payload:
        fake.ram[(buf_addr - fake.ram_base) + wr] = b
        wr = (wr + 1) % buf_sz
    struct.pack_into("<I", fake.ram, wr_addr - fake.ram_base, wr)


class CMSISDAPv2Tests(unittest.TestCase):
    def _make_client(self, pkt_size: int = 64, pkt_cnt: int = 32):
        fake = _FakeLibusb(pkt_size=pkt_size, pkt_cnt=pkt_cnt)
        client = CMSISDAPv2Client(
            speed_khz=12000,
            lib_override=fake,
            probe_override={
                "vid": 0xFAED, "pid": 0x4873, "serial": "MOCK01",
                "product": "Horco CMSIS-DAP", "interface_num": 0,
                "ep_out": 0x01, "ep_in": 0x81, "max_packet_size": pkt_size,
                "usb_speed": "HIGH (480M)" if pkt_size == 512 else "FULL (12M)",
            },
        )
        self.assertTrue(client.connect(), client.last_error)
        return fake, client

    def test_usb_fs_and_hs_connect_and_block_sizing(self):
        fake_fs, c_fs = self._make_client(pkt_size=64, pkt_cnt=32)
        try:
            self.assertEqual(c_fs.max_block_words, 15)
            self.assertEqual(c_fs.pipeline_depth, 16)
            self.assertIn("64B", c_fs.name)
            self.assertEqual(c_fs._csw_32, 0x23000012)
        finally:
            c_fs.close()
        self.assertTrue(fake_fs.disconnected)

        _fake_hs, c_hs = self._make_client(pkt_size=512, pkt_cnt=8)
        try:
            self.assertEqual(c_hs.max_block_words, 127)
            self.assertEqual(c_hs.pipeline_depth, 6)
            self.assertIn("512B", c_hs.name)
        finally:
            c_hs.close()

    def test_1kb_tar_boundary_split_and_unaligned_read(self):
        fake, client = self._make_client(pkt_size=64)
        try:
            pattern = bytes([(i * 37 + 11) & 0xFF for i in range(4096)])
            fake.ram[0:4096] = pattern
            # Cross 0x400 boundary explicitly
            got = client.read_memory(0x200003F0, 64)
            self.assertEqual(got, pattern[0x3F0 : 0x3F0 + 64])
            # Full 4 KB spanning 4 x 1 KB pages
            got4k = client.read_memory(0x20000000, 4096)
            self.assertEqual(got4k, pattern)
            # Unaligned slice
            self.assertEqual(client.read_memory(0x200003FD, 17), pattern[0x3FD : 0x3FD + 17])
            self.assertLessEqual(fake.max_block_seen, 15)
        finally:
            client.close()

    def test_write_memory_byte_halfword_word_and_csw_restore(self):
        fake, client = self._make_client()
        try:
            self.assertTrue(client.write_memory(0x20000010, struct.pack("<I", 0xDEADBEEF)))
            self.assertEqual(client.read_memory(0x20000010, 4), struct.pack("<I", 0xDEADBEEF))
            self.assertTrue(client.write_memory(0x20000016, struct.pack("<H", 0xCAFE)))
            self.assertEqual(client.read_memory(0x20000016, 2), struct.pack("<H", 0xCAFE))
            self.assertTrue(client.write_memory(0x2000001B, b"\x5A"))
            self.assertEqual(client.read_memory(0x2000001B, 1), b"\x5A")
            # Sub-word MMIO read restores CSW_32
            self.assertEqual(client.read_memory(0x40010002, 2), struct.pack("<H", 0x1234))
            self.assertEqual(fake.csw, client._csw_32)
        finally:
            client.close()

    def test_batched_read_memory_blocks(self):
        fake, client = self._make_client()
        try:
            struct.pack_into("<fff", fake.ram, 0x0C, 1.5, -0.75, -0.75)
            struct.pack_into("<I", fake.ram, 0x200, 42)
            packer = MemoryPacker()
            blocks, _specs = packer.pack_watch_items([
                {"name": "ia", "address": "0x2000000C", "size": 4, "type": "float"},
                {"name": "ib", "address": "0x20000010", "size": 4, "type": "float"},
                {"name": "cnt", "address": "0x20000200", "size": 4, "type": "uint32"},
            ])
            row = client.read_memory_blocks(blocks, 3)
            self.assertAlmostEqual(row[0][0], 1.5, places=5)
            self.assertAlmostEqual(row[1][0], -0.75, places=5)
            self.assertEqual(row[2][0], 42.0)
        finally:
            client.close()

    def test_state_registers_reset_and_resume(self):
        fake, client = self._make_client()
        try:
            self.assertEqual(client.get_target_state(), "running")
            self.assertEqual(client.read_registers(), {})
            fake.halted = True
            self.assertEqual(client.get_target_state(), "halted")
            regs = client.read_registers()
            self.assertEqual(len(regs), 17)
            self.assertEqual(regs["R0"], "0x00001000")
            self.assertEqual(regs["xPSR"], "0x00001010")
            ok_res, st_res, _ = client.resume_target()
            self.assertTrue(ok_res)
            self.assertEqual(st_res, "running")
            ok_rst, st_rst, _ = client.reset_run()
            self.assertTrue(ok_rst)
            self.assertEqual(st_rst, "running")
            self.assertEqual(fake.reset_count, 1)
        finally:
            client.close()

    def test_rtt_scan_wrap_read_and_down_write(self):
        fake, client = self._make_client()
        try:
            rtt = _install_fake_rtt(fake)
            scan = client.scan_rtt(0x20000000, 0x4000)
            self.assertTrue(scan["found"])
            self.assertEqual(scan["cb_address"], "0x20001000")
            self.assertEqual(len(scan["up_channels"]), 2)
            self.assertEqual(scan["up_channels"][0]["role"], "console")
            self.assertEqual(scan["up_channels"][1]["suggested_labels"], ["ia", "ib", "ic", "theta_e"])

            # Force wrap across end of 4096B ring buffer and test unaligned text read
            struct.pack_into("<II", fake.ram, rtt["ch1_wr"] - fake.ram_base, 4088, 4088)
            self.assertTrue(client.rtt_sync_channel(1, discard_backlog=False))
            tail = b"\x00\x00\x80\x7f"
            frame = struct.pack("<4f", 1.0, -0.5, -0.5, 90.0) + tail
            _push_rtt_bytes(fake, rtt["ch1_buf"], rtt["ch1_sz"], rtt["ch1_wr"], frame)
            self.assertEqual(client.rtt_read_channel(1, 1024), frame)

            # Unaligned console text
            _push_rtt_bytes(fake, rtt["ch0_buf"], rtt["ch0_sz"], rtt["ch0_wr"], b"hi!")
            self.assertEqual(client.rtt_read_channel(0, 64), b"hi!")

            # Down-channel write
            written = client.rtt_write_channel(0, b"PING\n")
            self.assertEqual(written, 5)
            self.assertEqual(bytes(fake.ram[rtt["dn0_buf"] - fake.ram_base : rtt["dn0_buf"] - fake.ram_base + 5]), b"PING\n")
        finally:
            client.close()

    def test_native_rtt_stream_source_and_manager_integration(self):
        fake, client = self._make_client()
        rtt = _install_fake_rtt(fake)
        hub = TelemetryHub()
        io_lock = threading.Lock()
        src = CMSISDAPNativeRTTStreamSource(
            client, io_lock, channel=1, protocol="justfloat", channel_count=4, sample_rate_hz=0, poll_idle_s=0.002
        )
        got: List[List[float]] = []
        try:
            self.assertTrue(src.start(on_sample=lambda _t, v: got.append(v)), src.last_error)
            frame = struct.pack("<4f", 2.0, -1.0, -1.0, 120.0) + b"\x00\x00\x80\x7f"
            with io_lock:
                _push_rtt_bytes(fake, rtt["ch1_buf"], rtt["ch1_sz"], rtt["ch1_wr"], frame * 3)
            deadline = time.perf_counter() + 1.0
            while len(got) < 3 and time.perf_counter() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(got), 3)
            self.assertAlmostEqual(got[0][0], 2.0, places=5)
            self.assertIn("RTT", src.name)
        finally:
            src.stop()

        # Verify StreamSessionManager reset restore + raw TX path
        session = DebugSessionManager(
            hub,
            on_stop_sampling=lambda: None,
            on_start_sampling=lambda _r: None,
            on_is_sampling=lambda: False,
            on_get_sampling_desired=lambda: False,
            on_set_sampling_desired=lambda _b: None,
            on_get_sample_rate=lambda: 50,
            on_stop_rtt_consumers=lambda _b: None,
            on_restore_rtt_after_recover=lambda _a, _b: False,
            on_restore_rtt_after_reset=lambda: {},
            on_restore_streams_on_reconnect=lambda _a, _b: {"stream_status": {}, "console_status": {}, "errors": []},
            on_snapshot_stream_cfgs=lambda: (None, None),
            on_has_active_rtt_consumer=lambda: False,
            on_stream_status_payload=lambda: {},
            on_console_status_payload=lambda: {},
            on_clear_rtt_state=lambda: None,
        )
        session.active_client = client
        session.active_driver_id = "cmsis_dap_native"
        session.active_mode_label = client.name
        streams = StreamSessionManager(
            session, hub, time.perf_counter(),
            rtt_source_cls_provider=lambda: CMSISDAPNativeRTTStreamSource,
            serial_source_cls_provider=lambda: CMSISDAPNativeRTTStreamSource,
            is_sampling_provider=lambda: False,
        )
        try:
            st = streams.start_stream({
                "source": "dap_rtt_native",
                "protocol": "justfloat",
                "rtt_channel": 1,
                "channels": ["ia", "ib", "ic", "theta_e"],
                "ram_start": "0x20000000",
                "ram_size": "0x4000",
            })
            self.assertTrue(st["running"], st.get("error"))
            con = streams.start_rtt_console({
                "source": "dap_rtt_native",
                "channel": 0,
                "ram_start": "0x20000000",
                "ram_size": "0x4000",
            })
            self.assertTrue(con["running"], con.get("error"))
            tx = streams.send_raw({"target": "rtt_console", "data": "HELP"})
            self.assertEqual(tx["bytes"], 4)
            restored = streams.restore_after_reset()
            self.assertTrue(restored["stream_status"]["running"])
            self.assertTrue(restored["console_status"]["running"])
        finally:
            streams.stop_rtt_console()
            streams.stop_stream()
            client.close()

    def test_linux_soname_accepted_without_isfile_rejection(self):
        fake = _FakeLibusb(pkt_size=64, pkt_cnt=8)
        client = CMSISDAPv2Client(
            lib_path="libusb-1.0.so.0",
            speed_khz=12000,
            lib_override=fake,
            probe_override={
                "vid": 0xFAED, "pid": 0x4873, "serial": "LNX01",
                "product": "Horco CMSIS-DAP", "interface_num": 0,
                "ep_out": 0x01, "ep_in": 0x81, "max_packet_size": 64,
                "usb_speed": "FULL (12M)",
            },
        )
        self.assertTrue(client.connect(), client.last_error)
        client.close()

    def test_linux_packaging_files_lf_and_udev_rules(self):
        from pathlib import Path

        linux_dir = Path(__file__).resolve().parent.parent / "packaging" / "linux"
        for name in (
            "99-cortexscope-debuggers.rules",
            "setup_ubuntu.sh",
            "install.sh",
            "cortexscope.desktop",
            "linux_doctor.py",
        ):
            raw = (linux_dir / name).read_bytes()
            self.assertNotIn(b"\r\n", raw, f"{name} contains CRLF line endings")
        rules = (linux_dir / "99-cortexscope-debuggers.rules").read_text(encoding="utf-8")
        self.assertIn('ATTRS{idVendor}=="faed"', rules)
        self.assertIn('ATTRS{idProduct}=="4873"', rules)
        self.assertIn('TAG+="uaccess"', rules)
        self.assertIn('SUBSYSTEM=="tty"', rules)

    def test_sanitize_frozen_linux_gtk_env_strips_meipass_overrides(self):
        import os
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from backend.main import _sanitize_frozen_linux_gtk_env

        keys = (
            "GI_TYPELIB_PATH",
            "GIO_MODULE_DIR",
            "GIO_EXTRA_MODULES",
            "GTK_DATA_PREFIX",
            "GTK_EXE_PREFIX",
            "GTK_PATH",
            "PANGO_LIBDIR",
            "PANGO_SYSCONFDIR",
            "GDK_PIXBUF_MODULE_FILE",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            share_dir = os.path.join(tmpdir, "share")
            fake_env = {k: os.path.join(tmpdir, "sub") for k in keys}
            fake_env["XDG_DATA_DIRS"] = os.pathsep.join([share_dir, "/usr/share/"])

            # 1) Pruned bundle (no gi_typelibs dir) -> strip _MEIPASS overrides
            with patch.object(os, "name", "posix"), \
                 patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", tmpdir, create=True), \
                 patch.dict(os.environ, fake_env, clear=False):
                _sanitize_frozen_linux_gtk_env()
                for k in keys:
                    self.assertNotIn(k, os.environ, f"Expected {k} to be stripped")
                self.assertEqual(os.environ.get("XDG_DATA_DIRS"), "/usr/share/")

            # 2) Unpruned bundle (gi_typelibs dir exists) -> keep overrides intact
            (Path(tmpdir) / "gi_typelibs").mkdir()
            with patch.object(os, "name", "posix"), \
                 patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "_MEIPASS", tmpdir, create=True), \
                 patch.dict(os.environ, fake_env, clear=False):
                _sanitize_frozen_linux_gtk_env()
                for k in keys:
                    self.assertEqual(os.environ.get(k), os.path.join(tmpdir, "sub"))
                self.assertIn(share_dir, os.environ.get("XDG_DATA_DIRS", ""))

    def test_should_disable_webkit_dmabuf_only_on_nvidia_wayland(self):
        import os
        import sys
        from pathlib import Path
        from unittest.mock import patch
        from backend.main import _should_disable_webkit_dmabuf

        real_exists = Path.exists

        def fake_exists_no_nv(self_path):
            if self_path.as_posix() == "/proc/driver/nvidia/version":
                return False
            return real_exists(self_path)

        def fake_exists_with_nv(self_path):
            if self_path.as_posix() == "/proc/driver/nvidia/version":
                return True
            return real_exists(self_path)

        with patch.object(sys, "platform", "linux"), \
             patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=False):
            with patch.object(Path, "exists", fake_exists_no_nv):
                self.assertFalse(_should_disable_webkit_dmabuf())
            with patch.object(Path, "exists", fake_exists_with_nv):
                self.assertTrue(_should_disable_webkit_dmabuf())

        with patch.object(sys, "platform", "linux"), \
             patch.dict(os.environ, {"WAYLAND_DISPLAY": ""}, clear=False):
            with patch.object(Path, "exists", fake_exists_with_nv):
                self.assertFalse(_should_disable_webkit_dmabuf())

    def test_pipeline_exchange_reuses_libusb_transfer_pool(self):
        fake = _FakeLibusb(pkt_size=64, pkt_cnt=12)
        alloc_calls = 0
        free_calls = 0
        orig_alloc = fake.libusb_alloc_transfer
        orig_free = fake.libusb_free_transfer

        def counting_alloc(iso_packets):
            nonlocal alloc_calls
            alloc_calls += 1
            return orig_alloc(iso_packets)

        def counting_free(tp):
            nonlocal free_calls
            free_calls += 1
            return orig_free(tp)

        fake.libusb_alloc_transfer = counting_alloc
        fake.libusb_free_transfer = counting_free

        client = CMSISDAPv2Client(
            speed_khz=12000,
            lib_override=fake,
            probe_override={"vid": 0xFAED, "pid": 0x4873, "max_packet_size": 64, "product": "Horco"},
        )
        self.assertTrue(client.connect(), client.last_error)
        try:
            for i in range(8):
                data = client.read_memory(0x20000000 + i * 16, 1024)
                self.assertEqual(len(data), 1024)
            self.assertGreater(alloc_calls, 0)
            self.assertLessEqual(alloc_calls, 2 * client.pipeline_depth)
        finally:
            client.close()
        self.assertEqual(free_calls, alloc_calls)

    def test_raw_preview_toggle_gates_buffering_but_keeps_byte_counts(self):
        from backend.publisher import TelemetryHub

        hub = TelemetryHub()
        hub.set_raw_preview(False)
        hub.tap_raw_rx("rtt_stream", b"\x01\x02\x03\x04")
        batch_off = hub.drain(0, 0, 0.0)
        self.assertEqual(batch_off["raw_chunks"], [])
        self.assertEqual(hub.raw_stats["rtt_stream"]["rx_bytes"], 4)

        hub.set_raw_preview(True)
        hub.tap_raw_rx("rtt_stream", b"\x05\x06")
        batch_on = hub.drain(0, 0, 0.0)
        self.assertEqual(len(batch_on["raw_chunks"]), 1)
        self.assertEqual(batch_on["raw_chunks"][0]["total_rx"], 6)

    def test_linux_chromium_app_discovery_and_cmd_args(self):
        import sys
        from pathlib import Path
        from unittest.mock import patch
        from backend.main import _build_linux_chromium_app_cmd, discover_linux_chromium

        def fake_which(name):
            if name == "chromium":
                return "/usr/bin/chromium"
            if name == "brave-browser":
                return "/usr/bin/brave-browser"
            return None

        with patch.object(sys, "platform", "linux"), \
             patch("backend.main.shutil.which", side_effect=fake_which):
            self.assertEqual(discover_linux_chromium(), "/usr/bin/chromium")

        cmd = _build_linux_chromium_app_cmd(
            "/usr/bin/google-chrome-stable",
            "http://127.0.0.1:18080/?ws_port=18765&token=abc",
            Path("/tmp/cs-profile"),
            1440,
            900,
        )
        self.assertEqual(cmd[0], "/usr/bin/google-chrome-stable")
        self.assertIn("--app=http://127.0.0.1:18080/?ws_port=18765&token=abc", cmd)
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in cmd))
        self.assertIn("--class=CortexScope", cmd)
        self.assertIn("--ozone-platform-hint=auto", cmd)


if __name__ == "__main__":
    unittest.main()
