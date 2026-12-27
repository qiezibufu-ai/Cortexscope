"""Phase 4 (v3.3.0) data-plane performance & two-stage cached ELF parser tests."""

from __future__ import annotations

import asyncio
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.drivers.rtt_stream import CUSTOM_SYNC, JUSTFLOAT_TAIL, FrameStreamDecoder
from backend.elf_parser import (
    ELFDwarfParser,
    ELFParseCancelled,
    clear_elf_cache,
    is_elf_cached,
    parse_elf_cached,
)
from backend.server import CortexScopeServer
from benchmarks.bench_stream import bench_offline_case
from tests.test_elf_parser import build_minimal_elf32_with_symtab


class PerfAndElfV33Tests(unittest.TestCase):
    def setUp(self) -> None:
        clear_elf_cache()

    def test_elf_quick_symtab_and_stat_cache_invalidation(self) -> None:
        raw = build_minimal_elf32_with_symtab()
        with tempfile.TemporaryDirectory() as tmp:
            elf_path = Path(tmp) / "fw.elf"
            elf_path.write_bytes(raw)

            quick = ELFDwarfParser(str(elf_path)).parse_quick_symtab()
            self.assertEqual(quick["stage"], "quick")
            self.assertEqual([s["name"] for s in quick["symbols"]], ["_SEGGER_RTT", "foc_id", "foc_iq"])
            self.assertEqual(quick["rtt_cb"]["address"], "0x20000200")
            self.assertFalse(is_elf_cached(str(elf_path)))

            full1 = parse_elf_cached(str(elf_path))
            self.assertEqual(full1["stage"], "full")
            self.assertTrue(is_elf_cached(str(elf_path)))

            with patch.object(ELFDwarfParser, "_parse_stream", side_effect=AssertionError("Should hit cache")):
                full2 = parse_elf_cached(str(elf_path))
            self.assertEqual(full2["count"], full1["count"])

            # Bump mtime to verify invalidation
            st = os.stat(elf_path)
            os.utime(elf_path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            self.assertFalse(is_elf_cached(str(elf_path)))
            full3 = parse_elf_cached(str(elf_path))
            self.assertEqual(full3["stage"], "full")
            self.assertTrue(is_elf_cached(str(elf_path)))

    def test_elf_dwarf_cancellation_aborts_cleanly(self) -> None:
        raw = build_minimal_elf32_with_symtab()
        parser = ELFDwarfParser(raw)
        with self.assertRaises(ELFParseCancelled):
            parser.parse_with_metadata(cancel_cb=lambda: True)

    def test_two_stage_large_elf_and_concurrent_recording_zero_drops(self) -> None:
        raw = build_minimal_elf32_with_symtab()
        with tempfile.TemporaryDirectory() as tmp:
            elf_path = Path(tmp) / "big.elf"
            elf_path.write_bytes(raw)
            rec_dir = Path(tmp) / "recs"
            srv = CortexScopeServer()
            srv.LARGE_ELF_QUICK_THRESHOLD_BYTES = 1
            sent = []

            async def fake_send(_ws, payload):
                sent.append(payload)

            srv._send_json = fake_send  # type: ignore[method-assign]
            try:
                rec_st = srv.recorder.start(path=str(rec_dir / "concurrent.csrec"))
                self.assertTrue(rec_st["running"])

                async def run_parse():
                    loop = asyncio.get_running_loop()
                    t_parse = asyncio.create_task(srv._handle_parse_elf(None, {"path": str(elf_path)}, loop))  # type: ignore[arg-type]
                    for off in range(0, 20000, 1000):
                        srv.hub.ingest_stream_batch([(i * 5e-5, [1.0, 2.0, 3.0, 4.0]) for i in range(off, off + 1000)])
                    await t_parse

                asyncio.run(run_parse())
                end_rec = srv.recorder.stop()
                self.assertEqual(end_rec["dropped_samples"], 0)
                self.assertEqual(end_rec["samples_written"], 20000)

                stages = [m.get("stage") for m in sent if m.get("type") == "elf_symbols"]
                self.assertEqual(stages, ["quick", "full"])
            finally:
                srv.shutdown()

    def test_optimized_decoder_semantics_and_throughput(self) -> None:
        # 1) JustFloat fragmented + mismatch after lock
        jf_frames = []
        jf_diags = []
        dec_jf = FrameStreamDecoder("justfloat", 3, on_diag=jf_diags.append)
        good = struct.pack("<3f", 1.5, -2.5, 3.5) + JUSTFLOAT_TAIL
        bad = struct.pack("<4f", 1, 2, 3, 4) + JUSTFLOAT_TAIL
        blob = b"\xAA\xBB" + good + good + bad + good
        for i in range(0, len(blob), 5):
            dec_jf.feed(blob[i : i + 5], jf_frames.append)
        self.assertEqual(len(jf_frames), 3)
        self.assertEqual(dec_jf.mismatch_count, 1)
        self.assertEqual(dec_jf.last_detected_channels, 4)
        self.assertTrue(jf_diags)

        # 2) cortex_seq fragmented + drop counting + bad count skip
        sq_frames = []
        dec_sq = FrameStreamDecoder("cortex_seq", 2)
        p0 = CUSTOM_SYNC + struct.pack("<BI2f", 2, 100, 1.0, 2.0)
        bad_cnt = CUSTOM_SYNC + bytes([0])
        p1 = CUSTOM_SYNC + struct.pack("<BI2f", 2, 103, 3.0, 4.0)
        blob2 = b"\x11" + p0 + bad_cnt + p1
        for i in range(0, len(blob2), 4):
            dec_sq.feed(blob2[i : i + 4], sq_frames.append)
        self.assertEqual(len(sq_frames), 2)
        self.assertEqual(dec_sq.dropped_frames, 2)
        self.assertEqual(dec_sq.frame_count, 2)

        # 3) custom_bin fast-path + auto-detect
        cb_frames = []
        cb_det = []
        dec_cb = FrameStreamDecoder("custom_bin", 0, on_channels_detected=cb_det.append)
        c_blob = CUSTOM_SYNC + struct.pack("<B2f", 2, 5.0, 6.0) + CUSTOM_SYNC + struct.pack("<B2f", 2, 7.0, 8.0)
        dec_cb.feed(c_blob, cb_frames.append)
        self.assertEqual(cb_det, [2])
        self.assertEqual(len(cb_frames), 2)
        self.assertAlmostEqual(cb_frames[1][1], 8.0)

        # 4) Clean wall-clock throughput (no tracemalloc distortion): far above 100 kHz target
        from backend.drivers.rtt_stream import _ChunkTimestamper
        from backend.protocol import encode_stream_batch
        from benchmarks.bench_stream import generate_stream_bytes

        for proto, min_khz in (("cortex_seq", 300.0), ("justfloat", 400.0)):
            raw = generate_stream_bytes(proto, 8, 50000)
            dec = FrameStreamDecoder(proto, 8)
            st = _ChunkTimestamper(20000.0, time.perf_counter())
            cf: list = []
            cg: list = []

            def onf(v, _dec=dec, _cf=cf, _cg=cg):
                _cf.append(v)
                _cg.append(_dec.pending_seq_gap)
                _dec.pending_seq_gap = 0

            t0 = time.perf_counter()
            seq = 0
            tot = 0
            for off in range(0, len(raw), 2048):
                cf.clear()
                cg.clear()
                dec.feed(raw[off : off + 2048], onf)
                if cf:
                    stamped = st.stamp(cf, cg)
                    seq += 1
                    encode_stream_batch(seq, 8, stamped)
                    tot += len(stamped)
            dt = max(1e-6, time.perf_counter() - t0)
            khz = tot / dt / 1000.0
            self.assertEqual(tot, 50000)
            self.assertEqual(dec.dropped_frames, 0)
            self.assertEqual(dec.mismatch_count, 0)
            self.assertGreater(khz, min_khz, f"{proto} only {khz:.1f} kHz")


if __name__ == "__main__":
    unittest.main()
