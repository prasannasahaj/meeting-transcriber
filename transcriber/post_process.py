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
    """Run diarization on the full audio file using streaming to avoid OOM.

    Uses generate_stream() with 30-second chunks instead of generate() on the
    full file. This keeps Metal GPU memory usage bounded while still providing
    better accuracy than the live 10-second streaming (larger context window).

    Returns a list of (start, end, speaker_id) tuples sorted by start time.
    """
    print("  Loading diarization model...", file=sys.stderr)
    from mlx_audio.vad import load

    model = load(DIARIZATION_MODEL)

    print("  Running diarization (chunked streaming)...", file=sys.stderr)
    segments = []
    chunk_count = 0
    for result in model.generate_stream(
        audio_path,
        chunk_duration=30.0,
        sample_rate=SAMPLE_RATE,
        threshold=DIARIZATION_THRESHOLD,
    ):
        for seg in result.segments:
            segments.append((seg.start, seg.end, seg.speaker))
        chunk_count += 1
        if chunk_count % 10 == 0:
            print(f"    Processed {chunk_count * 30}s...", file=sys.stderr)

    segments.sort(key=lambda x: x[0])

    num_speakers = len(set(s[2] for s in segments)) if segments else 0
    print(f"  Diarization complete: {len(segments)} segments, {num_speakers} speakers", file=sys.stderr)
    return segments


def run_transcription(audio_path: str, model: str) -> list:
    """Run Whisper transcription in chunks to avoid OOM on long audio.

    Reads the WAV file and processes it in 5-minute chunks with 10-second
    overlap. Each chunk is written to a temp file, transcribed, and the
    segment timestamps are adjusted to absolute positions.

    Returns a list of (start, end, text) tuples.
    """
    import wave
    import tempfile

    print(f"  Loading Whisper model: {model}", file=sys.stderr)
    import mlx_whisper

    # Read audio file info
    with wave.open(audio_path, "rb") as wf:
        n_channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        framerate = wf.getframerate()
        total_frames = wf.getnframes()

    total_duration = total_frames / framerate
    chunk_duration = 300  # 5 minutes per chunk
    overlap_duration = 10  # 10 second overlap between chunks
    chunk_frames = int(chunk_duration * framerate)
    overlap_frames = int(overlap_duration * framerate)

    print(f"  Transcribing {int(total_duration // 60)}m {int(total_duration % 60)}s "
          f"in {int(total_duration // chunk_duration) + 1} chunks...", file=sys.stderr)

    all_segments = []
    offset_frame = 0
    prev_end_text = ""  # for dedup at chunk boundaries

    with wave.open(audio_path, "rb") as wf:
        while offset_frame < total_frames:
            # Read chunk
            wf.setpos(offset_frame)
            frames_to_read = min(chunk_frames, total_frames - offset_frame)
            raw_data = wf.readframes(frames_to_read)

            # Write to temp WAV
            fd, tmp_path = tempfile.mkstemp(suffix=".wav")
            try:
                with wave.open(tmp_path, "wb") as tmp_wf:
                    tmp_wf.setnchannels(n_channels)
                    tmp_wf.setsampwidth(sample_width)
                    tmp_wf.setframerate(framerate)
                    tmp_wf.writeframes(raw_data)
                os.close(fd)

                # Transcribe chunk
                result = mlx_whisper.transcribe(
                    tmp_path,
                    path_or_hf_repo=model,
                    language="en",
                )
            finally:
                os.unlink(tmp_path)

            # Adjust timestamps to absolute position and collect segments
            chunk_offset_seconds = offset_frame / framerate
            for seg in result.get("segments", []):
                text = seg.get("text", "").strip()
                if not text:
                    continue

                abs_start = chunk_offset_seconds + seg["start"]
                abs_end = chunk_offset_seconds + seg["end"]

                # Simple dedup at chunk boundary: skip if text matches end of previous chunk
                if prev_end_text and text == prev_end_text:
                    continue

                all_segments.append((abs_start, abs_end, text))

            # Track last segment text for boundary dedup
            if result.get("segments"):
                last_text = result["segments"][-1].get("text", "").strip()
                prev_end_text = last_text
            else:
                prev_end_text = ""

            processed_seconds = min((offset_frame + frames_to_read) / framerate, total_duration)
            print(f"    Transcribed {int(processed_seconds // 60)}m {int(processed_seconds % 60)}s / "
                  f"{int(total_duration // 60)}m {int(total_duration % 60)}s", file=sys.stderr)

            # Advance by chunk minus overlap
            offset_frame += chunk_frames - overlap_frames

    print(f"  Transcription complete: {len(all_segments)} segments", file=sys.stderr)
    return all_segments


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


def group_into_paragraphs(aligned: list, pause_threshold: float = 15.0) -> list:
    """Group aligned segments into readable paragraphs.

    Consecutive segments from the same speaker are merged into a single
    paragraph. A new paragraph starts when:
      - The speaker changes
      - There's a pause longer than pause_threshold seconds

    Returns list of (start_time, speaker_id, combined_text) tuples.
    """
    if not aligned:
        return []

    paragraphs = []
    current_start, _, current_speaker, current_text = aligned[0]
    prev_end = aligned[0][1]

    for start, end, speaker, text in aligned[1:]:
        pause = start - prev_end
        if speaker != current_speaker or pause > pause_threshold:
            # Emit current paragraph, start new one
            paragraphs.append((current_start, current_speaker, current_text))
            current_start = start
            current_speaker = speaker
            current_text = text
        else:
            # Same speaker, continue paragraph
            current_text += " " + text
        prev_end = end

    # Emit final paragraph
    paragraphs.append((current_start, current_speaker, current_text))
    return paragraphs


def write_transcript(paragraphs: list, output_path: str, meeting_name: str, audio_duration: float):
    """Write the final transcript as readable markdown.

    Each paragraph is a speaker turn: one timestamp, one speaker label,
    followed by all their sentences grouped together. Visual separation
    between speaker turns.
    """
    from datetime import datetime

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(f"# {meeting_name} (Final)\n\n")
        f.write(f"**Date:** {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")
        f.write(f"**Duration:** {int(audio_duration // 60)} minutes\n")
        f.write("**Post-processed:** Full-audio re-transcription with offline diarization\n\n")
        f.write("---\n\n")

        for start, speaker, text in paragraphs:
            ts = format_timestamp(start)
            if speaker is not None:
                label = SPEAKER_LABELS[speaker] if speaker < len(SPEAKER_LABELS) else f"Speaker {speaker + 1}"
                f.write(f"**[{ts}] {label}:**\n{text}\n\n")
            else:
                f.write(f"**[{ts}]**\n{text}\n\n")

        f.write("---\n")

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
    else:
        aligned = [(s, e, None, t) for s, e, t in transcription]

    # Step 4: Group into readable paragraphs (by speaker turns)
    paragraphs = group_into_paragraphs(aligned)
    print(f"  Grouped into {len(paragraphs)} speaker turns", file=sys.stderr)

    # Step 5: Write final transcript
    write_transcript(paragraphs, args.output, args.meeting_name, duration)

    print(f"\nPost-processing complete.", file=sys.stderr)
    print(f"To generate a summary, run: claude", file=sys.stderr)
    print(f"Then ask: Please summarize the transcript at {args.output}", file=sys.stderr)


if __name__ == "__main__":
    main()
