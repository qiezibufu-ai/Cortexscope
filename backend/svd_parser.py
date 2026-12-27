"""CMSIS-SVD XML parser and local STM32CubeCLT SVD file discovery.

Supports:
- Two-pass `derivedFrom` peripheral inheritance (even forward references).
- `<cluster>` expansion (including `<dim>` / `<dimIncrement>` / `<dimIndex>` arrays).
- `readAction` and `modifiedWriteValues` on registers and bitfields for safe MMIO handling.
- Enumerated values (`enumeratedValues`).
"""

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


def _compact_desc(text: Optional[str], limit: int = 140) -> str:
    if not text:
        return ""
    s = " ".join(text.split())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def _expand_dim_names(name_template: str, dim_elem: ET.Element) -> List[tuple[str, int]]:
    """Expand `<dim>`, `<dimIncrement>`, `<dimIndex>` into `[(expanded_name, byte_offset_delta)]`."""
    dim_text = _child_text(dim_elem, "dim")
    if not dim_text:
        return [(name_template, 0)]
    count = max(1, _parse_int(dim_text, 1))
    inc = _parse_int(_child_text(dim_elem, "dimIncrement"), 0)
    idx_text = _child_text(dim_elem, "dimIndex")
    if idx_text:
        if "," in idx_text:
            indices = [s.strip() for s in idx_text.split(",") if s.strip()]
        elif "-" in idx_text:
            lo_s, hi_s = idx_text.split("-", 1)
            try:
                lo, hi = int(lo_s.strip()), int(hi_s.strip())
                indices = [str(i) for i in range(lo, hi + 1)]
            except ValueError:
                indices = [str(i) for i in range(count)]
        else:
            indices = [str(i) for i in range(count)]
    else:
        indices = [str(i) for i in range(count)]

    out: List[tuple[str, int]] = []
    for i in range(min(count, len(indices) if indices else count)):
        lbl = indices[i] if i < len(indices) else str(i)
        name = name_template.replace("%s", lbl) if "%s" in name_template else f"{name_template}{lbl}"
        out.append((name, i * inc))
    return out


def discover_svd_files() -> List[Dict[str, str]]:
    """Discover installed CMSIS-SVD files from env, user dir, and STM32CubeCLT / common toolchains."""
    patterns: List[str] = []
    env_dir = os.environ.get("CORTEXSCOPE_SVD_DIR", "").strip()
    if env_dir:
        patterns.append(os.path.join(os.path.expanduser(os.path.expandvars(env_dir)), "**", "*.svd"))
    patterns.append(str(Path.home() / ".cortexscope" / "svd" / "**" / "*.svd"))
    if os.name == "nt":
        patterns += [
            r"C:\ST\STM32CubeCLT_*\STMicroelectronics_CMSIS_SVD\*.svd",
            r"C:\Program Files\STMicroelectronics\**\*.svd",
            r"%LOCALAPPDATA%\Arm\Packs\*\*\*\SVD\*.svd",
            r"%LOCALAPPDATA%\Arm\Packs\*\*\*\*.svd",
            r"C:\Keil_v5\ARM\PACK\*\*\*\SVD\*.svd",
            r"C:\Keil_v5\ARM\SVD\*\*.svd",
        ]
    else:
        patterns += [
            "/opt/st/stm32cubeclt_*/STMicroelectronics_CMSIS_SVD/*.svd",
            "/opt/st/stm32cubeclt_*/**/*.svd",
            "/opt/STMicroelectronics/**/*.svd",
            "/usr/share/cmsis-svd/**/*.svd",
            "/usr/local/share/cmsis-svd/**/*.svd",
            str(Path.home() / ".cache" / "arm" / "packs" / "*" / "*" / "*" / "SVD" / "*.svd"),
            str(Path.home() / ".local" / "share" / "cmsis-svd" / "**" / "*.svd"),
            str(Path.home() / "STM32CubeCLT*" / "**" / "*.svd"),
        ]
    found: Dict[str, str] = {}
    for pattern in patterns:
        expanded = os.path.expandvars(os.path.expanduser(pattern))
        for path in glob.glob(expanded, recursive=("**" in expanded)):
            p = Path(path)
            if p.is_file():
                found.setdefault(p.stem, str(p))
    return [{"name": name, "path": path} for name, path in sorted(found.items())]


class SVDParser:
    """Parses CMSIS-SVD XML files including clusters, side-effect metadata, and derivedFrom."""

    def __init__(self, path: str):
        self.path = path

    def parse(self) -> Dict[str, Any]:
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"SVD file not found: {self.path}")

        tree = ET.parse(self.path)
        root = tree.getroot()
        for elem in root.iter():
            elem.tag = _strip_ns(elem.tag)

        device_name = _child_text(root, "name") or Path(self.path).stem
        default_size_bits = _parse_int(_child_text(root, "size"), 32)
        default_access = _child_text(root, "access") or "read-write"
        default_reset = _parse_int(_child_text(root, "resetValue"), 0)

        peripherals_node = root.find("peripherals")
        if peripherals_node is None:
            return {"device": device_name, "peripherals": [], "path": self.path}

        # Pass 1: parse all concrete peripherals
        elems_by_name: Dict[str, ET.Element] = {}
        ordered_elems: List[tuple[str, ET.Element]] = []
        parsed_map: Dict[str, Dict[str, Any]] = {}

        for p_elem in peripherals_node.findall("peripheral"):
            name = _child_text(p_elem, "name") or "PERIPH"
            elems_by_name[name] = p_elem
            ordered_elems.append((name, p_elem))

            regs_elem = p_elem.find("registers")
            if regs_elem is None:
                continue
            base_addr = _parse_int(_child_text(p_elem, "baseAddress"), 0)
            p_size_bits = _parse_int(_child_text(p_elem, "size"), default_size_bits)
            p_access = _child_text(p_elem, "access") or default_access
            p_reset = _parse_int(_child_text(p_elem, "resetValue"), default_reset)
            registers = self._parse_registers_container(
                regs_elem, name, base_addr, 0, "", p_size_bits, p_access, p_reset
            )
            p_obj: Dict[str, Any] = {
                "name": name,
                "baseAddress": f"0x{base_addr:08X}",
                "baseAddress_num": base_addr,
                "registers": registers,
            }
            group = _child_text(p_elem, "groupName") or ""
            desc = _compact_desc(_child_text(p_elem, "description"))
            if group:
                p_obj["group"] = group
            if desc:
                p_obj["description"] = desc
            parsed_map[name] = p_obj

        # Pass 2: resolve derivedFrom (handles forward references & multi-hop chains)
        def resolve(name: str, visited: set[str]) -> Dict[str, Any]:
            if name in parsed_map:
                return parsed_map[name]
            p_elem = elems_by_name[name]
            base_addr = _parse_int(_child_text(p_elem, "baseAddress"), 0)
            desc = _compact_desc(_child_text(p_elem, "description"))
            group = _child_text(p_elem, "groupName") or ""
            derived_from = p_elem.attrib.get("derivedFrom")
            registers: List[Dict[str, Any]] = []
            if derived_from and derived_from in elems_by_name and derived_from not in visited:
                parent = resolve(derived_from, visited | {name})
                desc = desc or parent.get("description", "")
                group = group or parent.get("group", "")
                for r in parent["registers"]:
                    new_addr = base_addr + r["offset"]
                    registers.append({
                        **r,
                        "name": f"{name}->{r['shortName']}",
                        "address": f"0x{new_addr:08X}",
                        "address_num": new_addr,
                        "fields": [dict(f) for f in r["fields"]],
                    })
            obj: Dict[str, Any] = {
                "name": name,
                "baseAddress": f"0x{base_addr:08X}",
                "baseAddress_num": base_addr,
                "registers": registers,
            }
            if group:
                obj["group"] = group
            if desc:
                obj["description"] = desc
            parsed_map[name] = obj
            return obj

        peripherals = [resolve(name, set()) for name, _ in ordered_elems]
        peripherals.sort(key=lambda p: p["name"])
        return {
            "device": device_name,
            "path": self.path,
            "peripherals": peripherals,
        }

    def _parse_registers_container(
        self,
        container: ET.Element,
        periph_name: str,
        base_addr: int,
        offset_prefix: int,
        name_prefix: str,
        default_size_bits: int,
        default_access: str,
        default_reset: int,
    ) -> List[Dict[str, Any]]:
        registers: List[Dict[str, Any]] = []
        ordered_slots: List[Tuple[str, Any]] = []
        reg_by_name: Dict[str, Dict[str, Any]] = {}
        reg_elems: List[Tuple[str, ET.Element, int, str]] = []

        for child in container:
            if child.tag == "register":
                raw_name = _child_text(child, "name") or "REG"
                base_off = _parse_int(_child_text(child, "addressOffset"), 0)
                for exp_name, delta in _expand_dim_names(raw_name, child):
                    full_short = f"{name_prefix}{exp_name}"
                    entry = (exp_name, child, offset_prefix + base_off + delta, full_short)
                    reg_elems.append(entry)
                    ordered_slots.append(("reg", entry))
            elif child.tag == "cluster":
                raw_cname = _child_text(child, "name") or "CLUSTER"
                base_off = _parse_int(_child_text(child, "addressOffset"), 0)
                c_size = _parse_int(_child_text(child, "size"), default_size_bits)
                c_access = _child_text(child, "access") or default_access
                c_reset = _parse_int(_child_text(child, "resetValue"), default_reset)
                for exp_cname, delta in _expand_dim_names(raw_cname, child):
                    c_regs = self._parse_registers_container(
                        child,
                        periph_name,
                        base_addr,
                        offset_prefix + base_off + delta,
                        f"{name_prefix}{exp_cname}_",
                        c_size,
                        c_access,
                        c_reset,
                    )
                    for r in c_regs:
                        reg_by_name[r["shortName"]] = r
                        ordered_slots.append(("done", r))

        elem_map = {exp_name: (child, abs_off, full_short) for exp_name, child, abs_off, full_short in reg_elems}

        def build_reg(exp_name: str, child: ET.Element, abs_off: int, full_short: str, visited: set[str]) -> Dict[str, Any]:
            if full_short in reg_by_name:
                return reg_by_name[full_short]
            derived = child.attrib.get("derivedFrom")
            parent_reg: Optional[Dict[str, Any]] = None
            if derived and derived not in visited:
                if derived in reg_by_name:
                    parent_reg = reg_by_name[derived]
                elif derived in elem_map:
                    p_child, p_off, p_short = elem_map[derived]
                    parent_reg = build_reg(derived, p_child, p_off, p_short, visited | {derived})
            reg_obj = self._parse_register(
                child,
                periph_name,
                base_addr,
                abs_off,
                full_short,
                default_size_bits,
                default_access,
                default_reset,
                parent=parent_reg,
            )
            reg_by_name[full_short] = reg_obj
            reg_by_name.setdefault(exp_name, reg_obj)
            return reg_obj

        for kind, payload in ordered_slots:
            if kind == "done":
                registers.append(payload)
            else:
                exp_name, child, abs_off, full_short = payload
                registers.append(build_reg(exp_name, child, abs_off, full_short, {exp_name}))
        return registers

    def _parse_register(
        self,
        r_elem: ET.Element,
        periph_name: str,
        base_addr: int,
        offset: int,
        short_name: str,
        default_size_bits: int,
        default_access: str,
        default_reset: int,
        parent: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        p_size_bits = parent["size"] * 8 if parent is not None else default_size_bits
        p_access = parent.get("access", default_access) if parent is not None else default_access
        p_reset = _parse_int(parent.get("resetValue"), default_reset) if parent is not None else default_reset
        size_bits = _parse_int(_child_text(r_elem, "size"), p_size_bits)
        byte_size = max(1, size_bits // 8)
        access = _child_text(r_elem, "access") or p_access
        reset_val = _parse_int(_child_text(r_elem, "resetValue"), p_reset)
        read_action = _child_text(r_elem, "readAction") or (parent.get("readAction", "") if parent is not None else "")
        mod_write = _child_text(r_elem, "modifiedWriteValues") or (parent.get("modifiedWriteValues", "") if parent is not None else "")
        desc = _compact_desc(_child_text(r_elem, "description")) or (parent.get("description", "") if parent is not None else "")
        addr = base_addr + offset

        var_type = {1: "uint8", 2: "uint16", 4: "uint32", 8: "uint64"}.get(byte_size, "uint32")

        fields: List[Dict[str, Any]] = []
        fields_elem = r_elem.find("fields")
        if fields_elem is None and parent is not None and parent.get("fields"):
            for pf in parent["fields"]:
                nf = dict(pf)
                if "access" not in nf and access:
                    nf["access"] = access
                if read_action and "readAction" not in nf:
                    nf["readAction"] = read_action
                if mod_write and "modifiedWriteValues" not in nf:
                    nf["modifiedWriteValues"] = mod_write
                fields.append(nf)
        if fields_elem is not None:
            for f_elem in fields_elem.findall("field"):
                f_name = _child_text(f_elem, "name") or "FIELD"
                f_desc = _compact_desc(_child_text(f_elem, "description"))
                f_access = _child_text(f_elem, "access") or access
                f_read_action = _child_text(f_elem, "readAction") or read_action
                f_mod_write = _child_text(f_elem, "modifiedWriteValues") or mod_write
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
                            })

                f_obj: Dict[str, Any] = {
                    "name": f_name,
                    "bitOffset": bit_offset,
                    "bitWidth": bit_width,
                    "access": f_access,
                }
                if f_desc:
                    f_obj["description"] = f_desc
                if enum_vals:
                    f_obj["enumeratedValues"] = enum_vals
                if f_read_action:
                    f_obj["readAction"] = f_read_action
                if f_mod_write:
                    f_obj["modifiedWriteValues"] = f_mod_write
                fields.append(f_obj)
            fields.sort(key=lambda f: f["bitOffset"], reverse=True)

        # Bubble field-level side effects (RC / W1C) up so RMW on any sibling field is flagged unsafe
        reg_read_action = read_action or next((f["readAction"] for f in fields if f.get("readAction")), "")
        reg_mod_write = mod_write or next((f["modifiedWriteValues"] for f in fields if f.get("modifiedWriteValues")), "")

        reg_obj: Dict[str, Any] = {
            "name": f"{periph_name}->{short_name}",
            "shortName": short_name,
            "offset": offset,
            "address": f"0x{addr:08X}",
            "address_num": addr,
            "size": byte_size,
            "type": var_type,
            "access": access,
            "resetValue": f"0x{reset_val:08X}",
            "fields": fields,
        }
        if desc:
            reg_obj["description"] = desc
        if reg_read_action:
            reg_obj["readAction"] = reg_read_action
        if reg_mod_write:
            reg_obj["modifiedWriteValues"] = reg_mod_write
        return reg_obj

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
