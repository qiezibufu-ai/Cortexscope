"""Offline build & packaging script for CortexScope Studio v2.

Steps:
1. Build frontend production bundle with Vite into `backend/web_dist`.
2. Package Python backend + web_dist + pywebview into `dist/CortexScope/CortexScope.exe`.
3. Optionally update `%USERPROFILE%\\Desktop\\CortexScope.lnk` with `--update-shortcut`.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"
WEB_DIST = ROOT / "backend" / "web_dist"
ICON = ROOT / "assets" / "icon.ico"
WINCHROME_CS = ROOT / "backend" / "win_chrome.cs"
WINCHROME_DLL = ROOT / "backend" / "WinChrome.dll"
CSC_EXE = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
DIST_EXE = ROOT / "dist" / "CortexScope" / "CortexScope.exe"


def build_winchrome() -> None:
    if os.name != "nt":
        return
    if not CSC_EXE.is_file():
        raise RuntimeError(f".NET csc.exe not found: {CSC_EXE}")
    run([
        str(CSC_EXE),
        "/nologo",
        "/target:library",
        "/optimize",
        f"/out:{WINCHROME_DLL}",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        str(WINCHROME_CS),
    ], ROOT)
    if not WINCHROME_DLL.is_file():
        raise RuntimeError(f"Expected compiled DLL not found: {WINCHROME_DLL}")


def run(cmd: list[str], cwd: Path) -> None:
    print(f"[build] {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(cwd), check=True)


def build_frontend() -> None:
    npm = "npm.cmd" if os.name == "nt" else "npm"
    run([npm, "run", "build"], FRONTEND)
    if not (WEB_DIST / "index.html").is_file():
        raise RuntimeError(f"Frontend build missing {WEB_DIST / 'index.html'}")


def build_exe() -> None:
    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--noconsole",
        "--name", "CortexScope",
        "--icon", str(ICON),
        "--paths", str(ROOT),
        "--add-data", f"{WEB_DIST}{sep}web_dist",
        "--add-data", f"{ROOT / 'firmware_snippets'}{sep}firmware_snippets",
        "--add-binary", f"{WINCHROME_DLL}{sep}.",
        "--collect-all", "webview",
        "--collect-all", "elftools",
        "--hidden-import", "serial.tools.list_ports",
        "--hidden-import", "websockets.asyncio.server",
        "--hidden-import", "backend.drivers",
        str(ROOT / "backend" / "main.py"),
    ]
    run(cmd, ROOT)
    if not DIST_EXE.is_file():
        raise RuntimeError(f"Expected packaged binary not found: {DIST_EXE}")


def update_desktop_shortcut() -> None:
    if os.name != "nt":
        return
    lnk = Path.home() / "Desktop" / "CortexScope.lnk"
    ps = (
        f"$sh = New-Object -ComObject WScript.Shell; "
        f"$s = $sh.CreateShortcut('{lnk}'); "
        f"$s.TargetPath = '{DIST_EXE}'; "
        f"$s.WorkingDirectory = '{DIST_EXE.parent}'; "
        f"$s.IconLocation = '{DIST_EXE},0'; "
        f"$s.Description = 'CortexScope Studio v2.4.3 - Embedded Debugger & FOC Scope'; "
        f"$s.Save(); "
        f"Write-Host 'Updated shortcut:' $s.TargetPath"
    )
    run(["powershell", "-NoProfile", "-Command", ps], ROOT)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--update-shortcut", action="store_true")
    args = parser.parse_args()

    if not args.skip_frontend:
        build_frontend()
    build_winchrome()
    build_exe()
    if args.update_shortcut:
        update_desktop_shortcut()
    print(f"\n[build] DONE -> {DIST_EXE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
