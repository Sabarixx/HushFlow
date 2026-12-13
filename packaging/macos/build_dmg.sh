#!/usr/bin/env bash
set -euo pipefail

# Build HushFlow.app and HushFlow.dmg on macOS (Apple Silicon / Intel)
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

VERSION="$(python3 -c 'import app_paths; print(app_paths.APP_VERSION)')"
echo "[1/4] Generating brand assets..."
python3 brand_assets.py

echo "[2/4] Building HushFlow.app with PyInstaller..."
rm -rf build dist/HushFlow dist/HushFlow.app
pyinstaller --noconfirm --clean \
  --windowed \
  --name HushFlow \
  --add-data "studio_ui:studio_ui" \
  --add-data "assets:assets" \
  --hidden-import platform_compat \
  --hidden-import core.constants \
  --hidden-import core.config \
  --hidden-import core.logging_utils \
  --hidden-import cleanup \
  --hidden-import engine.hotkeys \
  --hidden-import ui.hud_base \
  --exclude-module scipy \
  hushflow_main.py

echo "[3/4] Checking bundled whisper binaries..."
if [ -f "bin/whisper-server" ]; then
  mkdir -p "dist/HushFlow.app/Contents/Resources/bin"
  cp bin/whisper-server "dist/HushFlow.app/Contents/Resources/bin/"
fi

echo "[4/4] Creating HushFlow-${VERSION}.dmg..."
hdiutil create -volname "HushFlow" \
  -srcfolder "dist/HushFlow.app" \
  -ov -format UDZO \
  "dist/HushFlow-${VERSION}.dmg"
echo "[SUCCESS] Built dist/HushFlow-${VERSION}.dmg"
