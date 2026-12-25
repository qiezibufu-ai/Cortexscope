"""Loopback TCP mock tests for OpenOCD TCL, OpenOCD Telnet, GDB RSP, and RTT JustFloat."""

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
from backend.drivers.rtt_stream import JUSTFLOAT_TAIL, FrameStreamDecoder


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
                    cmd = raw_cmd.decode("utf-8").strip()
                    if cmd == "version":
                        conn.sendall(b"OpenOCD 0.12.0\x1a")
                    elif cmd.startswith("read_memory"):
                        _, addr_s, width_s, cnt_s = cmd.split()
                        cnt = int(cnt_s)
                        vals = struct.unpack_from(f"<{cnt}I", mem, 0)
                        conn.sendall((" ".join(f"0x{v:08x}" for v in vals) + "\x1a").encode())
                    elif cmd.startswith("write_memory"):
                        val_hex = cmd.split("{")[1].split("}")[0].strip()
                        struct.pack_into("<I", mem, 0, int(val_hex, 16))
                        conn.sendall(b"\x1a")
                    else:
                        conn.sendall(b"\x1a")

        port, t = _start_tcp_server(server_fn)
        client = OpenOCDTCLClient("127.0.0.1", port)
        self.assertTrue(client.connect())
        data = client.read_memory(0x20000000, 8)
        self.assertEqual(data, struct.pack("<II", 0x11223344, 0xAABBCCDD))
        self.assertTrue(client.write_memory(0x20000000, struct.pack("<I", 0xDEADBEEF)))
        self.assertEqual(struct.unpack_from("<I", mem, 0)[0], 0xDEADBEEF)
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
        self.assertEqual(decode_rle("0* 5"), "00005")  # ord(' ') - 29 = 3 -> total 4 '0's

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
                        # Expects NO '+' ACK wait on client side after NoAckMode!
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
        # Feed 3 bytes at a time to stress arbitrary TCP/UART chunk splitting
        for i in range(0, len(blob), 3):
            dec.feed(blob[i : i + 3], frames_out.append)
        self.assertEqual(len(frames_out), 2)
        self.assertAlmostEqual(frames_out[0][0], 1.25, places=5)
        self.assertAlmostEqual(frames_out[0][1], -2.5, places=5)
        self.assertAlmostEqual(frames_out[1][2], 6.0, places=5)

    def test_rtt_tcp_stream_source(self):
        def server_fn(conn: socket.socket):
            for k in range(5):
                pkt = struct.pack("<2f", float(k), float(k) * 2.0) + JUSTFLOAT_TAIL
                conn.sendall(pkt)
            time.sleep(0.2)

        port, t = _start_tcp_server(server_fn)
        received = []
        src = RTTStreamSource("127.0.0.1", port, protocol="justfloat", channel_count=2)
        self.assertTrue(src.start(on_sample=lambda ts, vals: received.append((ts, vals))))
        time.sleep(0.25)
        src.stop()
        t.join(timeout=2)
        self.assertEqual(len(received), 5)
        self.assertAlmostEqual(received[4][1][1], 8.0, places=5)


if __name__ == "__main__":
    unittest.main()
