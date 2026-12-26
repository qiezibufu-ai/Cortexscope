"""Unit tests for smart memory block packer and bitfield/float helpers."""

import math
import struct
import unittest

from backend.memory_packer import MemoryPacker, is_mmio_address


class TestMemoryPacker(unittest.TestCase):
    def test_ram_merge_and_alignment(self):
        packer = MemoryPacker(max_gap=16, max_block_size=256, align_ram=True)
        items = [
            {"name": "a", "address": 0x20000001, "size": 1, "type": "uint8"},
            {"name": "b", "address": 0x20000004, "size": 4, "type": "float"},
            {"name": "c", "address": 0x20000010, "size": 2, "type": "int16"},
            {"name": "far", "address": 0x20000100, "size": 4, "type": "uint32"},
        ]
        blocks, specs = packer.pack_watch_items(items)
        self.assertEqual(len(specs), 4)
        self.assertEqual(len(blocks), 2)
        self.assertFalse(blocks[0].is_mmio)
        self.assertEqual(blocks[0].start_address, 0x20000000)
        self.assertEqual(blocks[0].length, 0x14)  # aligned to 4B boundary
        self.assertEqual(blocks[0].variables[0].offset, 1)
        self.assertEqual(blocks[1].start_address, 0x20000100)
        self.assertEqual(blocks[1].length, 4)

    def test_overlapping_items_never_shrink_block(self):
        packer = MemoryPacker(max_gap=16, max_block_size=256, align_ram=False)
        items = [
            {"name": "whole", "address": 0x20000000, "size": 8, "type": "uint64"},
            {"name": "inner", "address": 0x20000002, "size": 2, "type": "uint16"},
        ]
        blocks, _ = packer.pack_watch_items(items)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].start_address, 0x20000000)
        self.assertEqual(blocks[0].length, 8)  # must NOT shrink to 4

    def test_mmio_never_merges_across_gaps(self):
        self.assertTrue(is_mmio_address(0x40012C34))
        self.assertTrue(is_mmio_address(0xE000E010))
        self.assertFalse(is_mmio_address(0x20000100))

        packer = MemoryPacker(max_gap=64, max_block_size=256, align_ram=True)
        items = [
            {"name": "TIM1->CCR1", "address": 0x40012C34, "size": 4, "type": "uint32"},
            {"name": "TIM1->CCR2", "address": 0x40012C38, "size": 4, "type": "uint32"},
            {"name": "TIM1->CCR1_alias", "address": 0x40012C34, "size": 4, "type": "uint32"},
        ]
        blocks, _ = packer.pack_watch_items(items)
        # Adjacent MMIO regs stay in separate blocks; identical addr+size share one read
        self.assertEqual(len(blocks), 2)
        self.assertTrue(all(b.is_mmio for b in blocks))
        self.assertEqual(len(blocks[0].variables), 2)
        self.assertEqual(len(blocks[1].variables), 1)

    def test_unpack_precision_and_raw_bits(self):
        tiny = 1.234567e-5
        raw = struct.pack("<f", tiny) + struct.pack("<I", 1) + struct.pack("<h", -1234)
        val_f, bits_f = MemoryPacker.unpack_variable(raw, 0, 4, "float")
        self.assertAlmostEqual(val_f, tiny, places=10)
        self.assertEqual(bits_f, struct.unpack("<I", raw[0:4])[0])

        val_u, bits_u = MemoryPacker.unpack_variable(raw, 4, 4, "uint32")
        self.assertEqual(val_u, 1.0)
        self.assertEqual(bits_u, 1)  # NOT float-reencoded 0x3F800000

        val_i, bits_i = MemoryPacker.unpack_variable(raw, 8, 2, "int16")
        self.assertEqual(val_i, -1234.0)
        self.assertEqual(bits_i, (-1234) & 0xFFFF)

        val_oob, bits_oob = MemoryPacker.unpack_variable(raw, 99, 4, "float")
        self.assertTrue(math.isnan(val_oob))
        self.assertEqual(bits_oob, 0)

    def test_bitfield_read_and_rmw_write(self):
        raw = struct.pack("<I", 0b1010_0110_0000)
        val, bits = MemoryPacker.unpack_variable(raw, 0, 4, "uint32", bit_offset=4, bit_size=4)
        self.assertEqual(val, 0b0110)
        self.assertEqual(bits, 0b0110)

        updated = MemoryPacker.apply_bitfield_write(raw, 0b1101, bit_offset=4, bit_size=4)
        self.assertEqual(struct.unpack("<I", updated)[0], 0b1010_1101_0000)

    def test_pack_value(self):
        self.assertEqual(MemoryPacker.pack_value(3.5, 4, "float"), struct.pack("<f", 3.5))
        self.assertEqual(MemoryPacker.pack_value(-5, 2, "int16"), struct.pack("<h", -5))
        self.assertEqual(MemoryPacker.pack_value(1, 1, "uint8"), b"\x01")


    def test_stale_watch_excluded_from_polling(self):
        packer = MemoryPacker()
        blocks, specs = packer.pack_watch_items([
            {"name": "dead_sym", "address": "0x20000010", "size": 4, "type": "float", "stale": True},
            {"name": "live_sym", "address": "0x20000020", "size": 4, "type": "float", "stale": False},
        ])
        self.assertFalse(specs[0].pollable)
        self.assertTrue(specs[1].pollable)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].start_address, 0x20000020)


if __name__ == "__main__":
    unittest.main()
