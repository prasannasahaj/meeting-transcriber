#!/bin/bash
set -uo pipefail

MEETING_NAME="${1:-meeting-$(date +%Y%m%d-%H%M%S)}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TRANSCRIPT_DIR="$HOME/Documents/Transcripts/$MEETING_NAME"

mkdir -p "$TRANSCRIPT_DIR"

echo "Starting transcription for: $MEETING_NAME"
echo "Transcript will be saved to: $TRANSCRIPT_DIR/transcript.md"
echo "Audio will be saved to: $TRANSCRIPT_DIR/audio.wav"
echo "Press Ctrl+C to stop."
echo ""

# Flip Sound Output to the BlackHole multi-output device just for the
# duration of this recording, then restore the user's previous device
# on exit (even on Ctrl+C). Skipped silently if record-mode.sh or
# SwitchAudioSource isn't available — falls back to manual mode where
# the user is expected to have set Output themselves.
RECORD_MODE_TOGGLED=false
if [ -x "$SCRIPT_DIR/record-mode.sh" ] && command -v SwitchAudioSource >/dev/null 2>&1; then
    if "$SCRIPT_DIR/record-mode.sh" on; then
        RECORD_MODE_TOGGLED=true
        # Restore the previous output device no matter how we exit.
        trap '"$SCRIPT_DIR/record-mode.sh" off >/dev/null 2>&1 || true' EXIT INT TERM
    fi
fi

# Run live transcription directly via Python.
# sounddevice (PortAudio) reads from the BlackHole aggregate device
# created by ./setup_audio.sh, so we no longer need a separate Swift
# AudioCapture binary, ScreenCaptureKit, or any code signing dance.
# Microphone permission is granted once to your terminal app and sticks.
uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/transcriber.py" \
    --output "$TRANSCRIPT_DIR/transcript.md" \
    --meeting-name "$MEETING_NAME" \
    || true

# Lightweight cleanup: merge fragmented lines, group by speaker turns (no models loaded)
LIVE_TRANSCRIPT="$TRANSCRIPT_DIR/transcript.md"
CLEAN_TRANSCRIPT="$TRANSCRIPT_DIR/transcript_clean.md"

if [ -f "$LIVE_TRANSCRIPT" ]; then
    echo ""
    echo "Cleaning up transcript..."
    uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/cleanup_transcript.py" \
        --input "$LIVE_TRANSCRIPT" \
        --output "$CLEAN_TRANSCRIPT" \
    || echo "Cleanup failed, using live transcript as-is."
fi

# Generate summary using Claude Code
SUMMARY_FILE="$TRANSCRIPT_DIR/summary.md"
# Use cleaned transcript if available, otherwise fall back to live transcript
if [ -f "$CLEAN_TRANSCRIPT" ]; then
    TRANSCRIPT_TO_SUMMARIZE="$CLEAN_TRANSCRIPT"
elif [ -f "$LIVE_TRANSCRIPT" ]; then
    TRANSCRIPT_TO_SUMMARIZE="$LIVE_TRANSCRIPT"
else
    TRANSCRIPT_TO_SUMMARIZE=""
fi

if [ -n "$TRANSCRIPT_TO_SUMMARIZE" ]; then
    echo ""
    echo "Generating meeting summary..."
    echo ""
    claude -p "Read the meeting transcript at $TRANSCRIPT_TO_SUMMARIZE and produce a well-structured markdown summary with these sections:

1. **Meeting Summary** — 3-5 bullet points of key topics discussed

2. **Speaker Identification**
   - Identify distinct speakers based on context clues (role references, name mentions, conversation patterns)
   - Label them as Speaker 1, Speaker 2, etc. or by name if mentioned
   - Note their likely role if inferable

3. **Action Items**
   - List any commitments, tasks, or follow-ups mentioned
   - Attribute to the relevant speaker where possible

4. **Key Decisions**
   - Any decisions that were made or agreed upon

5. **Open Questions / Parking Lot**
   - Topics raised but not resolved

Write ONLY the summary content to $SUMMARY_FILE — no other files, no explanation." \
    || echo "Summary generation failed. You can retry manually with: claude"
fi

echo ""
echo "Done. Files in: $TRANSCRIPT_DIR/"
ls -lh "$TRANSCRIPT_DIR/"
