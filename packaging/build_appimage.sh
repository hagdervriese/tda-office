#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained tda-office-<version>-x86_64.AppImage locally on Arch Linux
# (or any standard Linux host) using PyInstaller + appimagetool.
# Output matches appima's GitHub Releases convention:
#   dist/tda-office-<version>-x86_64.AppImage
#   dist/SHA256SUMS

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
ARCH="${ARCH:-$(uname -m)}"
VERSION="$("${PYTHON_BIN}" -c 'import tda_office; print(tda_office.__version__)')"
BUILD_DIR="${REPO_ROOT}/build/appimage"
APPDIR="${BUILD_DIR}/AppDir"
DIST_DIR="${REPO_ROOT}/dist"
OUT_NAME="tda-office-${VERSION}-${ARCH}.AppImage"
OUT_PATH="${DIST_DIR}/${OUT_NAME}"

if ! "${PYTHON_BIN}" -m PyInstaller --version >/dev/null 2>&1; then
  echo "Error: PyInstaller is not available in ${PYTHON_BIN}." >&2
  echo "Tip: create a build venv (e.g. python3 -m venv .venv-build && .venv-build/bin/pip install PySide6-Essentials pyinstaller)" >&2
  echo "     then run: PYTHON_BIN=.venv-build/bin/python bash packaging/build_appimage.sh" >&2
  exit 1
fi

echo "==> Building TDA-Office ${VERSION} (${ARCH}) AppImage"
rm -rf "${BUILD_DIR}"
mkdir -p "${APPDIR}/usr/bin" "${APPDIR}/usr/lib" "${APPDIR}/usr/share/icons/hicolor/scalable/apps" "${DIST_DIR}"

# 1. Freeze Python + PySide6 (Qt 6) + tda_office with PyInstaller
"${PYTHON_BIN}" -m PyInstaller \
  --noconfirm \
  --clean \
  --onedir \
  --name tda-office-bin \
  --distpath "${BUILD_DIR}/pyinstaller-dist" \
  --workpath "${BUILD_DIR}/pyinstaller-work" \
  --specpath "${BUILD_DIR}" \
  --paths "${REPO_ROOT}" \
  --add-data "${REPO_ROOT}/tda_office/gui/assets:tda_office/gui/assets" \
  --collect-submodules tda_office \
  --hidden-import PySide6.QtSvg \
  --hidden-import PySide6.QtPrintSupport \
  --exclude-module PySide6.QtWebEngineCore \
  --exclude-module PySide6.QtWebEngineWidgets \
  --exclude-module PySide6.QtQuick \
  --exclude-module PySide6.QtQml \
  --exclude-module PySide6.QtMultimedia \
  --exclude-module PySide6.QtMultimediaWidgets \
  --exclude-module PySide6.Qt3DCore \
  --exclude-module PySide6.Qt3DRender \
  --exclude-module PySide6.QtPdf \
  --exclude-module PySide6.QtSql \
  --exclude-module PySide6.QtCharts \
  --exclude-module PySide6.QtDataVisualization \
  --exclude-module PySide6.QtSensors \
  --exclude-module PySide6.QtPositioning \
  --exclude-module PySide6.QtBluetooth \
  --exclude-module PySide6.QtNfc \
  --exclude-module PySide6.QtSerialPort \
  --exclude-module PySide6.QtTest \
  --exclude-module tkinter \
  "${REPO_ROOT}/packaging/entrypoint.py"

mv "${BUILD_DIR}/pyinstaller-dist/tda-office-bin" "${APPDIR}/usr/lib/tda-office"

# 2. Desktop entry & scalable SVG icon (inspected safely by appima)
cp packaging/tda-office.desktop "${APPDIR}/tda-office.desktop"
printf 'X-AppImage-Version=%s\n' "${VERSION}" >> "${APPDIR}/tda-office.desktop"
cp tda_office/gui/assets/tda-office.svg "${APPDIR}/tda-office.svg"
cp tda_office/gui/assets/tda-office.svg "${APPDIR}/.DirIcon"
cp tda_office/gui/assets/tda-office.svg "${APPDIR}/usr/share/icons/hicolor/scalable/apps/tda-office.svg"

# 3. AppRun launcher
cat > "${APPDIR}/AppRun" <<'EOF'
#!/bin/sh
set -eu
HERE="$(dirname "$(readlink -f "$0")")"
export APPDIR="${HERE}"
exec "${HERE}/usr/lib/tda-office/tda-office-bin" "$@"
EOF
chmod 0755 "${APPDIR}/AppRun"

# 4. Locate or download official appimagetool
if command -v appimagetool >/dev/null 2>&1; then
  APPIMAGETOOL="$(command -v appimagetool)"
else
  APPIMAGETOOL="${BUILD_DIR}/appimagetool-${ARCH}.AppImage"
  if [[ ! -x "${APPIMAGETOOL}" ]]; then
    echo "==> Downloading appimagetool (${ARCH})"
    curl -fsSL \
      "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-${ARCH}.AppImage" \
      -o "${APPIMAGETOOL}"
    chmod 0755 "${APPIMAGETOOL}"
  fi
fi

# 5. Build AppImage
echo "==> Packaging ${OUT_PATH}"
if [[ "${APPIMAGETOOL}" == *.AppImage ]]; then
  ARCH="${ARCH}" "${APPIMAGETOOL}" --appimage-extract-and-run --no-appstream "${APPDIR}" "${OUT_PATH}"
else
  ARCH="${ARCH}" "${APPIMAGETOOL}" --no-appstream "${APPDIR}" "${OUT_PATH}"
fi
chmod 0755 "${OUT_PATH}"

# 6. Generate SHA256SUMS (auto-verified by appima)
(
  cd "${DIST_DIR}"
  sha256sum "${OUT_NAME}" > SHA256SUMS
)

echo "==> Built: ${OUT_PATH}"
cat "${DIST_DIR}/SHA256SUMS"
