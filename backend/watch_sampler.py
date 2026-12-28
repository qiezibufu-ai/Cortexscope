"""SWD watch block packer, high-precision polling worker, live writer, and register reader."""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.memory_packer import NON_RMW_WRITE_MODES, MemoryBlock, MemoryPacker, WatchItemSpec
from backend.publisher import TelemetryHub
from backend.session import OWNERSHIP_STREAM_ONLY, DebugSessionManager


class WatchSampler:
    """Owns SWD watch configuration, sampling loop, live write verification, and CPU registers."""

    def __init__(
        self,
        session: DebugSessionManager,
        hub: TelemetryHub,
        session_t0: float,
        *,
        is_replay_active: Callable[[], bool] = lambda: False,
        watch_lock_reason: Callable[[List[Dict[str, Any]]], Optional[str]] = lambda _v: None,
        activity_lock: Optional[threading.RLock] = None,
    ) -> None:
        self.session = session
        self.hub = hub
        self._session_t0 = session_t0
        self._is_replay_active = is_replay_active
        self._watch_lock_reason = watch_lock_reason
        self._activity_lock = activity_lock or threading.RLock()
        self.packer = MemoryPacker(max_gap=16, max_block_size=256, align_ram=True)

        self.watched_vars: List[Dict[str, Any]] = []
        self.packed_blocks: List[MemoryBlock] = []
        self.watch_specs: List[WatchItemSpec] = []
        self.watch_gen: int = 0

        self.sample_rate_hz: int = 50
        self.is_sampling: bool = False
        self.sampling_desired: bool = False
        self._sample_stop_event: Optional[threading.Event] = None
        self._sample_thread: Optional[threading.Thread] = None

    def set_watch(self, vars_list: List[Dict[str, Any]], *, _bypass_lock: bool = False) -> Dict[str, Any]:
        if not _bypass_lock:
            lock_err = self._watch_lock_reason(vars_list)
            if lock_err:
                return {
                    "type": "watch_ack",
                    "ok": False,
                    "error": lock_err,
                    "count": len(self.watched_vars),
                    "blocks": len(self.packed_blocks),
                    "mmio_blocks": sum(1 for b in self.packed_blocks if b.is_mmio),
                    "skipped_unsafe": sum(1 for s in self.watch_specs if not s.pollable),
                }
        try:
            next_blocks, next_specs = self.packer.pack_watch_items(vars_list)
        except Exception as exc:
            return {
                "type": "watch_ack",
                "ok": False,
                "error": f"Watch 配置无效：{exc}",
                "count": len(self.watched_vars),
                "blocks": len(self.packed_blocks),
                "mmio_blocks": sum(1 for b in self.packed_blocks if b.is_mmio),
                "skipped_unsafe": sum(1 for s in self.watch_specs if not s.pollable),
            }
        with self.session.io_lock:
            self.watched_vars = vars_list
            self.packed_blocks = next_blocks
            self.watch_specs = next_specs
            self.watch_gen += 1
            mmio_count = sum(1 for b in next_blocks if b.is_mmio)
            skipped_unsafe = sum(1 for s in next_specs if not s.pollable)
            block_count = len(next_blocks)
        with self.hub.queue_lock:
            self.hub.watch_queue.clear()
        return {
            "type": "watch_ack",
            "ok": True,
            "count": len(vars_list),
            "blocks": block_count,
            "mmio_blocks": mmio_count,
            "skipped_unsafe": skipped_unsafe,
        }

    def start_sampling(self, rate_hz: int) -> bool:
        with self._activity_lock:
            if self._is_replay_active():
                return False
            self.stop_sampling()
            self.sample_rate_hz = rate_hz
            stop_ev = threading.Event()
            self._sample_stop_event = stop_ev
            self.is_sampling = True
            self._sample_thread = threading.Thread(
                target=self._sampling_worker,
                args=(stop_ev, rate_hz),
                daemon=True,
                name="CortexScope-SWD-Sampler",
            )
            self._sample_thread.start()
            return True

    def stop_sampling(self) -> None:
        self.is_sampling = False
        stop_ev = self._sample_stop_event
        if stop_ev is not None:
            stop_ev.set()
        t = self._sample_thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        self._sample_thread = None

    def _sampling_worker(self, stop_ev: threading.Event, rate_hz: int) -> None:
        hi_res = False
        if sys.platform.startswith("win"):
            try:
                ctypes.windll.winmm.timeBeginPeriod(1)
                hi_res = True
            except Exception:
                hi_res = False
        period = 1.0 / max(1, rate_hz)
        next_tick = time.perf_counter()
        last_state_poll = 0.0
        consecutive_fails = 0
        try:
            while not stop_ev.is_set():
                need_backoff = False
                with self.session.io_lock:
                    client = self.session.active_client
                    blocks = list(self.packed_blocks)
                    count = len(self.watched_vars)
                    gen = self.watch_gen
                    if client is None or not client.connected:
                        break
                    if blocks and count > 0:
                        poll_indices = [sp.index for sp in self.watch_specs if sp.pollable and 0 <= sp.index < count]
                        row = client.read_memory_blocks(blocks, count)
                        ts = time.perf_counter() - self._session_t0
                        all_failed = bool(poll_indices) and all(
                            math.isnan(row[i][0]) and row[i][1] == 0 for i in poll_indices
                        )
                        if all_failed:
                            consecutive_fails += 1
                            if consecutive_fails == 1 or (consecutive_fails % 10) == 0:
                                self.hub.ingest_watch(gen, count, ts, row, notify_sinks=False)
                            if consecutive_fails >= 3:
                                need_backoff = True
                        else:
                            consecutive_fails = 0
                            self.hub.ingest_watch(gen, count, ts, row, notify_sinks=True)
                    now = time.perf_counter()
                    if (now - last_state_poll) >= 1.0:
                        last_state_poll = now
                        new_state = client.get_target_state()
                        if new_state and new_state != self.session.target_state:
                            self.session.target_state = new_state
                            self.hub.push_event(self.session.connection_status_payload())
                    if not client.connected:
                        self.hub.push_event(self.session.connection_status_payload())
                        self.hub.push_event({"type": "sampling_status", "running": False})
                        break

                if need_backoff:
                    stop_ev.wait(0.08)
                    self.session.schedule_target_recovery("swd_read_failed")
                    next_tick = time.perf_counter()
                    continue

                next_tick += period
                delay = next_tick - time.perf_counter()
                if delay > 0:
                    if delay > 0.002:
                        stop_ev.wait(delay - 0.0015)
                    while not stop_ev.is_set() and time.perf_counter() < next_tick:
                        time.sleep(0)
                else:
                    next_tick = time.perf_counter()
        finally:
            if hi_res:
                try:
                    ctypes.windll.winmm.timeEndPeriod(1)
                except Exception:
                    pass
            if self._sample_stop_event is stop_ev:
                self.is_sampling = False

    def write_var(self, data: Dict[str, Any]) -> Dict[str, Any]:
        req_id = data.get("reqId")
        addr_raw = data.get("address", 0)
        addr = int(addr_raw, 0) if isinstance(addr_raw, str) else int(addr_raw)
        addr_str = f"0x{addr:08X}"
        size = int(data.get("size", 4))
        var_type = str(data.get("type", "float"))
        raw_value = data.get("value", 0)
        bit_offset = data.get("bitOffset")
        bit_size = data.get("bitSize")
        access = str(data.get("access") or "read-write").strip().lower()
        read_action = str(data.get("readAction") or "").strip().lower()
        mod_write = str(data.get("modifiedWriteValues") or "").strip().lower()

        base_ack: Dict[str, Any] = {"type": "write_ack", "address": addr_str}
        if req_id is not None:
            base_ack["reqId"] = req_id

        if self._is_replay_active():
            return {**base_ack, "ok": False, "status": "failed", "error": "离线回放期间禁止写入目标 MCU 内存。"}

        if self.session.ownership_mode == OWNERSHIP_STREAM_ONLY:
            return {**base_ack, "ok": False, "status": "failed", "error": "仅数据流模式 (Stream Only) 禁止写入目标内存。"}

        if access == "read-only":
            return {**base_ack, "ok": False, "status": "failed", "error": "Variable is read-only."}

        is_bitfield = bit_offset is not None and bit_size is not None
        if is_bitfield and (
            access in ("write-only", "writeonce")
            or bool(read_action)
            or mod_write in NON_RMW_WRITE_MODES
        ):
            return {
                **base_ack,
                "ok": False,
                "status": "failed",
                "error": (
                    f"Bitfield RMW forbidden for access={access}, "
                    f"readAction={read_action or 'none'}, mode={mod_write or 'normal'}."
                ),
            }

        try:
            validated_value, packed_payload = MemoryPacker.validate_write_value(
                raw_value, size, var_type, bit_offset, bit_size
            )
        except ValueError as exc:
            return {**base_ack, "ok": False, "status": "failed", "error": str(exc)}

        with self.session.io_lock:
            client = self.session.active_client
            if client is None or not client.connected:
                return {**base_ack, "ok": False, "status": "failed", "error": "Debugger not connected."}

            if is_bitfield:
                bo = int(bit_offset)
                bs = int(bit_size)
                existing = client.read_memory(addr, size)
                if len(existing) != size:
                    return {
                        **base_ack,
                        "ok": False,
                        "status": "failed",
                        "error": client.last_error or "Read-modify-write failed: could not read register.",
                    }
                payload = MemoryPacker.apply_bitfield_write(existing, int(validated_value), bo, bs)
            else:
                assert packed_payload is not None
                payload = packed_payload

            ok = client.write_memory(addr, payload)
            if not ok:
                return {
                    **base_ack,
                    "ok": False,
                    "status": "failed",
                    "error": client.last_error or "Write failed.",
                }

            if access in ("write-only", "writeonce") or bool(read_action):
                return {**base_ack, "ok": True, "status": "unverified"}

            rb = client.read_memory(addr, len(payload))
            if len(rb) != len(payload):
                return {
                    **base_ack,
                    "ok": False,
                    "status": "unverified",
                    "error": client.last_error or "Readback failed or returned short response.",
                }

            if is_bitfield:
                bo = int(bit_offset)
                bs = int(bit_size)
                mask = (1 << bs) - 1
                rb_int = int.from_bytes(rb, "little", signed=False)
                matched = ((rb_int >> bo) & mask) == (int(validated_value) & mask)
            else:
                matched = rb == payload

            rb_val, rb_raw = MemoryPacker.unpack_variable(
                rb,
                0,
                size,
                var_type,
                int(bit_offset) if bit_offset is not None else None,
                int(bit_size) if bit_size is not None else None,
            )
            res: Dict[str, Any] = {
                **base_ack,
                "ok": matched,
                "status": "verified" if matched else "mismatch",
                "readback_value": rb_val if math.isfinite(rb_val) else None,
                "readback_raw": f"0x{rb_raw:0{size * 2}X}",
            }
            if not matched:
                res["error"] = (
                    f"Readback mismatch at {addr_str}: wrote 0x{payload.hex().upper()}, "
                    f"got 0x{rb.hex().upper()}"
                )
            return res

    def read_registers(self) -> Tuple[Dict[str, str], str]:
        with self.session.io_lock:
            client = self.session.active_client
            if client is None or not client.connected:
                return {}, "Debugger not connected."
            if not client.capabilities.registers:
                return {}, f"{client.name} does not support live CPU register reads."
            regs = client.read_registers()
            if not regs:
                state = client.get_target_state()
                if state in ("running", "debug-running"):
                    return {}, "目标 MCU 正在运行 (running)，ARM CoreSight 需暂停 (halt) 后才能读取内核寄存器 R0–R15。"
                return {}, "未读取到内核寄存器（请确认目标已连接且处于暂停状态）。"
            return regs, ""
