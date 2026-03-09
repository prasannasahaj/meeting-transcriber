#!/usr/bin/env python3
"""Post-processing: re-transcribe and re-diarize the full meeting audio.

Runs offline Whisper transcription + offline Sortformer diarization on the
saved WAV file, then aligns them to produce a cleaner, more accurate
transcript with better speaker attribution.

Usage:
    uv run python post_process.py --audio meeting.wav --output transcript_final.md
"""

import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import SAMPLE_RATE, WHISPER_MODEL, DIARIZATION_MODEL, DIARIZATION_THRESHOLD, SPEAKER_LABELS


def parse_args():
    parser = argparse.ArgumentParser(description="Post-process meeting audio")
    parser.add_argument("--audio", required=True, help="Path to the meeting WAV file")
    parser.add_argument("--output", required=True, help="Output transcript path (.md)")
    parser.add_argument("--meeting-name", default="Meeting", help="Meeting name for header")
    parser.add_argument("--model", default=WHISPER_MODEL, help="Whisper model")
    parser.add_argument("--no-diarize", action="store_true", help="Skip diarization")
    return parser.parse_args()


def format_timestamp(seconds: float) -> str:
    total = int(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def run_diarization(audio_path: str) -> list:
    """Run offline diarization on the full audio file.

    Returns a list of (start, end, speaker_id) tuples sorted by start time.
    """
    print("  Loading diarization model...", file=sys.stderr)
    from mlx_audio.vad import load

    model = load(DIARIZATION_MODEL)

    print("  Running diarization on full audio...", file=sys.stderr)
    result = model.generate(
        audio_path,
        sample_rate=SAMPLE_RATE,
        threshold=DIARIZATION_THRESHOLD,
        min_duration=0.5,
        merge_gap=0.3,
    )

    segments = [(seg.start, seg.end, seg.speaker) for seg in result.segments]
    segments.sort(key=lambda x: x[0])

    num_speakers = len(set(s[2] for s in segments)) if segments else 0
    print(f"  Diarization complete: {len(segments)} segments, {num_speakers} speakers", file=sys.stderr)
    return segments


def run_transcription(audio_path: str, model: str) -> list:
    """Run offline Whisper transcription on the full audio file.

    Returns a list of (start, end, text) tuples.
    """
    print(f"  Loading Whisper model: {model}", file=sys.stderr)
    import mlx_whisper

    print("  Transcribing full audio...", file=sys.stderr)
    result = mlx_whisper.transcribe(
        audio_path,
        path_or_hf_repo=model,
        language="en",
    )

    segments = []
    for seg in result.get("segments", []):
        text = seg.get("text", "").strip()
        if text:
            segments.append((seg["start"], seg["end"], text))

    print(f"  Transcription complete: {len(segments)} segments", file=sys.stderr)
    return segments


def align_speakers(transcription: list, diarization: list) -> list:
    """Align transcription segments with diarization segments.

    For each transcription segment, find the diarization segment(s) that
    overlap and assign the dominant speaker.

    Returns list of (start, end, speaker_id, text) tuples.
    """
    aligned = []
    for t_start, t_end, text in transcription:
        # Find overlapping diarization segments
        speaker_overlap: dict[int, float] = {}
        for d_start, d_end, speaker in diarization:
            # Skip if no overlap
            if d_end <= t_start or d_start >= t_end:
                continue
            overlap = min(t_end, d_end) - max(t_start, d_start)
            speaker_overlap[speaker] = speaker_overlap.get(speaker, 0.0) + overlap

        speaker = max(speaker_overlap, key=speaker_overlap.get) if speaker_overlap else None
        aligned.append((t_start, t_end, speaker, text))

    return aligned


def merge_consecutive_speaker(aligned: list) -> list:
    """Merge consecutive segments from the same speaker into paragraphs.

    Groups adjacent segments by the same speaker, combining their text
    but keeping the first segment's start time and last segment's end time.
    """
    if not aligned:
        return []

    merged = []
    current_start, current_end, current_speaker, current_text = aligned[0]

    for start, end, speaker, text in aligned[1:]:
        if speaker == current_speaker:
            # Same speaker — append text, extend end time
            current_text += " " + text
            current_end = end
        else:
            # Speaker changed — emit current group, start new one
            merged.append((current_start, current_end, current_speaker, current_text))
            current_start, current_end, current_speaker, current_text = start, end, speaker, text

    # Don't forget the last group
    merged.append((current_start, current_end, current_speaker, current_text))
    return merged


def write_transcript(segments: list, output_path: str, meeting_name: str, audio_duration: float):
    """Write the final transcript as markdown."""
    from datetime import datetime

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(f"# {meeting_name} (Final)\n\n")
        f.write(f"**Date:** {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")
        f.write(f"**Duration:** {int(audio_duration // 60)} minutes\n")
        f.write("**Post-processed:** Full-audio re-transcription with offline diarization\n\n")
        f.write("---\n\n")

        for start, end, speaker, text in segments:
            ts = format_timestamp(start)
            if speaker is not None:
                label = SPEAKER_LABELS[speaker] if speaker < len(SPEAKER_LABELS) else f"Speaker {speaker + 1}"
                f.write(f"**[{ts}] {label}:** {text}\n\n")
            else:
                f.write(f"**[{ts}]** {text}\n\n")

        f.write("\n---\n")

    print(f"  Final transcript saved to: {output_path}", file=sys.stderr)


def get_audio_duration(audio_path: str) -> float:
    """Get duration of a WAV file in seconds."""
    import wave
    with wave.open(audio_path, "rb") as wf:
        return wf.getnframes() / wf.getframerate()


def main():
    args = parse_args()

    if not os.path.exists(args.audio):
        print(f"Error: Audio file not found: {args.audio}", file=sys.stderr)
        sys.exit(1)

    duration = get_audio_duration(args.audio)
    print(f"Post-processing: {args.audio} ({int(duration // 60)}m {int(duration % 60)}s)", file=sys.stderr)

    # Step 1: Diarization (full audio, offline)
    diarization = []
    if not args.no_diarize:
        diarization = run_diarization(args.audio)

    # Step 2: Transcription (full audio, offline)
    transcription = run_transcription(args.audio, args.model)

    if not transcription:
        print("  No speech detected in audio.", file=sys.stderr)
        return

    # Step 3: Align speakers with transcription
    if diarization:
        aligned = align_speakers(transcription, diarization)
        # Step 4: Merge consecutive same-speaker segments
        merged = merge_consecutive_speaker(aligned)
    else:
        merged = [(s, e, None, t) for s, e, t in transcription]

    # Step 5: Write final transcript
    write_transcript(merged, args.output, args.meeting_name, duration)

    print(f"\nPost-processing complete.", file=sys.stderr)
    print(f"To generate a summary, run: claude", file=sys.stderr)
    print(f"Then ask: Please summarize the transcript at {args.output}", file=sys.stderr)


if __name__ == "__main__":
    main()
