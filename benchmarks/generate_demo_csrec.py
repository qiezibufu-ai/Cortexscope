"""Generate the deterministic bundled zero-hardware FOC Demo recording (`demo_foc_20khz.csrec`)."""

from __future__ import annotations

import math
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.recorder import CHUNK_RTT, CHUNK_WATCH, encode_chunk, encode_file_header
from backend.replay import inspect_recording

OUT_PATH = ROOT / "backend" / "demo_assets" / "demo_foc_20khz.csrec"

SAMPLE_RATE_RTT = 20000
SAMPLE_RATE_WATCH = 200
DURATION_S = 1.0
SLICES = 20  # 50 ms per interleaved slice
FUNDAMENTAL_HZ = 50.0  # Exact 50 integer cycles per 1.0 s for seamless loop
HARMONIC_HZ = 250.0    # 5th harmonic for realistic FFT peak
AMP = 3.0
H5_AMP = 0.06
IQ_REF = 3.0
KP = 8.77
KI = 0.88


def _f32_bits(v: float) -> int:
    return struct.unpack("<I", struct.pack("<f", v))[0]


def _foc_sample(t: float) -> tuple[float, float, float, float]:
    w1 = 2.0 * math.pi * FUNDAMENTAL_HZ * t
    w5 = 2.0 * math.pi * HARMONIC_HZ * t
    ia = AMP * math.sin(w1) + H5_AMP * math.sin(w5)
    ib = AMP * math.sin(w1 - 2.0 * math.pi / 3.0) + H5_AMP * math.sin(w5 + 2.0 * math.pi / 3.0)
    ic = -(ia + ib)
    theta_e = (FUNDAMENTAL_HZ * 360.0 * t) % 360.0
    return ia, ib, ic, theta_e


def generate(out_path: Path = OUT_PATH) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    watch_vars = [
        {"name": "g_foc.ia", "address": "0x2000000C", "size": 4, "type": "float", "access": "read-only"},
        {"name": "g_foc.ib", "address": "0x20000010", "size": 4, "type": "float", "access": "read-only"},
        {"name": "g_foc.ic", "address": "0x20000014", "size": 4, "type": "float", "access": "read-only"},
        {"name": "g_foc.iq_ref", "address": "0x20000018", "size": 4, "type": "float", "access": "read-only"},
        {"name": "g_foc.kp", "address": "0x2000001C", "size": 4, "type": "float", "access": "read-only"},
        {"name": "g_foc.ki", "address": "0x20000020", "size": 4, "type": "float", "access": "read-only"},
    ]
    metadata = {
        "version": 1,
        "created_at": "2026-12-28T00:00:00",
        "source": "all",
        "demo": True,
        "demo_note": "STM32F411CE 4-ch 20 kHz FOC RTT + 200 Hz Watch Demo",
        "cycle_duration_s": DURATION_S,
        "crafted_by": "CrowieHuang & Antigravity",
        "contact": "qiezibufu@gmail.com",
        "rtt_channels": ["ia", "ib", "ic", "theta_e"],
        "rtt_protocol": "justfloat",
        "rtt_fs_hz": SAMPLE_RATE_RTT,
        "sample_rate_hz": SAMPLE_RATE_WATCH,
        "watch_vars": watch_vars,
    }

    rtt_per_slice = SAMPLE_RATE_RTT // SLICES
    watch_per_slice = SAMPLE_RATE_WATCH // SLICES
    rtt_dt = 1.0 / SAMPLE_RATE_RTT
    watch_dt = 1.0 / SAMPLE_RATE_WATCH
    rtt_row = struct.Struct("<d4f")
    watch_ts = struct.Struct("<d")
    watch_cell = struct.Struct("<dQ")

    chunk_seq = 0
    with out_path.open("wb") as fh:
        fh.write(encode_file_header(metadata))
        for sl in range(SLICES):
            # 1) Watch slice (10 samples @ 200 Hz)
            w_buf = bytearray(watch_per_slice * (8 + 6 * 16))
            w_off = 0
            for j in range(watch_per_slice):
                idx = sl * watch_per_slice + j
                t = idx * watch_dt
                ia, ib, ic, _th = _foc_sample(t)
                vals = (ia, ib, ic, IQ_REF, KP, KI)
                watch_ts.pack_into(w_buf, w_off, t)
                w_off += 8
                for v in vals:
                    fv = struct.unpack("<f", struct.pack("<f", v))[0]
                    watch_cell.pack_into(w_buf, w_off, float(fv), _f32_bits(fv))
                    w_off += 16
            fh.write(encode_chunk(CHUNK_WATCH, 6, watch_per_slice, chunk_seq, bytes(w_buf)))
            chunk_seq += 1

            # 2) RTT slice (1000 samples @ 20 kHz)
            r_buf = bytearray(rtt_per_slice * rtt_row.size)
            r_off = 0
            for j in range(rtt_per_slice):
                idx = sl * rtt_per_slice + j
                t = idx * rtt_dt
                ia, ib, ic, th = _foc_sample(t)
                rtt_row.pack_into(r_buf, r_off, t, ia, ib, ic, th)
                r_off += rtt_row.size
            fh.write(encode_chunk(CHUNK_RTT, 4, rtt_per_slice, chunk_seq, bytes(r_buf)))
            chunk_seq += 1

    return out_path


def main() -> int:
    path = generate()
    info = inspect_recording(path)
    print(f"Generated: {path} ({info['size']} bytes)")
    print(
        f"  valid={info['valid']} truncated={info['truncated_tail']} "
        f"rtt={info['rtt_samples']} watch={info['watch_samples']} duration_s={info['duration_s']}"
    )
    assert info["valid"] and not info["truncated_tail"]
    assert info["rtt_samples"] == SAMPLE_RATE_RTT
    assert info["watch_samples"] == SAMPLE_RATE_WATCH
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
