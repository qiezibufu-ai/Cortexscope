"""Binary WebSocket telemetry frame encoder/decoder.

All multi-byte integers and floats are little-endian.

Header (12 bytes):
  offset 0 : uint8  magic = 0xC5
  offset 1 : uint8  frame_type (0x01 = Watch SWD batch, 0x02 = High-speed RTT stream batch,
                                0x03 = Serial COM stream batch)
  offset 2 : uint16 channel_count (K)
  offset 4 : uint32 sample_count (S)
  offset 8 : uint32 seq_id  (per-channel-group WebSocket batch sequence number, wrapping uint32;
                             distinct from firmware `cortex_seq` frame sequence numbers)

Payload:
  - frame_type 0x01 (Watch SWD batch):
      Repeated S times:
        float64 ts
        Repeated K times:
          float64 value   (NaN on read failure or genuine IEEE-754 NaN)
          uint64  raw_bits (exact little-endian integer bits, zero-extended to 64-bit;
                            read failure carries (NaN, 0), genuine NaN carries non-zero raw_bits)
  - frame_type 0x02 (High-speed RTT stream batch):
      Repeated S times:
        float64 ts
        float32[K] values (non-finite > float32 max clamped to +/-inf)
  - frame_type 0x03 (Serial COM stream batch):
      Identical binary layout to 0x02, carrying independent serial COM waveform channels.
"""

from __future__ import annotations

import math
import struct
from typing import List, Sequence, Tuple

FRAME_MAGIC = 0xC5
FRAME_TYPE_WATCH = 0x01
FRAME_TYPE_STREAM = 0x02
FRAME_TYPE_SERIAL_STREAM = 0x03

HEADER_STRUCT = struct.Struct("<BBHII")
HEADER_SIZE = HEADER_STRUCT.size  # 12 bytes
TS_STRUCT = struct.Struct("<d")
WATCH_CELL_STRUCT = struct.Struct("<dQ")
WATCH_CELL_SIZE = WATCH_CELL_STRUCT.size  # 16 bytes


def encode_watch_batch(
    seq_id: int,
    channel_count: int,
    samples: Sequence[Tuple[float, Sequence[Tuple[float, int]]]],
) -> bytes:
    """Encode a batch of SWD watch samples into a binary WebSocket frame."""
    sample_count = len(samples)
    buf = bytearray(HEADER_SIZE + sample_count * (8 + channel_count * WATCH_CELL_SIZE))
    HEADER_STRUCT.pack_into(
        buf, 0, FRAME_MAGIC, FRAME_TYPE_WATCH, channel_count, sample_count, seq_id & 0xFFFFFFFF
    )
    offset = HEADER_SIZE
    pack_ts = TS_STRUCT.pack_into
    pack_cell = WATCH_CELL_STRUCT.pack_into
    for ts, row in samples:
        pack_ts(buf, offset, ts)
        offset += 8
        for idx in range(channel_count):
            if idx < len(row):
                val, raw_bits = row[idx]
                fval = float(val) if val is not None else math.nan
                rbits = int(raw_bits) & 0xFFFFFFFFFFFFFFFF
            else:
                fval = math.nan
                rbits = 0
            pack_cell(buf, offset, fval, rbits)
            offset += WATCH_CELL_SIZE
    return bytes(buf)


_F32_MAX = 3.4028234663852886e38
_STREAM_ROW_STRUCTS: dict[int, struct.Struct] = {}


def _get_stream_row_struct(channel_count: int) -> struct.Struct:
    st = _STREAM_ROW_STRUCTS.get(channel_count)
    if st is None:
        st = struct.Struct(f"<d{channel_count}f")
        _STREAM_ROW_STRUCTS[channel_count] = st
    return st


def _safe_f32(v: float) -> float:
    f = float(v) if v is not None else math.nan
    if math.isfinite(f) and abs(f) > _F32_MAX:
        return math.copysign(math.inf, f)
    return f


def encode_stream_batch(
    seq_id: int,
    channel_count: int,
    samples: Sequence[Tuple[float, Sequence[float]]],
    frame_type: int = FRAME_TYPE_STREAM,
) -> bytes:
    """Encode a batch of high-speed stream samples (float32[K]) into a binary WebSocket frame."""
    sample_count = len(samples)
    row_fmt = _get_stream_row_struct(channel_count)
    row_size = row_fmt.size
    buf = bytearray(HEADER_SIZE + sample_count * row_size)
    HEADER_STRUCT.pack_into(
        buf, 0, FRAME_MAGIC, frame_type & 0xFF, channel_count, sample_count, seq_id & 0xFFFFFFFF
    )
    offset = HEADER_SIZE
    pack_row = row_fmt.pack_into
    for ts, values in samples:
        if len(values) == channel_count:
            try:
                pack_row(buf, offset, ts, *values)
            except (OverflowError, TypeError, ValueError):
                pack_row(buf, offset, ts, *(_safe_f32(v) for v in values))
        else:
            padded = [_safe_f32(values[i]) if i < len(values) else math.nan for i in range(channel_count)]
            pack_row(buf, offset, ts, *padded)
        offset += row_size
    return bytes(buf)


def decode_frame(data: bytes) -> dict:
    """Decode a binary telemetry frame (primarily for tests & diagnostics)."""
    if len(data) < HEADER_SIZE:
        raise ValueError(f"Frame too short: {len(data)} bytes")
    magic, frame_type, channel_count, sample_count, seq_id = HEADER_STRUCT.unpack_from(data, 0)
    if magic != FRAME_MAGIC:
        raise ValueError(f"Invalid frame magic: 0x{magic:02X}")

    offset = HEADER_SIZE
    rows: List[Tuple[float, list]] = []
    if frame_type == FRAME_TYPE_WATCH:
        expected = HEADER_SIZE + sample_count * (8 + channel_count * WATCH_CELL_SIZE)
        if len(data) != expected:
            raise ValueError(f"Watch frame length mismatch: got {len(data)}, expected {expected}")
        for _ in range(sample_count):
            (ts,) = TS_STRUCT.unpack_from(data, offset)
            offset += 8
            cells = []
            for _ in range(channel_count):
                val, raw_bits = WATCH_CELL_STRUCT.unpack_from(data, offset)
                offset += WATCH_CELL_SIZE
                cells.append((val, raw_bits))
            rows.append((ts, cells))
    elif frame_type in (FRAME_TYPE_STREAM, FRAME_TYPE_SERIAL_STREAM):
        row_fmt = _get_stream_row_struct(channel_count)
        expected = HEADER_SIZE + sample_count * row_fmt.size
        if len(data) != expected:
            raise ValueError(f"Stream frame length mismatch: got {len(data)}, expected {expected}")
        for _ in range(sample_count):
            unpacked = row_fmt.unpack_from(data, offset)
            offset += row_fmt.size
            rows.append((unpacked[0], list(unpacked[1:])))
    else:
        raise ValueError(f"Unknown frame type: 0x{frame_type:02X}")

    return {
        "frame_type": frame_type,
        "channel_count": channel_count,
        "sample_count": sample_count,
        "seq_id": seq_id,
        "samples": rows,
    }
