#!/usr/bin/env bash
# Re-sign the AudioCapture binary with the stable self-signed identity.
# Run this after every `swift build` (run.sh does it automatically).
#
# Needs the cert set up once via setup_signing.sh.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BINARY="$SCRIPT_DIR/.build/release/AudioCapture"
CERT_NAME="MeetingTranscriberDev"

if [[ ! -x "$BINARY" ]]; then
  echo "Error: $BINARY not found. Run 'swift build -c release' first." >&2
  exit 1
fi

if ! security find-identity -v -p codesigning login.keychain 2>/dev/null | grep -q "$CERT_NAME"; then
  echo "Signing identity '$CERT_NAME' not found in keychain." >&2
  echo "Run: ./AudioCapture/setup_signing.sh" >&2
  exit 1
fi

# Sign with entitlements that grant the binary access to mic + screen capture
# under TCC. Without entitlements, ScreenCaptureKit will still ask, but the
# permission will stick to (CDHash, designated requirement) instead of just
# CDHash — meaning even an identical rebuild keeps the same authorization.
ENTITLEMENTS="$SCRIPT_DIR/.build/audiocapture.entitlements"
cat > "$ENTITLEMENTS" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.device.audio-input</key>
    <true/>
    <key>com.apple.security.device.microphone</key>
    <true/>
</dict>
</plist>
EOF

codesign --force --sign "$CERT_NAME" \
  --identifier "ai.sahaj.AudioCapture" \
  --entitlements "$ENTITLEMENTS" \
  --options runtime \
  "$BINARY"

echo "✓ Signed $BINARY with identity '$CERT_NAME'."
codesign -dv "$BINARY" 2>&1 | grep -E "Identifier|Authority|TeamIdentifier|Signature" | sed 's/^/  /'
