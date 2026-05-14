#!/bin/bash
set -uo pipefail

MEETING_NAME="${1:-meeting-$(date +%Y%m%d-%H%M%S)}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TRANSCRIPT_DIR="$HOME/Documents/Transcripts/$MEETING_NAME"

mkdir -p "$TRANSCRIPT_DIR"

AUDIO_FILE="$TRANSCRIPT_DIR/audio.wav"
LIVE_TRANSCRIPT="$TRANSCRIPT_DIR/transcript.md"

echo "Starting meeting: $MEETING_NAME"
echo "Audio:      $AUDIO_FILE"
echo "Transcript: $LIVE_TRANSCRIPT"
echo "Press Ctrl+C to stop recording."
echo ""

# ─── Phase 1: Record ───────────────────────────────────────────────────
# Capture audio to disk only — no ASR models running. Minimal CPU/RAM
# use during the meeting itself; the heavy lifting happens in Phase 2
# after Ctrl+C.

# Flip Sound Output to "Speakers + BlackHole" so system audio routes
# into BlackHole. A trap also tries to restore on EXIT/INT/TERM in case
# the script dies before Phase 1 finishes naturally.
TOGGLED_OUTPUT=false
if [ -x "$SCRIPT_DIR/record-mode.sh" ] && command -v SwitchAudioSource >/dev/null 2>&1; then
    if "$SCRIPT_DIR/record-mode.sh" on; then
        TOGGLED_OUTPUT=true
        trap '"$SCRIPT_DIR/record-mode.sh" off >/dev/null 2>&1 || true' EXIT INT TERM
    fi
fi

uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/recorder.py" \
    --output "$AUDIO_FILE" \
    || true

# Recorder is done — restore Sound Output IMMEDIATELY rather than wait
# for the whole script to finish. Without this, Sound Output stays on
# "Speakers + BlackHole" during the (potentially multi-minute) Phase 2
# transcribe, which keeps the macOS mic indicator on and routes system
# audio through BlackHole longer than necessary.
if [ "$TOGGLED_OUTPUT" = true ]; then
    "$SCRIPT_DIR/record-mode.sh" off >/dev/null 2>&1 || true
    # Trap already cleaned up; clear it so EXIT doesn't re-run.
    trap - EXIT INT TERM
fi

echo ""

# ─── Phase 2: Transcribe ────────────────────────────────────────────────
# Run Whisper on the saved WAV. Loads models, may take a minute or so
# depending on meeting length and your machine. No live status during
# this phase — Whisper's terminal output is enough.

if [ ! -s "$AUDIO_FILE" ]; then
    echo "No audio captured. Skipping transcription."
    exit 1
fi

echo "Transcribing audio (this may take a minute)..."
uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/transcriber.py" \
    --input-file "$AUDIO_FILE" \
    --output "$LIVE_TRANSCRIPT" \
    --meeting-name "$MEETING_NAME" \
    --no-save-audio \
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
