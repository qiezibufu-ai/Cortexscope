"""Offline & loopback TCP telemetry benchmark for CortexScope Studio.

Measures exact baseline throughput, stage latency, memory allocation peak,
and drop counts across `cortex_seq` and `justfloat` streams.
"""

from __future__ import annotations

import argparse
import math
import socket
import struct
import sys
import threading
import time
import tracemalloc
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.drivers.rtt_stream import (
    CUSTOM_SYNC,
    JUSTFLOAT_TAIL,
    FrameStreamDecoder,
    RTTStreamSource,
    _ChunkTimestamper,
)
from backend.protocol import encode_stream_batch


def generate_stream_bytes(protocol: str, channels: int, frame_count: int) -> bytes:
    """Build deterministic binary telemetry stream payload."""
    out = bytearray()
    if protocol == "cortex_seq":
        fmt = struct.Struct(f"<2sBI{channels}f")
        for seq in range(frame_count):
            phase = seq * 0.05
            vals = [math.sin(phase + ch * 0.5) * 3.0 for ch in range(channels)]
            out.extend(fmt.pack(CUSTOM_SYNC, channels, seq, *vals))
    elif protocol == "justfloat":
        fmt = struct.Struct(f"<{channels}f4s")
        for seq in range(frame_count):
            phase = seq * 0.05
            vals = [math.sin(phase + ch * 0.5) * 3.0 for ch in range(channels)]
            out.extend(fmt.pack(*vals, JUSTFLOAT_TAIL))
    else:
        raise ValueError(f"Unsupported benchmark protocol: {protocol}")
    return bytes(out)


def bench_offline_case(
    protocol: str,
    channels: int,
    frames: int,
    chunk_size: int = 2048,
    fs_hz: float = 10000.0,
) -> dict:
    raw = generate_stream_bytes(protocol, channels, frames)
    decoder = FrameStreamDecoder(protocol, channels)
    stamper = _ChunkTimestamper(fs_hz, time.perf_counter())

    chunk_frames: List[List[float]] = []
    chunk_gaps: List[int] = []

    def on_frame(vals: List[float]) -> None:
        chunk_frames.append(vals)
        chunk_gaps.append(decoder.pending_seq_gap)
        decoder.pending_seq_gap = 0

    tracemalloc.start()
    decode_s = 0.0
    stamp_s = 0.0
    encode_s = 0.0
    seq_id = 0
    total_frames = 0
    total_encoded_bytes = 0

    t_all0 = time.perf_counter()
    for off in range(0, len(raw), chunk_size):
        chunk = raw[off : off + chunk_size]
        chunk_frames.clear()
        chunk_gaps.clear()

        t0 = time.perf_counter()
        decoder.feed(chunk, on_frame)
        t1 = time.perf_counter()
        decode_s += t1 - t0

        if chunk_frames:
            stamped = stamper.stamp(chunk_frames, chunk_gaps)
            t2 = time.perf_counter()
            stamp_s += t2 - t1

            seq_id += 1
            encoded = encode_stream_batch(seq_id, channels, stamped)
            t3 = time.perf_counter()
            encode_s += t3 - t2

            total_frames += len(stamped)
            total_encoded_bytes += len(encoded)

    total_s = time.perf_counter() - t_all0
    _cur, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "protocol": protocol,
        "channels": channels,
        "frames": total_frames,
        "raw_mb": len(raw) / (1024 * 1024),
        "rate_khz": (total_frames / total_s) / 1000.0 if total_s > 0 else 0.0,
        "throughput_mbps": (len(raw) / (1024 * 1024)) / total_s if total_s > 0 else 0.0,
        "decode_ms": decode_s * 1000.0,
        "stamp_ms": stamp_s * 1000.0,
        "encode_ms": encode_s * 1000.0,
        "total_ms": total_s * 1000.0,
        "peak_kib": peak_bytes / 1024.0,
        "dropped": decoder.dropped_frames,
        "mismatch": decoder.mismatch_count,
        "encoded_bytes": total_encoded_bytes,
    }


def bench_tcp_case(channels: int, rate_hz: int, duration_s: float = 0.6) -> dict:
    total_frames = max(100, int(rate_hz * duration_s))
    raw = generate_stream_bytes("cortex_seq", channels, total_frames)
    frame_size = 7 + channels * 4
    frames_per_pkt = max(1, min(100, rate_hz // 200 or 1))
    pkt_size = frames_per_pkt * frame_size
    pkt_period = frames_per_pkt / float(rate_hz)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def sender() -> None:
        conn, _ = srv.accept()
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            next_t = time.perf_counter()
            for off in range(0, len(raw), pkt_size):
                conn.sendall(raw[off : off + pkt_size])
                next_t += pkt_period
                delay = next_t - time.perf_counter()
                if delay > 0.001:
                    time.sleep(delay)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
            srv.close()

    sender_thread = threading.Thread(target=sender, daemon=True)
    sender_thread.start()

    recv_count = 0
    done_ev = threading.Event()
    lock = threading.Lock()

    def on_batch(batch: List[Tuple[float, List[float]]]) -> None:
        nonlocal recv_count
        with lock:
            recv_count += len(batch)

    def on_stop(_reason: str) -> None:
        done_ev.set()

    src = RTTStreamSource(
        host="127.0.0.1",
        port=port,
        protocol="cortex_seq",
        channel_count=channels,
        sample_rate_hz=float(rate_hz),
    )
    t0 = time.perf_counter()
    ok = src.start(on_sample=lambda _t, _v: None, on_batch=on_batch, on_stop=on_stop)
    if not ok:
        sender_thread.join(timeout=1.0)
        return {"rate_hz": rate_hz, "error": src.last_error}

    done_ev.wait(timeout=duration_s + 5.0)
    elapsed = time.perf_counter() - t0
    dec = src.decoder
    src.stop()
    sender_thread.join(timeout=1.0)

    return {
        "rate_hz": rate_hz,
        "target_frames": total_frames,
        "recv_frames": recv_count,
        "elapsed_s": elapsed,
        "achieved_khz": (recv_count / elapsed) / 1000.0 if elapsed > 0 else 0.0,
        "dropped": dec.dropped_frames if dec else 0,
        "mismatch": dec.mismatch_count if dec else 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="CortexScope telemetry benchmark")
    parser.add_argument("--mode", choices=("offline", "tcp", "all"), default="all")
    parser.add_argument("--frames", type=int, default=50000)
    parser.add_argument("--channels", type=int, default=8)
    args = parser.parse_args()

    if args.mode in ("offline", "all"):
        print("### Offline Pipeline Benchmark (decode + stamp + encode_stream_batch)")
        print(f"Frames/case: {args.frames}, Channels: {args.channels}, Chunk: 2048 B")
        print("| Protocol | Ch | Fs (kHz) | Rate (kHz) | MB/s | Decode (ms) | Stamp (ms) | Encode (ms) | Total (ms) | Peak (KiB) | Drop | Mismatch |")
        print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for proto in ("cortex_seq", "justfloat"):
            for fs_hz in (1000.0, 10000.0, 20000.0, 50000.0, 100000.0):
                r = bench_offline_case(proto, args.channels, args.frames, chunk_size=2048, fs_hz=fs_hz)
                print(
                    f"| `{r['protocol']}` | {r['channels']} | {fs_hz / 1000.0:.0f} | {r['rate_khz']:.1f} | {r['throughput_mbps']:.2f} "
                    f"| {r['decode_ms']:.1f} | {r['stamp_ms']:.1f} | {r['encode_ms']:.1f} | {r['total_ms']:.1f} "
                    f"| {r['peak_kib']:.1f} | {r['dropped']} | {r['mismatch']} |"
                )
        print()

    if args.mode in ("tcp", "all"):
        print("### Loopback TCP RTTStreamSource Benchmark (`cortex_seq`)")
        print("| Target (Hz) | Sent | Recv | Elapsed (s) | Achieved (kHz) | Drop | Mismatch |")
        print("| ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        for rate_hz in (1000, 10000, 20000):
            r = bench_tcp_case(args.channels, rate_hz, duration_s=0.6)
            if "error" in r:
                print(f"| {rate_hz} | - | - | - | ERR: {r['error']} | - | - |")
            else:
                print(
                    f"| {r['rate_hz']} | {r['target_frames']} | {r['recv_frames']} | {r['elapsed_s']:.3f} "
                    f"| {r['achieved_khz']:.2f} | {r['dropped']} | {r['mismatch']} |"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
