"""ELF and DWARF symbol parser for ARM Cortex-M / RISC-V / embedded firmware.

Fixes all bugs from v1:
- Uses pyelftools' `die.get_DIE_from_attribute('DW_AT_type')` so CU-relative
  DW_FORM_ref4 and global DW_FORM_ref_addr resolve accurately across multiple CUs.
- Detects writable RAM address ranges directly from ELF SHF_WRITE|SHF_ALLOC sections
  (falling back to common MCU SRAM ranges if absent).
- Recursively walks namespaces and subprograms to discover static locals and C++ globals.
- Resolves DW_AT_specification / DW_AT_abstract_origin links.
- Guards recursive struct/type resolution with cycle detection and depth limits.
- Properly decodes struct bitfields (DW_AT_data_bit_offset, DW_AT_bit_offset, DW_AT_bit_size).
- Computes accurate array byte sizes and previews up to 32 elements cleanly.
"""

from __future__ import annotations

import io
import os
import struct
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from elftools.dwarf.die import DIE
from elftools.elf.constants import SH_FLAGS
from elftools.elf.elffile import ELFFile
from elftools.elf.sections import SymbolTableSection


DEFAULT_RAM_REGIONS: List[Tuple[int, int]] = [
    (0x20000000, 0x30000000),  # STM32 / Cortex-M SRAM
    (0x10000000, 0x18000000),  # STM32 CCM / TCM
    (0x24000000, 0x24100000),  # STM32H7 AXI SRAM
    (0x30000000, 0x38000000),  # STM32H7 SRAM1-4 / D2-D3
    (0x00000000, 0x00080000),  # Low SRAM / ITCM
    (0x3FC00000, 0x3FFF0000),  # ESP32 DRAM
    (0x80000000, 0x90000000),  # External SDRAM / RISC-V RAM
]

MAX_TYPE_DEPTH = 10
MAX_ARRAY_EXPAND = 32
_ELF_CACHE_MAX = 4
_ELF_CACHE_LOCK = threading.Lock()
_ELF_CACHE: "OrderedDict[Tuple[str, int, int], Dict[str, Any]]" = OrderedDict()


class ELFParseCancelled(Exception):
    """Raised when a newer ELF parse/reload supersedes an in-flight DWARF parse."""


def clear_elf_cache() -> None:
    with _ELF_CACHE_LOCK:
        _ELF_CACHE.clear()


def is_elf_cached(path: str) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    with _ELF_CACHE_LOCK:
        return key in _ELF_CACHE


def parse_elf_cached(
    path: str,
    cancel_cb: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Parse ELF with stat-signature LRU caching (`(abspath, mtime_ns, size)`)."""
    st = os.stat(path)
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    with _ELF_CACHE_LOCK:
        hit = _ELF_CACHE.get(key)
        if hit is not None:
            _ELF_CACHE.move_to_end(key)
            return dict(hit)
    meta = ELFDwarfParser(path).parse_with_metadata(cancel_cb=cancel_cb)
    with _ELF_CACHE_LOCK:
        _ELF_CACHE[key] = meta
        _ELF_CACHE.move_to_end(key)
        while len(_ELF_CACHE) > _ELF_CACHE_MAX:
            _ELF_CACHE.popitem(last=False)
    return dict(meta)


@dataclass
class SymbolNode:
    name: str
    address: int
    size: int
    data_type: str
    offset: int = 0
    is_struct: bool = False
    is_array: bool = False
    array_len: Optional[int] = None
    bit_offset: Optional[int] = None
    bit_size: Optional[int] = None
    enums: Optional[Dict[str, str]] = None
    inferred_type: bool = False
    children: List["SymbolNode"] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "name": self.name,
            "address": f"0x{self.address:08X}" if self.address else "0x0",
            "address_num": self.address,
            "size": self.size,
            "type": self.data_type,
            "offset": self.offset,
            "is_struct": self.is_struct,
            "children": [c.to_dict() for c in self.children],
        }
        if self.is_array and self.array_len is not None:
            out["is_array"] = True
            out["array_len"] = self.array_len
        if self.bit_offset is not None and self.bit_size is not None:
            out["bitOffset"] = self.bit_offset
            out["bitSize"] = self.bit_size
        if self.enums:
            out["enums"] = self.enums
        if self.inferred_type:
            out["inferredType"] = True
        return out


class ELFDwarfParser:
    """Extracts typed global/static variable trees from ELF/AXF files or bytes."""

    def __init__(self, target: str | bytes):
        self.target = target
        self.ram_regions: List[Tuple[int, int]] = []
        self.sections_info: List[Dict[str, Any]] = []
        self.rtt_cb: Optional[Dict[str, Any]] = None
        self._ptr_size = 4

    def parse_quick_symtab(self) -> Dict[str, Any]:
        """Stage 1 fast scan: RAM regions, `.symtab` symbols, and `_SEGGER_RTT` without DWARF."""
        if isinstance(self.target, bytes):
            stream: io.BufferedIOBase | io.BytesIO = io.BytesIO(self.target)
            symbols = self._parse_quick_stream(stream)
        else:
            if not os.path.exists(self.target):
                raise FileNotFoundError(f"ELF file not found: {self.target}")
            with open(self.target, "rb") as f:
                symbols = self._parse_quick_stream(f)
        return {
            "symbols": symbols,
            "count": len(symbols),
            "sections": self.sections_info,
            "rtt_cb": self.rtt_cb,
            "stage": "quick",
        }

    def _parse_quick_stream(self, stream: io.BufferedIOBase | io.BytesIO) -> List[Dict[str, Any]]:
        elffile = ELFFile(stream)
        self._extract_ram_regions(elffile)
        symtab_symbols = self._parse_symtab(elffile)
        self.rtt_cb = self._discover_rtt_cb(symtab_symbols, symtab_symbols)
        return symtab_symbols

    def parse_with_metadata(self, cancel_cb: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        """Parse ELF and return {'symbols': [...], 'count': int, 'sections': [...], 'rtt_cb': ..., 'stage': 'full'}."""
        if isinstance(self.target, bytes):
            symbols = self._parse_stream(io.BytesIO(self.target), cancel_cb=cancel_cb)
        else:
            if not os.path.exists(self.target):
                raise FileNotFoundError(f"ELF file not found: {self.target}")
            with open(self.target, "rb") as f:
                symbols = self._parse_stream(f, cancel_cb=cancel_cb)
        return {
            "symbols": symbols,
            "count": len(symbols),
            "sections": self.sections_info,
            "rtt_cb": self.rtt_cb,
            "stage": "full",
        }

    def parse(self) -> List[Dict[str, Any]]:
        return self.parse_with_metadata()["symbols"]

    def _is_ram_address(self, addr: int) -> bool:
        if addr == 0:
            return False
        regions = self.ram_regions if self.ram_regions else DEFAULT_RAM_REGIONS
        return any(start <= addr < end for start, end in regions)

    def _extract_ram_regions(self, elffile: ELFFile) -> None:
        self._ptr_size = elffile.elfclass // 8
        self.ram_regions = []
        self.sections_info = []
        for sec in elffile.iter_sections():
            flags = sec["sh_flags"]
            addr = sec["sh_addr"]
            size = sec["sh_size"]
            is_alloc = bool(flags & SH_FLAGS.SHF_ALLOC)
            is_write = bool(flags & SH_FLAGS.SHF_WRITE)
            if is_alloc and size > 0:
                self.sections_info.append({
                    "name": sec.name,
                    "address": f"0x{addr:08X}",
                    "size": size,
                    "writable": is_write,
                })
                if is_write and addr > 0:
                    self.ram_regions.append((addr, addr + size))

    @staticmethod
    def _discover_rtt_cb(symbols: List[Dict[str, Any]], symtab_symbols: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for src in (symbols, symtab_symbols):
            for sym in src:
                if sym["name"] == "_SEGGER_RTT" and sym.get("address_num"):
                    return {
                        "address": sym["address"],
                        "address_num": sym["address_num"],
                        "size": max(int(sym.get("size") or 0), 64),
                    }
        return None

    def _parse_stream(
        self,
        stream: io.BufferedIOBase | io.BytesIO,
        cancel_cb: Optional[Callable[[], bool]] = None,
    ) -> List[Dict[str, Any]]:
        elffile = ELFFile(stream)
        self._extract_ram_regions(elffile)
        self.rtt_cb = None

        symbols: List[Dict[str, Any]] = []
        if elffile.has_dwarf_info():
            symbols = self._parse_dwarf(elffile, cancel_cb=cancel_cb)

        if cancel_cb is not None and cancel_cb():
            raise ELFParseCancelled()

        # Always scan .symtab and merge missing RAM objects (e.g. _SEGGER_RTT compiled without -g)
        symtab_symbols = self._parse_symtab(elffile)
        if not symbols:
            symbols = symtab_symbols
        elif symtab_symbols:
            existing_names = {s["name"] for s in symbols}
            existing_addrs = {s["address_num"] for s in symbols}
            for sym in symtab_symbols:
                if sym["name"] not in existing_names and sym["address_num"] not in existing_addrs:
                    symbols.append(sym)
                    existing_names.add(sym["name"])
                    existing_addrs.add(sym["address_num"])
            symbols.sort(key=lambda s: s["name"].lower())

        self.rtt_cb = self._discover_rtt_cb(symbols, symtab_symbols)
        return symbols

    def _parse_symtab(self, elffile: ELFFile) -> List[Dict[str, Any]]:
        seen: Set[Tuple[str, int]] = set()
        symbols: List[Dict[str, Any]] = []
        for section in elffile.iter_sections():
            if not isinstance(section, SymbolTableSection):
                continue
            for sym in section.iter_symbols():
                name = sym.name
                addr = sym["st_value"]
                size = sym["st_size"]
                if not name or name.startswith("$") or name.startswith("."):
                    continue
                if sym["st_info"]["type"] != "STT_OBJECT":
                    continue
                if not self._is_ram_address(addr):
                    continue
                key = (name, addr)
                if key in seen:
                    continue
                seen.add(key)
                var_size = size if size > 0 else 4
                symbols.append({
                    "name": name,
                    "address": f"0x{addr:08X}",
                    "address_num": addr,
                    "size": var_size,
                    "type": self._guess_primitive_type(var_size),
                    "offset": 0,
                    "is_struct": False,
                    "inferredType": True,
                    "children": [],
                })
        symbols.sort(key=lambda s: s["name"].lower())
        return symbols

    def _parse_dwarf(
        self,
        elffile: ELFFile,
        cancel_cb: Optional[Callable[[], bool]] = None,
    ) -> List[Dict[str, Any]]:
        dwarf_info = elffile.get_dwarf_info()
        symbols: List[Dict[str, Any]] = []
        seen: Set[Tuple[str, int]] = set()

        for cu_idx, cu in enumerate(dwarf_info.iter_CUs()):
            if cancel_cb is not None and cancel_cb():
                raise ELFParseCancelled()
            if cu_idx > 0 and (cu_idx & 3) == 0:
                time.sleep(0)  # cooperative GIL yield so RTT/recorder threads never starve
            top_die = cu.get_top_DIE()
            self._walk_scope(top_die, [], seen, symbols)

        symbols.sort(key=lambda s: s["name"].lower())
        return symbols

    def _walk_scope(
        self,
        parent_die: DIE,
        prefix_parts: List[str],
        seen: Set[Tuple[str, int]],
        out_symbols: List[Dict[str, Any]],
    ) -> None:
        for child in parent_die.iter_children():
            tag = child.tag
            if tag == "DW_TAG_namespace":
                ns_name = self._die_name(child)
                next_prefix = prefix_parts + ([ns_name] if ns_name else [])
                self._walk_scope(child, next_prefix, seen, out_symbols)
                continue
            if tag == "DW_TAG_subprogram":
                fn_name = self._die_name(child)
                next_prefix = prefix_parts + ([fn_name] if fn_name else [])
                self._walk_scope(child, next_prefix, seen, out_symbols)
                continue
            if tag == "DW_TAG_lexical_block":
                self._walk_scope(child, prefix_parts, seen, out_symbols)
                continue
            if tag != "DW_TAG_variable":
                continue

            if "DW_AT_location" not in child.attributes:
                continue
            addr = self._decode_location_address(child.attributes["DW_AT_location"], child.cu.header["address_size"])
            if not addr or not self._is_ram_address(addr):
                continue

            spec_die = self._resolve_specification(child)
            raw_name = self._die_name(child) or (self._die_name(spec_die) if spec_die else "")
            if not raw_name or raw_name.startswith("__"):
                continue

            full_name = "::".join(prefix_parts + [raw_name]) if prefix_parts else raw_name
            key = (full_name, addr)
            if key in seen:
                continue
            seen.add(key)

            type_die = self._get_type_die(child) or (self._get_type_die(spec_die) if spec_die else None)
            node = self._build_type_tree(
                name=full_name,
                base_addr=addr,
                member_offset=0,
                type_die=type_die,
                visited=set(),
                depth=0,
            )
            out_symbols.append(node.to_dict())

    def _resolve_specification(self, die: DIE) -> Optional[DIE]:
        for attr_name in ("DW_AT_specification", "DW_AT_abstract_origin"):
            if attr_name in die.attributes:
                try:
                    return die.get_DIE_from_attribute(attr_name)
                except Exception:
                    return None
        return None

    def _get_type_die(self, die: Optional[DIE]) -> Optional[DIE]:
        if die is None or "DW_AT_type" not in die.attributes:
            return None
        try:
            return die.get_DIE_from_attribute("DW_AT_type")
        except Exception:
            return None

    @staticmethod
    def _die_name(die: Optional[DIE]) -> str:
        if die is None or "DW_AT_name" not in die.attributes:
            return ""
        val = die.attributes["DW_AT_name"].value
        return val.decode("utf-8", errors="ignore") if isinstance(val, (bytes, bytearray)) else str(val)

    @staticmethod
    def _decode_location_address(loc_attr: Any, addr_size: int) -> Optional[int]:
        if loc_attr.form not in ("DW_FORM_exprloc", "DW_FORM_block1", "DW_FORM_block2", "DW_FORM_block4", "DW_FORM_block"):
            return None
        opcodes = loc_attr.value
        if not isinstance(opcodes, (list, bytes, bytearray)) or len(opcodes) < 1 + addr_size:
            return None
        if opcodes[0] != 0x03:  # DW_OP_addr
            return None
        raw = bytes(opcodes[1 : 1 + addr_size])
        if addr_size == 4:
            return struct.unpack("<I", raw)[0]
        if addr_size == 8:
            return struct.unpack("<Q", raw)[0]
        return None

    @staticmethod
    def _decode_member_offset(member_die: DIE) -> int:
        if "DW_AT_data_member_location" not in member_die.attributes:
            return 0
        val = member_die.attributes["DW_AT_data_member_location"].value
        if isinstance(val, int):
            return val
        if isinstance(val, (list, bytes, bytearray)) and len(val) >= 2 and val[0] == 0x23:
            # DW_OP_plus_uconst with ULEB128 operand
            result = 0
            shift = 0
            for b in val[1:]:
                result |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            return result
        return 0

    @staticmethod
    def _decode_bitfield(member_die: DIE, container_size: int) -> Tuple[Optional[int], Optional[int]]:
        if "DW_AT_bit_size" not in member_die.attributes:
            return (None, None)
        bit_size = int(member_die.attributes["DW_AT_bit_size"].value)
        if "DW_AT_data_bit_offset" in member_die.attributes:
            # DWARF 4/5: offset from start of struct in bits
            total_bit_offset = int(member_die.attributes["DW_AT_data_bit_offset"].value)
            return (total_bit_offset % (container_size * 8), bit_size)
        if "DW_AT_bit_offset" in member_die.attributes:
            # DWARF 2/3: bits from MSB of storage unit on big-endian; on little-endian ARM:
            bit_offset_msb = int(member_die.attributes["DW_AT_bit_offset"].value)
            byte_size_attr = member_die.attributes.get("DW_AT_byte_size")
            unit_bits = (int(byte_size_attr.value) if byte_size_attr else container_size) * 8
            lsb_offset = unit_bits - bit_offset_msb - bit_size
            if lsb_offset >= 0:
                return (lsb_offset, bit_size)
        return (None, None)

    def _compute_type_size(self, type_die: Optional[DIE], visited: Set[int]) -> int:
        if type_die is None or type_die.offset in visited:
            return 0
        if "DW_AT_byte_size" in type_die.attributes:
            return int(type_die.attributes["DW_AT_byte_size"].value)
        if type_die.tag == "DW_TAG_pointer_type":
            return self._ptr_size
        if type_die.tag in ("DW_TAG_typedef", "DW_TAG_volatile_type", "DW_TAG_const_type", "DW_TAG_restrict_type"):
            return self._compute_type_size(self._get_type_die(type_die), visited | {type_die.offset})
        if type_die.tag == "DW_TAG_array_type":
            elem_size = self._compute_type_size(self._get_type_die(type_die), visited | {type_die.offset})
            total_len = self._compute_array_length(type_die)
            return elem_size * total_len
        return 0

    @staticmethod
    def _compute_array_length(array_die: DIE) -> int:
        total = 1
        found = False
        for child in array_die.iter_children():
            if child.tag != "DW_TAG_subrange_type":
                continue
            if "DW_AT_count" in child.attributes:
                val = child.attributes["DW_AT_count"].value
                if isinstance(val, int) and val >= 0:
                    total *= val
                    found = True
            elif "DW_AT_upper_bound" in child.attributes:
                val = child.attributes["DW_AT_upper_bound"].value
                if isinstance(val, int) and val >= 0:
                    total *= val + 1
                    found = True
        return total if found else 1

    def _build_type_tree(
        self,
        name: str,
        base_addr: int,
        member_offset: int,
        type_die: Optional[DIE],
        visited: Set[int],
        depth: int,
    ) -> SymbolNode:
        current_addr = base_addr + member_offset if base_addr else 0
        if type_die is None or depth >= MAX_TYPE_DEPTH:
            return SymbolNode(name=name, address=current_addr, size=4, data_type="uint32", offset=member_offset)

        tag = type_die.tag

        if tag == "DW_TAG_pointer_type":
            return SymbolNode(name=name, address=current_addr, size=self._ptr_size, data_type="uint32*", offset=member_offset)

        if tag in ("DW_TAG_typedef", "DW_TAG_volatile_type", "DW_TAG_const_type", "DW_TAG_restrict_type", "DW_TAG_atomic_type"):
            next_die = self._get_type_die(type_die)
            node = self._build_type_tree(name, base_addr, member_offset, next_die, visited, depth + 1)
            # Keep user-friendly typedef name only if underlying type is generic struct
            if tag == "DW_TAG_typedef" and node.data_type == "struct":
                td_name = self._die_name(type_die)
                if td_name:
                    node.data_type = td_name
            return node

        if tag == "DW_TAG_base_type":
            type_name = self._die_name(type_die) or "int"
            size = int(type_die.attributes["DW_AT_byte_size"].value) if "DW_AT_byte_size" in type_die.attributes else 4
            encoding = int(type_die.attributes["DW_AT_encoding"].value) if "DW_AT_encoding" in type_die.attributes else 0
            return SymbolNode(
                name=name,
                address=current_addr,
                size=size,
                data_type=self._normalize_base_type(type_name, size, encoding),
                offset=member_offset,
            )

        if tag == "DW_TAG_enumeration_type":
            size = int(type_die.attributes["DW_AT_byte_size"].value) if "DW_AT_byte_size" in type_die.attributes else 4
            enums: Dict[str, str] = {}
            for ev in type_die.iter_children():
                if ev.tag != "DW_TAG_enumerator":
                    continue
                ev_name = self._die_name(ev)
                if ev_name and "DW_AT_const_value" in ev.attributes:
                    enums[str(int(ev.attributes["DW_AT_const_value"].value))] = ev_name
            return SymbolNode(
                name=name,
                address=current_addr,
                size=size,
                data_type=self._guess_int_type(size, signed=True),
                offset=member_offset,
                enums=enums or None,
            )

        if tag in ("DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_class_type"):
            if type_die.offset in visited:
                return SymbolNode(name=name, address=current_addr, size=0, data_type="struct (cycle)", offset=member_offset)
            next_visited = visited | {type_die.offset}
            raw_sname = self._die_name(type_die)
            prefix = "union" if tag == "DW_TAG_union_type" else "struct"
            type_str = f"{prefix} {raw_sname}" if raw_sname else prefix
            size = int(type_die.attributes["DW_AT_byte_size"].value) if "DW_AT_byte_size" in type_die.attributes else 0

            parent = SymbolNode(name=name, address=current_addr, size=size, data_type=type_str, offset=member_offset, is_struct=True)
            for member in type_die.iter_children():
                if member.tag == "DW_TAG_inheritance":
                    b_offset = self._decode_member_offset(member)
                    b_type_die = self._get_type_die(member)
                    if b_type_die is not None:
                        base_node = self._build_type_tree(
                            name=name,
                            base_addr=current_addr,
                            member_offset=b_offset,
                            type_die=b_type_die,
                            visited=next_visited,
                            depth=depth + 1,
                        )
                        parent.children.extend(base_node.children)
                    continue
                if member.tag != "DW_TAG_member":
                    continue
                if member.attributes.get("DW_AT_declaration"):
                    continue
                m_name = self._die_name(member) or "anon"
                m_offset = self._decode_member_offset(member)
                m_type_die = self._get_type_die(member)
                m_size = self._compute_type_size(m_type_die, next_visited) or 4
                bit_offset, bit_size = self._decode_bitfield(member, m_size)
                if bit_offset is not None and "DW_AT_data_bit_offset" in member.attributes:
                    total_bits = int(member.attributes["DW_AT_data_bit_offset"].value)
                    if size > 0 and m_size > size:
                        m_size = 1 if size == 1 else (2 if size <= 2 else 4)
                    unit_bits = max(8, m_size * 8)
                    m_offset = (total_bits // unit_bits) * m_size
                    if size > 0 and m_offset + m_size > size:
                        m_offset = max(0, total_bits // 8)
                        bit_offset = total_bits % 8
                        m_size = max(1, min(m_size, size - m_offset))
                    else:
                        bit_offset = total_bits % unit_bits

                child_node = self._build_type_tree(
                    name=f"{name}.{m_name}",
                    base_addr=current_addr,
                    member_offset=m_offset,
                    type_die=m_type_die,
                    visited=next_visited,
                    depth=depth + 1,
                )
                if bit_offset is not None and bit_size is not None:
                    child_node.size = m_size
                child_node.bit_offset = bit_offset
                child_node.bit_size = bit_size
                parent.children.append(child_node)
            return parent

        if tag == "DW_TAG_array_type":
            elem_type_die = self._get_type_die(type_die)
            array_len = self._compute_array_length(type_die)
            elem_size = self._compute_type_size(elem_type_die, visited)
            total_size = elem_size * array_len
            parent = SymbolNode(
                name=name,
                address=current_addr,
                size=total_size,
                data_type=f"array[{array_len}]",
                offset=member_offset,
                is_struct=True,
                is_array=True,
                array_len=array_len,
            )
            expand_count = min(array_len, MAX_ARRAY_EXPAND)
            for idx in range(expand_count):
                elem_offset = idx * elem_size
                elem_node = self._build_type_tree(
                    name=f"{name}[{idx}]",
                    base_addr=current_addr,
                    member_offset=elem_offset,
                    type_die=elem_type_die,
                    visited=visited,
                    depth=depth + 1,
                )
                parent.children.append(elem_node)
            return parent

        size = self._compute_type_size(type_die, visited) or 4
        return SymbolNode(name=name, address=current_addr, size=size, data_type=self._guess_primitive_type(size), offset=member_offset)

    @staticmethod
    def _guess_primitive_type(size: int) -> str:
        if size == 1:
            return "uint8"
        if size == 2:
            return "uint16"
        if size == 8:
            return "uint64"
        return "uint32"

    @staticmethod
    def _guess_int_type(size: int, signed: bool) -> str:
        prefix = "int" if signed else "uint"
        if size in (1, 2, 4, 8):
            return f"{prefix}{size * 8}"
        return f"{prefix}32"

    @classmethod
    def _normalize_base_type(cls, type_name: str, size: int, encoding: int) -> str:
        # DWARF encodings: DW_ATE_float=4, DW_ATE_boolean=2, DW_ATE_signed=5, DW_ATE_signed_char=6,
        # DW_ATE_unsigned=7, DW_ATE_unsigned_char=8
        if encoding == 4:
            return "double" if size == 8 else "float"
        if encoding == 2:
            return "uint8"
        if encoding in (5, 6):
            return cls._guess_int_type(size, signed=True)
        if encoding in (7, 8):
            return cls._guess_int_type(size, signed=False)

        lower = type_name.lower()
        if "float" in lower:
            return "float"
        if "double" in lower:
            return "double"
        if "bool" in lower:
            return "uint8"
        if "unsigned" in lower or lower.startswith("uint"):
            return cls._guess_int_type(size, signed=False)
        if "int" in lower or "short" in lower or "long" in lower or "char" in lower:
            return cls._guess_int_type(size, signed=True)
        return cls._guess_primitive_type(size)
