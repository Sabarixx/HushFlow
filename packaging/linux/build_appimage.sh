#!/usr/bin/env bash
set -euo pipefail

# Build portable HushFlow Linux bundle / AppDir for AppImage packaging
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

VERSION="$(python3 -c 'import app_paths; print(app_paths.APP_VERSION)')"
echo "[1/4] Generating brand assets..."
python3 brand_assets.py

echo "[2/4] Building HushFlow Linux bundle with PyInstaller..."
rm -rf build dist/HushFlow dist/HushFlow.AppDir
pyinstaller --noconfirm --clean \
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

echo "[3/4] Assembling AppDir..."
APPDIR="dist/HushFlow.AppDir"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/icons/hicolor/512x512/apps"
cp -r dist/HushFlow/* "$APPDIR/usr/bin/"
cp assets/hushflow_logo.png "$APPDIR/hushflow.png"
cp assets/hushflow_logo.png "$APPDIR/usr/share/icons/hicolor/512x512/apps/hushflow.png"

cat > "$APPDIR/hushflow.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=HushFlow
Exec=HushFlow
Icon=hushflow
Categories=AudioVideo;Utility;
EOF

cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/HushFlow" "$@"
EOF
chmod +x "$APPDIR/AppRun"

echo "[4/4] Packaging AppImage if appimagetool is installed..."
if command -v appimagetool >/dev/null 2>&1; then
  appimagetool "$APPDIR" "dist/HushFlow-${VERSION}-x86_64.AppImage"
  echo "[SUCCESS] Built dist/HushFlow-${VERSION}-x86_64.AppImage"
else
  echo "[INFO] AppDir assembled at $APPDIR (install appimagetool to emit .AppImage)."
fi
