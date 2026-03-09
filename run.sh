#!/bin/bash
set -euo pipefail

MEETING_NAME="${1:-meeting-$(date +%Y%m%d-%H%M%S)}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TRANSCRIPT_DIR="$HOME/Documents/Transcripts/$MEETING_NAME"

mkdir -p "$TRANSCRIPT_DIR"

echo "Starting transcription for: $MEETING_NAME"
echo "Transcript will be saved to: $TRANSCRIPT_DIR/transcript.md"
echo "Press Ctrl+C to stop."
echo ""

# Build release if needed
if [ ! -f "$SCRIPT_DIR/AudioCapture/.build/release/AudioCapture" ]; then
    echo "Building AudioCapture (release)..."
    (cd "$SCRIPT_DIR/AudioCapture" && swift build -c release 2>&1 | tail -1)
    echo ""
fi

"$SCRIPT_DIR/AudioCapture/.build/release/AudioCapture" --output stdout 2>/dev/null | \
    uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/transcriber.py" \
        --output "$TRANSCRIPT_DIR/transcript.md" \
        --meeting-name "$MEETING_NAME"
