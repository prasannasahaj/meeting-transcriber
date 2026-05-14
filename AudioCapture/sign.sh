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

# Sign with a stable identifier and our self-signed cert. We deliberately
# DON'T use --options runtime (Hardened Runtime) here: it requires
# notarisation + specific entitlements to permit mic / ScreenCaptureKit
# access, which we can't satisfy with a self-signed identity. For a
# local-only dev tool, plain signed (non-hardened) is the correct mode.
#
# We also don't pass entitlements at all. The
# com.apple.security.device.audio-input entitlement is only meaningful
# for sandboxed (App Store) apps; for non-sandboxed signed binaries it's
# a no-op and was contributing to the "0 bytes captured" failure.
#
# The key property TCC needs is a stable designated requirement, which
# this signature provides: (identifier "ai.sahaj.AudioCapture" AND
# certificate-anchor = the persistent cert in your keychain). Every
# future rebuild signed with the same cert produces the same DR, so
# permissions stick across builds.

codesign --force --sign "$CERT_NAME" \
  --identifier "ai.sahaj.AudioCapture" \
  "$BINARY"

echo "✓ Signed $BINARY with identity '$CERT_NAME'."
codesign -dv "$BINARY" 2>&1 | grep -E "Identifier|Authority|TeamIdentifier|Signature" | sed 's/^/  /'
