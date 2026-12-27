#!/usr/bin/env python3
"""Pre-flight environment diagnostic for CortexScope Studio on Linux (Ubuntu 24.04/26.04)."""

from __future__ import annotations

import argparse
import ctypes
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if (ROOT / "backend").is_dir() and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _read_os_pretty_name() -> str:
    os_rel = Path("/etc/os-release")
    if not os_rel.is_file():
        return f"{platform.system()} {platform.release()}"
    for line in os_rel.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return f"{platform.system()} {platform.release()}"


def _check_udev_and_groups() -> list[str]:
    notes: list[str] = []
    if os.name == "nt":
        return notes
    rules = Path("/etc/udev/rules.d/99-cortexscope-debuggers.rules")
    if rules.is_file():
        print(f"[PASS] udev rules installed: {rules}")
    else:
        print(f"[WARN] udev rules missing: {rules}")
        notes.append(
            "sudo cp packaging/linux/99-cortexscope-debuggers.rules /etc/udev/rules.d/ "
            "&& sudo udevadm control --reload-rules && sudo udevadm trigger"
        )
    try:
        import grp

        gids = set(os.getgroups()) | {os.getgid()}
        user_groups = {grp.getgrgid(g).gr_name for g in gids}
        missing = [g for g in ("dialout", "plugdev") if g not in user_groups]
        if missing:
            print(f"[WARN] current user missing groups: {', '.join(missing)} (current: {', '.join(sorted(user_groups))})")
            notes.append(f'sudo usermod -aG {",".join(missing)} "$USER"  # re-login required')
        else:
            print("[PASS] user groups include dialout and plugdev")
    except Exception as exc:
        print(f"[WARN] could not inspect user groups: {exc}")
    return notes


def _check_usb_eacces(lib_path: str) -> bool:
    if os.name == "nt":
        return False
    try:
        lib = ctypes.CDLL(lib_path)
        ctx = ctypes.c_void_p()
        lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_get_device_list.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))]
        lib.libusb_get_device_list.restype = ctypes.c_ssize_t
        lib.libusb_free_device_list.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
        lib.libusb_exit.argtypes = [ctypes.c_void_p]
        lib.libusb_open.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_close.argtypes = [ctypes.c_void_p]
        if lib.libusb_init(ctypes.byref(ctx)) != 0:
            return False
        devs = ctypes.POINTER(ctypes.c_void_p)()
        cnt = int(lib.libusb_get_device_list(ctx, ctypes.byref(devs)))
        saw_eacces = False
        try:
            for i in range(max(0, cnt)):
                h = ctypes.c_void_p()
                rc = int(lib.libusb_open(devs[i], ctypes.byref(h)))
                if rc == 0:
                    lib.libusb_close(h)
                elif rc == -3:
                    saw_eacces = True
        finally:
            if cnt >= 0:
                lib.libusb_free_device_list(devs, 1)
            lib.libusb_exit(ctx)
        return saw_eacces
    except Exception:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="CortexScope Studio Linux pre-flight check")
    parser.add_argument("--ci", action="store_true", help="Fail only on hard runtime/import errors")
    args = parser.parse_args()

    hard_errors: list[str] = []
    print("=== CortexScope Linux Doctor ===")
    print(f"OS     : {_read_os_pretty_name()}")
    print(f"Kernel : {platform.release()} ({platform.machine()})")
    print(f"Python : {sys.version.split()[0]} ({sys.executable})")
    if os.name != "nt":
        print(f"Display: DISPLAY={os.environ.get('DISPLAY', '')!r} WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')!r}")
        print(f"WebKit : WEBKIT_DISABLE_DMABUF_RENDERER={os.environ.get('WEBKIT_DISABLE_DMABUF_RENDERER', '')!r}")

    # 1. Core backend imports
    try:
        from backend.drivers import discover_libusb, list_cmsis_dap_v2_probes, list_serial_ports
        from backend.openocd_launcher import discover_openocd_scripts, discover_openocd_with_source
        print("[PASS] backend driver modules imported cleanly")
    except Exception as exc:
        print(f"[FAIL] backend import failed: {exc}")
        return 1

    # 2. Chromium --app shell (preferred on Linux) & GTK / WebKit2GTK fallback
    if os.name != "nt":
        try:
            from backend.main import discover_linux_chromium

            chrome = discover_linux_chromium()
            if chrome:
                print(f"[PASS] Chromium --app shell available: {chrome} (preferred for 60-90 FPS hardware Canvas)")
            else:
                print("[INFO] No Chromium/Chrome binary found; will use GTK/WebKit2GTK shell")
        except Exception as exc:
            print(f"[WARN] Could not probe Chromium binary: {exc}")
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_version("WebKit2", "4.1")
            from gi.repository import Gtk, WebKit2  # noqa: F401

            print("[PASS] GTK 3.0 + WebKit2GTK 4.1 bindings available")
        except Exception as exc:
            print(f"[WARN] GTK/WebKit2GTK 4.1 unavailable ({exc}); use `--browser` fallback")
    try:
        import webview  # noqa: F401

        print("[PASS] pywebview available")
    except Exception as exc:
        print(f"[WARN] pywebview unavailable ({exc}); use `--browser` fallback")

    # 3. libusb-1.0 & CMSIS-DAP v2 discovery
    libusb_path = discover_libusb()
    if not libusb_path:
        msg = "libusb-1.0 not found (install libusb-1.0-0 on Ubuntu/Debian)"
        print(f"[FAIL] {msg}")
        hard_errors.append(msg)
    else:
        try:
            ctypes.CDLL(libusb_path)
            print(f"[PASS] libusb-1.0 loaded: {libusb_path}")
        except OSError as exc:
            msg = f"libusb-1.0 failed to load ({libusb_path}): {exc}"
            print(f"[FAIL] {msg}")
            hard_errors.append(msg)

        probes = list_cmsis_dap_v2_probes(lib_path=libusb_path)
        if probes:
            for p in probes:
                print(
                    f"[PASS] DAP v2 probe: {p['product']} ({p['selector']}) "
                    f"{p['max_packet_size']}B {p['usb_speed']}"
                )
        else:
            if _check_usb_eacces(libusb_path):
                print(
                    "[WARN] No accessible CMSIS-DAP v2 probe found, and some USB devices returned EACCES. "
                    "Install udev rules and re-plug the probe."
                )
            else:
                print("[INFO] No CMSIS-DAP v2 probe currently attached")

    # 4. Serial ports
    ports = list_serial_ports()
    if ports:
        print(f"[INFO] Serial ports ({len(ports)}): " + ", ".join(p["device"] for p in ports))
    else:
        print("[INFO] No serial ports detected")

    # 5. OpenOCD
    ocd_path, ocd_src = discover_openocd_with_source()
    if ocd_path:
        ver_str = ""
        try:
            res = subprocess.run([ocd_path, "--version"], capture_output=True, text=True, timeout=5)
            ver_str = (res.stdout or res.stderr).splitlines()[0].strip() if (res.stdout or res.stderr) else ""
        except Exception as exc:
            ver_str = f"exec failed: {exc}"
        scripts = discover_openocd_scripts(ocd_path)
        has_f4 = bool(scripts and (scripts / "target" / "stm32f4x.cfg").is_file())
        print(f"[PASS] OpenOCD ({ocd_src}): {ocd_path} | {ver_str} | stm32f4x.cfg={has_f4}")
    else:
        print("[WARN] OpenOCD not found (only needed for ST-Link / HID v1 / external GDB)")

    # 6. udev & user groups
    notes = _check_udev_and_groups()
    if notes and not args.ci:
        print("\nSuggested permission setup:")
        for n in notes:
            print(f"  {n}")

    if hard_errors:
        print(f"\n[FAIL] {len(hard_errors)} hard error(s) found.")
        return 1
    print("\n[OK] Linux doctor completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
