#!/usr/bin/env bash
# Build the MenuBarApp Swift package and wrap the resulting binary in a
# proper macOS .app bundle, then optionally install it to ~/Applications.
#
# Usage:
#   ./MenuBarApp/build_app.sh              # build to ./MenuBarApp/MeetingTranscriber.app
#   ./MenuBarApp/build_app.sh --install    # also copy to ~/Applications/

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_NAME="MeetingTranscriber"
# Build the bundle inside .build/ so it lives next to other build artifacts and
# Launch Services never confuses it with the installed copy in ~/Applications.
APP_BUNDLE="$SCRIPT_DIR/.build/$APP_NAME.app"
INSTALL=false

for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=true ;;
    -h|--help)
      grep '^#' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "Unknown arg: $arg" >&2; exit 1 ;;
  esac
done

# ---- 1. Compile the Swift binary ----
echo "[1/4] Building Swift binary (release)..."
( cd "$SCRIPT_DIR" && swift build -c release )

BINARY="$SCRIPT_DIR/.build/release/$APP_NAME"
if [[ ! -x "$BINARY" ]]; then
  echo "Error: binary not found at $BINARY" >&2
  exit 1
fi

# ---- 2. Build the .app bundle structure ----
echo "[2/4] Assembling $APP_BUNDLE ..."
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS"
mkdir -p "$APP_BUNDLE/Contents/Resources"

cp "$BINARY" "$APP_BUNDLE/Contents/MacOS/$APP_NAME"

# Bundle the AudioCapture helper. macOS attributes Screen Recording +
# Microphone permissions to the binary that actually requests them, so we
# ship AudioCapture INSIDE the .app and ad-hoc-sign it as part of the same
# bundle. Without this, the OS would prompt for permissions against a bare
# "AudioCapture" identity that has no visible relationship to MeetingTranscriber.
AUDIOCAPTURE_BIN_SRC="$REPO_ROOT/AudioCapture/.build/release/AudioCapture"
if [[ ! -x "$AUDIOCAPTURE_BIN_SRC" ]]; then
  echo "Building AudioCapture (release)..."
  ( cd "$REPO_ROOT/AudioCapture" && swift build -c release )
fi
if [[ ! -x "$AUDIOCAPTURE_BIN_SRC" ]]; then
  echo "Error: AudioCapture binary not found at $AUDIOCAPTURE_BIN_SRC" >&2
  exit 1
fi
mkdir -p "$APP_BUNDLE/Contents/Resources"
cp "$AUDIOCAPTURE_BIN_SRC" "$APP_BUNDLE/Contents/Resources/AudioCapture"

# ---- 3. Write Info.plist ----
echo "[3/4] Writing Info.plist (repo path: $REPO_ROOT)..."
cat > "$APP_BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>$APP_NAME</string>
    <key>CFBundleIdentifier</key>
    <string>ai.sahaj.MeetingTranscriber</string>
    <key>CFBundleName</key>
    <string>Meeting Transcriber</string>
    <key>CFBundleDisplayName</key>
    <string>Meeting Transcriber</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>CFBundleShortVersionString</key>
    <string>0.1.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>LSMinimumSystemVersion</key>
    <string>13.0</string>
    <!-- No Dock icon — pure menu-bar utility. -->
    <key>LSUIElement</key>
    <true/>
    <!-- Permission strings shown on first launch. -->
    <key>NSMicrophoneUsageDescription</key>
    <string>Meeting Transcriber records your microphone to transcribe meetings locally on your Mac.</string>
    <key>NSScreenCaptureUsageDescription</key>
    <string>Meeting Transcriber captures system audio (the audio you hear) so it can transcribe both sides of a meeting.</string>
    <key>NSDocumentsFolderUsageDescription</key>
    <string>Meeting Transcriber saves and reads meeting transcripts in ~/Documents/Transcripts.</string>
    <!-- Default location of the transcriber repo. The Swift app reads this
         to find run.sh + transcriber/. Override at runtime with the env var
         of the same name. -->
    <key>MeetingTranscriberRepoRoot</key>
    <string>$REPO_ROOT</string>
</dict>
</plist>
PLIST

# ---- 4. Sign ad-hoc so Gatekeeper lets it run locally ----
echo "[4/4] Ad-hoc signing..."
codesign --force --deep --sign - "$APP_BUNDLE" >/dev/null 2>&1 || {
  echo "Warning: ad-hoc signing failed; app may need 'Open Anyway' from System Settings." >&2
}

echo
echo "Built: $APP_BUNDLE"

if $INSTALL; then
  DEST="$HOME/Applications/$APP_NAME.app"
  echo "Installing to $DEST ..."
  mkdir -p "$HOME/Applications"
  rm -rf "$DEST"
  cp -R "$APP_BUNDLE" "$DEST"
  echo "Installed. Launch via Spotlight ($APP_NAME) or open: open \"$DEST\""
fi
