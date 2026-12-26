# Third-Party Licenses

CortexScope Studio release packages include the following unmodified third-party binary distribution:

## xPack OpenOCD (v0.12.0-7)

- **Upstream project (OpenOCD)**: https://openocd.org/
- **Packaging distribution (xPack OpenOCD)**: https://github.com/xpack-dev-tools/openocd-xpack
- **License**: GNU General Public License v2.0 or later (GPL-2.0-or-later)
- **Bundled location**: `openocd/` alongside the CortexScope Studio executable
- **Complete license texts & component notices**: See `openocd/distro-info/licenses/` in the distributed archive or installation directory.

OpenOCD is launched as a separate external subprocess via its CLI and TCL RPC interface (`127.0.0.1:6666`), not statically or dynamically linked into CortexScope Studio.

Users may override the bundled OpenOCD executable at any time by setting the `CORTEXSCOPE_OPENOCD_PATH` environment variable to point to another `openocd` binary.
