#!/usr/bin/env python3
"""Lightweight post-processing: clean up the live transcript (text only, no models).

Reads the live markdown transcript, merges fragmented lines from the same
speaker, normalizes speaker labels, and outputs a cleaner version ready
for Claude summarization.

Usage:
    uv run python cleanup_transcript.py --input transcript.md --output transcript_clean.md
"""

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import HALLUCINATION_PATTERNS, HALLUCINATION_MIN_LENGTH


_HALLUCINATION_COMPILED = [re.compile(p) for p in HALLUCINATION_PATTERNS]

# Matches lines like: **[00:01:23] Speaker 1:** some text
_ENTRY_RE = re.compile(
    r"\*\*\[(\d{2}:\d{2}:\d{2})\]\s*(Speaker \d+)?:?\*\*\s*(.*)"
)


def parse_args():
    parser = argparse.ArgumentParser(description="Clean up live transcript")
    parser.add_argument("--input", required=True, help="Path to the live transcript (.md)")
    parser.add_argument("--output", required=True, help="Output cleaned transcript path (.md)")
    parser.add_argument("--pause-threshold", type=float, default=15.0,
                        help="Seconds of pause to start a new paragraph")
    return parser.parse_args()


def timestamp_to_seconds(ts: str) -> float:
    parts = ts.split(":")
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])


def is_hallucination(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < HALLUCINATION_MIN_LENGTH:
        return True
    for pattern in _HALLUCINATION_COMPILED:
        if pattern.search(stripped):
            return True
    return False


def parse_transcript(input_path: str) -> list:
    """Parse a live transcript markdown into structured entries.

    Returns list of (timestamp_seconds, speaker, text) tuples.
    """
    entries = []
    with open(input_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            m = _ENTRY_RE.match(line)
            if m:
                ts = timestamp_to_seconds(m.group(1))
                speaker = m.group(2)  # may be None
                text = m.group(3).strip()
                if text and not is_hallucination(text):
                    entries.append((ts, speaker, text))
    return entries


def group_into_paragraphs(entries: list, pause_threshold: float = 15.0) -> list:
    """Merge consecutive entries from the same speaker into paragraphs.

    A new paragraph starts when:
      - The speaker changes
      - There's a pause longer than pause_threshold seconds
    """
    if not entries:
        return []

    paragraphs = []
    current_ts, current_speaker, current_text = entries[0]

    for ts, speaker, text in entries[1:]:
        pause = ts - current_ts
        if speaker != current_speaker or pause > pause_threshold:
            paragraphs.append((current_ts, current_speaker, current_text))
            current_ts = ts
            current_speaker = speaker
            current_text = text
        else:
            current_text += " " + text

    paragraphs.append((current_ts, current_speaker, current_text))
    return paragraphs


def format_timestamp(seconds: float) -> str:
    total = int(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def extract_header(input_path: str) -> tuple[str, str]:
    """Extract meeting name and date from the live transcript header."""
    name = "Meeting"
    date = ""
    with open(input_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("# ") and not name:
                name = line[2:].strip()
            if line.startswith("**Date:**"):
                date = line.replace("**Date:**", "").strip()
            if line.startswith("---"):
                break
    return name, date


def write_clean_transcript(paragraphs: list, output_path: str,
                           meeting_name: str, date: str, duration_seconds: float):
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(f"# {meeting_name}\n\n")
        if date:
            f.write(f"**Date:** {date}\n")
        f.write(f"**Duration:** {int(duration_seconds // 60)} minutes\n\n")
        f.write("---\n\n")

        for ts, speaker, text in paragraphs:
            timestamp = format_timestamp(ts)
            if speaker:
                f.write(f"**[{timestamp}] {speaker}:**\n{text}\n\n")
            else:
                f.write(f"**[{timestamp}]**\n{text}\n\n")

        f.write("---\n")

    print(f"  Cleaned transcript saved to: {output_path}", file=sys.stderr)


def main():
    args = parse_args()

    if not os.path.exists(args.input):
        print(f"Error: Transcript not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    print(f"Cleaning up transcript: {args.input}", file=sys.stderr)

    entries = parse_transcript(args.input)
    if not entries:
        print("  No transcript entries found.", file=sys.stderr)
        return

    print(f"  Parsed {len(entries)} entries", file=sys.stderr)

    paragraphs = group_into_paragraphs(entries, pause_threshold=args.pause_threshold)
    print(f"  Grouped into {len(paragraphs)} speaker turns", file=sys.stderr)

    # Duration is the last entry timestamp
    duration = entries[-1][0] if entries else 0

    meeting_name, date = extract_header(args.input)
    write_clean_transcript(paragraphs, args.output, meeting_name, date, duration)

    print(f"Cleanup complete.", file=sys.stderr)


if __name__ == "__main__":
    main()
