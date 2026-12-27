"""Loopback TCP mock tests for OpenOCD TCL, OpenOCD Telnet, GDB RSP, RTT, and cortex_seq."""

import math
import re
import socket
import struct
import threading
import time
import unittest

from backend.drivers import (
    GDBRSPClient,
    OpenOCDTCLClient,
    OpenOCDTelnetClient,
    RTTStreamSource,
)
from backend.drivers.gdb_rsp import decode_rle
from backend.drivers.openocd_tcl import _parse_rtt_channels, compute_auto_rtt_poll_ms
from backend.drivers.rtt_stream import CUSTOM_SYNC, JUSTFLOAT_TAIL, FrameStreamDecoder, _ChunkTimestamper
from backend.memory_packer import MemoryBlock, BlockVariable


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


def _unwrap_catch(cmd: str) -> str:
    m = re.match(r'^set __rc \[catch \{(.*)\} __res\]; format "%d\|%s" \$__rc \$__res$', cmd, re.S)
    return m.group(1) if m else cmd


class TestDrivers(unittest.TestCase):
    def test_openocd_tcl_read_and_write(self):
        mem = bytearray(struct.pack("<II", 0x11223344, 0xAABBCCDD))

        def server_fn(conn: socket.socket):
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
                        cnt = int(cnt_s)
                        vals = struct.unpack_from(f"<{cnt}I", mem, 0)
                        body = " ".join(f"0x{v:08x}" for v in vals)
                        conn.sendall(((f"0|{body}" if wrapped else body) + "\x1a").encode())
                    elif inner.startswith("write_memory"):
                        val_hex = inner.split("{")[1].split("}")[0].strip()
                        struct.pack_into("<I", mem, 0, int(val_hex, 16))
                        conn.sendall(((f"0|" if wrapped else "") + "\x1a").encode())
                    elif inner == "[target current] curstate":
                        conn.sendall(b"0|running\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        self.assertEqual(client.get_target_state(), "running")
        data = client.read_memory(0x20000000, 8)
        self.assertEqual(data, struct.pack("<II", 0x11223344, 0xAABBCCDD))
        self.assertTrue(client.write_memory(0x20000000, struct.pack("<I", 0xDEADBEEF)))
        self.assertEqual(struct.unpack_from("<I", mem, 0)[0], 0xDEADBEEF)
        client.close()
        t.join(timeout=2)

    def test_openocd_tcl_rejects_failed_memory_messages(self):
        """Regression test: 'failed to read memory' must NEVER parse 'fa' as 0x000000FA."""
        def server_fn(conn: socket.socket):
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
                    if inner == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif inner.startswith("read_memory"):
                        conn.sendall(b"1|failed to read memory at 0x20000000\x1a")
                    elif inner.startswith("write_memory"):
                        conn.sendall(b"1|failed to write memory at 0x20000000\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        self.assertEqual(client.read_memory(0x20000000, 4), b"")
        self.assertIn("failed to read memory", client.last_error.lower())
        self.assertFalse(client.write_memory(0x20000000, struct.pack("<f", 6.25)))
        self.assertIn("failed to write memory", client.last_error.lower())
        client.close()
        t.join(timeout=2)

    def test_openocd_tcl_batched_read_isolates_fault(self):
        def server_fn(conn: socket.socket):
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
                    if inner == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif "lappend __out" in inner:
                        conn.sendall(b"0|0x3f800000\nERR:failed to read memory\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        blocks = [
            MemoryBlock(0x20000000, 4, False, [BlockVariable(0, "ok_var", 0, 4, "float")]),
            MemoryBlock(0x20000100, 4, False, [BlockVariable(1, "bad_var", 0, 4, "float")]),
        ]
        row = client.read_memory_blocks(blocks, 2)
        self.assertAlmostEqual(row[0][0], 1.0, places=5)
        self.assertTrue(math.isnan(row[1][0]))
        client.close()
        t.join(timeout=2)

    def test_openocd_tcl_batched_read_falls_back_on_invalid_cmd(self):
        def server_fn(conn: socket.socket):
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
                    if inner == "version":
                        conn.sendall(b"OpenOCD 0.10.0\x1a")
                    elif "lappend __out" in inner:
                        conn.sendall(b'0|ERR:invalid command name "read_memory"\nERR:invalid command name "read_memory"\x1a')
                    elif "mdw 0x20000000" in inner:
                        conn.sendall(b"0|0x20000000: 3f800000\x1a")
                    elif "mdw 0x20000100" in inner:
                        conn.sendall(b"0|0x20000100: 40000000\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        blocks = [
            MemoryBlock(0x20000000, 4, False, [BlockVariable(0, "a", 0, 4, "float")]),
            MemoryBlock(0x20000100, 4, False, [BlockVariable(1, "b", 0, 4, "float")]),
        ]
        row = client.read_memory_blocks(blocks, 2)
        self.assertTrue(client._use_legacy_md)
        self.assertAlmostEqual(row[0][0], 1.0, places=5)
        self.assertAlmostEqual(row[1][0], 2.0, places=5)
        client.close()
        t.join(timeout=2)

    def test_openocd_telnet_aligned_read_write(self):
        mem = bytearray(struct.pack("<I", 0xCAFEBABE))

        def server_fn(conn: socket.socket):
            conn.sendall(b"Open On-Chip Debugger\r\n> ")
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                cmd = chunk.decode("utf-8").strip()
                if cmd.startswith("mdw"):
                    val = struct.unpack_from("<I", mem, 0)[0]
                    conn.sendall(f"0x20000000: {val:08x}\r\n> ".encode())
                elif cmd.startswith("mww"):
                    _, _, val_s = cmd.split()
                    struct.pack_into("<I", mem, 0, int(val_s, 16))
                    conn.sendall(b"> ")
                else:
                    conn.sendall(b"> ")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTelnetClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        self.assertEqual(client.read_memory(0x20000000, 4), struct.pack("<I", 0xCAFEBABE))
        self.assertTrue(client.write_memory(0x20000000, struct.pack("<I", 0x12345678)))
        self.assertEqual(client.read_memory(0x20000000, 4), struct.pack("<I", 0x12345678))
        client.close()
        t.join(timeout=2)

    def test_gdb_rsp_no_ack_mode_and_rle(self):
        self.assertEqual(decode_rle("0* 5"), "00005")

        def mk_pkt(body: str) -> bytes:
            chk = sum(body.encode("ascii")) & 0xFF
            return f"${body}#{chk:02x}".encode("ascii")

        def server_fn(conn: socket.socket):
            no_ack = False
            buf = b""
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buf += chunk
                while b"$" in buf and b"#" in buf:
                    s = buf.index(b"$")
                    e = buf.index(b"#", s)
                    if len(buf) < e + 3:
                        break
                    body = buf[s + 1 : e].decode("ascii")
                    buf = buf[e + 3 :]
                    if not no_ack:
                        conn.sendall(b"+")
                    if body == "QStartNoAckMode":
                        conn.sendall(mk_pkt("OK"))
                        no_ack = True
                    elif body == "m20000000,4":
                        conn.sendall(mk_pkt("78563412"))
                    elif body.startswith("M20000000,4:"):
                        conn.sendall(mk_pkt("OK"))
                    else:
                        conn.sendall(mk_pkt(""))

        port, t = _start_tcp_server(server_fn)
        client = GDBRSPClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        self.assertTrue(client.no_ack_mode)
        self.assertEqual(client.read_memory(0x20000000, 4), b"\x78\x56\x34\x12")
        self.assertTrue(client.write_memory(0x20000000, b"\x01\x02\x03\x04"))
        client.close()
        t.join(timeout=2)

    def test_rtt_justfloat_fragmented_framing(self):
        frames_out = []
        dec = FrameStreamDecoder("justfloat", 3)
        f1 = struct.pack("<3f", 1.25, -2.5, 3.75) + JUSTFLOAT_TAIL
        f2 = struct.pack("<3f", 4.0, 5.0, 6.0) + JUSTFLOAT_TAIL
        blob = b"\x99\x88" + f1 + f2
        for i in range(0, len(blob), 3):
            dec.feed(blob[i : i + 3], frames_out.append)
        self.assertEqual(len(frames_out), 2)
        self.assertAlmostEqual(frames_out[0][0], 1.25, places=5)
        self.assertAlmostEqual(frames_out[0][1], -2.5, places=5)
        self.assertAlmostEqual(frames_out[1][2], 6.0, places=5)

    def test_justfloat_channel_mismatch_detected_after_lock(self):
        diags = []
        frames_out = []
        dec = FrameStreamDecoder("justfloat", 6, on_diag=diags.append)
        # First valid 6ch frame locks sync; subsequent 8ch frames MUST be flagged, not shifted!
        good6 = struct.pack("<6f", 1, 2, 3, 4, 5, 6) + JUSTFLOAT_TAIL
        bad8 = struct.pack("<8f", 10, 20, 30, 40, 50, 60, 70, 80) + JUSTFLOAT_TAIL
        dec.feed(good6 + bad8, frames_out.append)
        self.assertEqual(len(frames_out), 1)
        self.assertEqual(dec.mismatch_count, 1)
        self.assertEqual(dec.last_detected_channels, 8)
        self.assertTrue(len(diags) >= 1)

    def test_cortex_seq_drop_counting(self):
        frames_out = []
        dec = FrameStreamDecoder("cortex_seq", 2)
        p0 = CUSTOM_SYNC + struct.pack("<BI2f", 2, 10, 1.0, 2.0)
        p1 = CUSTOM_SYNC + struct.pack("<BI2f", 2, 13, 3.0, 4.0)  # skipped seq 11, 12
        dec.feed(p0 + p1, frames_out.append)
        self.assertEqual(len(frames_out), 2)
        self.assertEqual(dec.dropped_frames, 2)

    def test_rtt_tcp_fixed_fs_uniform_timestamps(self):
        def server_fn(conn: socket.socket):
            blob = b"".join(struct.pack("<2f", float(k), float(k) * 2.0) + JUSTFLOAT_TAIL for k in range(5))
            conn.sendall(blob)
            time.sleep(0.2)

        port, t = _start_tcp_server(server_fn)
        received = []
        src = RTTStreamSource("127.0.0.1", port, protocol="justfloat", channel_count=2, sample_rate_hz=10000.0)
        self.assertTrue(src.start(on_sample=lambda ts, vals: received.append((ts, vals))))
        time.sleep(0.25)
        src.stop()
        t.join(timeout=2)
        self.assertEqual(len(received), 5)
        t_base = received[0][0]
        self.assertGreaterEqual(t_base, 0.0)
        for i in range(5):
            self.assertAlmostEqual(received[i][0] - t_base, i * 0.0001, places=7)

    def test_parse_rtt_channels_roles_and_labels(self):
        sample = (
            "Channels: up=2, down=1\n"
            "Up-channels:\n"
            "0: Terminal 512 0\n"
            "1: P,R37Vlt,sin50,saw20 2048 0\n"
            "Down-channels:\n"
            "0: Terminal 32 0\n"
        )
        up, down = _parse_rtt_channels(sample)
        self.assertEqual(len(up), 2)
        self.assertEqual(len(down), 1)
        self.assertEqual(up[0]["role"], "console")
        self.assertEqual(up[0]["size"], 512)
        self.assertEqual(up[1]["role"], "stream")
        self.assertEqual(up[1]["suggested_labels"], ["P", "R37Vlt", "sin50", "saw20"])
        self.assertEqual(down[0]["size"], 32)

    def test_auto_detect_channels_justfloat_seq_firewater(self):
        detected_jf = []
        frames_jf = []
        dec_jf = FrameStreamDecoder("justfloat", 0, on_channels_detected=detected_jf.append)
        f = struct.pack("<4f", 1.0, 2.0, 3.0, 4.0) + JUSTFLOAT_TAIL
        dec_jf.feed(b"\x01\x02" + f + f + f, frames_jf.append)
        self.assertEqual(detected_jf, [4])
        self.assertEqual(len(frames_jf), 1)
        self.assertAlmostEqual(frames_jf[0][2], 3.0, places=5)

        detected_seq = []
        frames_seq = []
        dec_seq = FrameStreamDecoder("cortex_seq", 0, on_channels_detected=detected_seq.append)
        dec_seq.feed(CUSTOM_SYNC + struct.pack("<BI3f", 3, 7, 1.5, 2.5, 3.5), frames_seq.append)
        self.assertEqual(detected_seq, [3])
        self.assertEqual(len(frames_seq), 1)
        self.assertAlmostEqual(frames_seq[0][1], 2.5, places=5)

        detected_fw = []
        frames_fw = []
        dec_fw = FrameStreamDecoder("firewater", 0, on_channels_detected=detected_fw.append)
        dec_fw.feed(b"d:1.0, 2.0, 3.0\n", frames_fw.append)
        self.assertEqual(detected_fw, [3])
        self.assertEqual(len(frames_fw), 1)

    def test_compute_auto_rtt_poll_ms(self):
        # USB High-Speed probes (J-Link / DAP-Link-HS: <0.25ms) keep low 2ms polling
        self.assertEqual(compute_auto_rtt_poll_ms(0.15, 2048), 2)
        self.assertEqual(compute_auto_rtt_poll_ms(0.24, 4096), 2)
        # USB Full-Speed Bulk probes (WCH DAP v2 / ST-Link V2: 0.25-1.2ms) balance concurrency
        self.assertEqual(compute_auto_rtt_poll_ms(0.67, 4096), 30)
        self.assertEqual(compute_auto_rtt_poll_ms(0.67, 2048), 25)
        self.assertEqual(compute_auto_rtt_poll_ms(0.67, 512), 20)
        # Slow HID v1 probes (>=1.2ms) back off based on buffer size
        self.assertEqual(compute_auto_rtt_poll_ms(2.0, 2048), 45)
        self.assertEqual(compute_auto_rtt_poll_ms(2.0, 4096), 50)
        self.assertEqual(compute_auto_rtt_poll_ms(2.0, 512), 25)

    def test_chunk_timestamper_pll_wraparound_uniformity(self):
        ts = _ChunkTimestamper(0.0, 0.0)
        frames_30 = [[float(i)] for i in range(30)]
        gaps_30 = [0] * 30

        # 1. Steady 1000 Hz stream delivered in 30 ms polls for 0.6 s
        all_t = []
        for k in range(20):
            now_t = (k + 1) * 0.030
            out = ts.stamp(frames_30, gaps_30, now_t=now_t)
            all_t.extend(t for t, _ in out)

        # Verify strictly monotonic & steady mean step within +-5% of 1.0 ms
        for i in range(1, len(all_t)):
            self.assertGreater(all_t[i], all_t[i - 1])
        steady_steps = [all_t[i] - all_t[i - 1] for i in range(len(all_t) - 180, len(all_t))]
        mean_steady = sum(steady_steps) / len(steady_steps)
        self.assertAlmostEqual(mean_steady, 0.001, delta=0.00005)

        # 2. Severe ring-buffer wrap-around split: 12 frames at +30.0 ms, 18 frames at +30.5 ms
        split_t = []
        out_a = ts.stamp([[0.0]] * 12, [0] * 12, now_t=0.6300)
        out_b = ts.stamp([[0.0]] * 18, [0] * 18, now_t=0.6305)
        split_t.extend(t for t, _ in out_a)
        split_t.extend(t for t, _ in out_b)
        split_steps = [split_t[i] - split_t[i - 1] for i in range(1, len(split_t))]
        self.assertGreater(min(split_steps), 0.0)
        self.assertLess(max(split_steps) / min(split_steps), 1.15)
        self.assertGreater(split_t[0], all_t[-1])

        # 3. Stream pause (1.0 s) and resume: clean monotonic jump near resumed wall time
        prev_end = split_t[-1]
        resumed = ts.stamp(frames_30, gaps_30, now_t=1.6605)
        resumed_t = [t for t, _ in resumed]
        self.assertGreater(resumed_t[0], prev_end)
        self.assertAlmostEqual(resumed_t[-1], 1.6605, delta=0.08)

        # 4. Dynamic rate doubling: 1 kHz -> 2 kHz (60 frames per 30 ms poll) over ~1.0 s
        frames_60 = [[0.0]] * 60
        gaps_60 = [0] * 60
        dbl_last = []
        for k in range(34):
            now_t = 1.6605 + (k + 1) * 0.030
            out = ts.stamp(frames_60, gaps_60, now_t=now_t)
            dbl_last = [t for t, _ in out]
        dbl_steps = [dbl_last[i] - dbl_last[i - 1] for i in range(1, len(dbl_last))]
        mean_dbl = sum(dbl_steps) / len(dbl_steps)
        self.assertAlmostEqual(mean_dbl, 0.0005, delta=0.000075)

    def test_openocd_tcl_recover_reset_resume_and_rtt_reverify(self):
        state = {"speed": 4000, "halted_undef": True, "rtt_ok": False, "cmds": []}

        def server_fn(conn: socket.socket):
            buf = b""
            while True:
                chunk = conn.recv(2048)
                if not chunk:
                    break
                buf += chunk
                while b"\x1a" in buf:
                    raw, buf = buf.split(b"\x1a", 1)
                    cmd = raw.decode("utf-8").strip()
                    m = re.match(r'^set __rc \[catch \{(.*)\} __res\]; format "%d\|%s" \$__rc \$__res$', cmd, re.S)
                    inner = m.group(1) if m else cmd
                    state["cmds"].append(inner)
                    if inner == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif inner == "adapter speed":
                        conn.sendall(f"0|adapter speed: {state['speed']} kHz\x1a".encode())
                    elif inner.startswith("adapter speed "):
                        state["speed"] = int(inner.split()[-1])
                        conn.sendall(b"0|\x1a")
                    elif inner == "poll on":
                        conn.sendall(b"0|\x1a")
                    elif "arp_examine" in inner:
                        conn.sendall(b"0|\x1a")
                    elif inner == "capture { poll }":
                        if state["halted_undef"]:
                            conn.sendall(b"0|[stm32f1x.cpu] halted due to undefined, current mode: Thread\x1a")
                        else:
                            conn.sendall(b"0|target halted: none running\x1a")
                    elif inner == "[target current] curstate":
                        conn.sendall((b"0|halted\x1a" if state["halted_undef"] else b"0|running\x1a"))
                    elif inner == "capture { resume }":
                        state["halted_undef"] = False
                        conn.sendall(b"0|\x1a")
                    elif inner == "capture { reset run }":
                        state["halted_undef"] = False
                        conn.sendall(b"0|\x1a")
                    elif inner.startswith("read_memory"):
                        conn.sendall(b"0|0x12345678\x1a")
                    elif inner == "capture {rtt channels}":
                        if state["rtt_ok"]:
                            conn.sendall(b"0|Up-channels:\n0: Terminal 512 0\n1: ia,ib 4096 0\x1a")
                        else:
                            conn.sendall(b"0|rtt: Control block not available\x1a")
                    elif inner == "rtt stop":
                        state["rtt_ok"] = False
                        conn.sendall(b"0|\x1a")
                    elif inner.startswith("rtt setup"):
                        conn.sendall(b"0|\x1a")
                    elif inner.startswith("rtt polling_interval"):
                        conn.sendall(b"0|\x1a")
                    elif inner == "capture {rtt start}":
                        if "0x20000000 0x5000" in " ".join(state["cmds"][-4:]):
                            state["rtt_ok"] = True
                            conn.sendall(b"0|rtt: Control block found at 0x20001318\x1a")
                        else:
                            conn.sendall(b"1|rtt: No control block found\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())

        ok, st, _logs = client.recover_target(resume_if_undefined=True)
        self.assertTrue(ok)
        self.assertEqual(st, "running")
        self.assertEqual(state["speed"], 4000)
        self.assertIn("adapter speed 1000", state["cmds"])
        self.assertIn("capture { [target current] arp_examine }", state["cmds"])
        self.assertIn("capture { resume }", state["cmds"])

        # ensure_rtt_running with stale already_running=True must re-verify & fallback to full RAM
        ok_rtt, poll_ms, _ = client.ensure_rtt_running(
            ram_start=0x20001000,
            ram_size=96,
            polling_interval_ms=30,
            already_running=True,
            fallback_ram=(0x20000000, 0x5000),
        )
        self.assertTrue(ok_rtt)
        self.assertEqual(poll_ms, 30)
        self.assertTrue(state["rtt_ok"])

        # reset_run drops speed safely and restores it
        ok_rst, st_rst, _ = client.reset_run()
        self.assertTrue(ok_rst)
        self.assertEqual(st_rst, "running")
        self.assertEqual(state["speed"], 4000)

        # resume_target works cleanly
        state["halted_undef"] = True
        ok_res, st_res, _ = client.resume_target()
        self.assertTrue(ok_res)
        self.assertEqual(st_res, "running")

        client.close()
        t.join(timeout=2)

    def test_reset_run_reports_false_if_still_halted(self):
        def server_fn(conn: socket.socket):
            buf = b""
            while True:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buf += chunk
                while b"\x1a" in buf:
                    raw, buf = buf.split(b"\x1a", 1)
                    cmd = raw.decode("utf-8").strip()
                    m = re.match(r'^set __rc \[catch \{(.*)\} __res\]; format "%d\|%s" \$__rc \$__res$', cmd, re.S)
                    inner = m.group(1) if m else cmd
                    if inner == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif inner == "adapter speed":
                        conn.sendall(b"0|adapter speed: 1000 kHz\x1a")
                    elif inner == "[target current] curstate":
                        conn.sendall(b"0|halted\x1a")
                    elif inner == "capture { resume }":
                        conn.sendall(b"1|cannot resume\x1a")
                    else:
                        conn.sendall(b"0|\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        ok, st, _logs = client.reset_run()
        self.assertFalse(ok)
        self.assertEqual(st, "halted")
        client.close()
        t.join(timeout=2)

    def test_firewater_preserves_empty_fields_as_nan(self):
        frames = []
        dec = FrameStreamDecoder("firewater", 3)
        dec.feed(b"1,,3\n", frames.append)
        self.assertEqual(len(frames), 1)
        self.assertAlmostEqual(frames[0][0], 1.0)
        self.assertTrue(math.isnan(frames[0][1]))
        self.assertAlmostEqual(frames[0][2], 3.0)

    def test_pll_gap_no_double_count_and_cold_start_no_jump(self):
        # 1. cortex_seq with 50% drops: 10 frames every 20ms, each gap=1 (total 20 slots / 20ms = 1kHz)
        ts = _ChunkTimestamper(0.0, 0.0)
        all_t = []
        for k in range(500):  # 10.0s total
            now_t = 1.0 + (k + 1) * 0.020
            out = ts.stamp([[0.0]] * 10, [1] * 10, now_t=now_t)
            all_t.extend(t for t, _ in out)
        self.assertAlmostEqual(all_t[-1], 11.0, delta=0.15)
        for i in range(1, len(all_t)):
            self.assertGreater(all_t[i], all_t[i - 1])

        # 2. Cold start: 1 frame at t=1.000s, then 100 frames at t=1.001s (must NOT jump +0.85s)
        ts2 = _ChunkTimestamper(0.0, 0.0)
        o1 = ts2.stamp([[1.0]], [0], now_t=1.000)
        o2 = ts2.stamp([[2.0]] * 100, [0] * 100, now_t=1.001)
        self.assertLess(o2[-1][0] - o1[-1][0], 0.05)

    def test_chunk_timestamper_rtt_burst_wobble_suppressed(self):
        fs_true = 5000.44
        ts = _ChunkTimestamper(0.0, 0.0)
        burst = [(51, 0.016), (51, 0.007), (35, 0.007), (24, 0.005), (20, 0.004), (16, 0.0032), (13, 0.0026), (11, 0.0022)]
        scale = (221.0 / fs_true) / sum(b[1] for b in burst)

        pts = []
        t_wall = 1.0
        idx = 0
        while t_wall < 13.0:
            for cnt, dt_w in burst:
                t_wall += dt_w * scale
                frs = [[3.0 * math.sin(2.0 * math.pi * 50.0 * (idx + i) / fs_true)] for i in range(cnt)]
                idx += cnt
                pts.extend(ts.stamp(frs, [0] * cnt, now_t=t_wall))

        # Skip initial 2 s warmup
        steady = pts[10000:]
        for i in range(1, len(steady)):
            self.assertGreater(steady[i][0], steady[i - 1][0])

        zcs = []
        for i in range(1, len(steady)):
            v0, v1 = steady[i - 1][1][0], steady[i][1][0]
            if v0 <= 0.0 < v1:
                frac = -v0 / (v1 - v0)
                zcs.append(steady[i - 1][0] + frac * (steady[i][0] - steady[i - 1][0]))

        span2_ms = [(zcs[i] - zcs[i - 2]) * 1000.0 for i in range(2, len(zcs))]
        self.assertGreater(len(span2_ms), 200)
        self.assertLess(max(span2_ms) - min(span2_ms), 0.25)

    def test_chunk_timestamper_fixed_fs_backlog_and_crystal_trim(self):
        fs_true = 5000.44
        ts_rtt = _ChunkTimestamper(5000.0, 0.0)
        ts_ser = _ChunkTimestamper(0.0, 0.0)

        # Simulate +40 ms startup RTT backlog (4 x 51 frames arriving within 3 ms)
        r_pts = []
        for k in range(4):
            r_pts.extend(ts_rtt.stamp([[0.0]] * 51, [0] * 51, now_t=10.0 + k * 0.001))
        s_pts = ts_ser.stamp([[0.0]] * 3, [0] * 3, now_t=10.003)

        burst = [(51, 0.016), (51, 0.007), (35, 0.007), (24, 0.005), (20, 0.004), (16, 0.0032), (13, 0.0026), (11, 0.0022)]
        scale = (221.0 / fs_true) / sum(b[1] for b in burst)

        t_w = 10.003
        while t_w < 40.003:
            for cnt, dt_w in burst:
                t_w += dt_w * scale
                r_pts.extend(ts_rtt.stamp([[0.0]] * cnt, [0] * cnt, now_t=t_w))

        t_ws = 10.003
        while t_ws < t_w:
            t_ws += 3.0 / fs_true
            s_pts.extend(ts_ser.stamp([[0.0]] * 3, [0] * 3, now_t=t_ws))

        for i in range(1, len(r_pts)):
            self.assertGreater(r_pts[i][0], r_pts[i - 1][0])
        for i in range(1, len(s_pts)):
            self.assertGreater(s_pts[i][0], s_pts[i - 1][0])

        self.assertLess(abs(r_pts[-1][0] - s_pts[-1][0]), 0.010)


if __name__ == "__main__":
    unittest.main()
