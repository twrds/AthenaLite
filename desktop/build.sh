#!/usr/bin/env bash
#
# Build the desktop app for this computer.
#
#   bash desktop/build.sh            the backend, then the app and installers
#   bash desktop/build.sh backend    only freeze the backend
#   bash desktop/build.sh app        only the app (the backend is already staged)
#
# PYTHON picks the Python that has requirements.txt and pyinstaller installed
# (default: python3). TAURI_ARGS adds options for `tauri build`, for example
# "--bundles nsis,msi" or "--target aarch64-apple-darwin". The version comes
# from core/config.py.
#
# Output: desktop/dist/project-athena-backend/ (the frozen backend),
# desktop/src-tauri/target/.../bundle/ (the app and the Windows and Linux
# installers) and, on macOS, desktop/dist/Project-Athena_<version>_<arch>.dmg.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"
PY="${PYTHON:-python3}"
STEP="${1:-all}"
cd "$REPO"

VERSION="$("$PY" -c "from core import config; print(config.VERSION)")"
echo "Project Athena $VERSION"

if [[ "$STEP" == "all" || "$STEP" == "backend" ]]; then
  "$PY" -m PyInstaller --noconfirm --clean --log-level WARN \
    --distpath "$HERE/dist" --workpath "$HERE/build/pyinstaller" "$HERE/project-athena.spec"
  # The backend is a whole folder (the program next to its _internal/), so it
  # ships as a bundle resource; the shell starts resources/backend/project-athena-backend.
  STAGE="$HERE/src-tauri/backend"
  find "$STAGE" -mindepth 1 ! -name .gitkeep -exec rm -rf {} +
  cp -R "$HERE/dist/project-athena-backend/." "$STAGE/"
  echo "Backend: $HERE/dist/project-athena-backend"
fi

if [[ "$STEP" == "all" || "$STEP" == "app" ]]; then
  cd "$HERE"
  [[ -d node_modules/@tauri-apps/cli ]] || npm ci --no-audit --no-fund
  BUNDLES=()
  if [[ "$(uname -s)" == "Darwin" ]]; then
    # Only the .app from Tauri: the dmg is made below, after the backend is
    # copied in again with its folder links (Tauri's copy drops them, and
    # signing needs Python.framework whole).
    BUNDLES=(--bundles app)
  fi
  # CI=true: no Finder windows during the build.
  # shellcheck disable=SC2086
  CI=true npx --no-install tauri build --config "{\"version\":\"$VERSION\"}" ${BUNDLES[@]+"${BUNDLES[@]}"} ${TAURI_ARGS:-}

  if [[ "$(uname -s)" == "Darwin" ]]; then
    APP="$(find "$HERE/src-tauri/target" -maxdepth 5 -type d -path '*/bundle/macos/Project Athena.app' -print0 \
      | xargs -0 ls -dt | head -1)"
    rm -rf "$APP/Contents/Resources/backend"
    cp -R "$HERE/dist/project-athena-backend" "$APP/Contents/Resources/backend"
    # Ad-hoc signature over the whole bundle. Without it, a downloaded copy
    # is called "damaged" instead of offering Open Anyway. The release's
    # optional signing step replaces it with a real one.
    codesign --force --sign - "$APP"
    codesign --verify --deep --strict "$APP"
    ARCH="$(lipo -archs "$APP/Contents/MacOS/project-athena" | awk '{print $1}')"
    [[ "$ARCH" == "arm64" ]] && ARCH=aarch64
    DMG="$HERE/dist/Project-Athena_${VERSION}_${ARCH}.dmg"
    ROOT_DIR="$HERE/build/dmg"
    rm -rf "$ROOT_DIR" "$DMG"
    mkdir -p "$ROOT_DIR"
    cp -R "$APP" "$ROOT_DIR/"
    ln -s /Applications "$ROOT_DIR/Applications"
    hdiutil create -quiet -volname "Project Athena" -srcfolder "$ROOT_DIR" -fs HFS+ -format UDZO -ov "$DMG"
    rm -rf "$ROOT_DIR"
    echo "App: $APP"
    echo "Disk image: $DMG"
  fi
fi
