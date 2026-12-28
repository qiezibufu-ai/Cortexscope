#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/cortexscope"
BIN_DIR="${HOME}/.local/bin"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
LAUNCHER="${BIN_DIR}/cortexscope"
DESKTOP_FILE="${DESKTOP_DIR}/cortexscope.desktop"
ICON_FILE="${ICON_DIR}/cortexscope.png"

if [[ "${1:-}" == "--uninstall" ]]; then
  rm -rf "${APP_DIR}" "${LAUNCHER}" "${DESKTOP_FILE}" "${ICON_FILE}"
  if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${DESKTOP_DIR}" >/dev/null 2>&1 || true
  fi
  echo "Uninstalled CortexScope Studio from ${APP_DIR}"
  exit 0
fi

if [[ ! -x "${SCRIPT_DIR}/CortexScope" ]]; then
  echo "ERROR: ${SCRIPT_DIR}/CortexScope not found or not executable." >&2
  exit 1
fi

SRC_REAL="$(realpath "${SCRIPT_DIR}" 2>/dev/null || (cd "${SCRIPT_DIR}" && pwd -P))"
APP_REAL="$(realpath -m "${APP_DIR}" 2>/dev/null || printf '%s' "${APP_DIR}")"

mkdir -p "${APP_DIR}" "${BIN_DIR}" "${DESKTOP_DIR}" "${ICON_DIR}"
if [[ "${SRC_REAL}" != "${APP_REAL}" ]]; then
  rm -rf "${APP_DIR:?}/"*
  cp -a "${SCRIPT_DIR}/." "${APP_DIR}/"
  chmod +x "${APP_DIR}/CortexScope"
else
  echo "Already installed in ${APP_DIR}; refreshing launcher and desktop entry."
fi

ln -sfn "${APP_DIR}/CortexScope" "${LAUNCHER}"
if [[ -f "${APP_DIR}/icon.png" ]]; then
  cp -f "${APP_DIR}/icon.png" "${ICON_FILE}"
fi
if [[ -f "${APP_DIR}/cortexscope.desktop" ]]; then
  sed "s|^Exec=cortexscope$|Exec=${LAUNCHER}|" "${APP_DIR}/cortexscope.desktop" > "${DESKTOP_FILE}"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${DESKTOP_DIR}" >/dev/null 2>&1 || true
fi

echo "Installed CortexScope Studio to ${APP_DIR}"
echo "Launcher: ${LAUNCHER}"
echo
echo "Optional: grant non-root USB access to DAPLink / Horco / ST-Link / J-Link / WCH probes:"
echo "  sudo cp \"${APP_DIR}/99-cortexscope-debuggers.rules\" /etc/udev/rules.d/"
echo "  sudo udevadm control --reload-rules && sudo udevadm trigger"
echo "  sudo usermod -aG dialout,plugdev \"\$USER\"   # then re-login"
echo
echo "Note: native CMSIS-DAP v2 requires libusb-1.0-0 (included automatically by .deb)."
if [[ -f "${APP_DIR}/linux_doctor.py" ]]; then
  echo "Diagnostic check: python3 \"${APP_DIR}/linux_doctor.py\""
fi
echo "If desktop shell libraries (GTK/WebKit2GTK) are unavailable, run: cortexscope --browser"
