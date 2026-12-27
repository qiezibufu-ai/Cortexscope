"""OpenOCD TCL RPC Client (default port 6666, framed with 0x1A).

Preferred driver for STM32 + DAPLink + OpenOCD:
- Machine-readable responses with unambiguous `\\x1a` framing (no prompt parsing hacks).
- Uses Jim Tcl `catch` + `format "%d|%s"` so every OpenOCD error (including
  `"failed to read memory"` / `"failed to write memory"`) is caught strictly.
- Strictly validates memory read tokens (never regex-extracts `"fa"` from `"failed"`).
- Batches multiple RAM/MMIO block reads into one TCP round-trip with per-block isolation.
- Supports fast non-intrusive `write_memory`, `target curstate`, and RTT setup with
  explicit `rtt polling_interval`.
- Coexists peacefully with CLion / VSCode GDB debugging on port 3333.
"""

from __future__ import annotations

import math
import re
import socket
import struct
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.memory_packer import MemoryBlock, MemoryPacker

from .base import BaseDebuggerClient, DebuggerCapabilities

TCL_TERMINATOR = b"\x1a"
_STRICT_MEM_TOKEN_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)$")
_MDW_LINE_RE = re.compile(r"0x[0-9a-fA-F]+:\s+((?:[0-9a-fA-F]{2,8}\s*)+)")
_REG_LINE_RE = re.compile(r"\(?\d+\)?\s*([rR]\d+|sp|lr|pc|xpsr|msp|psp)\s*\([^)]*\):\s*(0x[0-9a-fA-F]+)")
_RTT_CH_LINE_RE = re.compile(r"^\s*(\d+):\s*(.*?)\s+(\d+)\s+(\d+)\s*$")
_HEX_ADDR_RE = re.compile(r"0[xX][0-9a-fA-F]+")
_ERROR_WORDS = ("error", "failed", "invalid", "timed out", "not halted", "cannot")


def estimate_stream_frame_bytes(protocol: str, channel_count: int) -> int:
    """Estimate wire frame size in bytes for a given telemetry protocol and channel count."""
    ch = max(1, int(channel_count))
    p = (protocol or "").strip().lower()
    if p == "justfloat":
        return 4 * ch + 4
    if p == "cortex_seq":
        return 7 + 4 * ch
    if p == "custom_bin":
        return 3 + 4 * ch
    if p == "firewater":
        return 10 * ch + 2
    return 0


def compute_rtt_poll_plan(
    probe_ms: float,
    buffer_size: int,
    *,
    target_fs_hz: float = 0.0,
    frame_bytes: int = 0,
    watch_active: bool = True,
) -> Tuple[int, Optional[str]]:
    """Compute bandwidth- and mode-aware RTT polling interval (ms) plus optional warning."""
    buf = buffer_size or 2048
    if probe_ms >= 1.2:
        # CMSIS-DAP v1 HID probes (~2ms/read)
        base_ms = min(50, max(25, buf // 45))
    elif probe_ms >= 0.25:
        # USB Full-Speed Bulk probes (WCH DAP v2, ST-Link V2: ~0.5-1.0ms/read)
        base_ms = min(30, max(20, buf // 80))
    else:
        # USB High-Speed probes (J-Link / DAP-Link-HS: <0.25ms/read)
        base_ms = 2

    if target_fs_hz > 0 and frame_bytes > 0:
        bytes_per_sec = float(target_fs_hz) * int(frame_bytes)
        fill_ms = (max(64, buf) / bytes_per_sec) * 1000.0
        safe_poll_ms = max(1, int(math.floor(fill_ms * 0.4)))
        if not watch_active:
            chosen_ms = max(1, min(base_ms, safe_poll_ms))
            warn: Optional[str] = None
            if probe_ms > 0 and fill_ms < probe_ms * 2.5:
                warn = (
                    f"RTT 带宽预警：{target_fs_hz:.0f} Hz × {frame_bytes} B"
                    f"（{bytes_per_sec / 1024:.1f} KB/s）填满 {buf} B 缓冲仅需 {fill_ms:.1f} ms，"
                    f"接近当前探针读延迟（{probe_ms:.2f} ms），可能发生 MCU 端丢帧；"
                    f"建议扩大 RTT 缓冲、改用 cortex_seq 监测丢帧或降低采样率。"
                )
            return chosen_ms, warn

        min_coexist_ms = max(1, int(math.ceil(probe_ms * 2.0))) if probe_ms >= 0.25 else 1
        chosen_ms = max(min_coexist_ms, min(base_ms, safe_poll_ms))
        warn = None
        if chosen_ms > safe_poll_ms or (probe_ms > 0 and fill_ms < chosen_ms * 1.6):
            warn = (
                f"RTT/Watch 带宽冲突预警：同时开启 SWD 监视与 {target_fs_hz:.0f} Hz RTT"
                f"（40% 缓冲阈值 {safe_poll_ms} ms），已采用 {chosen_ms} ms 轮询；"
                f"若出现丢帧请暂停 SWD 监视或扩大 RTT 缓冲。"
            )
        return chosen_ms, warn

    if not watch_active:
        if probe_ms >= 1.2:
            return min(base_ms, 15), None
        if probe_ms >= 0.25:
            return min(base_ms, 5), None
        return 2, None
    return base_ms, None


def compute_auto_rtt_poll_ms(
    probe_ms: float,
    buffer_size: int,
    *,
    target_fs_hz: float = 0.0,
    frame_bytes: int = 0,
    watch_active: bool = True,
) -> int:
    """Choose RTT polling interval by probe latency tier, bandwidth budget, and watch mode."""
    return compute_rtt_poll_plan(
        probe_ms,
        buffer_size,
        target_fs_hz=target_fs_hz,
        frame_bytes=frame_bytes,
        watch_active=watch_active,
    )[0]


def _parse_rtt_channels(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Parse OpenOCD `rtt channels` output into `(up_channels, down_channels)`."""
    up_channels: List[Dict[str, Any]] = []
    down_channels: List[Dict[str, Any]] = []
    section: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith("up-channels"):
            section = "up"
            continue
        if low.startswith("down-channels"):
            section = "down"
            continue
        if section is None:
            continue
        m = _RTT_CH_LINE_RE.match(raw)
        if not m:
            continue
        idx = int(m.group(1))
        name = m.group(2).strip()
        size = int(m.group(3))
        flags = int(m.group(4))
        if section == "up":
            if size <= 0:
                continue
            is_console = (
                idx == 0
                and "," not in name
                and name.lower() in ("terminal", "log", "console", "stdout", "")
            )
            suggested = [p.strip() for p in name.split(",") if p.strip()] if "," in name else []
            up_channels.append({
                "index": idx,
                "name": name,
                "size": size,
                "flags": flags,
                "role": "console" if is_console else "stream",
                "suggested_labels": suggested,
            })
        else:
            if size <= 0:
                continue
            down_channels.append({
                "index": idx,
                "name": name,
                "size": size,
                "flags": flags,
            })
    return up_channels, down_channels


def _parse_memory_words(resp: str, width: int, count: int) -> Optional[bytes]:
    """Strictly parse `count` integer tokens of bit-width `width` into LE bytes."""
    text = resp.strip()
    if not text or count <= 0:
        return None
    tokens = text.split()
    if len(tokens) != count:
        return None
    if width == 32:
        fmt, limit = "<I", 1 << 32
    elif width == 16:
        fmt, limit = "<H", 1 << 16
    elif width == 8:
        fmt, limit = "<B", 1 << 8
    else:
        return None

    out = bytearray(count * (width // 8))
    stride = width // 8
    for idx, tok in enumerate(tokens):
        if not _STRICT_MEM_TOKEN_RE.match(tok):
            return None
        val = int(tok, 0)
        if val < 0 or val >= limit:
            return None
        struct.pack_into(fmt, out, idx * stride, val)
    return bytes(out)


def _block_width_count(address: int, length: int) -> Tuple[int, int]:
    if (address & 3) == 0 and (length & 3) == 0:
        return 32, length // 4
    if (address & 1) == 0 and (length & 1) == 0:
        return 16, length // 2
    return 8, length


class OpenOCDTCLClient(BaseDebuggerClient):
    """High-speed OpenOCD TCL RPC client."""

    def __init__(self, host: str = "127.0.0.1", port: int = 6666, timeout: float = 3.0):
        super().__init__(
            "OpenOCD TCL RPC",
            DebuggerCapabilities(live_write=True, rtt=True, registers=True),
        )
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self._recv_buf = bytearray()
        self._use_legacy_md = False
        self._cached_probe_ms = 0.0
        self.last_rtt_warning: str = ""

    def connect(self) -> bool:
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.settimeout(self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = sock
            self._recv_buf.clear()
            self.connected = True
            self.last_error = ""
            # Probe connectivity with lightweight command
            _ = self.command("version")
            return self.connected
        except OSError as exc:
            self.last_error = f"OpenOCD TCL connection failed ({self.host}:{self.port}): {exc}"
            self.close()
            return False

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self._recv_buf.clear()
        self.connected = False
        self._cached_probe_ms = 0.0

    def command(self, cmd: str) -> str:
        """Send a TCL command terminated with 0x1A and return the framed response text."""
        if not self.connected or self.sock is None:
            return ""
        payload = cmd.encode("utf-8") + TCL_TERMINATOR
        try:
            self.sock.sendall(payload)
            while True:
                idx = self._recv_buf.find(TCL_TERMINATOR)
                if idx != -1:
                    raw = bytes(self._recv_buf[:idx])
                    del self._recv_buf[: idx + 1]
                    return raw.decode("utf-8", errors="ignore").strip()
                chunk = self.sock.recv(8192)
                if not chunk:
                    raise ConnectionError("OpenOCD TCL socket closed by peer")
                self._recv_buf.extend(chunk)
        except OSError as exc:
            self.last_error = str(exc)
            self.close()
            return ""

    def _exec_checked(self, tcl_cmd: str) -> Tuple[bool, str]:
        """Run `tcl_cmd` wrapped in Jim Tcl `catch` and return `(ok, body)`."""
        wrapped = f'set __rc [catch {{{tcl_cmd}}} __res]; format "%d|%s" $__rc $__res'
        resp = self.command(wrapped)
        if not self.connected:
            return False, self.last_error or "Disconnected"
        if "|" in resp:
            rc_s, body = resp.split("|", 1)
            rc_s = rc_s.strip()
            body = body.strip()
            if rc_s == "0":
                return True, body
            self.last_error = body or f"OpenOCD TCL error (rc={rc_s})"
            return False, body
        # Fallback for non-catch-aware servers/mocks: reject if any error keyword appears
        low = resp.lower()
        if any(w in low for w in _ERROR_WORDS):
            self.last_error = resp
            return False, resp
        return True, resp

    def read_memory(self, address: int, length: int) -> bytes:
        if not self.connected or length <= 0:
            return b""

        if not self._use_legacy_md:
            data = self._read_via_read_memory(address, length)
            if data is not None:
                return data
            self._use_legacy_md = True

        return self._read_via_md(address, length)

    def _read_via_read_memory(self, address: int, length: int) -> Optional[bytes]:
        width, count = _block_width_count(address, length)
        ok, body = self._exec_checked(f"read_memory 0x{address:08X} {width} {count}")
        if not ok:
            if "invalid command name" in body.lower():
                return None
            return b""
        if not self.connected:
            return b""
        parsed = _parse_memory_words(body, width, count)
        if parsed is None:
            self.last_error = f"read_memory invalid response at 0x{address:08X}: {body[:120]}"
            return b""
        return parsed

    def _read_via_md(self, address: int, length: int) -> bytes:
        if (address & 3) == 0 and (length & 3) == 0:
            cmd, fmt, count = f"capture {{mdw 0x{address:08X} {length // 4}}}", "<I", length // 4
        elif (address & 1) == 0 and (length & 1) == 0:
            cmd, fmt, count = f"capture {{mdh 0x{address:08X} {length // 2}}}", "<H", length // 2
        else:
            cmd, fmt, count = f"capture {{mdb 0x{address:08X} {length}}}", "<B", length

        ok, resp = self._exec_checked(cmd)
        if not ok:
            return b""
        matches = _MDW_LINE_RE.findall(resp)
        if not matches:
            self.last_error = f"md read invalid response at 0x{address:08X}: {resp[:120]}"
            return b""
        tokens = " ".join(matches).split()
        if len(tokens) < count:
            self.last_error = f"md read short response at 0x{address:08X}: got {len(tokens)}, expected {count}"
            return b""
        out = bytearray()
        for token in tokens[:count]:
            try:
                out.extend(struct.pack(fmt, int(token, 16)))
            except (ValueError, struct.error):
                return b""
        return bytes(out[:length])

    def read_memory_blocks(
        self,
        blocks: List[MemoryBlock],
        channel_count: int,
    ) -> List[Tuple[float, int]]:
        """Batch multiple block reads into a single TCP round-trip with per-block fault isolation."""
        if len(blocks) <= 1 or self._use_legacy_md or not self.connected:
            return super().read_memory_blocks(blocks, channel_count)

        row: List[Tuple[float, int]] = [(math.nan, 0) for _ in range(channel_count)]
        # Build a compact Jim Tcl script that catches each block independently and joins with '\n'
        parts: List[str] = ["set __out {}"]
        meta: List[Tuple[MemoryBlock, int, int]] = []
        for b in blocks:
            width, count = _block_width_count(b.start_address, b.length)
            meta.append((b, width, count))
            parts.append(
                f'if {{[catch {{read_memory 0x{b.start_address:08X} {width} {count}}} __v]}} '
                f'{{lappend __out "ERR:$__v"}} else {{lappend __out $__v}}'
            )
        parts.append('join $__out "\\n"')
        script = "; ".join(parts)

        ok, body = self._exec_checked(script)
        if not ok:
            if "invalid command name" in body.lower():
                self._use_legacy_md = True
            return super().read_memory_blocks(blocks, channel_count)

        lines = body.split("\n")
        if len(lines) != len(blocks):
            return super().read_memory_blocks(blocks, channel_count)

        for (block, width, count), line in zip(meta, lines):
            text = line.strip()
            if text.startswith("ERR:"):
                if "invalid command name" in text.lower():
                    self._use_legacy_md = True
                    return super().read_memory_blocks(blocks, channel_count)
                continue
            raw = _parse_memory_words(text, width, count)
            if raw is None or len(raw) < block.length:
                continue
            for var in block.variables:
                val, raw_bits = MemoryPacker.unpack_variable(
                    raw,
                    var.offset,
                    var.size,
                    var.var_type,
                    var.bit_offset,
                    var.bit_size,
                )
                if 0 <= var.index < channel_count:
                    row[var.index] = (val, raw_bits)
        return row

    def write_memory(self, address: int, data: bytes) -> bool:
        if not self.connected or not data:
            return False
        length = len(data)
        if (address & 3) == 0 and (length & 3) == 0:
            words = [f"0x{w:08X}" for (w,) in struct.iter_unpack("<I", data)]
            cmd = f"write_memory 0x{address:08X} 32 {{{' '.join(words)}}}"
            fallback = " ".join(f"mww 0x{address + i * 4:08X} {w};" for i, w in enumerate(words))
        elif (address & 1) == 0 and (length & 1) == 0:
            halfs = [f"0x{h:04X}" for (h,) in struct.iter_unpack("<H", data)]
            cmd = f"write_memory 0x{address:08X} 16 {{{' '.join(halfs)}}}"
            fallback = " ".join(f"mwh 0x{address + i * 2:08X} {h};" for i, h in enumerate(halfs))
        else:
            bs = [f"0x{b:02X}" for b in data]
            cmd = f"write_memory 0x{address:08X} 8 {{{' '.join(bs)}}}"
            fallback = " ".join(f"mwb 0x{address + i:08X} {b};" for i, b in enumerate(bs))

        if self._use_legacy_md:
            ok, _ = self._exec_checked(fallback)
            return ok and self.connected

        ok, body = self._exec_checked(cmd)
        if not ok:
            if "invalid command name" in body.lower():
                self._use_legacy_md = True
                fb_ok, _ = self._exec_checked(fallback)
                return fb_ok and self.connected
            return False
        return self.connected

    def read_registers(self) -> Dict[str, str]:
        if not self.connected:
            return {}
        ok, resp = self._exec_checked("capture {reg}")
        if not ok:
            return {}
        regs: Dict[str, str] = {}
        for name, val in _REG_LINE_RE.findall(resp):
            regs[name.upper()] = val
        return regs

    def get_target_state(self) -> str:
        if not self.connected:
            return ""
        ok, resp = self._exec_checked("[target current] curstate")
        if not ok:
            return ""
        state = resp.strip().lower()
        return state if state in ("running", "halted", "reset", "debug-running", "unknown") else ""

    def get_adapter_speed_khz(self) -> int:
        if not self.connected:
            return 0
        ok, out = self._exec_checked("adapter speed")
        if not ok:
            return 0
        m = re.search(r"(\d+)", out)
        return int(m.group(1)) if m else 0

    def set_adapter_speed_khz(self, khz: int) -> bool:
        if not self.connected or khz <= 0:
            return False
        ok, _ = self._exec_checked(f"adapter speed {int(khz)}")
        return ok and self.connected

    def recover_target(
        self,
        resume_if_undefined: bool = True,
        resume_if_halted: bool = False,
    ) -> Tuple[bool, str, List[str]]:
        """Re-examine target after hardware reset, lower SWD clock safely if needed, and resume if stuck."""
        logs: List[str] = []
        if not self.connected:
            return False, "", ["TCL not connected"]
        self._cached_probe_ms = 0.0
        orig_speed = self.get_adapter_speed_khz()
        lowered = False
        if orig_speed > 1000:
            lowered = self.set_adapter_speed_khz(1000)
            if lowered:
                logs.append(f"Temporarily lowered adapter speed {orig_speed} -> 1000 kHz")

        try:
            self._exec_checked("poll on")
            ok_ex, out_ex = self._exec_checked("capture { [target current] arp_examine }")
            if out_ex:
                logs.append(out_ex)
            ok_poll, poll_out = self._exec_checked("capture { poll }")
            if poll_out:
                logs.append(poll_out)
            state = self.get_target_state()
            poll_low = poll_out.lower()
            should_resume = (
                (resume_if_halted and state == "halted")
                or (
                    resume_if_undefined
                    and ("halted due to undefined" in poll_low or state == "reset")
                )
            )
            if should_resume:
                ok_res, out_res = self._exec_checked("capture { resume }")
                if out_res:
                    logs.append(out_res)
                if ok_res:
                    logs.append("Resumed target after reset/undefined halt")
                time.sleep(0.08)
                _, poll_after = self._exec_checked("capture { poll }")
                if poll_after:
                    logs.append(poll_after)
                state = self.get_target_state()
        finally:
            if lowered and self.connected:
                self.set_adapter_speed_khz(orig_speed)

        if not self.connected:
            return False, "", logs
        verify = self.read_memory(0x20000000, 4)
        ok = len(verify) == 4
        if not ok:
            logs.append(f"SWD verify read failed: {self.last_error}")
        return ok, state, logs

    def reset_run(self) -> Tuple[bool, str, List[str]]:
        """Perform a clean `reset run` with safe post-reset SWD speed and re-examine."""
        logs: List[str] = []
        if not self.connected:
            return False, "", ["TCL not connected"]
        self._cached_probe_ms = 0.0
        orig_speed = self.get_adapter_speed_khz()
        lowered = False
        if orig_speed > 1000:
            lowered = self.set_adapter_speed_khz(1000)
        try:
            ok_rst, out_rst = self._exec_checked("capture { reset run }")
            if out_rst:
                logs.append(out_rst)
            time.sleep(0.12)
            _, out_ex = self._exec_checked("capture { [target current] arp_examine }")
            if out_ex:
                logs.append(out_ex)
            _, out_poll = self._exec_checked("capture { poll }")
            if out_poll:
                logs.append(out_poll)
            state = self.get_target_state()
            ok_res = True
            if state == "halted":
                # Some probes/targets leave VC_CORERESET asserted and halt at Reset_Handler after `reset run`
                ok_res, out_res = self._exec_checked("capture { resume }")
                if out_res:
                    logs.append(out_res)
                logs.append("Target stayed halted after reset run; issued resume" if ok_res else "Failed to resume after reset run")
                time.sleep(0.15)
                _, out_poll2 = self._exec_checked("capture { poll }")
                if out_poll2:
                    logs.append(out_poll2)
                state = self.get_target_state()
        finally:
            if lowered and self.connected:
                self.set_adapter_speed_khz(orig_speed)
        if not self.connected:
            return False, "", logs
        return ok_rst and ok_res and self.connected and state != "halted", state, logs

    def resume_target(self) -> Tuple[bool, str, List[str]]:
        """Resume a halted target and refresh its state."""
        logs: List[str] = []
        if not self.connected:
            return False, "", ["TCL not connected"]
        ok_res, out_res = self._exec_checked("capture { resume }")
        if out_res:
            logs.append(out_res)
        time.sleep(0.05)
        _, out_poll = self._exec_checked("capture { poll }")
        if out_poll:
            logs.append(out_poll)
        state = self.get_target_state()
        return ok_res and self.connected, state, logs

    def stop_rtt(self) -> Tuple[bool, str]:
        """Stop OpenOCD background RTT polling so it never contends with SWD watch reads."""
        return self._exec_checked("rtt stop")

    def probe_swd_latency_ms(self, address: int = 0x20000000) -> float:
        """Time a single 4-byte SWD memory read in milliseconds (cached per connection)."""
        if self._cached_probe_ms > 0.0:
            return self._cached_probe_ms
        if not self.connected:
            return 0.0
        t0 = time.perf_counter()
        raw = self.read_memory(address, 4)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if len(raw) == 4 and elapsed_ms > 0.0:
            self._cached_probe_ms = elapsed_ms
            return elapsed_ms
        return 0.0

    def ensure_rtt_running(
        self,
        ram_start: int = 0x20000000,
        ram_size: int = 0x20000,
        polling_interval_ms: int = 0,
        buffer_size: int = 2048,
        already_running: bool = False,
        fallback_ram: Optional[Tuple[int, int]] = None,
        target_fs_hz: float = 0.0,
        frame_bytes: int = 0,
        watch_active: bool = True,
    ) -> Tuple[bool, int, List[str]]:
        """Start RTT (or update polling interval if genuinely active) with probe-aware auto-backoff."""
        logs: List[str] = []
        self.last_rtt_warning = ""
        if polling_interval_ms > 0:
            poll_ms = int(polling_interval_ms)
        else:
            probe_ms = self._cached_probe_ms if already_running and self._cached_probe_ms > 0.0 else self.probe_swd_latency_ms(ram_start)
            poll_ms, warn = compute_rtt_poll_plan(
                probe_ms,
                buffer_size,
                target_fs_hz=target_fs_hz,
                frame_bytes=frame_bytes,
                watch_active=watch_active,
            )
            if warn:
                self.last_rtt_warning = warn
                logs.append(warn)

        if already_running:
            ok_ch, out_ch = self._exec_checked("capture {rtt channels}")
            if ok_ch and "not available" not in out_ch.lower():
                up_chs, _ = _parse_rtt_channels(out_ch)
                if up_chs:
                    ok, out = self._exec_checked(f"rtt polling_interval {poll_ms}")
                    if out:
                        logs.append(out)
                    if ok:
                        return True, poll_ms, logs

        attempts: List[Tuple[int, int]] = [(ram_start, ram_size)]
        if fallback_ram and fallback_ram != (ram_start, ram_size):
            attempts.append(fallback_ram)

        for start_addr, size_len in attempts:
            self._exec_checked("rtt stop")
            failed = False
            for cmd in (
                f'rtt setup 0x{start_addr:08X} 0x{size_len:X} "SEGGER RTT"',
                f"rtt polling_interval {poll_ms}",
                "capture {rtt start}",
            ):
                ok, out = self._exec_checked(cmd)
                if out:
                    logs.append(out)
                if not ok:
                    logs.append(f"FAILED: {cmd}")
                    failed = True
                    break
            if not failed:
                return True, poll_ms, logs
        return False, poll_ms, logs

    def scan_rtt(
        self,
        ram_start: int = 0x20000000,
        ram_size: int = 0x20000,
        polling_interval_ms: int = 0,
        keep_running: bool = False,
    ) -> Dict[str, Any]:
        """Setup/start OpenOCD RTT over a running target and return discovered up/down channels."""
        poll_ms = max(1, int(polling_interval_ms)) if polling_interval_ms > 0 else 20
        logs: List[str] = []
        # Stop any prior RTT session cleanly before re-scanning
        self._exec_checked("rtt stop")

        for cmd in (
            f'rtt setup 0x{ram_start:08X} 0x{ram_size:X} "SEGGER RTT"',
            f"rtt polling_interval {poll_ms}",
        ):
            ok, out = self._exec_checked(cmd)
            if out:
                logs.append(out)
            if not ok:
                logs.append(f"FAILED: {cmd}")
                return {
                    "found": False,
                    "cb_address": "",
                    "ram_start": f"0x{ram_start:08X}",
                    "ram_size": f"0x{ram_size:X}",
                    "polling_interval_ms": poll_ms,
                    "up_channels": [],
                    "down_channels": [],
                    "logs": logs,
                    "error": out or f"FAILED: {cmd}",
                }

        ok_start, out_start = self._exec_checked("capture {rtt start}")
        if out_start:
            logs.append(out_start)
        if not ok_start:
            return {
                "found": False,
                "cb_address": "",
                "ram_start": f"0x{ram_start:08X}",
                "ram_size": f"0x{ram_size:X}",
                "polling_interval_ms": poll_ms,
                "up_channels": [],
                "down_channels": [],
                "logs": logs,
                "error": out_start or "RTT control block not found.",
            }

        cb_match = _HEX_ADDR_RE.search(out_start)
        cb_addr = cb_match.group(0) if cb_match else ""

        ok_ch, out_ch = self._exec_checked("capture {rtt channels}")
        if out_ch:
            logs.append(out_ch)
        if not keep_running:
            self.stop_rtt()
        if not ok_ch:
            return {
                "found": False,
                "cb_address": cb_addr,
                "ram_start": f"0x{ram_start:08X}",
                "ram_size": f"0x{ram_size:X}",
                "polling_interval_ms": poll_ms,
                "up_channels": [],
                "down_channels": [],
                "logs": logs,
                "error": out_ch or "Failed to query RTT channels.",
            }

        up_channels, down_channels = _parse_rtt_channels(out_ch)
        return {
            "found": bool(up_channels),
            "cb_address": cb_addr,
            "ram_start": f"0x{ram_start:08X}",
            "ram_size": f"0x{ram_size:X}",
            "polling_interval_ms": poll_ms,
            "up_channels": up_channels,
            "down_channels": down_channels,
            "logs": logs,
        }

    def start_rtt_server(self, port: int, channel: int) -> Tuple[bool, str]:
        """Bind/rebind an OpenOCD RTT TCP server on `port` for `channel`."""
        self._exec_checked(f"rtt server stop {int(port)}")
        ok, out = self._exec_checked(f"rtt server start {int(port)} {int(channel)}")
        return ok, out

    def stop_rtt_server(self, port: int) -> Tuple[bool, str]:
        """Stop an OpenOCD RTT TCP server on `port`."""
        return self._exec_checked(f"rtt server stop {int(port)}")

    def configure_rtt(
        self,
        ram_start: int = 0x20000000,
        ram_size: int = 0x20000,
        rtt_port: int = 9090,
        channel: int = 0,
        polling_interval_ms: int = 2,
    ) -> Tuple[bool, List[str]]:
        """Configure and start OpenOCD RTT server with low-latency polling interval."""
        logs: List[str] = []
        poll_ms = max(1, int(polling_interval_ms))
        self._exec_checked("rtt stop")
        self._exec_checked(f"rtt server stop {int(rtt_port)}")
        cmds = [
            f'rtt setup 0x{ram_start:08X} 0x{ram_size:X} "SEGGER RTT"',
            f"rtt polling_interval {poll_ms}",
            "rtt start",
            f"rtt server start {int(rtt_port)} {int(channel)}",
        ]
        all_ok = True
        for c in cmds:
            ok, out = self._exec_checked(c)
            if out:
                logs.append(out)
            if not ok:
                all_ok = False
                logs.append(f"FAILED: {c}")
                break
        return all_ok, logs
