#!/usr/bin/env bash
set -euo pipefail
export PATH="${HOME}/.local/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

NO_APT=0
NO_UDEV=0
BUILD_FRONTEND=0
BUILD_DIST=0
RUN_APP=0

for arg in "$@"; do
  case "$arg" in
    --no-apt) NO_APT=1 ;;
    --no-udev) NO_UDEV=1 ;;
    --build-frontend) BUILD_FRONTEND=1 ;;
    --build-dist) BUILD_DIST=1 ;;
    --run) RUN_APP=1 ;;
    -h|--help)
      cat <<'EOF'
Usage: ./packaging/linux/setup_ubuntu.sh [options]

Options:
  --no-apt          Skip apt-get dependency installation
  --no-udev         Skip installing udev rules and adding user to dialout/plugdev
  --build-frontend  Force rebuilding frontend/ into backend/web_dist
  --build-dist      Also build Linux .tar.gz and .deb via build_dist.py
  --run             Launch CortexScope Studio after checks complete
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

echo "=== CortexScope Studio Ubuntu Setup ==="
if [[ -f /etc/os-release ]]; then
  grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release || true
fi
/usr/bin/python3 --version

if [[ "$NO_APT" -eq 0 ]]; then
  APT_PKGS=(
    python3-venv
    python3-gi
    python3-gi-cairo
    gir1.2-gtk-3.0
    gir1.2-soup-3.0
    gir1.2-webkit2-4.1
    libwebkit2gtk-4.1-0
    libusb-1.0-0
    openocd
    dpkg-dev
  )
  if [[ "$BUILD_FRONTEND" -eq 1 ]] || [[ ! -f "${REPO_ROOT}/backend/web_dist/index.html" ]]; then
    if ! command -v npm >/dev/null 2>&1; then
      APT_PKGS+=(nodejs npm)
    fi
  fi
  echo "[apt] Installing: ${APT_PKGS[*]}"
  sudo apt-get update
  sudo apt-get install -y --no-install-recommends "${APT_PKGS[@]}"
fi

if [[ "$NO_UDEV" -eq 0 ]]; then
  echo "[udev] Installing 99-cortexscope-debuggers.rules"
  sudo cp "${SCRIPT_DIR}/99-cortexscope-debuggers.rules" /etc/udev/rules.d/
  sudo udevadm control --reload-rules
  sudo udevadm trigger
  sudo usermod -aG dialout,plugdev "$USER" || true
  echo "[udev] Added $USER to dialout,plugdev (re-login if permission changes do not apply immediately)."
fi

VENV_DIR="${REPO_ROOT}/.venv"
if [[ ! -d "$VENV_DIR" ]]; then
  echo "[venv] Creating ${VENV_DIR} (--system-site-packages for python3-gi)"
  /usr/bin/python3 -m venv --system-site-packages "$VENV_DIR"
fi

"${VENV_DIR}/bin/pip" install --upgrade pip
if [[ "$BUILD_DIST" -eq 1 ]]; then
  "${VENV_DIR}/bin/pip" install -r "${REPO_ROOT}/requirements.txt"
else
  if ! "${VENV_DIR}/bin/pip" install -r "${REPO_ROOT}/requirements.txt"; then
    echo "[venv] Full requirements failed (likely pyinstaller wheel on brand-new Python); installing runtime core..."
    "${VENV_DIR}/bin/pip" install websockets pyelftools pyserial pywebview
  fi
fi

if [[ "$BUILD_FRONTEND" -eq 1 ]] || [[ ! -f "${REPO_ROOT}/backend/web_dist/index.html" ]]; then
  echo "[frontend] Building Vite production bundle"
  (cd "${REPO_ROOT}/frontend" && npm ci && npm run build)
fi

echo "[check] Running linux_doctor.py"
"${VENV_DIR}/bin/python" "${SCRIPT_DIR}/linux_doctor.py"

echo "[check] Running backend self-test"
"${VENV_DIR}/bin/python" "${REPO_ROOT}/backend/main.py" --self-test

if [[ "$BUILD_DIST" -eq 1 ]]; then
  echo "[dist] Packaging Linux .tar.gz and .deb"
  (cd "${REPO_ROOT}" && "${VENV_DIR}/bin/python" build_dist.py --skip-frontend --bundle-openocd --archive --deb)
fi

if [[ "$RUN_APP" -eq 1 ]]; then
  echo "[run] Launching CortexScope Studio"
  exec "${VENV_DIR}/bin/python" "${REPO_ROOT}/backend/main.py"
fi

echo
echo "Done! Launch with:"
echo "  ${VENV_DIR}/bin/python ${REPO_ROOT}/backend/main.py"
echo "  # Or browser fallback if desktop shell has issues:"
echo "  ${VENV_DIR}/bin/python ${REPO_ROOT}/backend/main.py --browser"
