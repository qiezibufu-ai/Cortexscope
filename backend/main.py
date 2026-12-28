"""CortexScope Studio v2 entrypoint: dynamic HTTP/WS servers + pywebview desktop shell."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import functools
import json
import multiprocessing
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, IO, Optional

import websockets

# Allow running directly as `python backend/main.py` or frozen PyInstaller exe
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend import server as _backend_server
from backend.logging_setup import setup_logging
from backend.server import CortexScopeServer

WINDOW_STATE_PATH = Path.home() / ".cortexscope" / "window_state.json"


def _get_web_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "web_dist"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "web_dist"


def _is_rect_on_any_monitor(x: int, y: int, w: int, h: int) -> bool:
    """Return True if at least a title-bar strip intersects any active Windows monitor work area."""
    if not sys.platform.startswith("win"):
        return True
    try:
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        rc = RECT(x, y, x + max(100, w), y + 40)
        hmon = user32.MonitorFromRect(ctypes.byref(rc), 0)  # MONITOR_DEFAULTTONULL
        if not hmon:
            return False
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return False
        return (
            rc.right > mi.rcWork.left + 80
            and rc.left < mi.rcWork.right - 80
            and rc.bottom > mi.rcWork.top + 20
            and rc.top < mi.rcWork.bottom - 40
        )
    except Exception:
        return True


def _load_window_state() -> dict:
    try:
        if WINDOW_STATE_PATH.is_file():
            data = json.loads(WINDOW_STATE_PATH.read_text(encoding="utf-8"))
            w = max(760, min(7680, int(data.get("width", 1440))))
            h = max(480, min(4320, int(data.get("height", 900))))
            x = data.get("x")
            y = data.get("y")
            if isinstance(x, int) and isinstance(y, int) and _is_rect_on_any_monitor(x, y, w, h):
                return {"width": w, "height": h, "x": x, "y": y, "maximized": bool(data.get("maximized", False))}
            return {"width": w, "height": h, "maximized": bool(data.get("maximized", False))}
    except Exception:
        pass
    return {"width": 1440, "height": 900, "maximized": False}


def _save_window_state(window, is_max: bool, normal_bounds: Optional[dict] = None) -> None:
    try:
        WINDOW_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        if is_max and normal_bounds:
            payload = {**normal_bounds, "maximized": True}
        else:
            payload: dict = {"maximized": bool(is_max)}
            w = getattr(window, "width", None)
            h = getattr(window, "height", None)
            x = getattr(window, "x", None)
            y = getattr(window, "y", None)
            if w is not None and int(w) > 0:
                payload["width"] = int(w)
            if h is not None and int(h) > 0:
                payload["height"] = int(h)
            if x is not None and y is not None:
                payload["x"] = int(x)
                payload["y"] = int(y)
        WINDOW_STATE_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


_FIRMWARE_SNIPPET_FILES = frozenset({
    "SEGGER_RTT.h",
    "SEGGER_RTT.c",
    "cortexscope_foc_rtt.h",
    "LICENSE",
})


def _get_firmware_snippets_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "firmware_snippets"  # type: ignore[attr-defined]
    return _ROOT / "firmware_snippets"


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _try_serve_firmware_snippet(self, send_body: bool) -> bool:
        parsed_path = urllib.parse.urlsplit(self.path).path
        prefix = "/firmware-snippets/"
        if not parsed_path.startswith(prefix):
            return False
        raw_name = urllib.parse.unquote(parsed_path[len(prefix):])
        if (
            not raw_name
            or "/" in raw_name
            or "\\" in raw_name
            or ".." in raw_name
            or raw_name not in _FIRMWARE_SNIPPET_FILES
        ):
            self.send_error(404, "Snippet not found")
            return True
        root = _get_firmware_snippets_dir().resolve()
        target = root / raw_name
        if target.parent != root or not target.is_file():
            self.send_error(404, "Snippet not found")
            return True
        try:
            payload = target.read_bytes()
        except OSError:
            self.send_error(404, "Snippet unreadable")
            return True
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if send_body:
            self.wfile.write(payload)
        return True

    def _try_serve_user_plugin(self, send_body: bool) -> bool:
        parsed_path = urllib.parse.urlsplit(self.path).path
        prefix = "/user-plugins/"
        if not parsed_path.startswith(prefix):
            return False
        raw_name = urllib.parse.unquote(parsed_path[len(prefix):])
        if (
            not raw_name
            or "/" in raw_name
            or "\\" in raw_name
            or ".." in raw_name
            or raw_name.startswith(".")
            or not raw_name.lower().endswith((".js", ".mjs"))
        ):
            self.send_error(404, "Plugin not found")
            return True
        root = _backend_server.PLUGINS_DIR.resolve()
        target = root / raw_name
        if target.parent != root or not target.is_file():
            self.send_error(404, "Plugin not found")
            return True
        try:
            payload = target.read_bytes()
        except OSError:
            self.send_error(404, "Plugin unreadable")
            return True
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        if send_body:
            self.wfile.write(payload)
        return True

    def do_GET(self) -> None:
        if self._try_serve_firmware_snippet(True) or self._try_serve_user_plugin(True):
            return
        super().do_GET()

    def do_HEAD(self) -> None:
        if self._try_serve_firmware_snippet(False) or self._try_serve_user_plugin(False):
            return
        super().do_HEAD()


def _start_http_server(web_dir: Path, port: int) -> tuple[ThreadingHTTPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(web_dir))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    actual_port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True, name="CortexScope-HTTP")
    thread.start()
    return httpd, actual_port


def _run_ws_server(
    server: CortexScopeServer,
    requested_port: int,
    stop_event: threading.Event,
    bound_port: list[int],
    ready_event: threading.Event,
) -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def runner() -> None:
        async with websockets.serve(
            server.ws_handler,
            "127.0.0.1",
            requested_port,
            max_size=128 * 1024 * 1024,
            ping_interval=20,
            ping_timeout=20,
        ) as ws_srv:
            sock = ws_srv.sockets[0]
            bound_port[0] = int(sock.getsockname()[1])
            ready_event.set()
            while not stop_event.is_set():
                await asyncio.sleep(0.1)

    try:
        loop.run_until_complete(runner())
    except Exception:
        ready_event.set()
        raise
    finally:
        loop.close()


def _get_winchrome_dll() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "WinChrome.dll"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "WinChrome.dll"


def _load_winchrome():
    import clr  # type: ignore[import-not-found]
    clr.AddReference(str(_get_winchrome_dll()))
    from CortexScope import WinChrome  # type: ignore[import-not-found]
    return WinChrome


class WindowAPI:
    """JS <-> Python bridge for native Win32 window controls and file dialogs."""

    def __init__(self) -> None:
        self._window = None
        self._chrome = None
        self._open_files: Dict[str, tuple[str, IO[str]]] = {}
        self._file_seq = 0

    def set_window(self, window) -> None:
        self._window = window

    def set_chrome(self, chrome) -> None:
        self._chrome = chrome

    def _get_hwnd(self) -> int:
        if not sys.platform.startswith("win") or not self._window or self._window.native is None:
            return 0
        handle = getattr(self._window.native, "Handle", None)
        if handle is None:
            return 0
        try:
            return int(handle.ToInt64())
        except Exception:
            return 0

    def start_drag(self) -> bool:
        if self._chrome is not None:
            self._chrome.StartDrag()
            return bool(self._chrome.IsMaximized())
        hwnd = self._get_hwnd()
        if hwnd and sys.platform.startswith("win"):
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, 0x0112, 0xF012, 0)
            return bool(ctypes.windll.user32.IsZoomed(hwnd))
        return False

    def is_maximized(self) -> bool:
        if self._chrome is not None:
            return bool(self._chrome.IsMaximized())
        hwnd = self._get_hwnd()
        if hwnd and sys.platform.startswith("win"):
            return bool(ctypes.windll.user32.IsZoomed(hwnd))
        native = self._window.native if self._window is not None else None
        if native is not None:
            for attr in ("is_maximized", "isMaximized"):
                fn = getattr(native, attr, None)
                if callable(fn):
                    try:
                        return bool(fn())
                    except Exception:
                        pass
        return False

    def minimize(self) -> None:
        if self._chrome is not None:
            self._chrome.Minimize()
        elif self._window:
            self._window.minimize()

    def toggle_maximize(self) -> bool:
        if self._chrome is not None:
            return bool(self._chrome.ToggleMaximize())
        if not self._window:
            return False
        if self.is_maximized():
            self._window.restore()
            return False
        self._window.maximize()
        return True

    def close(self) -> None:
        if self._window:
            self._window.destroy()

    def set_theme(
        self,
        is_dark: bool,
        bg_rgb: int,
        border_rgb: int,
        hover_rgb: int,
        pressed_rgb: int,
        glyph_rgb: int,
        glyph_inactive_rgb: int,
    ) -> bool:
        if self._chrome is None or not hasattr(self._chrome, "SetTheme"):
            return False
        self._chrome.SetTheme(
            bool(is_dark),
            int(bg_rgb),
            int(border_rgb),
            int(hover_rgb),
            int(pressed_rgb),
            int(glyph_rgb),
            int(glyph_inactive_rgb),
        )
        return True

    ELF_FILE_TYPES = ("ELF AXF Firmware (*.elf;*.axf)", "All files (*.*)")
    SVD_FILE_TYPES = ("CMSIS SVD Files (*.svd)", "All files (*.*)")
    WORKSPACE_FILE_TYPES = ("CortexScope Workspace (*.json)", "All files (*.*)")
    PLUGIN_FILE_TYPES = ("CortexScope Plugin (*.js;*.mjs)", "All files (*.*)")
    RECORDING_FILE_TYPES = ("CortexScope Recording (*.csrec)", "All files (*.*)")

    def pick_elf_file(self) -> str:
        if not self._window:
            return ""
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            file_types=self.ELF_FILE_TYPES,
        )
        return result[0] if result else ""

    def pick_svd_file(self) -> str:
        if not self._window:
            return ""
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            file_types=self.SVD_FILE_TYPES,
        )
        return result[0] if result else ""

    def pick_workspace_file(self) -> str:
        if not self._window:
            return ""
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            file_types=self.WORKSPACE_FILE_TYPES,
        )
        return result[0] if result else ""

    def pick_plugin_file(self) -> str:
        if not self._window:
            return ""
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            file_types=self.PLUGIN_FILE_TYPES,
        )
        return result[0] if result else ""

    def pick_recording_file(self) -> str:
        if not self._window:
            return ""
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            file_types=self.RECORDING_FILE_TYPES,
        )
        return result[0] if result else ""

    def save_text_file(self, default_name: str, content: str, ext_label: str = "CSV Files (*.csv)") -> str:
        if not self._window:
            return ""
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "SAVE", webview.SAVE_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            save_filename=default_name,
            file_types=(ext_label, "All files (*.*)"),
        )
        if not result:
            return ""
        out_path = result if isinstance(result, str) else result[0]
        Path(out_path).write_text(content, encoding="utf-8")
        return out_path

    def open_save_file(self, default_name: str, ext_label: str = "CSV Files (*.csv)") -> dict:
        if not self._window:
            return {"handle": "", "path": ""}
        import webview
        dialog_type = getattr(getattr(webview, "FileDialog", None), "SAVE", webview.SAVE_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            save_filename=default_name,
            file_types=(ext_label, "All files (*.*)"),
        )
        if not result:
            return {"handle": "", "path": ""}
        out_path = result if isinstance(result, str) else result[0]
        fh = open(out_path, "w", encoding="utf-8", newline="")
        self._file_seq += 1
        handle = f"f{self._file_seq}"
        self._open_files[handle] = (out_path, fh)
        return {"handle": handle, "path": out_path}

    def write_save_chunk(self, handle: str, text: str) -> bool:
        entry = self._open_files.get(handle)
        if entry is None:
            return False
        _, fh = entry
        fh.write(text)
        return True

    def close_save_file(self, handle: str) -> str:
        entry = self._open_files.pop(handle, None)
        if entry is None:
            return ""
        path, fh = entry
        fh.close()
        return path


def _serve_until_interrupt(stop_event: threading.Event, httpd: ThreadingHTTPServer, server: CortexScopeServer) -> None:
    shutdown_flag = threading.Event()

    def _on_signal(_signum, _frame) -> None:
        shutdown_flag.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    try:
        while not shutdown_flag.is_set():
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        httpd.shutdown()
        server.shutdown()


def _should_disable_webkit_dmabuf() -> bool:
    """Disable WebKit2GTK DMA-BUF only on Linux Wayland with proprietary NVIDIA drivers.

    Intel/AMD Mesa Wayland drivers render smoothly with GPU DMA-BUF; forcing it off on
    HiDPI displays (e.g. 3200x2000 @ 90 Hz) drops WebKitWebProcess to ~10 FPS CPU copies.
    """
    return (
        sys.platform.startswith("linux")
        and bool(os.environ.get("WAYLAND_DISPLAY"))
        and Path("/proc/driver/nvidia/version").exists()
    )


def discover_linux_chromium() -> Optional[str]:
    """Return the first installed Chromium-family browser binary on Linux for `--app` mode."""
    if not sys.platform.startswith("linux"):
        return None
    for name in (
        "google-chrome-stable",
        "google-chrome",
        "chromium",
        "chromium-browser",
        "microsoft-edge-stable",
        "microsoft-edge",
        "brave-browser",
    ):
        found = shutil.which(name)
        if found:
            return found
    return None


def _build_linux_chromium_app_cmd(
    chromium_bin: str,
    url: str,
    profile_dir: Path,
    width: int,
    height: int,
) -> list[str]:
    return [
        chromium_bin,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        f"--window-size={width},{height}",
        "--class=CortexScope",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-timer-throttling",
        "--ozone-platform-hint=auto",
    ]


def _run_linux_chromium_app(
    chromium_bin: str,
    url: str,
    win_state: dict,
    stop_event: threading.Event,
    httpd: ThreadingHTTPServer,
    server: CortexScopeServer,
) -> bool:
    """Launch a standalone frameless-tab Chromium `--app` window (V8 + Skia GPU).

    Returns True when the app window ran normally and closed cleanly; returns False
    if Chromium exited non-zero rapidly so caller can fall back to WebKit2GTK.
    """
    base_profile = Path.home() / ".cortexscope" / "chromium_app_profile"
    tmp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        base_profile.mkdir(parents=True, exist_ok=True)
        if (base_profile / "SingletonLock").exists():
            tmp_ctx = tempfile.TemporaryDirectory(prefix="cortexscope-chrome-")
            profile_dir = Path(tmp_ctx.name)
        else:
            profile_dir = base_profile
    except OSError:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="cortexscope-chrome-")
        profile_dir = Path(tmp_ctx.name)

    cmd = _build_linux_chromium_app_cmd(
        chromium_bin,
        url,
        profile_dir,
        int(win_state.get("width", 1440)),
        int(win_state.get("height", 900)),
    )
    t_start = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
        return False

    def _forward_sig(_signum, _frame) -> None:
        stop_event.set()
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    prev_int = signal.signal(signal.SIGINT, _forward_sig)
    prev_term = signal.signal(signal.SIGTERM, _forward_sig)
    try:
        rc = proc.wait()
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        if tmp_ctx is not None:
            try:
                tmp_ctx.cleanup()
            except OSError:
                pass

    if rc != 0 and (time.monotonic() - t_start) < 2.0:
        return False
    stop_event.set()
    httpd.shutdown()
    server.shutdown()
    return True


def _sanitize_frozen_linux_gtk_env() -> None:
    """Strip PyInstaller GTK/GIO runtime-hook overrides when host runtime data is used."""
    if os.name == "nt" or not getattr(sys, "frozen", False):
        return
    meipass = str(getattr(sys, "_MEIPASS", "") or "")
    if not meipass or os.path.isdir(os.path.join(meipass, "gi_typelibs")):
        return
    for key in (
        "GI_TYPELIB_PATH",
        "GIO_MODULE_DIR",
        "GIO_EXTRA_MODULES",
        "GTK_DATA_PREFIX",
        "GTK_EXE_PREFIX",
        "GTK_PATH",
        "PANGO_LIBDIR",
        "PANGO_SYSCONFDIR",
        "GDK_PIXBUF_MODULE_FILE",
    ):
        val = os.environ.get(key)
        if val and val.startswith(meipass):
            os.environ.pop(key, None)
    xdg = os.environ.get("XDG_DATA_DIRS")
    if xdg:
        share_dir = os.path.join(meipass, "share")
        kept = [p for p in xdg.split(os.pathsep) if p and p != share_dir]
        if kept:
            os.environ["XDG_DATA_DIRS"] = os.pathsep.join(kept)
        else:
            os.environ.pop("XDG_DATA_DIRS", None)


def _redact_ui_url(url: str) -> str:
    """Replace `token=<secret>` in UI URL with `<redacted>` for non-headless console logs."""
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return url
    pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    redacted = [(k, "<redacted>" if k == "token" else v) for k, v in pairs]
    return urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(redacted, safe="<>")))


def main() -> int:
    _sanitize_frozen_linux_gtk_env()
    try:
        setup_logging(version="3.4.10")
    except OSError:
        pass
    parser = argparse.ArgumentParser(description="CortexScope Studio v3.4.10")
    parser.add_argument("--version", "--about", action="store_true", dest="show_version", help="Print version and credits then exit")
    parser.add_argument("--headless", action="store_true", help="Run HTTP+WS servers without opening pywebview window")
    parser.add_argument("--browser", action="store_true", help="Serve UI locally and open it in the default web browser")
    parser.add_argument("--http-port", type=int, default=0, help="HTTP port (0 = auto)")
    parser.add_argument("--ws-port", type=int, default=0, help="WebSocket port (0 = auto)")
    parser.add_argument("--elf", type=str, default="", help="ELF/AXF file to auto-parse on startup")
    parser.add_argument("--workspace", type=str, default="", help="Workspace name to auto-load on startup")
    parser.add_argument("--self-test", action="store_true", help="Verify startup/imports/ports and exit 0")
    parser.add_argument("--webkit", action="store_true", help="Force GTK/WebKit2GTK desktop shell on Linux")
    parser.add_argument("--chromium", action="store_true", help="Force Chromium --app standalone desktop window on Linux")
    args = parser.parse_args()

    if args.show_version:
        print("CortexScope Studio v3.4.10 — Crafted by CrowieHuang <qiezibufu@gmail.com> & Antigravity", flush=True)
        return 0

    web_dir = _get_web_dir()
    ws_token = secrets.token_urlsafe(16)
    server = CortexScopeServer(auth_token=ws_token)
    stop_event = threading.Event()
    httpd, http_port = _start_http_server(web_dir, args.http_port)

    bound_ws_port = [0]
    ws_ready = threading.Event()
    ws_thread = threading.Thread(
        target=_run_ws_server,
        args=(server, args.ws_port, stop_event, bound_ws_port, ws_ready),
        daemon=True,
        name="CortexScope-WS",
    )
    ws_thread.start()
    ws_ready.wait(timeout=5.0)
    ws_port = bound_ws_port[0]
    if ws_port <= 0:
        httpd.shutdown()
        server.shutdown()
        print("[CortexScope v3.4.10] ERROR: WebSocket server failed to bind", flush=True)
        return 1

    params = {"ws_port": str(ws_port)}
    if ws_token:
        params["token"] = ws_token
    if args.elf:
        params["elf"] = args.elf
    if args.workspace:
        params["workspace"] = args.workspace
    use_win_chrome = sys.platform.startswith("win") and not args.headless and not args.browser
    if use_win_chrome:
        params["chrome"] = "win"
    url = f"http://127.0.0.1:{http_port}/?{urllib.parse.urlencode(params)}"
    no_display_linux = (
        not sys.platform.startswith("win")
        and sys.platform != "darwin"
        and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    )
    expose_token = bool(args.headless or args.browser or no_display_linux)
    printed_url = url if expose_token else _redact_ui_url(url)
    print(f"[CortexScope v3.4.10] UI={printed_url}  WS=ws://127.0.0.1:{ws_port}  web_dist={web_dir}", flush=True)

    if args.self_test:
        time.sleep(0.25)
        stop_event.set()
        httpd.shutdown()
        server.shutdown()
        print("[CortexScope v3.4.10] SELF-TEST OK", flush=True)
        return 0

    if args.headless:
        _serve_until_interrupt(stop_event, httpd, server)
        return 0

    if args.browser:
        webbrowser.open(url)
        _serve_until_interrupt(stop_event, httpd, server)
        return 0

    if no_display_linux:
        print(
            "[CortexScope v3.4.10] No DISPLAY/WAYLAND_DISPLAY detected; running in headless server mode.",
            flush=True,
        )
        _serve_until_interrupt(stop_event, httpd, server)
        return 0

    is_linux_wayland = sys.platform.startswith("linux") and bool(os.environ.get("WAYLAND_DISPLAY"))
    win_state = _load_window_state()
    if sys.platform.startswith("linux"):
        shell_pref = os.environ.get("CORTEXSCOPE_SHELL", "auto").strip().lower()
        use_chromium = not args.webkit and shell_pref != "webkit" and (
            args.chromium or shell_pref in ("", "auto", "chromium")
        )
        if use_chromium:
            chromium_bin = discover_linux_chromium()
            if chromium_bin:
                print(f"[CortexScope v3.4.10] Desktop shell: chromium-app ({chromium_bin})", flush=True)
                if _run_linux_chromium_app(chromium_bin, url, win_state, stop_event, httpd, server):
                    return 0
                print(
                    "[CortexScope v3.4.10] Chromium --app exited early; falling back to GTK/WebKit2GTK.",
                    flush=True,
                )

    if _should_disable_webkit_dmabuf():
        # Avoid WebKit2GTK 4.1 blank-window / GBM buffer bugs on proprietary NVIDIA Wayland
        os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

    try:
        import webview
    except Exception as exc:
        if not sys.platform.startswith("win"):
            print(
                f"[CortexScope v3.4.10] Desktop shell unavailable ({exc}); falling back to browser mode.",
                flush=True,
            )
            webbrowser.open(url)
            _serve_until_interrupt(stop_event, httpd, server)
            return 0
        stop_event.set()
        httpd.shutdown()
        server.shutdown()
        raise

    api = WindowAPI()
    create_kwargs = dict(
        title="CortexScope Studio v3.4.10",
        url=url,
        width=win_state["width"],
        height=win_state["height"],
        min_size=(760, 480),
        resizable=True,
        frameless=False,
        easy_drag=False,
        background_color="#1e1f22",
        js_api=api,
    )
    if "x" in win_state and "y" in win_state and not is_linux_wayland:
        create_kwargs["x"] = win_state["x"]
        create_kwargs["y"] = win_state["y"]
    window = webview.create_window(**create_kwargs)
    api.set_window(window)

    normal_bounds = {
        "width": win_state["width"],
        "height": win_state["height"],
        **({"x": win_state["x"], "y": win_state["y"]} if ("x" in win_state and "y" in win_state and not is_linux_wayland) else {}),
    }

    def track_bounds(*_a) -> None:
        if not api.is_maximized():
            w = getattr(window, "width", None)
            h = getattr(window, "height", None)
            x = getattr(window, "x", None)
            y = getattr(window, "y", None)
            if w is not None and int(w) > 0:
                normal_bounds["width"] = int(w)
            if h is not None and int(h) > 0:
                normal_bounds["height"] = int(h)
            if x is not None and y is not None:
                normal_bounds["x"] = int(x)
                normal_bounds["y"] = int(y)

    window.events.resized += track_bounds
    window.events.moved += track_bounds

    def on_closing() -> None:
        _save_window_state(window, api.is_maximized(), normal_bounds)

    window.events.closing += on_closing

    if sys.platform.startswith("win"):
        WinChrome = _load_winchrome()
        navigated_with_nc = [False]

        def on_before_show() -> None:
            form = window.native
            wv = getattr(form, "webview", None)
            if form is None or wv is None:
                return
            chrome = WinChrome.Attach(form, wv, 40, 46)
            api.set_chrome(chrome)

            def apply_wv_settings(cwv) -> None:
                cwv.Settings.IsNonClientRegionSupportEnabled = True
                cwv.Settings.IsZoomControlEnabled = False
                chrome.SetCoreWebView2(cwv)

            def on_wv_ready(sender, event_args) -> None:
                if not event_args.IsSuccess or sender.CoreWebView2 is None:
                    return
                apply_wv_settings(sender.CoreWebView2)
                if not navigated_with_nc[0] and sender.Source is not None:
                    navigated_with_nc[0] = True
                    sender.CoreWebView2.Navigate(sender.Source.AbsoluteUri)

            wv.CoreWebView2InitializationCompleted += on_wv_ready
            if wv.CoreWebView2 is not None:
                apply_wv_settings(wv.CoreWebView2)
            if win_state.get("maximized"):
                chrome.ToggleMaximize()

        window.events.before_show += on_before_show

    try:
        webview.start(debug=False)
    except Exception as exc:
        if not sys.platform.startswith("win"):
            print(
                f"[CortexScope v3.4.10] pywebview failed to start ({exc}); falling back to browser mode.",
                flush=True,
            )
            webbrowser.open(url)
            _serve_until_interrupt(stop_event, httpd, server)
            return 0
        stop_event.set()
        httpd.shutdown()
        server.shutdown()
        raise
    else:
        stop_event.set()
        httpd.shutdown()
        server.shutdown()
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
