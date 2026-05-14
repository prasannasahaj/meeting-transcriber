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
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    SAMPLE_RATE,
    WHISPER_MODEL,
    DIARIZATION_MODEL,
    DIARIZATION_THRESHOLD,
    SPEAKER_LABELS,
    HALLUCINATION_PATTERNS,
    HALLUCINATION_REPEAT_THRESHOLD,
    HALLUCINATION_MIN_LENGTH,
)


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


_HALLUCINATION_COMPILED = [re.compile(p) for p in HALLUCINATION_PATTERNS]


def is_hallucination(text: str, recent_texts: list) -> bool:
    """Check if text is a Whisper hallucination."""
    stripped = text.strip()
    if len(stripped) < HALLUCINATION_MIN_LENGTH:
        return True

    for pattern in _HALLUCINATION_COMPILED:
        if pattern.search(stripped):
            return True

    normalized = stripped.lower().strip(" .,!?")
    recent_texts.append(normalized)
    if len(recent_texts) > HALLUCINATION_REPEAT_THRESHOLD * 2:
        del recent_texts[:len(recent_texts) - HALLUCINATION_REPEAT_THRESHOLD * 2]

    if recent_texts.count(normalized) >= HALLUCINATION_REPEAT_THRESHOLD:
        return True

    return False


def fuzzy_text_overlap(prev_text: str, new_text: str) -> str | None:
    """Fuzzy chunk-boundary deduplication.

    Compares the tail of prev_text with the head of new_text using
    character-level and word-level matching. Returns the de-duplicated
    portion of new_text (text after the overlap), or None if no overlap found.
    """
    if not prev_text or not new_text:
        return None

    # Character-level: compare last 60 chars of prev with start of new
    tail = prev_text[-60:].strip().lower()
    new_lower = new_text.lower()
    for length in range(len(tail), 9, -1):
        suffix = tail[-length:]
        idx = new_lower.find(suffix)
        if idx != -1:
            after = new_text[idx + length:].strip()
            return after if after else ""

    # Word-level: compare last 8 words of prev with first words of new
    prev_words = prev_text.split()
    new_words = new_text.split()
    if len(prev_words) < 3 or len(new_words) < 3:
        return None

    tail_words = prev_words[-8:]
    for start_len in range(min(8, len(tail_words)), 1, -1):
        tail_seq = " ".join(tail_words[-start_len:]).lower()
        new_prefix = " ".join(new_words[:start_len]).lower()
        if tail_seq == new_prefix:
            after = " ".join(new_words[start_len:])
            return after if after else ""

    return None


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
    try:
        import mlx.core as mx
        _has_mlx = True
    except ImportError:
        _has_mlx = False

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
        # Clear Metal cache periodically to prevent GPU memory buildup
        if _has_mlx and chunk_count % 5 == 0:
            mx.metal.clear_cache()
        if chunk_count % 10 == 0:
            print(f"    Processed {chunk_count * 30}s...", file=sys.stderr)

    segments.sort(key=lambda x: x[0])

    num_speakers = len(set(s[2] for s in segments)) if segments else 0
    print(f"  Diarization complete: {len(segments)} segments, {num_speakers} speakers", file=sys.stderr)

    # Free the diarization model before Whisper loads — both together exceed
    # available Metal GPU memory on 16GB machines, causing swap thrashing.
    del model
    import gc
    gc.collect()
    try:
        import mlx.core as mx
        mx.metal.clear_cache()
    except Exception:
        pass
    print("  Diarization model unloaded to free memory.", file=sys.stderr)

    return segments


_ENERGY_SILENCE_THRESHOLD = 0.01


def _find_silence_split_wav(audio_path: str, start_frame: int, end_frame: int,
                             framerate: int, sample_width: int, n_channels: int) -> int | None:
    """Find a silence gap in a region of the WAV file for smart chunking.

    Simple energy-based search: scans the region for the lowest-energy 500 ms
    window and returns its midpoint. Good enough for offline chunk boundaries;
    the live pipeline uses Silero VAD via silero_vad.py instead.
    """
    import wave

    with wave.open(audio_path, "rb") as wf:
        wf.setpos(start_frame)
        frames_to_read = end_frame - start_frame
        raw_data = wf.readframes(frames_to_read)

    if sample_width == 2:
        samples = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0
    elif sample_width == 4:
        samples = np.frombuffer(raw_data, dtype=np.float32)
    else:
        return None

    if n_channels > 1:
        samples = samples.reshape(-1, n_channels).mean(axis=1)

    window = int(framerate * 0.5)  # 500 ms
    step = int(framerate * 0.03)   # 30 ms
    if len(samples) < window:
        return None

    best_pos = None
    best_energy = float("inf")
    # Search the last 30% of the region.
    scan_start = int(len(samples) * 0.7)
    for pos in range(scan_start, len(samples) - window, step):
        segment = samples[pos:pos + window]
        energy = float(np.sqrt(np.mean(segment * segment)))
        if energy < _ENERGY_SILENCE_THRESHOLD and energy < best_energy:
            best_energy = energy
            best_pos = pos + window // 2

    if best_pos is None:
        return None
    return start_frame + best_pos


def run_transcription(audio_path: str, model: str) -> list:
    """Run Whisper transcription in chunks to avoid OOM on long audio.

    Uses silence-aware chunking: targets ~5-minute chunks but adjusts
    boundaries to fall on silence gaps for cleaner splits. Falls back to
    fixed boundaries when no silence is found.

    Applies fuzzy chunk-boundary deduplication and hallucination filtering.

    Returns a list of (start, end, text) tuples.
    """
    import time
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
    chunk_duration = 120  # 2 minutes per chunk — keeps Metal GPU memory bounded on 16GB Macs
    overlap_duration = 5  # 5 second overlap between chunks
    chunk_frames = int(chunk_duration * framerate)
    overlap_frames = int(overlap_duration * framerate)

    print(f"  Transcribing {int(total_duration // 60)}m {int(total_duration % 60)}s "
          f"in ~{int(total_duration // chunk_duration) + 1} chunks...", file=sys.stderr)

    all_segments = []
    offset_frame = 0
    prev_chunk_last_text = ""  # for fuzzy dedup at chunk boundaries
    recent_texts: list[str] = []  # for hallucination detection

    with wave.open(audio_path, "rb") as wf:
        while offset_frame < total_frames:
            chunk_start_time = time.monotonic()

            # Determine chunk end — try to find silence near the target boundary
            target_end = min(offset_frame + chunk_frames, total_frames)
            actual_end = target_end

            if target_end < total_frames:
                # Look for silence in the last 20% of the target chunk
                search_start = offset_frame + int(chunk_frames * 0.8)
                split_point = _find_silence_split_wav(
                    audio_path, search_start, target_end,
                    framerate, sample_width, n_channels,
                )
                if split_point is not None:
                    actual_end = split_point

            # Read chunk
            wf.setpos(offset_frame)
            frames_to_read = actual_end - offset_frame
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

            # Free MLX intermediate tensors after each chunk to prevent
            # Metal GPU memory from accumulating across chunks.
            try:
                import mlx.core as mx
                mx.metal.clear_cache()
            except Exception:
                pass

            # Adjust timestamps to absolute position and collect segments
            chunk_offset_seconds = offset_frame / framerate
            chunk_segments = result.get("segments", [])

            for i, seg in enumerate(chunk_segments):
                text = seg.get("text", "").strip()
                if not text:
                    continue

                # Hallucination filter
                if is_hallucination(text, recent_texts):
                    continue

                abs_start = chunk_offset_seconds + seg["start"]
                abs_end = chunk_offset_seconds + seg["end"]

                # Fuzzy dedup at chunk boundary (first few segments)
                if prev_chunk_last_text and i < 3:
                    overlap_result = fuzzy_text_overlap(prev_chunk_last_text, text)
                    if overlap_result is not None:
                        if overlap_result == "":
                            continue  # Entire segment was overlap
                        text = overlap_result

                all_segments.append((abs_start, abs_end, text))

            # Track last segment text for boundary dedup
            if chunk_segments:
                last_text = chunk_segments[-1].get("text", "").strip()
                prev_chunk_last_text = last_text
            else:
                prev_chunk_last_text = ""

            chunk_elapsed = time.monotonic() - chunk_start_time
            processed_seconds = min(actual_end / framerate, total_duration)
            chunk_audio_seconds = frames_to_read / framerate
            print(f"    Transcribed {int(processed_seconds // 60)}m {int(processed_seconds % 60)}s / "
                  f"{int(total_duration // 60)}m {int(total_duration % 60)}s "
                  f"({chunk_elapsed:.1f}s for {int(chunk_audio_seconds)}s audio)", file=sys.stderr)

            # Advance — use smaller overlap when we split on silence
            if actual_end < target_end:
                # Split on silence — minimal overlap needed
                offset_frame = actual_end
            else:
                # Fixed boundary — use standard overlap
                offset_frame = actual_end - overlap_frames

    print(f"  Transcription complete: {len(all_segments)} segments", file=sys.stderr)
    return all_segments


def align_speakers(transcription: list, diarization: list) -> list:
    """Align transcription segments with diarization segments.

    For each transcription segment, find the diarization segment(s) that
    overlap and assign the dominant speaker.

    Uses bisect to efficiently find overlapping diarization segments
    instead of scanning the full list each time.

    Returns list of (start, end, speaker_id, text) tuples.
    """
    import bisect

    if not diarization:
        return [(s, e, None, t) for s, e, t in transcription]

    # Diarization is already sorted by start time.
    # Build a list of end times for bisect searching.
    d_ends = [d[1] for d in diarization]

    aligned = []
    for t_start, t_end, text in transcription:
        # Find first diarization segment that could overlap:
        # We need d_end > t_start, so find leftmost index where d_end > t_start
        lo = bisect.bisect_right(d_ends, t_start)
        # But a segment starting before lo could still overlap if its end > t_start.
        # bisect_right on d_ends gives us the first segment whose end > t_start,
        # but we should also check one before in case of edge alignment.
        lo = max(0, lo - 1)

        speaker_overlap: dict[int, float] = {}
        for j in range(lo, len(diarization)):
            d_start, d_end, speaker = diarization[j]
            if d_start >= t_end:
                break  # All remaining diarization segments are past this transcription segment
            if d_end <= t_start:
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
