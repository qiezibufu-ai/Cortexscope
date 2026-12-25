"""CMSIS-SVD XML parser and local STM32CubeCLT SVD file discovery."""

from __future__ import annotations

import glob
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional


_BIT_RANGE_RE = re.compile(r"\[(\d+):(\d+)\]")


def _parse_int(text: Optional[str], default: int = 0) -> int:
    if not text:
        return default
    s = text.strip().lower()
    if s.startswith("0x"):
        return int(s, 16)
    if s.startswith("0b"):
        return int(s, 2)
    return int(s, 10)


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _child_text(elem: ET.Element, name: str) -> Optional[str]:
    child = elem.find(name)
    if child is not None and child.text:
        return child.text.strip()
    return None


def discover_svd_files() -> List[Dict[str, str]]:
    """Discover installed CMSIS-SVD files from STM32CubeCLT / common toolchains."""
    patterns = [
        r"C:\ST\STM32CubeCLT_*\STMicroelectronics_CMSIS_SVD\*.svd",
        r"C:\Program Files\STMicroelectronics\**\*.svd",
    ]
    found: Dict[str, str] = {}
    for pattern in patterns:
        for path in glob.glob(pattern, recursive=True):
            p = Path(path)
            if p.is_file():
                found[p.stem] = str(p)
    return [{"name": name, "path": path} for name, path in sorted(found.items())]


class SVDParser:
    """Parses CMSIS-SVD XML files including derivedFrom peripheral inheritance."""

    def __init__(self, path: str):
        self.path = path

    def parse(self) -> Dict[str, Any]:
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"SVD file not found: {self.path}")

        tree = ET.parse(self.path)
        root = tree.getroot()
        # Strip XML namespaces if present so element lookups stay clean
        for elem in root.iter():
            elem.tag = _strip_ns(elem.tag)

        device_name = _child_text(root, "name") or Path(self.path).stem
        default_size_bits = _parse_int(_child_text(root, "size"), 32)
        default_access = _child_text(root, "access") or "read-write"
        default_reset = _parse_int(_child_text(root, "resetValue"), 0)

        peripherals_node = root.find("peripherals")
        if peripherals_node is None:
            return {"device": device_name, "peripherals": [], "path": self.path}

        raw_map: Dict[str, Dict[str, Any]] = {}
        peripherals: List[Dict[str, Any]] = []

        for p_elem in peripherals_node.findall("peripheral"):
            name = _child_text(p_elem, "name") or "PERIPH"
            base_addr = _parse_int(_child_text(p_elem, "baseAddress"), 0)
            desc = _child_text(p_elem, "description") or ""
            group = _child_text(p_elem, "groupName") or ""
            derived_from = p_elem.attrib.get("derivedFrom")

            p_size_bits = _parse_int(_child_text(p_elem, "size"), default_size_bits)
            p_access = _child_text(p_elem, "access") or default_access
            p_reset = _parse_int(_child_text(p_elem, "resetValue"), default_reset)

            regs_elem = p_elem.find("registers")
            registers: List[Dict[str, Any]] = []
            if regs_elem is not None:
                for r_elem in regs_elem.findall("register"):
                    registers.append(
                        self._parse_register(r_elem, name, base_addr, p_size_bits, p_access, p_reset)
                    )
            elif derived_from and derived_from in raw_map:
                parent = raw_map[derived_from]
                desc = desc or parent["description"]
                group = group or parent["group"]
                for r in parent["registers"]:
                    new_addr = base_addr + r["offset"]
                    registers.append({
                        **r,
                        "name": f"{name}->{r['shortName']}",
                        "address": f"0x{new_addr:08X}",
                        "address_num": new_addr,
                        "fields": [dict(f) for f in r["fields"]],
                    })

            periph_obj = {
                "name": name,
                "group": group,
                "description": desc,
                "baseAddress": f"0x{base_addr:08X}",
                "baseAddress_num": base_addr,
                "registers": registers,
            }
            raw_map[name] = periph_obj
            peripherals.append(periph_obj)

        peripherals.sort(key=lambda p: p["name"])
        return {
            "device": device_name,
            "path": self.path,
            "peripherals": peripherals,
        }

    def _parse_register(
        self,
        r_elem: ET.Element,
        periph_name: str,
        base_addr: int,
        default_size_bits: int,
        default_access: str,
        default_reset: int,
    ) -> Dict[str, Any]:
        short_name = _child_text(r_elem, "name") or "REG"
        offset = _parse_int(_child_text(r_elem, "addressOffset"), 0)
        size_bits = _parse_int(_child_text(r_elem, "size"), default_size_bits)
        byte_size = max(1, size_bits // 8)
        access = _child_text(r_elem, "access") or default_access
        reset_val = _parse_int(_child_text(r_elem, "resetValue"), default_reset)
        desc = _child_text(r_elem, "description") or ""
        addr = base_addr + offset

        var_type = {1: "uint8", 2: "uint16", 4: "uint32", 8: "uint64"}.get(byte_size, "uint32")

        fields: List[Dict[str, Any]] = []
        fields_elem = r_elem.find("fields")
        if fields_elem is not None:
            for f_elem in fields_elem.findall("field"):
                f_name = _child_text(f_elem, "name") or "FIELD"
                f_desc = _child_text(f_elem, "description") or ""
                f_access = _child_text(f_elem, "access") or access
                bit_offset, bit_width = self._parse_bitfield_range(f_elem)

                enum_vals: List[Dict[str, Any]] = []
                ev_parent = f_elem.find("enumeratedValues")
                if ev_parent is not None:
                    for ev in ev_parent.findall("enumeratedValue"):
                        ev_name = _child_text(ev, "name") or ""
                        ev_val_text = _child_text(ev, "value")
                        if ev_val_text is not None and not ev_val_text.startswith("#"):
                            enum_vals.append({
                                "name": ev_name,
                                "value": _parse_int(ev_val_text, 0),
                                "description": _child_text(ev, "description") or "",
                            })

                fields.append({
                    "name": f_name,
                    "description": f_desc,
                    "bitOffset": bit_offset,
                    "bitWidth": bit_width,
                    "access": f_access,
                    "enumeratedValues": enum_vals,
                })
            fields.sort(key=lambda f: f["bitOffset"], reverse=True)

        return {
            "name": f"{periph_name}->{short_name}",
            "shortName": short_name,
            "description": desc,
            "offset": offset,
            "address": f"0x{addr:08X}",
            "address_num": addr,
            "size": byte_size,
            "type": var_type,
            "access": access,
            "resetValue": f"0x{reset_val:08X}",
            "fields": fields,
        }

    @staticmethod
    def _parse_bitfield_range(f_elem: ET.Element) -> tuple[int, int]:
        bo = _child_text(f_elem, "bitOffset")
        bw = _child_text(f_elem, "bitWidth")
        if bo is not None and bw is not None:
            return (_parse_int(bo, 0), _parse_int(bw, 1))

        lsb = _child_text(f_elem, "lsb")
        msb = _child_text(f_elem, "msb")
        if lsb is not None and msb is not None:
            l_val = _parse_int(lsb, 0)
            m_val = _parse_int(msb, l_val)
            return (l_val, max(1, m_val - l_val + 1))

        br = _child_text(f_elem, "bitRange")
        if br:
            m = _BIT_RANGE_RE.search(br)
            if m:
                msb_i, lsb_i = int(m.group(1)), int(m.group(2))
                return (lsb_i, max(1, msb_i - lsb_i + 1))
        return (0, 1)
