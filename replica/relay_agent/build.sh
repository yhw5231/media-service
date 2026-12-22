#!/bin/sh
set -eu
cd "$(dirname "$0")"
BUILD_ROOT=${TVK_RELAY_BUILD_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/tvk-relay/build}
RELEASE_DIR=${TVK_RELAY_RELEASES:-${TVK_RELAY_RELEASE_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/tvk-relay/releases}}
mkdir -p "$BUILD_ROOT" "$RELEASE_DIR"
python3 -m venv "$BUILD_ROOT/venv"
"$BUILD_ROOT/venv/bin/python" -m pip install -r requirements.txt pyinstaller
"$BUILD_ROOT/venv/bin/python" -m PyInstaller --clean --noconfirm --onefile --name tvk-relay \
  --distpath "$BUILD_ROOT/dist" --workpath "$BUILD_ROOT/work" --specpath "$BUILD_ROOT/spec" agent.py
"$BUILD_ROOT/venv/bin/python" packages.py --platform linux-x64 \
  --binary "$BUILD_ROOT/dist/tvk-relay" --release-dir "$RELEASE_DIR"
printf 'Build output: %s\nRelease archive: %s\n' \
  "$BUILD_ROOT/dist/tvk-relay" "$RELEASE_DIR/tvk-relay-linux-x64.zip"
