"""Smart memory block packer and typed value encoder/decoder.

Key safety guarantees for ARM Cortex-M targets:
- RAM regions (< 0x40000000 or 0x60000000..0xDFFFFFFF) can be merged across small gaps
  and optionally 4-byte aligned to minimize SWD transaction overhead.
- MMIO peripheral regions (0x40000000..0x5FFFFFFF and >= 0xE0000000) are NEVER merged
  across gaps, preventing BusFaults on reserved addresses and accidental clear-on-read
  side effects on adjacent status/data registers.
- Overlapping watch items extend the block end via max(curr_end, item_end) instead of
  shrinking the block length.
- Preserves full IEEE-754 float/double precision and always returns exact unsigned raw bits.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


TYPE_FORMATS: Dict[str, Tuple[str, int]] = {
    "float": ("<f", 4),
    "float32": ("<f", 4),
    "f32": ("<f", 4),
    "double": ("<d", 8),
    "float64": ("<d", 8),
    "f64": ("<d", 8),
    "uint32": ("<I", 4),
    "uint32*": ("<I", 4),
    "u32": ("<I", 4),
    "int32": ("<i", 4),
    "i32": ("<i", 4),
    "uint16": ("<H", 2),
    "u16": ("<H", 2),
    "int16": ("<h", 2),
    "i16": ("<h", 2),
    "uint8": ("<B", 1),
    "u8": ("<B", 1),
    "bool": ("<B", 1),
    "int8": ("<b", 1),
    "i8": ("<b", 1),
    "uint64": ("<Q", 8),
    "u64": ("<Q", 8),
    "int64": ("<q", 8),
    "i64": ("<q", 8),
}


def is_mmio_address(address: int) -> bool:
    """Return True if address lies in ARM Cortex-M peripheral or PPB MMIO space."""
    return (0x40000000 <= address < 0x60000000) or (address >= 0xE0000000)


def is_unsafe_periodic_read(is_mmio: bool, access: str, read_action: str) -> bool:
    """Return True if polling this MMIO item periodically could fault or trigger side effects."""
    if not is_mmio:
        return False
    acc = (access or "").strip().lower()
    if acc in ("write-only", "writeonce"):
        return True
    return bool((read_action or "").strip())


NON_RMW_WRITE_MODES = frozenset({
    "onetoclear",
    "zerotoclear",
    "onetoset",
    "zerotoset",
    "onetotoggle",
    "zerototoggle",
    "clear",
    "set",
})


def normalize_var_type(var_type: str, size: int) -> Tuple[str, int]:
    """Normalize a variable type string and return (canonical_type, byte_size)."""
    t = (var_type or "").strip().lower()
    if t.endswith("*"):
        return ("uint32*", 4)
    if t in TYPE_FORMATS:
        _, fmt_size = TYPE_FORMATS[t]
        canonical = {
            "float32": "float",
            "f32": "float",
            "float64": "double",
            "f64": "double",
            "u32": "uint32",
            "i32": "int32",
            "u16": "uint16",
            "i16": "int16",
            "u8": "uint8",
            "i8": "int8",
            "u64": "uint64",
            "i64": "int64",
            "bool": "uint8",
        }.get(t, t)
        return (canonical, fmt_size)
    if size == 1:
        return ("uint8", 1)
    if size == 2:
        return ("uint16", 2)
    if size == 8:
        return ("uint64", 8)
    return ("uint32", 4)


@dataclass
class WatchItemSpec:
    index: int
    name: str
    address: int
    size: int
    var_type: str
    bit_offset: Optional[int] = None
    bit_size: Optional[int] = None
    access: str = "read-write"
    read_action: str = ""
    modified_write_values: str = ""
    pollable: bool = True


@dataclass
class BlockVariable:
    index: int
    name: str
    offset: int
    size: int
    var_type: str
    bit_offset: Optional[int] = None
    bit_size: Optional[int] = None


@dataclass
class MemoryBlock:
    start_address: int
    length: int
    is_mmio: bool
    variables: List[BlockVariable] = field(default_factory=list)


class MemoryPacker:
    def __init__(self, max_gap: int = 16, max_block_size: int = 256, align_ram: bool = True):
        self.max_gap = max_gap
        self.max_block_size = max_block_size
        self.align_ram = align_ram

    def pack_watch_items(self, watch_items: List[Dict[str, Any]]) -> Tuple[List[MemoryBlock], List[WatchItemSpec]]:
        """Pack watch items into minimal safe memory read blocks.

        Returns (blocks, normalized_specs) where each BlockVariable carries its original
        `index` matching the watch list order sent by the frontend.
        """
        specs: List[WatchItemSpec] = []
        for idx, item in enumerate(watch_items):
            addr_raw = item["address"]
            addr = int(addr_raw, 0) if isinstance(addr_raw, str) else int(addr_raw)
            req_size = int(item.get("size", 4))
            canonical_type, type_size = normalize_var_type(str(item.get("type", "uint32")), req_size)
            size = req_size if req_size in (1, 2, 4, 8) else type_size
            bit_offset = item.get("bitOffset")
            bit_size = item.get("bitSize")
            access = str(item.get("access") or "read-write")
            read_action = str(item.get("readAction") or "")
            mod_write = str(item.get("modifiedWriteValues") or "")
            is_stale = bool(item.get("stale", False))
            pollable = (not is_stale) and (not is_unsafe_periodic_read(is_mmio_address(addr), access, read_action))
            specs.append(
                WatchItemSpec(
                    index=idx,
                    name=str(item["name"]),
                    address=addr,
                    size=size,
                    var_type=canonical_type,
                    bit_offset=int(bit_offset) if bit_offset is not None else None,
                    bit_size=int(bit_size) if bit_size is not None else None,
                    access=access,
                    read_action=read_action,
                    modified_write_values=mod_write,
                    pollable=pollable,
                )
            )

        if not specs:
            return [], specs

        ram_specs = sorted([s for s in specs if s.pollable and not is_mmio_address(s.address)], key=lambda s: (s.address, -s.size))
        mmio_specs = sorted([s for s in specs if s.pollable and is_mmio_address(s.address)], key=lambda s: (s.address, s.index))

        blocks: List[MemoryBlock] = []
        blocks.extend(self._pack_ram_specs(ram_specs))
        blocks.extend(self._pack_mmio_specs(mmio_specs))
        return blocks, specs

    def _pack_ram_specs(self, sorted_specs: List[WatchItemSpec]) -> List[MemoryBlock]:
        blocks: List[MemoryBlock] = []
        curr_start = 0
        curr_end = 0
        curr_vars: List[BlockVariable] = []

        for spec in sorted_specs:
            item_start = spec.address
            item_end = spec.address + spec.size
            if self.align_ram:
                aligned_start = item_start & ~0x3
                aligned_end = (item_end + 3) & ~0x3
            else:
                aligned_start = item_start
                aligned_end = item_end

            if not curr_vars:
                curr_start = aligned_start
                curr_end = aligned_end
                curr_vars = [
                    BlockVariable(
                        index=spec.index,
                        name=spec.name,
                        offset=item_start - curr_start,
                        size=spec.size,
                        var_type=spec.var_type,
                        bit_offset=spec.bit_offset,
                        bit_size=spec.bit_size,
                    )
                ]
                continue

            gap = aligned_start - curr_end
            new_end = max(curr_end, aligned_end)
            new_len = new_end - curr_start

            # Guard against crossing into MMIO space during alignment/merging
            crosses_mmio = is_mmio_address(curr_start) != is_mmio_address(new_end - 1)
            if not crosses_mmio and gap <= self.max_gap and new_len <= self.max_block_size:
                curr_end = new_end
                curr_vars.append(
                    BlockVariable(
                        index=spec.index,
                        name=spec.name,
                        offset=item_start - curr_start,
                        size=spec.size,
                        var_type=spec.var_type,
                        bit_offset=spec.bit_offset,
                        bit_size=spec.bit_size,
                    )
                )
            else:
                blocks.append(MemoryBlock(start_address=curr_start, length=curr_end - curr_start, is_mmio=False, variables=curr_vars))
                curr_start = aligned_start
                curr_end = aligned_end
                curr_vars = [
                    BlockVariable(
                        index=spec.index,
                        name=spec.name,
                        offset=item_start - curr_start,
                        size=spec.size,
                        var_type=spec.var_type,
                        bit_offset=spec.bit_offset,
                        bit_size=spec.bit_size,
                    )
                ]

        if curr_vars:
            blocks.append(MemoryBlock(start_address=curr_start, length=curr_end - curr_start, is_mmio=False, variables=curr_vars))
        return blocks

    def _pack_mmio_specs(self, sorted_specs: List[WatchItemSpec]) -> List[MemoryBlock]:
        """Group ONLY identical (address, size) MMIO register reads together; never bridge gaps."""
        blocks: List[MemoryBlock] = []
        grouped: Dict[Tuple[int, int], List[WatchItemSpec]] = {}
        for spec in sorted_specs:
            grouped.setdefault((spec.address, spec.size), []).append(spec)

        for (addr, size), group in sorted(grouped.items()):
            vars_list = [
                BlockVariable(
                    index=s.index,
                    name=s.name,
                    offset=0,
                    size=s.size,
                    var_type=s.var_type,
                    bit_offset=s.bit_offset,
                    bit_size=s.bit_size,
                )
                for s in group
            ]
            blocks.append(MemoryBlock(start_address=addr, length=size, is_mmio=True, variables=vars_list))
        return blocks

    @staticmethod
    def unpack_variable(
        raw_bytes: bytes,
        offset: int,
        size: int,
        var_type: str,
        bit_offset: Optional[int] = None,
        bit_size: Optional[int] = None,
    ) -> Tuple[float, int]:
        """Return (numeric_value, raw_unsigned_bits) from a raw memory slice.

        Never truncates floating-point precision and returns (NaN, 0) if out of bounds.
        """
        if offset < 0 or len(raw_bytes) < offset + size:
            return (math.nan, 0)

        data = raw_bytes[offset : offset + size]
        raw_bits = int.from_bytes(data, byteorder="little", signed=False)

        if bit_offset is not None and bit_size is not None and bit_size > 0:
            mask = (1 << bit_size) - 1
            field_raw = (raw_bits >> bit_offset) & mask
            if var_type.startswith("int"):
                sign_bit = 1 << (bit_size - 1)
                signed_val = (field_raw ^ sign_bit) - sign_bit
                return (float(signed_val), field_raw)
            return (float(field_raw), field_raw)

        canonical, _ = normalize_var_type(var_type, size)
        fmt, fmt_size = TYPE_FORMATS.get(canonical, ("<I", 4))
        if len(data) != fmt_size:
            if len(data) == 1:
                return (float(data[0]), raw_bits)
            if len(data) == 2:
                return (float(struct.unpack("<H", data)[0]), raw_bits)
            if len(data) == 4:
                return (float(struct.unpack("<I", data)[0]), raw_bits)
            if len(data) == 8:
                return (float(struct.unpack("<Q", data)[0]), raw_bits)
            return (math.nan, raw_bits)

        val = struct.unpack(fmt, data)[0]
        return (float(val), raw_bits)

    @staticmethod
    def pack_value(value: float, size: int, var_type: str) -> bytes:
        """Encode a numeric value into little-endian bytes for target memory write."""
        canonical, fmt_size = normalize_var_type(var_type, size)
        fmt, expected = TYPE_FORMATS.get(canonical, ("<I", 4))
        target_size = size if size in (1, 2, 4, 8) else fmt_size

        if canonical in ("float", "double"):
            return struct.pack(fmt, float(value))[:target_size]

        int_val = int(round(value))
        if canonical == "uint8":
            int_val &= 0xFF
        elif canonical == "int8":
            int_val = max(-128, min(127, int_val))
        elif canonical == "uint16":
            int_val &= 0xFFFF
        elif canonical == "int16":
            int_val = max(-32768, min(32767, int_val))
        elif canonical in ("uint32", "uint32*"):
            int_val &= 0xFFFFFFFF
        elif canonical == "int32":
            int_val = max(-2147483648, min(2147483647, int_val))
        elif canonical == "uint64":
            int_val &= 0xFFFFFFFFFFFFFFFF
        elif canonical == "int64":
            int_val = max(-(1 << 63), min((1 << 63) - 1, int_val))

        packed = struct.pack(fmt, int_val)
        if expected != target_size:
            return int_val.to_bytes(target_size, byteorder="little", signed=canonical.startswith("int"))
        return packed

    @staticmethod
    def apply_bitfield_write(
        existing_bytes: bytes,
        value: int,
        bit_offset: int,
        bit_size: int,
    ) -> bytes:
        """Read-modify-write helper for bitfield updates."""
        current = int.from_bytes(existing_bytes, byteorder="little", signed=False)
        mask = ((1 << bit_size) - 1) << bit_offset
        updated = (current & ~mask) | ((int(value) << bit_offset) & mask)
        return updated.to_bytes(len(existing_bytes), byteorder="little", signed=False)
