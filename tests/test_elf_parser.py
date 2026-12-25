"""Unit tests for ELF symbol parser using synthetic minimal ELF32 binary."""

import struct
import unittest

from backend.elf_parser import ELFDwarfParser


def build_minimal_elf32_with_symtab() -> bytes:
    """Create a valid little-endian ARM ELF32 containing .data, .symtab, .strtab, .shstrtab."""
    shstrtab = b"\x00.shstrtab\x00.data\x00.symtab\x00.strtab\x00"
    strtab = b"\x00foc_iq\x00foc_id\x00flash_const\x00_SEGGER_RTT\x00"

    # Elf32_Sym: st_name, st_value, st_size, st_info, st_other, st_shndx
    # STT_OBJECT = 1, STB_GLOBAL = 1 => st_info = 0x11
    sym0 = struct.pack("<IIIBBH", 0, 0, 0, 0, 0, 0)
    sym1 = struct.pack("<IIIBBH", 1, 0x20000100, 4, 0x11, 0, 2)       # foc_iq in RAM
    sym2 = struct.pack("<IIIBBH", 8, 0x20000104, 4, 0x11, 0, 2)       # foc_id in RAM
    sym3 = struct.pack("<IIIBBH", 15, 0x08001000, 4, 0x11, 0, 0)      # flash_const (not writable RAM)
    sym4 = struct.pack("<IIIBBH", 27, 0x20000200, 168, 0x11, 0, 2)    # _SEGGER_RTT in RAM
    symtab = sym0 + sym1 + sym2 + sym3 + sym4

    ehdr_size = 52
    shdr_size = 40
    num_shdrs = 5  # null, .shstrtab, .data, .symtab, .strtab

    off_shstrtab = ehdr_size
    off_strtab = off_shstrtab + len(shstrtab)
    off_symtab = (off_strtab + len(strtab) + 3) & ~3
    off_shdrs = off_symtab + len(symtab)

    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x01\x01" + b"\x00" * 9,
        2, 40, 1, 0x08000000, 0, off_shdrs, 0,
        ehdr_size, 0, 0, shdr_size, num_shdrs, 1,
    )

    sh_null = struct.pack("<IIIIIIIIII", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_shstr = struct.pack("<IIIIIIIIII", 1, 3, 0, 0, off_shstrtab, len(shstrtab), 0, 0, 1, 0)
    # .data: SHF_WRITE (1) | SHF_ALLOC (2) = 3, addr 0x20000000 size 0x1000
    sh_data = struct.pack("<IIIIIIIIII", 11, 1, 3, 0x20000000, off_shstrtab, 0x1000, 0, 0, 4, 0)
    sh_symtab = struct.pack("<IIIIIIIIII", 17, 2, 0, 0, off_symtab, len(symtab), 4, 1, 4, 16)
    sh_strtab = struct.pack("<IIIIIIIIII", 25, 3, 0, 0, off_strtab, len(strtab), 0, 0, 1, 0)

    out = bytearray(ehdr)
    out.extend(shstrtab)
    out.extend(strtab)
    while len(out) < off_symtab:
        out.append(0)
    out.extend(symtab)
    out.extend(sh_null + sh_shstr + sh_data + sh_symtab + sh_strtab)
    return bytes(out)


class TestELFDwarfParser(unittest.TestCase):
    def test_parses_ram_symbols_and_excludes_flash(self):
        elf_bytes = build_minimal_elf32_with_symtab()
        parser = ELFDwarfParser(elf_bytes)
        meta = parser.parse_with_metadata()
        names = [s["name"] for s in meta["symbols"]]
        self.assertEqual(names, ["_SEGGER_RTT", "foc_id", "foc_iq"])
        self.assertEqual(meta["symbols"][1]["address"], "0x20000104")
        self.assertEqual(meta["symbols"][2]["address"], "0x20000100")
        self.assertIsNotNone(meta["rtt_cb"])
        self.assertEqual(meta["rtt_cb"]["address"], "0x20000200")
        self.assertEqual(meta["rtt_cb"]["size"], 168)
        self.assertTrue(len(meta["sections"]) >= 1)


if __name__ == "__main__":
    unittest.main()
