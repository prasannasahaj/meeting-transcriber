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

# Build release if needed
BUILT_BINARY="$SCRIPT_DIR/AudioCapture/.build/release/AudioCapture"
NEEDS_SIGNING=false
if [ ! -f "$BUILT_BINARY" ]; then
    echo "Building AudioCapture (release)..."
    (cd "$SCRIPT_DIR/AudioCapture" && swift build -c release 2>&1 | tail -1)
    NEEDS_SIGNING=true
    echo ""
fi

# Re-sign with stable identity so macOS doesn't re-prompt for Screen Recording
# / Microphone on every build. Skip silently if the signing cert hasn't been
# set up — falls back to ad-hoc behavior (re-prompts every rebuild).
if security find-identity -v -p codesigning login.keychain 2>/dev/null | grep -q "MeetingTranscriberDev"; then
    # Check if the current signature is from our stable identity; re-sign only
    # if it's missing or different (cheap, idempotent).
    CURRENT_SIG=$(codesign -dv "$BUILT_BINARY" 2>&1 | grep "Authority=" | head -1 || echo "")
    if $NEEDS_SIGNING || ! echo "$CURRENT_SIG" | grep -q "MeetingTranscriberDev"; then
        "$SCRIPT_DIR/AudioCapture/sign.sh" >/dev/null
    fi
elif [ "${MEETING_TRANSCRIBER_QUIET:-0}" != "1" ]; then
    echo "Tip: run ./AudioCapture/setup_signing.sh once so macOS stops re-prompting on every build."
    echo ""
fi

# Run live transcription — allow non-zero exit from SIGINT.
# AudioCapture's stderr is critical for diagnosing TCC / permission issues
# (which look like a silent 0-byte WAV otherwise). Capture it to a log file
# inside the transcript directory so it's preserved alongside the audio.
AUDIO_CAPTURE_LOG="$TRANSCRIPT_DIR/audiocapture.log"
"$SCRIPT_DIR/AudioCapture/.build/release/AudioCapture" --output stdout 2>"$AUDIO_CAPTURE_LOG" | \
    uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/transcriber.py" \
        --output "$TRANSCRIPT_DIR/transcript.md" \
        --meeting-name "$MEETING_NAME" \
    || true

# If the audio file is suspiciously small, surface the AudioCapture log so
# the user sees the real error.
if [ -f "$TRANSCRIPT_DIR/audio.wav" ] && [ "$(stat -f%z "$TRANSCRIPT_DIR/audio.wav")" -lt 1000 ] && [ -s "$AUDIO_CAPTURE_LOG" ]; then
    echo ""
    echo "WARNING: audio.wav is empty. AudioCapture stderr was:"
    echo "------"
    cat "$AUDIO_CAPTURE_LOG"
    echo "------"
fi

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
