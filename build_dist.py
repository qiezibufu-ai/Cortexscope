"""Offline build & packaging script for CortexScope Studio v2 (Windows & Linux).

Steps:
1. Build frontend production bundle with Vite into `backend/web_dist`.
2. On Windows, compile native `backend/WinChrome.dll` via .NET `csc.exe`.
3. Package Python backend + web_dist + pywebview into `dist/CortexScope/`.
4. Optionally bundle pinned xPack OpenOCD (`--bundle-openocd`) or a local tree (`--openocd-dir`)
   into `dist/CortexScope/openocd/`.
5. Optionally update Desktop shortcut on Windows (`--update-shortcut`).
6. Optionally create release archives (`--archive`: `.zip` on Windows, `.tar.gz` on Linux)
   and Debian package (`--deb` on Linux when `dpkg-deb` is available).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"
WEB_DIST = ROOT / "backend" / "web_dist"
ICON_ICO = ROOT / "assets" / "icon.ico"
ICON_PNG = ROOT / "assets" / "icon.png"
WINCHROME_CS = ROOT / "backend" / "win_chrome.cs"
WINCHROME_DLL = ROOT / "backend" / "WinChrome.dll"
CSC_EXE = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
LINUX_PKG_DIR = ROOT / "packaging" / "linux"
THIRD_PARTY_LICENSES = ROOT / "THIRD_PARTY_LICENSES.md"
VENDOR_CACHE_DIR = ROOT / "build" / "vendor_cache"
DIST_ROOT = ROOT / "dist"
DIST_DIR = DIST_ROOT / "CortexScope"
DIST_EXE = DIST_DIR / ("CortexScope.exe" if os.name == "nt" else "CortexScope")

XPACK_OPENOCD_VERSION = "0.12.0-7"
XPACK_OPENOCD_ASSETS: dict[tuple[str, str], tuple[str, str, str]] = {
    ("win32", "x64"): (
        f"https://github.com/xpack-dev-tools/openocd-xpack/releases/download/v{XPACK_OPENOCD_VERSION}/xpack-openocd-{XPACK_OPENOCD_VERSION}-win32-x64.zip",
        "6bfd3c97135aafef8affc9af1acf34fd0e2b9ca26044506f6abd7f95b7630052",
        f"xpack-openocd-{XPACK_OPENOCD_VERSION}-win32-x64.zip",
    ),
    ("linux", "x86_64"): (
        f"https://github.com/xpack-dev-tools/openocd-xpack/releases/download/v{XPACK_OPENOCD_VERSION}/xpack-openocd-{XPACK_OPENOCD_VERSION}-linux-x64.tar.gz",
        "94b3790983beaf8ed57e646c0620dd66d705fddae03d290823a6ed3b439468d6",
        f"xpack-openocd-{XPACK_OPENOCD_VERSION}-linux-x64.tar.gz",
    ),
}


def get_version() -> str:
    pkg_json = FRONTEND / "package.json"
    data = json.loads(pkg_json.read_text(encoding="utf-8"))
    ver = str(data.get("version", "2.7.0")).strip()
    return ver or "2.7.0"


def _arch_tag() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "x64" if os.name == "nt" else "x86_64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return m or "unknown"


def _deb_arch() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return m or "amd64"


def run(cmd: list[str], cwd: Path) -> None:
    print(f"[build] {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(cwd), check=True)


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


def build_frontend() -> None:
    npm = "npm.cmd" if os.name == "nt" else "npm"
    run([npm, "run", "build"], FRONTEND)
    if not (WEB_DIST / "index.html").is_file():
        raise RuntimeError(f"Frontend build missing {WEB_DIST / 'index.html'}")


def _copy_common_extras() -> None:
    for fname in ("LICENSE", "CHANGELOG.md", "THIRD_PARTY_LICENSES.md"):
        src_file = ROOT / fname
        if src_file.is_file():
            shutil.copy2(src_file, DIST_DIR / fname)
    for dname in ("plugin_sdk", "firmware_snippets"):
        src_dir = ROOT / dname
        if src_dir.is_dir():
            dst_dir = DIST_DIR / dname
            if dst_dir.exists():
                shutil.rmtree(dst_dir)
            shutil.copytree(src_dir, dst_dir)
    if os.name == "nt":
        return
    if ICON_PNG.is_file():
        shutil.copy2(ICON_PNG, DIST_DIR / "icon.png")
    readme = ROOT / "README.md"
    if readme.is_file():
        shutil.copy2(readme, DIST_DIR / "README.md")
    if LINUX_PKG_DIR.is_dir():
        for name in ("99-cortexscope-debuggers.rules", "cortexscope.desktop", "install.sh", "linux_doctor.py"):
            src = LINUX_PKG_DIR / name
            if src.is_file():
                dst = DIST_DIR / name
                shutil.copy2(src, dst)
                if name in ("install.sh", "linux_doctor.py"):
                    mode = dst.stat().st_mode
                    dst.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _prune_linux_system_libs() -> None:
    """Remove host-ABI-sensitive system libraries and GTK runtime data from PyInstaller bundle.

    Allows an Ubuntu 24.04 CI binary to load the target host's GTK 3.0, WebKit2GTK 4.1,
    GIO/GLib, libmount, systemd, udev, and X11/Wayland stack cleanly on Ubuntu 26.04+
    while preserving libpython*.so*, *.cpython-*.so extensions, and package-internal dirs.
    """
    if os.name == "nt":
        return
    internal_dir = DIST_DIR / "_internal"
    if not internal_dir.is_dir():
        return
    removed_libs = 0
    for entry in internal_dir.iterdir():
        if (
            (entry.is_file() or entry.is_symlink())
            and entry.name.startswith("lib")
            and ".so" in entry.name
            and not entry.name.startswith("libpython")
        ):
            try:
                entry.unlink()
                removed_libs += 1
            except OSError:
                pass
    removed_dirs = 0
    for rel in ("gi_typelibs", "gio_modules", os.path.join("lib", "gdk-pixbuf"), "share"):
        target = internal_dir / rel
        if target.is_dir() or target.is_symlink():
            try:
                if target.is_symlink():
                    target.unlink()
                else:
                    shutil.rmtree(target)
                removed_dirs += 1
            except OSError:
                pass
    if removed_libs or removed_dirs:
        print(
            f"[build] Pruned {removed_libs} host-sensitive Linux system lib(s) and "
            f"{removed_dirs} GTK/GIO runtime dir(s) from _internal/",
            flush=True,
        )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_verified_archive(url: str, expected_sha256: str, filename: str) -> Path:
    VENDOR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = VENDOR_CACHE_DIR / filename
    if cached.is_file():
        actual = _sha256_file(cached)
        if actual.lower() == expected_sha256.lower():
            print(f"[openocd] Using verified cache: {cached}", flush=True)
            return cached
        print(f"[openocd] Cached checksum mismatch ({actual}); re-downloading...", flush=True)
        cached.unlink()

    print(f"[openocd] Downloading {url}", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "CortexScope-Build"})
    tmp = cached.with_suffix(cached.suffix + ".part")
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
        shutil.copyfileobj(resp, out)
    actual = _sha256_file(tmp)
    if actual.lower() != expected_sha256.lower():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA256 mismatch for {filename}: expected {expected_sha256}, got {actual}"
        )
    os.replace(tmp, cached)
    print(f"[openocd] Verified SHA256: {actual}", flush=True)
    return cached


def _find_openocd_root(base_dir: Path) -> Path:
    exe_name = "openocd.exe" if os.name == "nt" else "openocd"
    if (base_dir / "bin" / exe_name).is_file() and (base_dir / "openocd" / "scripts").is_dir():
        return base_dir
    for child in sorted(base_dir.iterdir()):
        if child.is_dir() and (child / "bin" / exe_name).is_file() and (child / "openocd" / "scripts").is_dir():
            return child
    raise RuntimeError(f"Could not find OpenOCD root (bin/{exe_name} + openocd/scripts) inside {base_dir}")


def bundle_openocd(openocd_dir: Optional[Path] = None) -> Path:
    exe_name = "openocd.exe" if os.name == "nt" else "openocd"
    dst = DIST_DIR / "openocd"
    if dst.exists():
        shutil.rmtree(dst)

    if openocd_dir is not None:
        src_root = _find_openocd_root(openocd_dir.resolve())
        print(f"[openocd] Copying local OpenOCD from {src_root} -> {dst}", flush=True)
        shutil.copytree(src_root, dst, symlinks=True)
    else:
        key = (sys.platform if os.name != "nt" else "win32", _arch_tag())
        if key not in XPACK_OPENOCD_ASSETS:
            raise RuntimeError(f"No pinned xPack OpenOCD asset configured for platform {key}")
        url, sha256, filename = XPACK_OPENOCD_ASSETS[key]
        archive_path = _download_verified_archive(url, sha256, filename)
        with tempfile.TemporaryDirectory(prefix="cortexscope-openocd-") as tmp:
            extract_dir = Path(tmp) / "extract"
            extract_dir.mkdir(parents=True, exist_ok=True)
            if filename.endswith(".zip"):
                with zipfile.ZipFile(archive_path, "r") as zf:
                    zf.extractall(extract_dir)
            elif filename.endswith(".tar.gz"):
                with tarfile.open(archive_path, "r:gz") as tf:
                    if hasattr(tarfile, "tar_filter"):
                        tf.extractall(extract_dir, filter="tar")
                    else:
                        tf.extractall(extract_dir)
            else:
                raise RuntimeError(f"Unsupported archive format: {filename}")
            src_root = _find_openocd_root(extract_dir)
            shutil.copytree(src_root, dst, symlinks=True)

    exe_path = dst / "bin" / exe_name
    if os.name != "nt" and exe_path.is_file():
        mode = exe_path.stat().st_mode
        exe_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    stm32_cfg = dst / "openocd" / "scripts" / "target" / "stm32f4x.cfg"
    if not exe_path.is_file():
        raise RuntimeError(f"Bundled OpenOCD executable missing: {exe_path}")
    if not stm32_cfg.is_file():
        raise RuntimeError(f"Bundled OpenOCD scripts missing: {stm32_cfg}")
    print(f"[openocd] Bundled -> {dst}", flush=True)
    return dst


def build_exe() -> None:
    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name", "CortexScope",
        "--paths", str(ROOT),
        "--add-data", f"{WEB_DIST}{sep}web_dist",
        "--add-data", f"{ROOT / 'firmware_snippets'}{sep}firmware_snippets",
        "--add-data", f"{ROOT / 'backend' / 'targets'}{sep}targets",
        "--add-data", f"{ROOT / 'backend' / 'demo_assets'}{sep}demo_assets",
        "--collect-all", "webview",
        "--collect-all", "elftools",
        "--hidden-import", "serial.tools.list_ports",
        "--hidden-import", "websockets.asyncio.server",
        "--hidden-import", "backend.drivers",
        "--hidden-import", "backend.drivers.cmsis_dap",
        "--hidden-import", "backend.drivers.cmsis_dap_rtt",
    ]
    if os.name == "nt":
        cmd += [
            "--noconsole",
            "--icon", str(ICON_ICO),
            "--add-binary", f"{WINCHROME_DLL}{sep}.",
        ]
    else:
        cmd += ["--hidden-import", "webview.platforms.gtk"]
        if importlib.util.find_spec("gi") is not None:
            cmd += [
                "--collect-submodules", "gi",
                "--hidden-import", "gi.repository.WebKit2",
                "--hidden-import", "gi.repository.Soup",
            ]

    cmd.append(str(ROOT / "backend" / "main.py"))
    run(cmd, ROOT)
    if not DIST_EXE.is_file():
        raise RuntimeError(f"Expected packaged binary not found: {DIST_EXE}")
    _prune_linux_system_libs()
    _copy_common_extras()


def update_desktop_shortcut() -> None:
    if os.name != "nt":
        return
    ver = get_version()
    lnk = str(Path.home() / "Desktop" / "CortexScope.lnk").replace("'", "''")
    exe = str(DIST_EXE).replace("'", "''")
    wd = str(DIST_EXE.parent).replace("'", "''")
    ps = (
        f"$sh = New-Object -ComObject WScript.Shell; "
        f"$s = $sh.CreateShortcut('{lnk}'); "
        f"$s.TargetPath = '{exe}'; "
        f"$s.WorkingDirectory = '{wd}'; "
        f"$s.IconLocation = '{exe},0'; "
        f"$s.Description = 'CortexScope Studio v{ver} - Embedded Debugger & FOC Scope'; "
        f"$s.Save(); "
        f"Write-Host 'Updated shortcut:' $s.TargetPath"
    )
    run(["powershell", "-NoProfile", "-Command", ps], ROOT)


def _write_sha256_sidecar(archive_path: Path) -> Path:
    digest = _sha256_file(archive_path)
    sidecar = archive_path.with_name(archive_path.name + ".sha256")
    sidecar.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8", newline="\n")
    print(f"[archive] SHA256 -> {sidecar} ({digest})", flush=True)
    return sidecar


def create_archive() -> Path:
    ver = get_version()
    arch = _arch_tag()
    if os.name == "nt":
        out = DIST_ROOT / f"CortexScope-v{ver}-windows-{arch}.zip"
        if out.exists():
            out.unlink()
        print(f"[archive] Creating {out}", flush=True)
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for item in sorted(DIST_DIR.rglob("*")):
                if item.is_file():
                    zf.write(item, item.relative_to(DIST_ROOT))
        _write_sha256_sidecar(out)
        return out

    out = DIST_ROOT / f"CortexScope-v{ver}-linux-{arch}.tar.gz"
    if out.exists():
        out.unlink()
    print(f"[archive] Creating {out}", flush=True)
    with tarfile.open(out, "w:gz") as tf:
        tf.add(DIST_DIR, arcname=DIST_DIR.name)
    _write_sha256_sidecar(out)
    return out


def create_deb() -> Path:
    if os.name == "nt":
        raise RuntimeError("--deb is only supported on Linux.")
    dpkg_deb = shutil.which("dpkg-deb")
    if not dpkg_deb:
        raise RuntimeError("dpkg-deb not found. Install dpkg-dev first.")

    ver = get_version()
    arch = _deb_arch()
    out = DIST_ROOT / f"cortexscope_{ver}_{arch}.deb"
    if out.exists():
        out.unlink()

    with tempfile.TemporaryDirectory(prefix="cortexscope-deb-") as tmp:
        stage = Path(tmp) / "pkg"
        debian_dir = stage / "DEBIAN"
        opt_dir = stage / "opt" / "cortexscope"
        bin_dir = stage / "usr" / "bin"
        apps_dir = stage / "usr" / "share" / "applications"
        icon_dir = stage / "usr" / "share" / "icons" / "hicolor" / "256x256" / "apps"
        udev_dir = stage / "lib" / "udev" / "rules.d"

        for d in (debian_dir, opt_dir.parent, bin_dir, apps_dir, icon_dir, udev_dir):
            d.mkdir(parents=True, exist_ok=True)

        shutil.copytree(DIST_DIR, opt_dir, symlinks=True)
        os.symlink("/opt/cortexscope/CortexScope", bin_dir / "cortexscope")

        desktop_src = LINUX_PKG_DIR / "cortexscope.desktop"
        if desktop_src.is_file():
            shutil.copy2(desktop_src, apps_dir / "cortexscope.desktop")
        if ICON_PNG.is_file():
            shutil.copy2(ICON_PNG, icon_dir / "cortexscope.png")
        udev_src = LINUX_PKG_DIR / "99-cortexscope-debuggers.rules"
        if udev_src.is_file():
            shutil.copy2(udev_src, udev_dir / "99-cortexscope-debuggers.rules")

        has_bundled_openocd = (DIST_DIR / "openocd").is_dir()
        recommends_line = "" if has_bundled_openocd else "Recommends: openocd\n"
        control = (
            "Package: cortexscope\n"
            f"Version: {ver}\n"
            "Section: devel\n"
            "Priority: optional\n"
            f"Architecture: {arch}\n"
            "Maintainer: CrowieHuang <qiezibufu@gmail.com>\n"
            "Depends: libc6, libusb-1.0-0, libwebkit2gtk-4.1-0 | libwebkit2gtk-4.0-37, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0, gir1.2-gtk-3.0\n"
            f"{recommends_line}"
            "Description: Embedded SWD/RTT Debugger and High-Speed FOC Oscilloscope\n"
            " CortexScope Studio connects to STM32 targets via OpenOCD/DAPLink/ST-Link/J-Link\n"
            " for live watch sampling, RTT streaming, ELF/SVD inspection, and FFT/FOC plots.\n"
        )
        debian_dir.chmod(0o755)
        control_path = debian_dir / "control"
        control_path.write_text(control, encoding="utf-8")
        control_path.chmod(0o644)

        postinst = (
            "#!/bin/sh\n"
            "set -e\n"
            "if command -v udevadm >/dev/null 2>&1; then\n"
            "  udevadm control --reload-rules >/dev/null 2>&1 || true\n"
            "  udevadm trigger >/dev/null 2>&1 || true\n"
            "fi\n"
            "if command -v update-desktop-database >/dev/null 2>&1; then\n"
            "  update-desktop-database /usr/share/applications >/dev/null 2>&1 || true\n"
            "fi\n"
            "exit 0\n"
        )
        postinst_path = debian_dir / "postinst"
        postinst_path.write_text(postinst, encoding="utf-8")
        postinst_path.chmod(0o755)

        run([dpkg_deb, "--build", "--root-owner-group", str(stage), str(out)], ROOT)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--update-shortcut", action="store_true")
    parser.add_argument("--bundle-openocd", action="store_true", help=f"Download & bundle xPack OpenOCD v{XPACK_OPENOCD_VERSION}")
    parser.add_argument("--openocd-dir", type=str, default="", help="Bundle an existing local OpenOCD directory into dist/CortexScope/openocd")
    parser.add_argument("--archive", action="store_true", help="Create .zip (Windows) or .tar.gz (Linux) release archive")
    parser.add_argument("--deb", action="store_true", help="Create .deb package (Linux only)")
    args = parser.parse_args()

    if not args.skip_frontend:
        build_frontend()
    build_winchrome()
    build_exe()
    if args.openocd_dir:
        bundle_openocd(Path(args.openocd_dir))
    elif args.bundle_openocd:
        bundle_openocd()
    if args.update_shortcut:
        update_desktop_shortcut()
    if args.archive:
        arc = create_archive()
        print(f"[build] ARCHIVE -> {arc}")
    if args.deb:
        deb = create_deb()
        print(f"[build] DEB -> {deb}")
    print(f"\n[build] DONE -> {DIST_EXE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
