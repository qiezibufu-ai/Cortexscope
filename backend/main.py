"""CortexScope Studio v2 entrypoint: dynamic HTTP/WS servers + pywebview frameless desktop shell."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import functools
import socket
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import websockets

# Allow running directly as `python backend/main.py` or frozen PyInstaller exe
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.server import CortexScopeServer


def _get_web_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "web_dist"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "web_dist"


def _pick_free_port(preferred: int = 0) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", preferred))
        return int(s.getsockname()[1])


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


def _start_http_server(web_dir: Path, port: int) -> ThreadingHTTPServer:
    handler = functools.partial(_QuietHandler, directory=str(web_dir))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True, name="CortexScope-HTTP")
    thread.start()
    return httpd


def _run_ws_server(server: CortexScopeServer, ws_port: int, stop_event: threading.Event) -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def runner() -> None:
        async with websockets.serve(
            server.ws_handler,
            "127.0.0.1",
            ws_port,
            max_size=128 * 1024 * 1024,
            ping_interval=20,
            ping_timeout=20,
        ):
            while not stop_event.is_set():
                await asyncio.sleep(0.1)

    try:
        loop.run_until_complete(runner())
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

    def set_window(self, window) -> None:
        self._window = window

    def set_chrome(self, chrome) -> None:
        self._chrome = chrome

    def _get_hwnd(self) -> int:
        if not self._window or self._window.native is None:
            return 0
        return int(self._window.native.Handle.ToInt64())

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

    ELF_FILE_TYPES = ("ELF AXF Firmware (*.elf;*.axf)", "All files (*.*)")
    SVD_FILE_TYPES = ("CMSIS SVD Files (*.svd)", "All files (*.*)")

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


def main() -> int:
    parser = argparse.ArgumentParser(description="CortexScope Studio v2")
    parser.add_argument("--headless", action="store_true", help="Run HTTP+WS servers without opening pywebview window")
    parser.add_argument("--http-port", type=int, default=0, help="HTTP port (0 = auto)")
    parser.add_argument("--ws-port", type=int, default=0, help="WebSocket port (0 = auto)")
    parser.add_argument("--self-test", action="store_true", help="Verify startup/imports/ports and exit 0")
    args = parser.parse_args()

    web_dir = _get_web_dir()
    http_port = _pick_free_port(args.http_port)
    ws_port = _pick_free_port(args.ws_port)

    server = CortexScopeServer()
    stop_event = threading.Event()
    httpd = _start_http_server(web_dir, http_port)
    ws_thread = threading.Thread(
        target=_run_ws_server,
        args=(server, ws_port, stop_event),
        daemon=True,
        name="CortexScope-WS",
    )
    ws_thread.start()

    url = f"http://127.0.0.1:{http_port}/?ws_port={ws_port}"
    print(f"[CortexScope v2] UI={url}  WS=ws://127.0.0.1:{ws_port}  web_dist={web_dir}", flush=True)

    if args.self_test:
        time.sleep(0.3)
        stop_event.set()
        httpd.shutdown()
        server.shutdown()
        print("[CortexScope v2] SELF-TEST OK", flush=True)
        return 0

    if args.headless:
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            stop_event.set()
            httpd.shutdown()
            server.shutdown()
        return 0

    import webview
    api = WindowAPI()
    window = webview.create_window(
        title="CortexScope Studio v2",
        url=url,
        width=1440,
        height=900,
        min_size=(1024, 680),
        resizable=True,
        frameless=False,
        easy_drag=False,
        background_color="#1e1f22",
        js_api=api,
    )
    api.set_window(window)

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

            def on_wv_ready(sender, args) -> None:
                if not args.IsSuccess or sender.CoreWebView2 is None:
                    return
                sender.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
                chrome.SetCoreWebView2(sender.CoreWebView2)
                if not navigated_with_nc[0] and sender.Source is not None:
                    navigated_with_nc[0] = True
                    sender.CoreWebView2.Navigate(sender.Source.AbsoluteUri)

            wv.CoreWebView2InitializationCompleted += on_wv_ready
            if wv.CoreWebView2 is not None:
                wv.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
                chrome.SetCoreWebView2(wv.CoreWebView2)

        window.events.before_show += on_before_show

    try:
        webview.start(debug=False)
    finally:
        stop_event.set()
        httpd.shutdown()
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
