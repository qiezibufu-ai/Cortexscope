"""Abstract interfaces for hardware debuggers and high-speed telemetry streams."""

from __future__ import annotations

import abc
import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Tuple

from backend.memory_packer import MemoryBlock, MemoryPacker


@dataclass
class DebuggerCapabilities:
    live_write: bool = True
    rtt: bool = False
    registers: bool = False

    def to_dict(self) -> Dict[str, bool]:
        return {
            "live_write": self.live_write,
            "rtt": self.rtt,
            "registers": self.registers,
        }


class BaseDebuggerClient(abc.ABC):
    """Unified non-intrusive target memory read/write interface."""

    def __init__(self, name: str, capabilities: DebuggerCapabilities | None = None):
        self.name = name
        self.connected = False
        self.capabilities = capabilities or DebuggerCapabilities()
        self.last_error: str = ""

    @abc.abstractmethod
    def connect(self) -> bool:
        """Open connection to target debugger interface."""

    @abc.abstractmethod
    def close(self) -> None:
        """Close connection and release resources."""

    @abc.abstractmethod
    def read_memory(self, address: int, length: int) -> bytes:
        """Read `length` raw little-endian bytes starting at `address`."""

    @abc.abstractmethod
    def write_memory(self, address: int, data: bytes) -> bool:
        """Write raw little-endian bytes to `address`."""

    def read_registers(self) -> Dict[str, str]:
        """Read CPU core registers when supported (may halt briefly on some probes)."""
        return {}

    def get_target_state(self) -> str:
        """Return target state ('running', 'halted', 'reset', or '')."""
        return ""

    def read_memory_blocks(
        self,
        blocks: List[MemoryBlock],
        channel_count: int,
    ) -> List[Tuple[float, int]]:
        """Execute batched memory reads and return list of (value, raw_bits) indexed by watch order."""
        row: List[Tuple[float, int]] = [(math.nan, 0) for _ in range(channel_count)]
        for block in blocks:
            raw = self.read_memory(block.start_address, block.length)
            if len(raw) < block.length:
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


class BaseStreamSource(abc.ABC):
    """High-speed continuous telemetry stream source (RTT, UART/USB-CDC, Mock FOC)."""

    def __init__(self, name: str):
        self.name = name
        self.running = False
        self.last_error = ""

    @abc.abstractmethod
    def start(
        self,
        on_sample: Callable[[float, List[float]], None],
        on_text: Callable[[str], None] | None = None,
    ) -> bool:
        """Start streaming telemetry asynchronously on a background thread."""

    @abc.abstractmethod
    def stop(self) -> None:
        """Stop streaming and close underlying transport."""
