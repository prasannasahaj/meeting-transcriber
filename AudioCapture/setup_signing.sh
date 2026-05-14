#!/usr/bin/env bash
# One-time setup: create a self-signed code-signing certificate in the login
# keychain so AudioCapture can be signed with a stable identity across rebuilds.
# Without this, every `swift build` produces a new ad-hoc CDHash and macOS
# re-prompts for Screen Recording + Microphone every time you run.
#
# After running this once, ./run.sh will use the stable cert automatically.

set -euo pipefail

CERT_NAME="MeetingTranscriberDev"
CERT_CN="MeetingTranscriberDev"

# Idempotent: bail early if the identity already exists.
if security find-identity -v -p codesigning login.keychain 2>/dev/null | grep -q "$CERT_NAME"; then
  echo "✓ Signing identity '$CERT_NAME' already exists in your login keychain."
  echo "  Run AudioCapture/sign.sh to (re-)sign the AudioCapture binary."
  exit 0
fi

echo "Creating self-signed code-signing certificate '$CERT_NAME'..."

TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

# 1. Generate a private key + self-signed cert with the CodeSigning EKU.
cat > "$TMP_DIR/openssl.cnf" <<EOF
[req]
distinguished_name = req_dn
prompt = no
x509_extensions = v3_codesign

[req_dn]
CN = $CERT_CN

[v3_codesign]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
EOF

openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$TMP_DIR/key.pem" \
  -out "$TMP_DIR/cert.pem" \
  -days 3650 \
  -config "$TMP_DIR/openssl.cnf"

# 2. Bundle into a .p12 with a known passphrase (just for import).
openssl pkcs12 -export \
  -inkey "$TMP_DIR/key.pem" \
  -in "$TMP_DIR/cert.pem" \
  -out "$TMP_DIR/cert.p12" \
  -passout pass:temp \
  -name "$CERT_NAME"

# 3. Import into the login keychain. The -T flag whitelists codesign to use
#    the private key without re-prompting on every signature.
security import "$TMP_DIR/cert.p12" \
  -k "$HOME/Library/Keychains/login.keychain-db" \
  -P temp \
  -T /usr/bin/codesign \
  -A

# 4. Mark the cert as trusted for code signing.
#    (Self-signed certs need this; otherwise codesign fails with
#     "no identity found that is valid for code signing".)
security add-trusted-cert \
  -d -r trustRoot -k "$HOME/Library/Keychains/login.keychain-db" \
  -p codeSign \
  "$TMP_DIR/cert.pem" 2>/dev/null || true

echo
echo "✓ Certificate '$CERT_NAME' created and trusted for code signing."
echo "  Verify with: security find-identity -v -p codesigning"
echo
echo "Next: run AudioCapture/sign.sh to sign the current AudioCapture binary."
