#!/usr/bin/env python3
"""Live meeting transcription pipeline using mlx-whisper with speaker diarization.

Captures audio from a CoreAudio input device via sounddevice/PortAudio
(see audio_source.py), runs it through Silero VAD to extract
speech-bounded chunks (variable length, typically 3-20s, ending on
natural silence), transcribes each chunk with mlx-whisper, optionally
identifies speakers using Sortformer diarization (--diarize), and
outputs timestamped speaker-labeled text to terminal and a markdown
file.
"""

import argparse
import os
import re
import signal
import sys
import tempfile
import threading
import wave

import numpy as np

# Add script directory to path for local imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    SAMPLE_RATE,
    CHANNELS,
    WHISPER_MODEL,
    MEMORY_WARNING_GB,
    METAL_CACHE_CLEAR_INTERVAL,
    HALLUCINATION_PATTERNS,
    HALLUCINATION_REPEAT_THRESHOLD,
    HALLUCINATION_MIN_LENGTH,
    WHISPER_NO_SPEECH_THRESHOLD,
    WHISPER_COMPRESSION_RATIO_THRESHOLD,
    WHISPER_HALLUCINATION_SILENCE_THRESHOLD,
    WHISPER_INITIAL_PROMPT_LENGTH,
    WHISPER_LOGPROB_THRESHOLD,
    WHISPER_SUPPRESS_TOKENS,
)
from audio_reader import AudioBuffer
from display import Display
from diarizer import Diarizer


def parse_args():
    parser = argparse.ArgumentParser(description="Live meeting transcriber")
    parser.add_argument("--output", type=str, default=None, help="Transcript output file path (.md)")
    parser.add_argument("--meeting-name", type=str, default="Meeting", help="Meeting name for transcript header")
    parser.add_argument("--input-file", type=str, default=None, help="Read from WAV file instead of stdin (test mode)")
    parser.add_argument("--model", type=str, default=WHISPER_MODEL, help="Whisper model to use")
    parser.add_argument("--diarize", action="store_true", help="Enable speaker diarization (loads ~200MB model, extra GPU load)")
    parser.add_argument("--no-diarize", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-save-audio", action="store_true", help="Don't save raw audio for post-processing")
    parser.add_argument("--device", type=str, default=None,
                        help="Audio input device for live mode (name substring or index). "
                             "Unused for offline transcription via --input-file.")
    parser.add_argument("--list-devices", action="store_true",
                        help="List available audio input devices and exit.")
    return parser.parse_args()


def load_wav_as_pcm(wav_path: str):
    """Load a WAV file and return a file-like object of raw PCM Float32 data."""
    import io

    with wave.open(wav_path, "rb") as wf:
        n_channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        raw_data = wf.readframes(n_frames)

    # Convert to Float32 mono at SAMPLE_RATE
    if sample_width == 2:
        samples = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0
    elif sample_width == 4:
        samples = np.frombuffer(raw_data, dtype=np.float32)
    else:
        print(f"Unsupported sample width: {sample_width}", file=sys.stderr)
        sys.exit(1)

    # Downmix to mono if stereo
    if n_channels > 1:
        samples = samples.reshape(-1, n_channels).mean(axis=1)

    # Resample if needed (simple linear interpolation)
    if framerate != SAMPLE_RATE:
        duration = len(samples) / framerate
        target_len = int(duration * SAMPLE_RATE)
        indices = np.linspace(0, len(samples) - 1, target_len)
        samples = np.interp(indices, np.arange(len(samples)), samples).astype(np.float32)

    # Return as a BytesIO of raw PCM Float32
    pcm_bytes = samples.tobytes()
    return io.BytesIO(pcm_bytes)


def samples_to_wav_tempfile(samples: np.ndarray) -> str:
    """Write Float32 samples to a temporary WAV file for mlx-whisper."""
    fd, path = tempfile.mkstemp(suffix=".wav")
    try:
        with wave.open(path, "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(2)  # 16-bit for WAV
            wf.setframerate(SAMPLE_RATE)
            # Convert Float32 to Int16
            int16_data = (samples * 32767).clip(-32768, 32767).astype(np.int16)
            wf.writeframes(int16_data.tobytes())
    finally:
        os.close(fd)
    return path


class HallucinationFilter:
    """Detects and filters Whisper hallucinations."""

    def __init__(self):
        self._compiled = [re.compile(p) for p in HALLUCINATION_PATTERNS]
        self._recent_texts: list[str] = []

    def is_hallucination(self, text: str) -> bool:
        """Returns True if text looks like a Whisper hallucination."""
        stripped = text.strip()

        # Too short
        if len(stripped) < HALLUCINATION_MIN_LENGTH:
            return True

        # Matches known hallucination patterns
        for pattern in self._compiled:
            if pattern.search(stripped):
                return True

        # Repetition detection: same text repeated too many times
        normalized = stripped.lower().strip(" .,!?")
        self._recent_texts.append(normalized)
        if len(self._recent_texts) > HALLUCINATION_REPEAT_THRESHOLD * 2:
            self._recent_texts = self._recent_texts[-HALLUCINATION_REPEAT_THRESHOLD * 2:]

        if self._recent_texts.count(normalized) >= HALLUCINATION_REPEAT_THRESHOLD:
            return True

        return False


class SpeakerConsistencyTracker:
    """Stabilizes speaker labels across chunks.

    Sortformer streaming can flip speaker IDs between chunks (e.g., what was
    Speaker 0 becomes Speaker 1). This tracker uses the overlap region between
    chunks to detect flips and maintain consistent labels.
    """

    def __init__(self):
        self._mapping: dict[int, int] = {}  # raw_id -> stable_id
        self._prev_chunk_speakers: dict[int, float] = {}  # speaker -> duration in overlap region
        self._next_stable_id = 0

    def stabilize(self, diar_result, chunk_overlap_seconds: float = 2.0) -> None:
        """Update the speaker mapping based on overlap with previous chunk.

        Modifies diar_result segments in-place to use stable speaker IDs.
        """
        if diar_result is None or not diar_result.segments:
            return

        if not self._mapping:
            # First chunk — assign stable IDs directly
            for seg in diar_result.segments:
                if seg.speaker not in self._mapping:
                    self._mapping[seg.speaker] = self._next_stable_id
                    self._next_stable_id += 1
        else:
            # Find speakers active in the overlap region of this chunk
            overlap_speakers: dict[int, float] = {}
            for seg in diar_result.segments:
                if seg.start < chunk_overlap_seconds:
                    duration = min(seg.end, chunk_overlap_seconds) - seg.start
                    if duration > 0:
                        overlap_speakers[seg.speaker] = overlap_speakers.get(seg.speaker, 0.0) + duration

            # Match overlap speakers to previous chunk's overlap speakers
            new_mapping: dict[int, int] = {}
            used_stable: set[int] = set()

            # Sort by duration for best matching
            for raw_id, _ in sorted(overlap_speakers.items(), key=lambda x: -x[1]):
                best_stable = None
                best_overlap = 0.0
                for prev_raw, prev_dur in self._prev_chunk_speakers.items():
                    stable = self._mapping.get(prev_raw)
                    if stable is not None and stable not in used_stable:
                        if prev_dur > best_overlap:
                            best_overlap = prev_dur
                            best_stable = stable
                if best_stable is not None:
                    new_mapping[raw_id] = best_stable
                    used_stable.add(best_stable)

            # Assign new stable IDs for speakers not seen in overlap
            for seg in diar_result.segments:
                if seg.speaker not in new_mapping:
                    # Check if this raw ID was in our old mapping
                    if seg.speaker in self._mapping and self._mapping[seg.speaker] not in used_stable:
                        new_mapping[seg.speaker] = self._mapping[seg.speaker]
                        used_stable.add(self._mapping[seg.speaker])
                    elif seg.speaker not in new_mapping:
                        new_mapping[seg.speaker] = self._next_stable_id
                        self._next_stable_id += 1

            self._mapping = new_mapping

        # Record speakers in the tail region for next chunk's overlap matching
        chunk_duration = max(seg.end for seg in diar_result.segments) if diar_result.segments else 0
        tail_start = max(0, chunk_duration - chunk_overlap_seconds)
        self._prev_chunk_speakers = {}
        for seg in diar_result.segments:
            if seg.end > tail_start:
                duration = seg.end - max(seg.start, tail_start)
                if duration > 0:
                    self._prev_chunk_speakers[seg.speaker] = (
                        self._prev_chunk_speakers.get(seg.speaker, 0.0) + duration
                    )

        # Update dominant_speaker
        if diar_result.dominant_speaker is not None and diar_result.dominant_speaker in self._mapping:
            diar_result.dominant_speaker = self._mapping[diar_result.dominant_speaker]

    def map_speaker(self, raw_speaker: int | None) -> int | None:
        """Map a raw speaker ID to its stable ID."""
        if raw_speaker is None:
            return None
        return self._mapping.get(raw_speaker, raw_speaker)


def check_memory():
    """Check memory usage and warn if too high."""
    try:
        import resource
        usage_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # On macOS, ru_maxrss is in bytes
        usage_gb = usage_bytes / (1024**3)
        if usage_gb > MEMORY_WARNING_GB:
            print(f"  WARNING: Memory usage is {usage_gb:.1f}GB (threshold: {MEMORY_WARNING_GB}GB)", file=sys.stderr)
            return True
    except Exception:
        pass
    return False


def main():
    args = parse_args()

    if args.list_devices:
        from audio_source import SoundDeviceSource
        print(SoundDeviceSource.list_devices_text())
        return

    shutdown_event = threading.Event()
    force_exit = False

    def signal_handler(signum, frame):
        nonlocal force_exit
        if shutdown_event.is_set():
            print("\nForce exit.", file=sys.stderr)
            sys.exit(1)
        print("\nShutting down... (press Ctrl+C again to force)", file=sys.stderr)
        shutdown_event.set()

    signal.signal(signal.SIGINT, signal_handler)

    # Set up display
    display = Display(output_path=args.output, meeting_name=args.meeting_name)

    # Set up audio input.
    # - --input-file <wav>: offline testing path (reads the WAV directly).
    # - Otherwise: live capture via sounddevice from BlackHole aggregate device.
    input_file = None
    live_source = None
    if args.input_file:
        display.status(f"Reading from file: {args.input_file}")
        input_file = load_wav_as_pcm(args.input_file)
    else:
        from audio_source import SoundDeviceSource
        try:
            live_source = SoundDeviceSource(device=args.device)
            live_source.start()
        except RuntimeError as e:
            print(f"\nError: {e}\n", file=sys.stderr)
            sys.exit(1)
        input_file = live_source  # file-like .read(n) interface

    # Determine audio save path (alongside transcript)
    audio_save_path = None
    if not args.no_save_audio and args.output:
        audio_save_path = os.path.join(os.path.dirname(args.output), "audio.wav")

    audio_buffer = AudioBuffer(
        input_file=input_file,
        shutdown_event=shutdown_event,
        save_audio_path=audio_save_path,
    )
    audio_buffer.start_reader()

    # Load the diarization model (opt-in: off by default to reduce CPU/GPU load)
    diarizer = None
    if args.diarize:
        display.status("Loading diarization model...")
        diarizer = Diarizer()
        try:
            diarizer.load()
            display.status("Diarization model loaded.")
        except Exception as e:
            display.status(f"Diarization model failed to load: {e}")
            display.status("Continuing without speaker identification.")
            diarizer = None

    # Load the whisper model
    display.status(f"Loading whisper model: {args.model}")
    import mlx_whisper

    # Warm up the model with a tiny silent audio
    warmup_path = samples_to_wav_tempfile(np.zeros(SAMPLE_RATE, dtype=np.float32))
    try:
        mlx_whisper.transcribe(warmup_path, path_or_hf_repo=args.model)
    except Exception:
        pass
    finally:
        os.unlink(warmup_path)
    display.status("Models loaded. Listening...")

    # Main transcription loop — driven by speech-bounded chunks from Silero VAD.
    hallucination_filter = HallucinationFilter()
    speaker_tracker = SpeakerConsistencyTracker()
    previous_text = ""  # Rolling context for Whisper prompt conditioning
    chunk_index = 0
    memory_check_interval = 15

    for speech_chunk in audio_buffer.speech_chunks():
        chunk_offset = speech_chunk.start_seconds

        # Speaker diarization on the same speech-bounded chunk.
        diar_result = None
        if diarizer is not None:
            try:
                diar_result = diarizer.process_chunk(speech_chunk.samples, sample_rate=SAMPLE_RATE)
                # No fixed overlap any more — the VAD chooses chunk boundaries
                # on silence, so chunks are essentially non-overlapping. We pass
                # a small overlap for the stabilizer's matching heuristic.
                speaker_tracker.stabilize(diar_result, chunk_overlap_seconds=0.5)
            except Exception as e:
                display.status(f"Diarization error: {e}")

        # Build initial_prompt from previous transcription for continuity.
        initial_prompt = previous_text[-WHISPER_INITIAL_PROMPT_LENGTH:] if previous_text else None

        wav_path = samples_to_wav_tempfile(speech_chunk.samples)
        try:
            result = mlx_whisper.transcribe(
                wav_path,
                path_or_hf_repo=args.model,
                language="en",
                initial_prompt=initial_prompt,
                # condition_on_previous_text=True causes hallucination cascades:
                # once Whisper hallucinates once, feeding that back as decoder
                # context amplifies the same hallucination in later chunks.
                # Keep continuity via initial_prompt only.
                condition_on_previous_text=False,
                no_speech_threshold=WHISPER_NO_SPEECH_THRESHOLD,
                compression_ratio_threshold=WHISPER_COMPRESSION_RATIO_THRESHOLD,
                logprob_threshold=WHISPER_LOGPROB_THRESHOLD,
                hallucination_silence_threshold=WHISPER_HALLUCINATION_SILENCE_THRESHOLD,
                suppress_tokens=WHISPER_SUPPRESS_TOKENS,
            )
            segments = result.get("segments", [])
        except Exception as e:
            display.status(f"Transcription error: {e}")
            segments = []
        finally:
            os.unlink(wav_path)

        chunk_text_parts = []
        for seg in segments:
            text = seg.get("text", "").strip()
            if not text:
                continue
            if hallucination_filter.is_hallucination(text):
                continue

            # Chunk boundaries are silence-aligned, so no boundary dedup needed.
            seg_offset = chunk_offset + seg.get("start", 0.0)

            speaker = None
            if diar_result is not None:
                raw_speaker = diar_result.speaker_at(seg.get("start", 0.0), seg.get("end", 0.0))
                speaker = speaker_tracker.map_speaker(raw_speaker)

            display.show(text, offset_seconds=seg_offset, speaker=speaker)
            chunk_text_parts.append(text)

        if chunk_text_parts:
            previous_text = " ".join(chunk_text_parts)

        chunk_index += 1

        if chunk_index % METAL_CACHE_CLEAR_INTERVAL == 0:
            try:
                import mlx.core as mx
                # mlx >= 0.21 renamed metal.clear_cache → clear_cache.
                _clear = getattr(mx, "clear_cache", None) or mx.metal.clear_cache
                _clear()
            except Exception:
                pass

        if chunk_index % memory_check_interval == 0:
            check_memory()

    display.status("Done.")
    display.close()
    audio_buffer.close()
    if live_source is not None:
        live_source.stop()

    # Print summary info
    if args.output:
        print(f"\nLive transcript saved to: {args.output}", file=sys.stderr)

    if audio_save_path and os.path.exists(audio_save_path):
        size_mb = os.path.getsize(audio_save_path) / (1024 * 1024)
        print(f"Audio saved to: {audio_save_path} ({size_mb:.1f} MB)", file=sys.stderr)


if __name__ == "__main__":
    main()
