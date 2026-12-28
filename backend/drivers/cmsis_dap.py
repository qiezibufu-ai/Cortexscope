"""Cross-platform native CMSIS-DAP v2 (libusb-1.0 / WinUSB Bulk) SWD & RTT driver."""

from __future__ import annotations

import ctypes
import ctypes.util
import math
import os
import struct
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.memory_packer import MemoryBlock, MemoryPacker

from .base import BaseDebuggerClient, DebuggerCapabilities

# USB constants
_USB_CLASS_VENDOR = 0xFF
_USB_TRANSFER_TYPE_BULK = 2
_LIBUSB_TRANSFER_COMPLETED = 0
_LIBUSB_TRANSFER_NO_DEVICE = 4

_LIBUSB_ERROR_IO = -1
_LIBUSB_ERROR_ACCESS = -3
_LIBUSB_ERROR_NO_DEVICE = -4
_LIBUSB_ERROR_NOT_FOUND = -5
_LIBUSB_ERROR_BUSY = -6
_LIBUSB_ERROR_PIPE = -9
_LIBUSB_ERROR_NOT_SUPPORTED = -12

_SPEED_MAP = {
    0: "UNKNOWN",
    1: "LOW (1.5M)",
    2: "FULL (12M)",
    3: "HIGH (480M)",
    4: "SUPER (5G)",
    5: "SUPER_PLUS (10G)",
}

_PROBE_KEYWORDS = (
    "cmsis-dap",
    "daplink",
    "hslink",
    "cherrydap",
    "debugprobe",
    "wch-link",
)

# ARM CoreSight Debug Registers
_DHCSR_ADDR = 0xE000EDF0
_DCRSR_ADDR = 0xE000EDF4
_DCRDR_ADDR = 0xE000EDF8
_AIRCR_ADDR = 0xE000ED0C
_CPUID_ADDR = 0xE000ED00

_DBGKEY = 0xA05F0000
_C_DEBUGEN = 0x00000001
_S_REGRDY = 0x00010000
_S_HALT = 0x00020000
_AIRCR_SYSRESETREQ = 0x05FA0004

_CORTEX_M_REG_NAMES = (
    "R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7",
    "R8", "R9", "R10", "R11", "R12", "SP", "LR", "PC", "xPSR",
)

_RTT_MAGIC = b"SEGGER RTT\x00\x00\x00\x00\x00\x00"
_LIBUSB_TRANSFER_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p)


class LibusbTransfer(ctypes.Structure):
    _fields_ = [
        ("dev_handle", ctypes.c_void_p),
        ("flags", ctypes.c_uint8),
        ("endpoint", ctypes.c_uint8),
        ("type", ctypes.c_uint8),
        ("timeout", ctypes.c_uint32),
        ("status", ctypes.c_int),
        ("length", ctypes.c_int),
        ("actual_length", ctypes.c_int),
        ("callback", _LIBUSB_TRANSFER_CB),
        ("user_data", ctypes.c_void_p),
        ("buffer", ctypes.c_void_p),
        ("num_iso_packets", ctypes.c_int),
    ]


class Timeval(ctypes.Structure):
    _fields_ = [
        ("tv_sec", ctypes.c_long),
        ("tv_usec", ctypes.c_long),
    ]


class DevDesc(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bcdUSB", ctypes.c_uint16),
        ("bDeviceClass", ctypes.c_uint8),
        ("bDeviceSubClass", ctypes.c_uint8),
        ("bDeviceProtocol", ctypes.c_uint8),
        ("bMaxPacketSize0", ctypes.c_uint8),
        ("idVendor", ctypes.c_uint16),
        ("idProduct", ctypes.c_uint16),
        ("bcdDevice", ctypes.c_uint16),
        ("iManufacturer", ctypes.c_uint8),
        ("iProduct", ctypes.c_uint8),
        ("iSerialNumber", ctypes.c_uint8),
        ("bNumConfigurations", ctypes.c_uint8),
    ]


class EpDesc(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bEndpointAddress", ctypes.c_uint8),
        ("bmAttributes", ctypes.c_uint8),
        ("wMaxPacketSize", ctypes.c_uint16),
        ("bInterval", ctypes.c_uint8),
        ("bRefresh", ctypes.c_uint8),
        ("bSynchAddress", ctypes.c_uint8),
        ("extra", ctypes.c_void_p),
        ("extra_length", ctypes.c_int),
    ]


class IfDesc(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bInterfaceNumber", ctypes.c_uint8),
        ("bAlternateSetting", ctypes.c_uint8),
        ("bNumEndpoints", ctypes.c_uint8),
        ("bInterfaceClass", ctypes.c_uint8),
        ("bInterfaceSubClass", ctypes.c_uint8),
        ("bInterfaceProtocol", ctypes.c_uint8),
        ("iInterface", ctypes.c_uint8),
        ("endpoint", ctypes.POINTER(EpDesc)),
        ("extra", ctypes.c_void_p),
        ("extra_length", ctypes.c_int),
    ]


class Interface(ctypes.Structure):
    _fields_ = [
        ("altsetting", ctypes.POINTER(IfDesc)),
        ("num_altsetting", ctypes.c_int),
    ]


class CfgDesc(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("wTotalLength", ctypes.c_uint16),
        ("bNumInterfaces", ctypes.c_uint8),
        ("bConfigurationValue", ctypes.c_uint8),
        ("iConfiguration", ctypes.c_uint8),
        ("bmAttributes", ctypes.c_uint8),
        ("MaxPower", ctypes.c_uint8),
        ("interface", ctypes.POINTER(Interface)),
        ("extra", ctypes.c_void_p),
        ("extra_length", ctypes.c_int),
    ]


def discover_libusb() -> Optional[str]:
    """Locate libusb-1.0 shared library across Windows, Linux, and macOS."""
    env_override = os.environ.get("CORTEXSCOPE_LIBUSB_PATH", "").strip()
    if env_override and os.path.isfile(env_override):
        return env_override

    if os.name == "nt":
        candidates: List[str] = []
        try:
            from backend.openocd_launcher import discover_openocd_with_source

            ocd_path, _src = discover_openocd_with_source()
            if ocd_path:
                candidates.append(os.path.join(os.path.dirname(ocd_path), "libusb-1.0.dll"))
        except Exception:
            pass

        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(os.path.join(meipass, "openocd", "bin", "libusb-1.0.dll"))
            candidates.append(os.path.join(meipass, "libusb-1.0.dll"))
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.append(os.path.join(exe_dir, "openocd", "bin", "libusb-1.0.dll"))
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidates.append(os.path.join(repo_root, "dist", "CortexScope", "openocd", "bin", "libusb-1.0.dll"))
        candidates.append(os.path.join(repo_root, "openocd", "bin", "libusb-1.0.dll"))

        for cand in candidates:
            if cand and os.path.isfile(cand):
                return cand
        found = ctypes.util.find_library("libusb-1.0")
        return found

    if sys.platform == "darwin":
        found = ctypes.util.find_library("usb-1.0")
        if found:
            return found
        for cand in ("/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib", "libusb-1.0.dylib"):
            if os.path.isfile(cand):
                return cand
        return None

    # Linux: prefer bundled libusb next to OpenOCD, then ctypes.util, multi-arch paths, and bare soname dlopen
    linux_candidates: List[str] = []
    try:
        from backend.openocd_launcher import discover_openocd_with_source

        ocd_path, _src = discover_openocd_with_source()
        if ocd_path:
            ocd_root = os.path.dirname(os.path.dirname(ocd_path))
            linux_candidates.append(os.path.join(ocd_root, "libexec", "libusb-1.0.so.0"))
            linux_candidates.append(os.path.join(ocd_root, "lib", "libusb-1.0.so.0"))
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        linux_candidates.append(os.path.join(meipass, "openocd", "libexec", "libusb-1.0.so.0"))
        linux_candidates.append(os.path.join(meipass, "openocd", "lib", "libusb-1.0.so.0"))
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    linux_candidates.append(os.path.join(exe_dir, "openocd", "libexec", "libusb-1.0.so.0"))
    linux_candidates.append(os.path.join(exe_dir, "openocd", "lib", "libusb-1.0.so.0"))
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    linux_candidates.append(os.path.join(repo_root, "openocd", "libexec", "libusb-1.0.so.0"))
    linux_candidates.append(os.path.join(repo_root, "openocd", "lib", "libusb-1.0.so.0"))
    for cand in linux_candidates:
        if cand and os.path.isfile(cand):
            return cand

    found = ctypes.util.find_library("usb-1.0")
    if found:
        return found
    for cand in (
        "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
        "/lib/x86_64-linux-gnu/libusb-1.0.so.0",
        "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
        "/lib/aarch64-linux-gnu/libusb-1.0.so.0",
        "/usr/lib64/libusb-1.0.so.0",
        "/usr/lib/libusb-1.0.so.0",
    ):
        if os.path.isfile(cand):
            return cand
    for soname in ("libusb-1.0.so.0", "libusb-1.0.so"):
        try:
            ctypes.CDLL(soname)
            return soname
        except OSError:
            continue
    return None


def _configure_libusb(lib: Any) -> Any:
    if not isinstance(lib, ctypes.CDLL):
        return lib
    lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_init.restype = ctypes.c_int
    lib.libusb_exit.argtypes = [ctypes.c_void_p]
    lib.libusb_exit.restype = None
    lib.libusb_get_device_list.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))]
    lib.libusb_get_device_list.restype = ctypes.c_ssize_t
    lib.libusb_free_device_list.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
    lib.libusb_free_device_list.restype = None
    lib.libusb_get_device_descriptor.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.libusb_get_device_descriptor.restype = ctypes.c_int
    lib.libusb_get_active_config_descriptor.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(CfgDesc))]
    lib.libusb_get_active_config_descriptor.restype = ctypes.c_int
    lib.libusb_free_config_descriptor.argtypes = [ctypes.POINTER(CfgDesc)]
    lib.libusb_free_config_descriptor.restype = None
    lib.libusb_get_device_speed.argtypes = [ctypes.c_void_p]
    lib.libusb_get_device_speed.restype = ctypes.c_int
    lib.libusb_get_string_descriptor_ascii.argtypes = [ctypes.c_void_p, ctypes.c_uint8, ctypes.c_char_p, ctypes.c_int]
    lib.libusb_get_string_descriptor_ascii.restype = ctypes.c_int
    lib.libusb_open.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_open.restype = ctypes.c_int
    lib.libusb_close.argtypes = [ctypes.c_void_p]
    lib.libusb_close.restype = None
    lib.libusb_claim_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_claim_interface.restype = ctypes.c_int
    lib.libusb_release_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.libusb_release_interface.restype = ctypes.c_int
    if hasattr(lib, "libusb_set_auto_detach_kernel_driver"):
        lib.libusb_set_auto_detach_kernel_driver.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_set_auto_detach_kernel_driver.restype = ctypes.c_int
    lib.libusb_bulk_transfer.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint8,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_uint,
    ]
    lib.libusb_bulk_transfer.restype = ctypes.c_int
    lib.libusb_alloc_transfer.argtypes = [ctypes.c_int]
    lib.libusb_alloc_transfer.restype = ctypes.POINTER(LibusbTransfer)
    lib.libusb_free_transfer.argtypes = [ctypes.POINTER(LibusbTransfer)]
    lib.libusb_free_transfer.restype = None
    lib.libusb_submit_transfer.argtypes = [ctypes.POINTER(LibusbTransfer)]
    lib.libusb_submit_transfer.restype = ctypes.c_int
    lib.libusb_cancel_transfer.argtypes = [ctypes.POINTER(LibusbTransfer)]
    lib.libusb_cancel_transfer.restype = ctypes.c_int
    lib.libusb_handle_events_timeout_completed.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(Timeval),
        ctypes.POINTER(ctypes.c_int),
    ]
    lib.libusb_handle_events_timeout_completed.restype = ctypes.c_int
    return lib


def _read_usb_str(lib: Any, handle: Any, idx: int) -> str:
    if not idx:
        return ""
    buf = ctypes.create_string_buffer(256)
    n = int(lib.libusb_get_string_descriptor_ascii(handle, idx, buf, len(buf)))
    if n <= 0:
        return ""
    return buf.raw[:n].decode("ascii", errors="ignore").strip()


def _format_open_error(rc: int) -> str:
    if rc == _LIBUSB_ERROR_ACCESS:
        if os.name == "nt":
            return f"USB 访问被拒绝 (rc={rc})：请确认没有其他程序（如 OpenOCD / Keil / 串口工具）占用探针，且 WinUSB 驱动正常。"
        return f"USB 权限不足 (rc={rc})：Linux 请配置 udev 规则（MODE=\"0660\", GROUP=\"plugdev\"）并重新插拔探针。"
    if rc == _LIBUSB_ERROR_BUSY:
        return f"USB 接口被占用 (rc={rc})：请先停止 OpenOCD 或断开其他调试器会话。"
    if rc == _LIBUSB_ERROR_NO_DEVICE:
        return f"探针已断开 (rc={rc})。"
    return f"libusb 错误 (rc={rc})。"


def list_cmsis_dap_v2_probes(
    lib_path: Optional[str] = None,
    lib_override: Any = None,
) -> List[Dict[str, Any]]:
    """Enumerate connected CMSIS-DAP v2 (WinUSB / Bulk) debug probes via libusb-1.0."""
    if lib_override is not None:
        lib = _configure_libusb(lib_override)
    else:
        path = lib_path if lib_path else (discover_libusb() or "")
        if not path:
            return []
        try:
            lib = _configure_libusb(ctypes.CDLL(path))
        except OSError:
            return []

    ctx = ctypes.c_void_p()
    try:
        if int(lib.libusb_init(ctypes.byref(ctx))) != 0:
            return []
    except Exception:
        return []

    probes: List[Dict[str, Any]] = []
    devs = ctypes.POINTER(ctypes.c_void_p)()
    try:
        cnt = int(lib.libusb_get_device_list(ctx, ctypes.byref(devs)))
        if cnt < 0:
            return []
        try:
            for i in range(cnt):
                dev = devs[i]
                dd = DevDesc()
                if int(lib.libusb_get_device_descriptor(dev, ctypes.byref(dd))) != 0:
                    continue
                cfg_p = ctypes.POINTER(CfgDesc)()
                if int(lib.libusb_get_active_config_descriptor(dev, ctypes.byref(cfg_p))) != 0:
                    continue
                vendor_bulk_ifaces: List[Tuple[int, int, int, int, int]] = []
                try:
                    cfg = cfg_p.contents
                    for j in range(cfg.bNumInterfaces):
                        ifc_entry = cfg.interface[j]
                        if ifc_entry.num_altsetting <= 0:
                            continue
                        ifc = ifc_entry.altsetting[0]
                        if ifc.bInterfaceClass != _USB_CLASS_VENDOR:
                            continue
                        ep_out = -1
                        ep_in = -1
                        mps = 64
                        for k in range(ifc.bNumEndpoints):
                            ep = ifc.endpoint[k]
                            if (ep.bmAttributes & 0x03) != _USB_TRANSFER_TYPE_BULK:
                                continue
                            if ep.bEndpointAddress & 0x80:
                                ep_in = ep.bEndpointAddress
                                mps = int(ep.wMaxPacketSize or 64)
                            else:
                                ep_out = ep.bEndpointAddress
                        if ep_out >= 0 and ep_in >= 0:
                            vendor_bulk_ifaces.append(
                                (int(ifc.bInterfaceNumber), ep_out, ep_in, mps, int(ifc.iInterface))
                            )
                finally:
                    lib.libusb_free_config_descriptor(cfg_p)

                if not vendor_bulk_ifaces:
                    continue

                handle = ctypes.c_void_p()
                if int(lib.libusb_open(dev, ctypes.byref(handle))) != 0:
                    continue
                try:
                    product = _read_usb_str(lib, handle, int(dd.iProduct))
                    serial = _read_usb_str(lib, handle, int(dd.iSerialNumber))
                    spd = int(lib.libusb_get_device_speed(dev))
                    prod_low = product.lower()
                    for if_num, ep_out, ep_in, mps, i_iface in vendor_bulk_ifaces:
                        iface_name = _read_usb_str(lib, handle, i_iface)
                        if_low = iface_name.lower()
                        if "cmsis-dap" not in if_low and not any(kw in prod_low for kw in _PROBE_KEYWORDS):
                            continue
                        vid = int(dd.idVendor)
                        pid = int(dd.idProduct)
                        selector = f"{vid:04X}:{pid:04X}:{serial}" if serial else f"{vid:04X}:{pid:04X}"
                        probes.append({
                            "vid": vid,
                            "pid": pid,
                            "serial": serial,
                            "product": product or f"CMSIS-DAP ({vid:04X}:{pid:04X})",
                            "interface_name": iface_name,
                            "interface_num": if_num,
                            "ep_out": ep_out,
                            "ep_in": ep_in,
                            "max_packet_size": mps,
                            "usb_speed": _SPEED_MAP.get(spd, "UNKNOWN"),
                            "selector": selector,
                        })
                        break
                finally:
                    lib.libusb_close(handle)
        finally:
            lib.libusb_free_device_list(devs, 1)
    except Exception:
        return probes
    finally:
        try:
            lib.libusb_exit(ctx)
        except Exception:
            pass
    return probes


class CMSISDAPv2Client(BaseDebuggerClient):
    """High-speed native CMSIS-DAP v2 SWD client using async libusb-1.0 Bulk pipelining."""

    def __init__(
        self,
        device: str = "",
        speed_khz: int = 12000,
        lib_path: str = "",
        lib_override: Any = None,
        probe_override: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            "CMSIS-DAP v2",
            DebuggerCapabilities(live_write=True, rtt=True, registers=True),
        )
        self.device = str(device or "").strip()
        self.speed_khz = max(100, int(speed_khz or 12000))
        self.lib_path = lib_path
        self._lib_override = lib_override
        self._probe_override = probe_override

        self._lib: Any = None
        self._ctx: Any = ctypes.c_void_p()
        self._handle: Any = ctypes.c_void_p()
        self._claimed = False
        self._swd_connected = False

        self.if_num = 0
        self.ep_out = 0x01
        self.ep_in = 0x81
        self.pkt_size = 64
        self.pkt_cnt = 1
        self.max_block_words = 15
        self.pipeline_depth = 1
        self.product_name = "CMSIS-DAP v2"
        self.serial_number = ""
        self.fw_ver = ""
        self.usb_speed = "UNKNOWN"

        self._csw_32 = 0x23000012
        self._csw_16 = 0x23000011
        self._csw_8 = 0x23000010
        self._rtt_cb: Optional[Dict[str, Any]] = None
        self._xfer_pool: List[Dict[str, Any]] = []
        self._xfer_pool_pkt_size: int = 0
        self._sync_rx_buf: Optional[ctypes.Array] = None
        self._sync_rx_size: int = 0

    def _match_probe(self, probes: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not probes:
            return None
        want = self.device.strip().lower()
        if not want or want == "auto":
            return probes[0]
        for p in probes:
            sel = str(p.get("selector", "")).lower()
            ser = str(p.get("serial", "")).lower()
            vidpid = f"{int(p['vid']):04x}:{int(p['pid']):04x}"
            prod = str(p.get("product", "")).lower()
            if want in (sel, ser, vidpid) or want in prod or want in sel:
                return p
        return None

    def _open_probe_handle(self, probe: Dict[str, Any]) -> Tuple[bool, str]:
        devs = ctypes.POINTER(ctypes.c_void_p)()
        cnt = int(self._lib.libusb_get_device_list(self._ctx, ctypes.byref(devs)))
        if cnt < 0:
            return False, f"libusb_get_device_list failed: {cnt}"
        try:
            target_vid = int(probe["vid"])
            target_pid = int(probe["pid"])
            target_serial = str(probe.get("serial", ""))
            last_err = ""
            for i in range(cnt):
                dev = devs[i]
                dd = DevDesc()
                if int(self._lib.libusb_get_device_descriptor(dev, ctypes.byref(dd))) != 0:
                    continue
                if int(dd.idVendor) != target_vid or int(dd.idProduct) != target_pid:
                    continue
                h = ctypes.c_void_p()
                rc = int(self._lib.libusb_open(dev, ctypes.byref(h)))
                if rc != 0:
                    last_err = _format_open_error(rc)
                    continue
                ser = _read_usb_str(self._lib, h, int(dd.iSerialNumber))
                if target_serial and ser != target_serial:
                    self._lib.libusb_close(h)
                    continue
                self._handle = h
                self.if_num = int(probe["interface_num"])
                self.ep_out = int(probe["ep_out"])
                self.ep_in = int(probe["ep_in"])
                self.pkt_size = max(64, int(probe.get("max_packet_size", 64)))
                self.product_name = str(probe.get("product", "CMSIS-DAP v2"))
                self.serial_number = ser
                self.usb_speed = str(probe.get("usb_speed", "UNKNOWN"))
                if os.name != "nt" and hasattr(self._lib, "libusb_set_auto_detach_kernel_driver"):
                    rc_det = int(self._lib.libusb_set_auto_detach_kernel_driver(self._handle, 1))
                    if rc_det not in (0, _LIBUSB_ERROR_NOT_SUPPORTED):
                        pass
                rc_claim = int(self._lib.libusb_claim_interface(self._handle, self.if_num))
                if rc_claim != 0:
                    self._lib.libusb_close(self._handle)
                    self._handle = ctypes.c_void_p()
                    return False, _format_open_error(rc_claim)
                self._claimed = True
                return True, ""
            return False, last_err or f"未找到指定的 CMSIS-DAP v2 探针 ({self.device or 'auto'})。"
        finally:
            self._lib.libusb_free_device_list(devs, 1)

    def connect(self) -> bool:
        self.close()
        try:
            if self._lib_override is not None:
                lib = _configure_libusb(self._lib_override)
            else:
                path = (
                    self.lib_path.strip()
                    if self.lib_path and (os.path.isfile(self.lib_path) or os.sep not in self.lib_path)
                    else (discover_libusb() or "")
                )
                if not path:
                    self.last_error = "未找到 libusb-1.0 动态库（Windows 可随内置 OpenOCD 自动加载，Linux 请安装 libusb-1.0-0）。"
                    return False
                lib = _configure_libusb(ctypes.CDLL(path))
                self.lib_path = path

            self._lib = lib
            ctx = ctypes.c_void_p()
            rc_init = int(lib.libusb_init(ctypes.byref(ctx)))
            if rc_init != 0:
                self.last_error = f"libusb_init 失败 (rc={rc_init})"
                self.close()
                return False
            self._ctx = ctx

            if self._probe_override is not None:
                probe = dict(self._probe_override)
                self._handle = self._probe_override.get("handle", ctypes.c_void_p(1))
                self.if_num = int(probe.get("interface_num", 0))
                self.ep_out = int(probe.get("ep_out", 0x01))
                self.ep_in = int(probe.get("ep_in", 0x81))
                self.pkt_size = max(64, int(probe.get("max_packet_size", 64)))
                self.product_name = str(probe.get("product", "CMSIS-DAP v2"))
                self.serial_number = str(probe.get("serial", ""))
                self.usb_speed = str(probe.get("usb_speed", "FULL (12M)"))
                self._claimed = True
            else:
                probes = list_cmsis_dap_v2_probes(lib_path=self.lib_path or None)
                probe = self._match_probe(probes)
                if probe is None:
                    self.last_error = (
                        "未检测到 CMSIS-DAP v2 (WinUSB Bulk) 探针。"
                        "若是老式纯 HID v1 DAPLink 或 ST-Link，请切换为 OpenOCD 模式。"
                    )
                    self.close()
                    return False
                ok_open, err = self._open_probe_handle(probe)
                if not ok_open:
                    self.last_error = err
                    self.close()
                    return False

            self._probe_dap_info()
            self._init_swd()
            self.name = f"CMSIS-DAP v2 ({self.product_name}, {self.pkt_size}B)"
            self.connected = True
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc) or f"CMSIS-DAP v2 连接失败: {type(exc).__name__}"
            self.close()
            return False

    def _free_xfer_pool(self) -> None:
        pool = self._xfer_pool
        self._xfer_pool = []
        self._xfer_pool_pkt_size = 0
        if not pool or self._lib is None:
            return
        for slot in pool:
            for key in ("tx_xfer", "rx_xfer"):
                xfer = slot.get(key)
                if xfer:
                    try:
                        self._lib.libusb_free_transfer(xfer)
                    except Exception:
                        pass

    def _ensure_xfer_pool(self, depth: int) -> List[Dict[str, Any]]:
        if self._xfer_pool_pkt_size != self.pkt_size:
            self._free_xfer_pool()
        while len(self._xfer_pool) < depth:
            rx_buf = ctypes.create_string_buffer(self.pkt_size)
            tx_buf = ctypes.create_string_buffer(self.pkt_size)
            rx_ptr = ctypes.cast(rx_buf, ctypes.c_void_p)
            tx_ptr = ctypes.cast(tx_buf, ctypes.c_void_p)
            rx_xfer = self._lib.libusb_alloc_transfer(0)
            if not rx_xfer:
                raise RuntimeError("libusb_alloc_transfer(IN) failed")
            tx_xfer = self._lib.libusb_alloc_transfer(0)
            if not tx_xfer:
                self._lib.libusb_free_transfer(rx_xfer)
                raise RuntimeError("libusb_alloc_transfer(OUT) failed")
            slot: Dict[str, Any] = {
                "rx_buf": rx_buf,
                "tx_buf": tx_buf,
                "rx_ptr": rx_ptr,
                "tx_ptr": tx_ptr,
                "rx_xfer": rx_xfer,
                "tx_xfer": tx_xfer,
                "in_done": False,
                "in_status": 0,
                "in_actual": 0,
                "out_done": False,
                "out_status": 0,
            }

            def _on_in(tp: Any, _s: Dict[str, Any] = slot) -> None:
                t = ctypes.cast(tp, ctypes.POINTER(LibusbTransfer)).contents
                _s["in_status"] = t.status
                _s["in_actual"] = t.actual_length
                _s["in_done"] = True

            def _on_out(tp: Any, _s: Dict[str, Any] = slot) -> None:
                t = ctypes.cast(tp, ctypes.POINTER(LibusbTransfer)).contents
                _s["out_status"] = t.status
                _s["out_done"] = True

            cb_in = _LIBUSB_TRANSFER_CB(_on_in)
            cb_out = _LIBUSB_TRANSFER_CB(_on_out)
            slot["cb_in"] = cb_in
            slot["cb_out"] = cb_out

            rc = rx_xfer.contents
            rc.dev_handle = self._handle
            rc.flags = 0
            rc.endpoint = self.ep_in
            rc.type = _USB_TRANSFER_TYPE_BULK
            rc.callback = cb_in
            rc.user_data = None
            rc.buffer = rx_ptr
            rc.num_iso_packets = 0

            tc = tx_xfer.contents
            tc.dev_handle = self._handle
            tc.flags = 0
            tc.endpoint = self.ep_out
            tc.type = _USB_TRANSFER_TYPE_BULK
            tc.callback = cb_out
            tc.user_data = None
            tc.buffer = tx_ptr
            tc.num_iso_packets = 0

            self._xfer_pool.append(slot)
        self._xfer_pool_pkt_size = self.pkt_size
        return self._xfer_pool

    def close(self) -> None:
        if self._swd_connected and self._handle and self._lib is not None:
            try:
                self._sync_cmd(bytes([0x03]), timeout_ms=200)  # DAP_Disconnect
            except Exception:
                pass
        self._swd_connected = False
        self._free_xfer_pool()
        self._sync_rx_buf = None
        self._sync_rx_size = 0
        if self._claimed and self._handle and self._lib is not None and self._probe_override is None:
            try:
                self._lib.libusb_release_interface(self._handle, self.if_num)
            except Exception:
                pass
        self._claimed = False
        if self._handle and self._lib is not None and self._probe_override is None:
            try:
                self._lib.libusb_close(self._handle)
            except Exception:
                pass
        self._handle = ctypes.c_void_p()
        if self._ctx and self._lib is not None:
            try:
                self._lib.libusb_exit(self._ctx)
            except Exception:
                pass
        self._ctx = ctypes.c_void_p()
        self._rtt_cb = None
        self.connected = False

    def _handle_usb_error(self, rc: int) -> None:
        if rc in (_LIBUSB_ERROR_NO_DEVICE, _LIBUSB_ERROR_IO, _LIBUSB_ERROR_PIPE):
            self.connected = False

    def _sync_cmd(self, payload: bytes, timeout_ms: int = 500) -> bytes:
        tx_buf = ctypes.create_string_buffer(payload, len(payload))
        if self._sync_rx_buf is None or self._sync_rx_size != self.pkt_size:
            self._sync_rx_buf = ctypes.create_string_buffer(self.pkt_size)
            self._sync_rx_size = self.pkt_size
        rx_buf = self._sync_rx_buf
        transferred = ctypes.c_int(0)
        rc = int(self._lib.libusb_bulk_transfer(
            self._handle, self.ep_out, tx_buf, len(payload), ctypes.byref(transferred), timeout_ms
        ))
        if rc != 0:
            self._handle_usb_error(rc)
            raise RuntimeError(f"CMSIS-DAP bulk OUT failed rc={rc} cmd=0x{payload[0]:02X}")
        rc = int(self._lib.libusb_bulk_transfer(
            self._handle, self.ep_in, rx_buf, self.pkt_size, ctypes.byref(transferred), timeout_ms
        ))
        if rc != 0:
            self._handle_usb_error(rc)
            raise RuntimeError(f"CMSIS-DAP bulk IN failed rc={rc} cmd=0x{payload[0]:02X}")
        return rx_buf.raw[: transferred.value]

    def _dap_info(self, info_id: int) -> bytes:
        r = self._sync_cmd(bytes([0x00, info_id]))
        if len(r) < 2 or r[0] != 0x00:
            return b""
        return r[2 : 2 + r[1]]

    def _probe_dap_info(self) -> None:
        fw_raw = self._dap_info(0x04)
        self.fw_ver = fw_raw.rstrip(b"\x00").decode("ascii", errors="replace")
        cnt_raw = self._dap_info(0xFE)
        sz_raw = self._dap_info(0xFF)
        self.pkt_cnt = int(cnt_raw[0]) if cnt_raw else 1
        if len(sz_raw) >= 2:
            self.pkt_size = max(64, int(struct.unpack("<H", sz_raw[:2])[0]))
        self.max_block_words = max(1, (self.pkt_size - 4) // 4)
        self.pipeline_depth = max(1, min(16, max(1, self.pkt_cnt - 2)))

    def _clear_abort(self) -> None:
        try:
            self._sync_cmd(bytes([0x05, 0, 1, 0x00]) + struct.pack("<I", 0x1E))
        except Exception:
            pass

    def _swd_transfer(self, cmd: bytes) -> bytes:
        r = self._sync_cmd(cmd)
        if len(r) < 3 or r[0] != 0x05:
            raise RuntimeError(f"Bad DAP_Transfer response: {r.hex()}")
        ack = r[2] & 0x07
        if ack != 0x01:
            self._clear_abort()
            raise RuntimeError(f"SWD ACK={ack} (resp={r.hex()})")
        return r

    def _powerup_dp(self) -> int:
        # JTAG-to-SWD line reset sequence
        for seq in (
            bytes([0x12, 56]) + b"\xFF" * 7,
            bytes([0x12, 16, 0x9E, 0xE7]),
            bytes([0x12, 56]) + b"\xFF" * 7,
            bytes([0x12, 8, 0x00]),
        ):
            r = self._sync_cmd(seq)
            if len(r) < 2 or r[1] != 0x00:
                raise RuntimeError(f"DAP_SWJ_Sequence 失败: {r.hex()}")
        r_id = self._swd_transfer(bytes([0x05, 0, 1, 0x02]))
        dp_id = struct.unpack("<I", r_id[3:7])[0]
        self._swd_transfer(bytes([0x05, 0, 1, 0x00]) + struct.pack("<I", 0x1E))
        self._swd_transfer(bytes([0x05, 0, 1, 0x04]) + struct.pack("<I", 0x50000000))
        ctrl = 0
        for _ in range(50):
            rc = self._swd_transfer(bytes([0x05, 0, 1, 0x06]))
            ctrl = struct.unpack("<I", rc[3:7])[0]
            if (ctrl & 0xA0000000) == 0xA0000000:
                break
            time.sleep(0.002)
        if (ctrl & 0xA0000000) != 0xA0000000:
            raise RuntimeError(f"DP 上电超时 (CTRL/STAT=0x{ctrl:08X})")
        self._swd_transfer(bytes([0x05, 0, 1, 0x08]) + struct.pack("<I", 0x00000000))
        return dp_id

    def _init_swd(self) -> None:
        r = self._sync_cmd(bytes([0x02, 0x01]))  # DAP_Connect(SWD)
        if len(r) < 2 or r[1] != 0x01:
            raise RuntimeError(f"DAP_Connect(SWD) 失败: {r.hex()}")
        self._swd_connected = True
        r = self._sync_cmd(bytes([0x11]) + struct.pack("<I", self.speed_khz * 1000))
        if len(r) < 2 or r[1] != 0x00:
            raise RuntimeError(f"DAP_SWJ_Clock({self.speed_khz} kHz) 失败: {r.hex()}")
        r = self._sync_cmd(bytes([0x04, 0, 80, 0, 0, 0]))  # DAP_TransferConfigure
        if len(r) < 2 or r[1] != 0x00:
            raise RuntimeError(f"DAP_TransferConfigure 失败: {r.hex()}")
        r = self._sync_cmd(bytes([0x13, 0x00]))  # DAP_SWD_Configure
        if len(r) < 2 or r[1] != 0x00:
            raise RuntimeError(f"DAP_SWD_Configure 失败: {r.hex()}")

        self._powerup_dp()
        # Preserve upper control/protection bits from target AP.CSW reset state
        orig_csw = 0
        try:
            rcsw = self._swd_transfer(bytes([0x05, 0, 1, 0x03]))
            orig_csw = struct.unpack("<I", rcsw[3:7])[0]
        except Exception:
            orig_csw = 0
        base_csw = (orig_csw & 0xFFFFF000) if (orig_csw & 0xFF000000) else 0x23000000
        self._csw_32 = base_csw | 0x12
        self._csw_16 = base_csw | 0x11
        self._csw_8 = base_csw | 0x10
        self._write_csw(self._csw_32)
        # Verify target responds cleanly via standard Cortex-M CPUID register
        _ = self._read_u32_raw(_CPUID_ADDR)

    def _write_csw(self, csw: int) -> None:
        self._swd_transfer(bytes([0x05, 0, 1, 0x01]) + struct.pack("<I", csw & 0xFFFFFFFF))

    def _read_u32_raw(self, address: int) -> int:
        cmd = bytes([0x05, 0, 2, 0x05]) + struct.pack("<I", address & 0xFFFFFFFF) + bytes([0x0F])
        r = self._swd_transfer(cmd)
        return struct.unpack("<I", r[3:7])[0]

    def _write_u32_raw(self, address: int, value: int) -> None:
        cmd = (
            bytes([0x05, 0, 2, 0x05])
            + struct.pack("<I", address & 0xFFFFFFFF)
            + bytes([0x0D])
            + struct.pack("<I", value & 0xFFFFFFFF)
        )
        self._swd_transfer(cmd)

    def pipeline_exchange(
        self,
        commands: List[bytes],
        depth: Optional[int] = None,
        timeout_ms: int = 1000,
    ) -> List[bytes]:
        total = len(commands)
        if total == 0:
            return []
        d_req = self.pipeline_depth if depth is None else depth
        eff_depth = max(1, min(int(d_req), self.pipeline_depth, total))
        if eff_depth == 1:
            return [self._sync_cmd(cmd, timeout_ms=timeout_ms) for cmd in commands]

        pool = self._ensure_xfer_pool(eff_depth)
        responses: List[Optional[bytes]] = [None] * total
        in_flight: List[Dict[str, Any]] = []
        tv = Timeval(0, 20000)

        def submit_pair(idx: int) -> None:
            slot = pool[idx % eff_depth]
            tx_data = commands[idx]
            n_tx = len(tx_data)
            if n_tx > self.pkt_size:
                raise ValueError(f"CMSIS-DAP command length {n_tx} exceeds packet size {self.pkt_size}")
            ctypes.memmove(slot["tx_ptr"], tx_data, n_tx)
            slot["in_done"] = False
            slot["out_done"] = False
            slot["in_status"] = 0
            slot["in_actual"] = 0
            slot["out_status"] = 0

            rx_xfer = slot["rx_xfer"]
            rc_s = rx_xfer.contents
            rc_s.dev_handle = self._handle
            rc_s.endpoint = self.ep_in
            rc_s.timeout = timeout_ms
            rc_s.status = 0
            rc_s.actual_length = 0
            rc_s.length = self.pkt_size

            tx_xfer = slot["tx_xfer"]
            tc_s = tx_xfer.contents
            tc_s.dev_handle = self._handle
            tc_s.endpoint = self.ep_out
            tc_s.timeout = timeout_ms
            tc_s.status = 0
            tc_s.actual_length = 0
            tc_s.length = n_tx

            in_flight.append(slot)
            rc_in = int(self._lib.libusb_submit_transfer(rx_xfer))
            if rc_in != 0:
                slot["in_done"] = True
                slot["out_done"] = True
                in_flight.pop()
                self._handle_usb_error(rc_in)
                raise RuntimeError(f"submit IN[{idx}] failed rc={rc_in}")
            rc_out = int(self._lib.libusb_submit_transfer(tx_xfer))
            if rc_out != 0:
                slot["out_done"] = True
                self._lib.libusb_cancel_transfer(rx_xfer)
                self._handle_usb_error(rc_out)
                raise RuntimeError(f"submit OUT[{idx}] failed rc={rc_out}")

        next_submit = 0
        next_retire = 0
        deadline = time.monotonic() + (timeout_ms / 1000.0) * 3.0 + 1.0
        try:
            while next_submit < eff_depth:
                submit_pair(next_submit)
                next_submit += 1

            while next_retire < total:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"CMSIS-DAP pipeline timeout at {next_retire}/{total}")
                rc = int(self._lib.libusb_handle_events_timeout_completed(self._ctx, ctypes.byref(tv), None))
                if rc < 0:
                    self._handle_usb_error(rc)
                    raise RuntimeError(f"libusb_handle_events failed rc={rc}")
                while next_retire < total:
                    slot = pool[next_retire % eff_depth]
                    if not (slot["in_done"] and slot["out_done"]):
                        break
                    if slot["out_status"] != _LIBUSB_TRANSFER_COMPLETED:
                        if slot["out_status"] == _LIBUSB_TRANSFER_NO_DEVICE:
                            self.connected = False
                        raise RuntimeError(f"OUT[{next_retire}] transfer status={slot['out_status']}")
                    if slot["in_status"] != _LIBUSB_TRANSFER_COMPLETED:
                        if slot["in_status"] == _LIBUSB_TRANSFER_NO_DEVICE:
                            self.connected = False
                        raise RuntimeError(f"IN[{next_retire}] transfer status={slot['in_status']}")
                    responses[next_retire] = slot["rx_buf"].raw[: slot["in_actual"]]
                    in_flight.remove(slot)
                    next_retire += 1
                    if next_submit < total:
                        submit_pair(next_submit)
                        next_submit += 1
        except Exception:
            for slot in in_flight:
                if not slot["out_done"]:
                    self._lib.libusb_cancel_transfer(slot["tx_xfer"])
                if not slot["in_done"]:
                    self._lib.libusb_cancel_transfer(slot["rx_xfer"])
            t_cancel = time.monotonic() + 0.5
            while time.monotonic() < t_cancel:
                if all(slot["out_done"] and slot["in_done"] for slot in in_flight):
                    break
                self._lib.libusb_handle_events_timeout_completed(self._ctx, ctypes.byref(tv), None)
            if any(not (slot["out_done"] and slot["in_done"]) for slot in in_flight):
                # Drop references without freeing still-live transfers to prevent use-after-free
                self._xfer_pool = []
                self._xfer_pool_pkt_size = 0
            raise

        return responses  # type: ignore[return-value]

    def _build_read_words_cmds(self, addr: int, word_count: int) -> Tuple[List[bytes], List[int]]:
        """Split TAR writes at 1 KB (0x400) auto-increment boundaries and chunk TransferBlock."""
        cmds: List[bytes] = []
        expected_words: List[int] = []
        cur = addr & 0xFFFFFFFF
        rem = word_count
        while rem > 0:
            next_1k = (cur & ~0x3FF) + 0x400
            seg_words = min(rem, (next_1k - cur) // 4)
            cmds.append(bytes([0x05, 0, 1, 0x05]) + struct.pack("<I", cur))
            expected_words.append(0)
            left = seg_words
            while left > 0:
                n = min(left, self.max_block_words)
                cmds.append(bytes([0x06, 0, n & 0xFF, (n >> 8) & 0xFF, 0x0F]))
                expected_words.append(n)
                left -= n
            cur = (cur + seg_words * 4) & 0xFFFFFFFF
            rem -= seg_words
        return cmds, expected_words

    def _parse_block_responses(self, resps: List[bytes], expected_words: List[int]) -> bytearray:
        out = bytearray()
        for r, exp in zip(resps, expected_words):
            if exp == 0:
                if len(r) < 3 or r[0] != 0x05 or (r[2] & 0x07) != 0x01:
                    self._clear_abort()
                    raise RuntimeError(f"TAR write ACK error: {r.hex()}")
            else:
                if len(r) < 4 + exp * 4 or r[0] != 0x06:
                    self._clear_abort()
                    raise RuntimeError(f"TransferBlock bad len={len(r)} exp={exp}")
                cnt = struct.unpack("<H", r[1:3])[0]
                ack = r[3] & 0x07
                if ack != 0x01 or cnt != exp:
                    self._clear_abort()
                    raise RuntimeError(f"TransferBlock ACK={ack} cnt={cnt}/{exp}")
                out.extend(r[4 : 4 + exp * 4])
        return out

    @staticmethod
    def _is_mmio(address: int) -> bool:
        return (0x40000000 <= address < 0x60000000) or address >= 0xE0000000

    def read_memory(self, address: int, length: int) -> bytes:
        if not self.connected or length <= 0:
            return b""
        addr = int(address) & 0xFFFFFFFF
        try:
            # Exact sub-word MMIO access (avoids unintended side-effects on adjacent registers)
            if self._is_mmio(addr) and length in (1, 2) and (addr & (length - 1)) == 0:
                self._write_csw(self._csw_8 if length == 1 else self._csw_16)
                try:
                    val = self._read_u32_raw(addr)
                finally:
                    self._write_csw(self._csw_32)
                shifted = val >> ((addr & 3) * 8)
                return struct.pack("<B" if length == 1 else "<H", shifted & ((1 << (8 * length)) - 1))

            aligned = addr & ~3
            end = (addr + length + 3) & ~3
            words = (end - aligned) // 4
            same_1k = (aligned & ~0x3FF) == ((end - 4) & ~0x3FF)
            single_cap = min(12, self.max_block_words)
            if same_1k and words <= single_cap:
                cmd = bytes([0x05, 0, 1 + words, 0x05]) + struct.pack("<I", aligned) + (b"\x0F" * words)
                r = self._swd_transfer(cmd)
                raw = r[3 : 3 + words * 4]
                if len(raw) < words * 4:
                    return b""
            else:
                cmds, exp = self._build_read_words_cmds(aligned, words)
                resps = self.pipeline_exchange(cmds)
                raw = bytes(self._parse_block_responses(resps, exp))
            off = addr - aligned
            return raw[off : off + length]
        except Exception as exc:
            self.last_error = str(exc)
            return b""

    def read_memory_blocks(
        self,
        blocks: List[MemoryBlock],
        channel_count: int,
    ) -> List[Tuple[float, int]]:
        """Batch all aligned watch blocks into a single pipelined USB exchange."""
        if not self.connected or not blocks:
            return [(math.nan, 0) for _ in range(channel_count)]

        row: List[Tuple[float, int]] = [(math.nan, 0) for _ in range(channel_count)]
        batch_cmds: List[bytes] = []
        batch_meta: List[Tuple[MemoryBlock, int, int, int, int]] = []  # block, start_idx, count, off, words

        for block in blocks:
            if block.is_mmio and block.length in (1, 2):
                raw = self.read_memory(block.start_address, block.length)
                if len(raw) >= block.length:
                    for var in block.variables:
                        val, raw_bits = MemoryPacker.unpack_variable(
                            raw, var.offset, var.size, var.var_type, var.bit_offset, var.bit_size
                        )
                        if 0 <= var.index < channel_count:
                            row[var.index] = (val, raw_bits)
                continue
            aligned = block.start_address & ~3
            end = (block.start_address + block.length + 3) & ~3
            words = (end - aligned) // 4
            same_1k = (aligned & ~0x3FF) == ((end - 4) & ~0x3FF)
            single_cap = min(12, self.max_block_words)
            start_idx = len(batch_cmds)
            if same_1k and words <= single_cap:
                cmd = bytes([0x05, 0, 1 + words, 0x05]) + struct.pack("<I", aligned) + (b"\x0F" * words)
                batch_cmds.append(cmd)
                batch_meta.append((block, start_idx, 1, block.start_address - aligned, words))
            else:
                sub_cmds, _sub_exp = self._build_read_words_cmds(aligned, words)
                batch_cmds.extend(sub_cmds)
                batch_meta.append((block, start_idx, len(sub_cmds), block.start_address - aligned, words))

        if not batch_cmds:
            return row

        try:
            resps = self.pipeline_exchange(batch_cmds)
        except Exception as exc:
            self.last_error = str(exc)
            return row

        for block, start_idx, cmd_cnt, off, words in batch_meta:
            sub_resps = resps[start_idx : start_idx + cmd_cnt]
            try:
                if cmd_cnt == 1 and sub_resps[0][:1] == b"\x05":
                    r = sub_resps[0]
                    if len(r) < 3 + words * 4 or (r[2] & 0x07) != 0x01:
                        continue
                    raw = r[3 : 3 + words * 4]
                else:
                    aligned = block.start_address & ~3
                    _, sub_exp = self._build_read_words_cmds(aligned, words)
                    raw = bytes(self._parse_block_responses(sub_resps, sub_exp))
            except Exception:
                continue
            sliced = raw[off : off + block.length]
            if len(sliced) < block.length:
                continue
            for var in block.variables:
                val, raw_bits = MemoryPacker.unpack_variable(
                    sliced, var.offset, var.size, var.var_type, var.bit_offset, var.bit_size
                )
                if 0 <= var.index < channel_count:
                    row[var.index] = (val, raw_bits)
        return row

    def write_memory(self, address: int, data: bytes) -> bool:
        if not self.connected or not data:
            return False
        addr = int(address) & 0xFFFFFFFF
        length = len(data)
        try:
            if (addr & 3) == 0 and (length & 3) == 0:
                for i in range(0, length, 4):
                    w = struct.unpack_from("<I", data, i)[0]
                    self._write_u32_raw(addr + i, w)
                return True
            if (addr & 1) == 0 and (length & 1) == 0:
                self._write_csw(self._csw_16)
                try:
                    for i in range(0, length, 2):
                        cur = addr + i
                        hw = struct.unpack_from("<H", data, i)[0]
                        # ARM ADIv5 MEM-AP byte-lane steering for 16-bit writes
                        self._write_u32_raw(cur, hw << ((cur & 2) * 8))
                finally:
                    self._write_csw(self._csw_32)
                return True
            self._write_csw(self._csw_8)
            try:
                for i, b in enumerate(data):
                    cur = addr + i
                    # ARM ADIv5 MEM-AP byte-lane steering for 8-bit writes
                    self._write_u32_raw(cur, b << ((cur & 3) * 8))
            finally:
                self._write_csw(self._csw_32)
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def get_target_state(self) -> str:
        if not self.connected:
            return ""
        try:
            dhcsr = self._read_u32_raw(_DHCSR_ADDR)
            return "halted" if (dhcsr & _S_HALT) else "running"
        except Exception as exc:
            self.last_error = str(exc)
            return ""

    def read_registers(self) -> Dict[str, str]:
        if not self.connected:
            return {}
        if self.get_target_state() != "halted":
            return {}
        regs: Dict[str, str] = {}
        try:
            for idx, name in enumerate(_CORTEX_M_REG_NAMES):
                self._write_u32_raw(_DCRSR_ADDR, idx)
                ready = False
                for _ in range(20):
                    if self._read_u32_raw(_DHCSR_ADDR) & _S_REGRDY:
                        ready = True
                        break
                if not ready:
                    break
                val = self._read_u32_raw(_DCRDR_ADDR)
                regs[name] = f"0x{val:08X}"
        except Exception as exc:
            self.last_error = str(exc)
            return {}
        return regs

    def reset_run(self) -> Tuple[bool, str, List[str]]:
        logs: List[str] = []
        if not self.connected:
            return False, "", ["CMSIS-DAP v2 未连接"]
        try:
            self._write_u32_raw(_AIRCR_ADDR, _AIRCR_SYSRESETREQ)
            logs.append("Issued AIRCR SYSRESETREQ")
        except Exception as exc:
            # Target reset can legitimately drop the ACK mid-transaction
            logs.append(f"AIRCR write interrupted (expected on reset): {exc}")
        time.sleep(0.10)
        try:
            self._clear_abort()
            self._powerup_dp()
            self._write_csw(self._csw_32)
            state = self.get_target_state()
            if state == "halted":
                self._write_u32_raw(_DHCSR_ADDR, _DBGKEY | _C_DEBUGEN)
                time.sleep(0.05)
                state = self.get_target_state() or "running"
                logs.append("Target was halted after reset; resumed via DHCSR")
            self._rtt_cb = None
            logs.append(f"CMSIS-DAP v2 Reset OK (state={state or 'running'})")
            return True, state or "running", logs
        except Exception as exc:
            self.last_error = str(exc)
            logs.append(f"Post-reset recovery failed: {exc}")
            return False, "", logs

    def resume_target(self) -> Tuple[bool, str, List[str]]:
        if not self.connected:
            return False, "", ["CMSIS-DAP v2 未连接"]
        try:
            self._write_u32_raw(_DHCSR_ADDR, _DBGKEY | _C_DEBUGEN)
            time.sleep(0.02)
            state = self.get_target_state() or "running"
            return True, state, [f"CMSIS-DAP v2 Resume OK (state={state})"]
        except Exception as exc:
            self.last_error = str(exc)
            return False, "", [f"DHCSR resume failed: {exc}"]

    def _read_cstr(self, ptr: int, max_len: int = 32) -> str:
        if not (0x00000000 < ptr < 0x40000000):
            return ""
        raw = self.read_memory(ptr, max_len)
        if not raw:
            return ""
        return raw.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()

    def scan_rtt(self, ram_start: int = 0x20000000, ram_size: int = 0x20000) -> Dict[str, Any]:
        if not self.connected:
            return {
                "found": False,
                "cb_address": "",
                "ram_start": f"0x{ram_start:08X}",
                "ram_size": f"0x{ram_size:X}",
                "polling_interval_ms": 0,
                "up_channels": [],
                "down_channels": [],
                "error": "CMSIS-DAP v2 未连接。",
            }
        start = int(ram_start) & 0xFFFFFFFF
        size = max(24, int(ram_size))
        found_addr = 0
        header = b""

        if size <= 256:
            buf = self.read_memory(start, max(24, size))
            pos = buf.find(_RTT_MAGIC)
            if pos >= 0:
                found_addr = start + pos
                header = buf[pos : pos + 24]
        else:
            chunk_sz = 16384
            overlap = 16
            offset = 0
            prev_tail = b""
            while offset < size:
                n = min(chunk_sz, size - offset)
                chunk = self.read_memory(start + offset, n)
                if not chunk:
                    break
                hay = prev_tail + chunk
                pos = hay.find(_RTT_MAGIC)
                if pos >= 0:
                    found_addr = start + offset - len(prev_tail) + pos
                    break
                prev_tail = chunk[-overlap:] if len(chunk) >= overlap else chunk
                offset += n

        if not found_addr:
            self._rtt_cb = None
            return {
                "found": False,
                "cb_address": "",
                "ram_start": f"0x{start:08X}",
                "ram_size": f"0x{size:X}",
                "polling_interval_ms": 0,
                "up_channels": [],
                "down_channels": [],
                "error": "未在指定 RAM 区间检测到 SEGGER RTT 控制块。",
            }

        header = self.read_memory(found_addr, 24)
        if len(header) < 24 or header[:16] != _RTT_MAGIC:
            return {
                "found": False,
                "cb_address": "",
                "ram_start": f"0x{start:08X}",
                "ram_size": f"0x{size:X}",
                "polling_interval_ms": 0,
                "up_channels": [],
                "down_channels": [],
                "error": "RTT 控制块头读取失败。",
            }
        max_up, max_dn = struct.unpack_from("<II", header, 16)
        if not (1 <= max_up <= 16 and 0 <= max_dn <= 16):
            return {
                "found": False,
                "cb_address": "",
                "ram_start": f"0x{start:08X}",
                "ram_size": f"0x{size:X}",
                "polling_interval_ms": 0,
                "up_channels": [],
                "down_channels": [],
                "error": f"RTT 控制块通道数异常 (up={max_up}, down={max_dn})。",
            }

        desc_bytes = self.read_memory(found_addr + 24, (max_up + max_dn) * 24)
        if len(desc_bytes) < (max_up + max_dn) * 24:
            return {
                "found": False,
                "cb_address": "",
                "ram_start": f"0x{start:08X}",
                "ram_size": f"0x{size:X}",
                "polling_interval_ms": 0,
                "up_channels": [],
                "down_channels": [],
                "error": "RTT 通道描述符读取不完整。",
            }

        up_meta: Dict[int, Dict[str, Any]] = {}
        down_meta: Dict[int, Dict[str, Any]] = {}
        up_channels: List[Dict[str, Any]] = []
        down_channels: List[Dict[str, Any]] = []

        for idx in range(max_up):
            base = idx * 24
            p_name, p_buf, buf_sz, wr_off, rd_off, flags = struct.unpack_from("<IIIIII", desc_bytes, base)
            if buf_sz <= 0 or p_buf == 0:
                continue
            name = self._read_cstr(p_name)
            is_console = (
                idx == 0
                and "," not in name
                and name.lower() in ("terminal", "log", "console", "stdout", "")
            )
            suggested = [p.strip() for p in name.split(",") if p.strip()] if "," in name else []
            up_meta[idx] = {
                "p_buf": p_buf,
                "size": int(buf_sz),
                "wroff_addr": found_addr + 24 + base + 12,
                "rdoff_addr": found_addr + 24 + base + 16,
                "flags": int(flags),
                "name": name,
                "rd": int(rd_off) % int(buf_sz),
                "next_wr": int(wr_off) % int(buf_sz),
            }
            up_channels.append({
                "index": idx,
                "name": name,
                "size": int(buf_sz),
                "flags": int(flags),
                "role": "console" if is_console else "stream",
                "suggested_labels": suggested,
            })

        for idx in range(max_dn):
            base = (max_up + idx) * 24
            p_name, p_buf, buf_sz, _wr_off, _rd_off, flags = struct.unpack_from("<IIIIII", desc_bytes, base)
            if buf_sz <= 0 or p_buf == 0:
                continue
            name = self._read_cstr(p_name)
            down_meta[idx] = {
                "p_buf": p_buf,
                "size": int(buf_sz),
                "wroff_addr": found_addr + 24 + base + 12,
                "rdoff_addr": found_addr + 24 + base + 16,
                "flags": int(flags),
                "name": name,
            }
            down_channels.append({
                "index": idx,
                "name": name,
                "size": int(buf_sz),
                "flags": int(flags),
            })

        self._rtt_cb = {
            "cb_address": found_addr,
            "up": up_meta,
            "down": down_meta,
        }
        return {
            "found": len(up_channels) > 0,
            "cb_address": f"0x{found_addr:08X}",
            "ram_start": f"0x{start:08X}",
            "ram_size": f"0x{size:X}",
            "polling_interval_ms": 0,
            "up_channels": up_channels,
            "down_channels": down_channels,
        }

    def has_rtt_channel(self, channel: int) -> bool:
        return bool(self._rtt_cb and int(channel) in self._rtt_cb["up"])

    def rtt_sync_channel(self, channel: int, discard_backlog: bool = True) -> bool:
        if not self.connected or not self._rtt_cb:
            return False
        ch = self._rtt_cb["up"].get(int(channel))
        if not ch:
            return False
        wr = self._read_u32_raw(ch["wroff_addr"]) % ch["size"]
        if discard_backlog:
            self._write_u32_raw(ch["rdoff_addr"], wr)
            ch["rd"] = wr
            ch["next_wr"] = wr
        else:
            rd = self._read_u32_raw(ch["rdoff_addr"]) % ch["size"]
            ch["rd"] = rd
            ch["next_wr"] = wr
        return True

    def _build_tail_commit_cmd(self, rdoff_addr: int, new_rdoff: int, wroff_addr: int) -> bytes:
        return (
            bytes([0x05, 0, 4, 0x05])
            + struct.pack("<I", rdoff_addr)
            + bytes([0x0D])
            + struct.pack("<I", new_rdoff & 0xFFFFFFFF)
            + bytes([0x05])
            + struct.pack("<I", wroff_addr)
            + bytes([0x0F])
        )

    def _build_aligned_seg_cmds(self, addr: int, length: int) -> Tuple[List[bytes], List[int], int]:
        aligned = addr & ~3
        end = (addr + length + 3) & ~3
        words = (end - aligned) // 4
        cmds, exp = self._build_read_words_cmds(aligned, words)
        return cmds, exp, addr - aligned

    def rtt_read_channel(self, channel: int, max_bytes: int = 8192) -> bytes:
        """Read up to `max_bytes` from RTT up-channel with zero-extra-RTT RdOff commit + next WrOff peek."""
        if not self.connected or not self._rtt_cb or max_bytes <= 0:
            return b""
        ch = self._rtt_cb["up"].get(int(channel))
        if not ch:
            return b""
        if ch.get("desynced"):
            self.rtt_sync_channel(int(channel), discard_backlog=False)
            ch["desynced"] = False
        size = int(ch["size"])
        rd = int(ch["rd"]) % size
        wr = int(ch["next_wr"]) % size
        avail = (wr - rd) % size
        if avail == 0:
            wr = self._read_u32_raw(ch["wroff_addr"]) % size
            ch["next_wr"] = wr
            avail = (wr - rd) % size
            if avail == 0:
                return b""

        to_read = min(avail, int(max_bytes))
        first_len = min(to_read, size - rd)
        second_len = to_read - first_len
        new_rd = (rd + to_read) % size
        p_buf = int(ch["p_buf"])

        cmds1, exp1, off1 = self._build_aligned_seg_cmds(p_buf + rd, first_len)
        tail_cmd = self._build_tail_commit_cmd(ch["rdoff_addr"], new_rd, ch["wroff_addr"])

        try:
            if second_len == 0:
                cmds = cmds1 + [tail_cmd]
                resps = self.pipeline_exchange(cmds)
                tail_r = resps.pop()
                raw1 = self._parse_block_responses(resps, exp1)
                data = bytes(raw1[off1 : off1 + first_len])
            else:
                cmds2, exp2, off2 = self._build_aligned_seg_cmds(p_buf, second_len)
                cmds = cmds1 + cmds2 + [tail_cmd]
                resps = self.pipeline_exchange(cmds)
                tail_r = resps.pop()
                split = len(cmds1)
                raw1 = self._parse_block_responses(resps[:split], exp1)
                raw2 = self._parse_block_responses(resps[split:], exp2)
                data = bytes(raw1[off1 : off1 + first_len]) + bytes(raw2[off2 : off2 + second_len])

            if len(tail_r) < 7 or tail_r[0] != 0x05 or (tail_r[2] & 0x07) != 0x01:
                raise RuntimeError(f"RTT tail RdOff/WrOff ACK error: {tail_r.hex()}")
        except Exception as exc:
            ch["desynced"] = True
            try:
                self._clear_abort()
                self.rtt_sync_channel(int(channel), discard_backlog=False)
                ch["desynced"] = False
            except Exception:
                pass
            raise RuntimeError(f"{exc}（已尝试重同步设备 RdOff，数据连续性未知）") from exc

        ch["rd"] = new_rd
        ch["next_wr"] = struct.unpack("<I", tail_r[3:7])[0] % size
        return data

    def rtt_write_channel(self, channel: int, data: bytes) -> int:
        if not self.connected or not self._rtt_cb or not data:
            return 0
        ch = self._rtt_cb["down"].get(int(channel))
        if not ch:
            return 0
        size = int(ch["size"])
        wr = self._read_u32_raw(ch["wroff_addr"]) % size
        rd = self._read_u32_raw(ch["rdoff_addr"]) % size
        free = (rd - wr - 1) % size
        if free <= 0:
            return 0
        payload = data[:free]
        first = min(len(payload), size - wr)
        second = len(payload) - first
        p_buf = int(ch["p_buf"])
        if not self.write_memory(p_buf + wr, payload[:first]):
            return 0
        if second > 0 and not self.write_memory(p_buf, payload[first:]):
            return 0
        new_wr = (wr + len(payload)) % size
        self._write_u32_raw(ch["wroff_addr"], new_wr)
        return len(payload)
