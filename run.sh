#!/bin/bash
set -uo pipefail

MEETING_NAME="${1:-meeting-$(date +%Y%m%d-%H%M%S)}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TRANSCRIPT_DIR="$HOME/Documents/Transcripts/$MEETING_NAME"

mkdir -p "$TRANSCRIPT_DIR"

echo "Starting transcription for: $MEETING_NAME"
echo "Transcript will be saved to: $TRANSCRIPT_DIR/transcript.md"
echo "Audio will be saved to: $TRANSCRIPT_DIR/audio.wav"
echo "Press Ctrl+C to stop and start post-processing."
echo ""

# Build release if needed
if [ ! -f "$SCRIPT_DIR/AudioCapture/.build/release/AudioCapture" ]; then
    echo "Building AudioCapture (release)..."
    (cd "$SCRIPT_DIR/AudioCapture" && swift build -c release 2>&1 | tail -1)
    echo ""
fi

# Run live transcription — allow non-zero exit from SIGINT
"$SCRIPT_DIR/AudioCapture/.build/release/AudioCapture" --output stdout 2>/dev/null | \
    uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/transcriber.py" \
        --output "$TRANSCRIPT_DIR/transcript.md" \
        --meeting-name "$MEETING_NAME" \
    || true

# Automatically run post-processing if audio was saved
AUDIO_FILE="$TRANSCRIPT_DIR/audio.wav"
FINAL_TRANSCRIPT="$TRANSCRIPT_DIR/transcript_final.md"

if [ -f "$AUDIO_FILE" ]; then
    echo ""
    echo "Starting post-processing for improved speaker identification..."
    echo ""
    uv run --project "$SCRIPT_DIR/transcriber" python "$SCRIPT_DIR/transcriber/post_process.py" \
        --audio "$AUDIO_FILE" \
        --output "$FINAL_TRANSCRIPT" \
        --meeting-name "$MEETING_NAME"
fi

# Generate summary using Claude Code
SUMMARY_FILE="$TRANSCRIPT_DIR/summary.md"
# Use final transcript if available, otherwise fall back to live transcript
if [ -f "$FINAL_TRANSCRIPT" ]; then
    TRANSCRIPT_TO_SUMMARIZE="$FINAL_TRANSCRIPT"
elif [ -f "$TRANSCRIPT_DIR/transcript.md" ]; then
    TRANSCRIPT_TO_SUMMARIZE="$TRANSCRIPT_DIR/transcript.md"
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
