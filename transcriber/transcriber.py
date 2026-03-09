#!/usr/bin/env python3
"""Live meeting transcription pipeline using mlx-whisper with speaker diarization.

Reads raw PCM Float32 audio from stdin (piped from Swift AudioCapture CLI),
transcribes in 10-second chunks with 1-second overlap, identifies speakers
using Sortformer diarization, and outputs timestamped speaker-labeled text
to terminal and markdown file.
"""

import argparse
import os
import re
import signal
import struct
import sys
import tempfile
import threading
import time
import wave

import numpy as np

# Add script directory to path for local imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import (
    SAMPLE_RATE,
    CHANNELS,
    CHUNK_DURATION,
    CHUNK_SAMPLES,
    OVERLAP_SAMPLES,
    WHISPER_MODEL,
    ENERGY_THRESHOLD,
    MEMORY_WARNING_GB,
    HALLUCINATION_PATTERNS,
    HALLUCINATION_REPEAT_THRESHOLD,
    HALLUCINATION_MIN_LENGTH,
)
from audio_reader import AudioBuffer
from vad import has_speech
from display import Display
from diarizer import Diarizer, DiarizationResult


def parse_args():
    parser = argparse.ArgumentParser(description="Live meeting transcriber")
    parser.add_argument("--output", type=str, default=None, help="Transcript output file path (.md)")
    parser.add_argument("--meeting-name", type=str, default="Meeting", help="Meeting name for transcript header")
    parser.add_argument("--input-file", type=str, default=None, help="Read from WAV file instead of stdin (test mode)")
    parser.add_argument("--model", type=str, default=WHISPER_MODEL, help="Whisper model to use")
    parser.add_argument("--energy-threshold", type=float, default=ENERGY_THRESHOLD, help="VAD energy threshold")
    parser.add_argument("--no-diarize", action="store_true", help="Disable speaker diarization")
    parser.add_argument("--no-save-audio", action="store_true", help="Don't save raw audio for post-processing")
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


class Deduplicator:
    """Removes overlapping text between consecutive transcription chunks."""

    def __init__(self):
        self._prev_text = ""

    def deduplicate(self, new_text: str) -> str:
        if not self._prev_text or not new_text:
            self._prev_text = new_text
            return new_text

        result = self._try_char_dedup(new_text)
        if result is None:
            result = self._try_word_dedup(new_text)
        if result is None:
            result = new_text  # No overlap found, keep full text

        self._prev_text = new_text
        return result

    def _try_char_dedup(self, new_text: str) -> str | None:
        """Compare last 40 chars of previous with prefix of new text."""
        tail = self._prev_text[-40:].strip().lower()
        if len(tail) < 10:
            return None

        new_lower = new_text.lower()
        # Try progressively shorter suffixes
        for length in range(len(tail), 9, -1):
            suffix = tail[-length:]
            idx = new_lower.find(suffix)
            if idx != -1:
                # Found overlap — return text after the overlap
                after = new_text[idx + length:].strip()
                return after if after else None
        return None

    def _try_word_dedup(self, new_text: str) -> str | None:
        """Compare last 6 words of previous with first words of new text."""
        prev_words = self._prev_text.split()
        new_words = new_text.split()

        if len(prev_words) < 3 or len(new_words) < 3:
            return None

        tail_words = prev_words[-6:]

        # Try to find the longest matching word sequence
        for start_len in range(min(6, len(tail_words)), 1, -1):
            tail_seq = " ".join(tail_words[-start_len:]).lower()
            new_prefix_words = " ".join(new_words[:start_len]).lower()
            if tail_seq == new_prefix_words:
                after = " ".join(new_words[start_len:])
                return after if after else None
        return None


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

    # Set up audio input
    input_file = None
    if args.input_file:
        display.status(f"Reading from file: {args.input_file}")
        input_file = load_wav_as_pcm(args.input_file)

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

    # Load the diarization model
    diarizer = None
    if not args.no_diarize:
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

    # Main transcription loop
    dedup = Deduplicator()
    hallucination_filter = HallucinationFilter()
    chunk_index = 0
    memory_check_interval = 30  # Check memory every 30 chunks (~5 min)

    while not shutdown_event.is_set():
        chunk = audio_buffer.pop_chunk()
        if chunk is None:
            if audio_buffer.is_eof:
                break
            # Not enough data yet — wait a bit
            time.sleep(0.5)
            continue

        # VAD check
        if not has_speech(chunk, threshold=args.energy_threshold):
            chunk_index += 1
            continue

        # Calculate timestamp offset for this chunk
        chunk_offset = chunk_index * (CHUNK_DURATION - 1)  # account for overlap

        # Speaker diarization
        diar_result = None
        if diarizer is not None:
            try:
                diar_result = diarizer.process_chunk(chunk, sample_rate=SAMPLE_RATE)
            except Exception as e:
                display.status(f"Diarization error: {e}")

        # Write to temp WAV and transcribe
        wav_path = samples_to_wav_tempfile(chunk)
        try:
            result = mlx_whisper.transcribe(
                wav_path,
                path_or_hf_repo=args.model,
                language="en",
            )
            segments = result.get("segments", [])
        except Exception as e:
            display.status(f"Transcription error: {e}")
            segments = []
        finally:
            os.unlink(wav_path)

        # Output each segment separately for natural sentence breaks
        for seg in segments:
            text = seg.get("text", "").strip()
            if not text:
                continue

            # Filter hallucinations
            if hallucination_filter.is_hallucination(text):
                continue

            # Deduplicate overlap (first segment of chunk may overlap with previous chunk)
            deduped = dedup.deduplicate(text)
            if not deduped:
                continue

            # Calculate absolute timestamp from chunk offset + segment start
            seg_offset = chunk_offset + seg.get("start", 0.0)

            # Get speaker for this specific segment's time range
            speaker = None
            if diar_result is not None:
                speaker = diar_result.speaker_at(seg.get("start", 0.0), seg.get("end", 0.0))

            display.show(deduped, offset_seconds=seg_offset, speaker=speaker)

        chunk_index += 1

        # Periodic memory check
        if chunk_index % memory_check_interval == 0:
            check_memory()

    # Final flush: transcribe any remaining audio
    display.status("Flushing remaining audio...")
    remaining = audio_buffer.pop_remaining()
    if remaining is not None and has_speech(remaining, threshold=args.energy_threshold):
        chunk_offset = chunk_index * (CHUNK_DURATION - 1)

        diar_result = None
        if diarizer is not None:
            try:
                diar_result = diarizer.process_chunk(remaining, sample_rate=SAMPLE_RATE)
            except Exception:
                pass

        wav_path = samples_to_wav_tempfile(remaining)
        try:
            result = mlx_whisper.transcribe(
                wav_path,
                path_or_hf_repo=args.model,
                language="en",
            )
            for seg in result.get("segments", []):
                text = seg.get("text", "").strip()
                if not text:
                    continue
                if hallucination_filter.is_hallucination(text):
                    continue
                deduped = dedup.deduplicate(text)
                if not deduped:
                    continue
                seg_offset = chunk_offset + seg.get("start", 0.0)
                speaker = None
                if diar_result is not None:
                    speaker = diar_result.speaker_at(seg.get("start", 0.0), seg.get("end", 0.0))
                display.show(deduped, offset_seconds=seg_offset, speaker=speaker)
        except Exception as e:
            display.status(f"Final transcription error: {e}")
        finally:
            os.unlink(wav_path)

    display.close()
    audio_buffer.close()

    # Print summary info
    if args.output:
        print(f"\nLive transcript saved to: {args.output}", file=sys.stderr)

    if audio_save_path and os.path.exists(audio_save_path):
        size_mb = os.path.getsize(audio_save_path) / (1024 * 1024)
        print(f"Audio saved to: {audio_save_path} ({size_mb:.1f} MB)", file=sys.stderr)

        transcript_dir = os.path.dirname(args.output)
        final_path = os.path.join(transcript_dir, "transcript_final.md")
        script_dir = os.path.dirname(os.path.abspath(__file__))
        print(
            f"\nTo generate an improved transcript with better speaker identification, run:\n"
            f"  uv run --project {script_dir} python {script_dir}/post_process.py \\\n"
            f"    --audio {audio_save_path} \\\n"
            f"    --output {final_path} \\\n"
            f"    --meeting-name \"{args.meeting_name}\"",
            file=sys.stderr,
        )

    print(
        f"\nTo generate a summary, run: claude\n"
        f"Then ask: Please summarize the transcript",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
