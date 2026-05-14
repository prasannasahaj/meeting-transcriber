"""Silero VAD + speech-bounded chunking.

Port of anarlog's hypr_audio_chunking::vad pipeline (Rust → Python).

The VadSession consumes 32 ms audio frames at 16 kHz, runs them through
Silero VAD, and emits SpeechChunk objects when a complete utterance has
been observed (speech start, then `redemption_time` of trailing silence).

Behavior:
  - Hysteresis: enter speech at prob > positive_threshold; leave speech
    when prob stays below a `negative_threshold` for `redemption_time`.
  - Adaptive negative threshold: for short utterances (< min_chunk_duration),
    use `max_negative_threshold` (sticky) so we don't prematurely cut
    speakers mid-sentence. For long utterances (>= target_chunk_duration),
    use the base `negative_threshold`. Linear interpolation in between.
  - Pre-speech pad: retain `pre_speech_pad` of audio BEFORE the detected
    speech-start, so leading consonants aren't clipped.
  - Short-chunk merge: chunks with < min_detected_speech_ms of actual
    speech are merged with the next chunk if separated by <= merge_gap_ms.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np


SAMPLE_RATE = 16000
SILERO_FRAME_SAMPLES = 512  # 32 ms at 16 kHz; Silero's native frame size
# Silero v5+ ONNX wants the previous 64 samples of context prepended to each
# 512-sample frame (i.e. the model input is shape (1, 576)). The wrapper keeps
# a rolling context buffer across calls.
_SILERO_CONTEXT_SAMPLES = 64

_MODEL_PATH = Path(__file__).parent / "models" / "silero_vad.onnx"


@dataclass
class SpeechChunk:
    """A speech-bounded audio chunk."""
    samples: np.ndarray            # Float32 audio
    sample_start: int              # Absolute sample offset (from session start) of chunk start
    sample_end: int                # Absolute sample offset of chunk end
    detected_speech_samples: int   # Samples within the chunk classified as speech (excludes pre-roll and trailing silence)

    @property
    def start_seconds(self) -> float:
        return self.sample_start / SAMPLE_RATE

    @property
    def duration_seconds(self) -> float:
        return (self.sample_end - self.sample_start) / SAMPLE_RATE


class _SileroVad:
    """Thin wrapper around the Silero VAD ONNX model.

    Stateful: maintains the LSTM hidden state between calls. Reset via reset().
    """

    def __init__(self, model_path: Path = _MODEL_PATH):
        import onnxruntime as ort

        if not model_path.exists():
            raise FileNotFoundError(
                f"Silero VAD model not found at {model_path}. "
                "Run the download step from the README."
            )

        # CPU only — model is tiny (~2 MB), GPU would be overhead.
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        # Suppress onnxruntime info logs
        opts.log_severity_level = 3
        self._session = ort.InferenceSession(
            str(model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self.reset()

    def reset(self) -> None:
        # Silero VAD v5 uses a unified LSTM state tensor of shape (2, 1, 128)
        # plus a rolling 64-sample context window prepended to each input.
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, _SILERO_CONTEXT_SAMPLES), dtype=np.float32)

    def process(self, frame: np.ndarray) -> float:
        """Process one 512-sample (32 ms @ 16 kHz) frame and return P(speech).

        Internally prepends the previous 64 samples of context so the model
        input is shape (1, 576), as required by Silero v5 ONNX.
        """
        if frame.dtype != np.float32:
            frame = frame.astype(np.float32)
        if len(frame) != SILERO_FRAME_SAMPLES:
            padded = np.zeros(SILERO_FRAME_SAMPLES, dtype=np.float32)
            padded[: len(frame)] = frame
            frame = padded

        # input = [previous 64 samples of context | current 512-sample frame]
        frame_batched = frame[np.newaxis, :]                       # (1, 512)
        x = np.concatenate([self._context, frame_batched], axis=1) # (1, 576)

        inputs = {
            "input": x,
            "state": self._state,
            "sr": np.array(SAMPLE_RATE, dtype=np.int64),
        }
        prob, new_state = self._session.run(None, inputs)
        self._state = new_state
        # Stash the last 64 samples as context for the next call.
        self._context = x[:, -_SILERO_CONTEXT_SAMPLES:]
        return float(prob[0, 0])


# ---------- VadSession: speech-bounded chunker ----------

class _State:
    SILENCE = "silence"
    SPEECH = "speech"


class VadSession:
    """Streaming speech-bounded chunker.

    Feed audio in any-sized chunks via `process(samples)`. It internally
    accumulates 512-sample frames, runs them through Silero, and yields
    completed SpeechChunks once trailing silence has been observed.
    """

    def __init__(
        self,
        positive_threshold: float = 0.5,
        negative_threshold: float = 0.35,
        max_negative_threshold: float = 0.80,
        redemption_ms: int = 600,
        pre_speech_pad_ms: int = 600,
        min_speech_ms: int = 150,
        min_chunk_seconds: float = 3.0,
        target_chunk_seconds: float = 20.0,
        min_detected_speech_ms: int = 200,
        merge_gap_ms_max: int = 250,
    ):
        self._vad = _SileroVad()
        self._positive_threshold = positive_threshold
        self._negative_threshold = negative_threshold
        self._max_negative_threshold = max_negative_threshold
        self._redemption_samples = _ms_to_samples(redemption_ms)
        self._pre_speech_pad_samples = _ms_to_samples(pre_speech_pad_ms)
        self._min_speech_samples = _ms_to_samples(min_speech_ms)
        self._min_chunk_samples = int(min_chunk_seconds * SAMPLE_RATE)
        self._target_chunk_samples = int(target_chunk_seconds * SAMPLE_RATE)
        self._min_detected_speech_samples = _ms_to_samples(min_detected_speech_ms)
        self._merge_gap_samples = _ms_to_samples(
            max(min(redemption_ms, merge_gap_ms_max), 100)
        )

        # Sample-accurate ring buffer. We keep `retained_audio` containing
        # all samples from `retained_start_sample` onwards. As silence
        # accumulates past pre_speech_pad, old samples are trimmed.
        self._retained_audio: list[np.ndarray] = []  # list of chunks for cheap append
        self._retained_audio_len = 0
        self._retained_start_sample = 0

        # Cursor: absolute sample index we've consumed up to (i.e., next
        # frame to process starts here).
        self._cursor_sample = 0

        self._state = _State.SILENCE
        self._speech_start_sample = 0
        self._speech_confirmed = False
        self._speech_samples_in_state = 0  # samples classified as speech since speech start
        self._silent_samples_in_state = 0  # consecutive silence samples while in speech

        # Pending short chunk waiting to be merged with the next one.
        self._pending: SpeechChunk | None = None

        # Carry-over for incomplete trailing frames between process() calls.
        self._carry = np.zeros(0, dtype=np.float32)

    # ---- Public API ----

    def process(self, samples: np.ndarray) -> Iterator[SpeechChunk]:
        """Feed audio samples and yield any completed SpeechChunks."""
        if samples.dtype != np.float32:
            samples = samples.astype(np.float32)
        if len(samples) == 0:
            return

        # Append to retained audio and to the unprocessed carry.
        self._retained_audio.append(samples)
        self._retained_audio_len += len(samples)

        if len(self._carry) > 0:
            buf = np.concatenate([self._carry, samples])
        else:
            buf = samples

        # Process complete 512-sample frames.
        n_full_frames = len(buf) // SILERO_FRAME_SAMPLES
        for i in range(n_full_frames):
            frame = buf[i * SILERO_FRAME_SAMPLES : (i + 1) * SILERO_FRAME_SAMPLES]
            prob = self._vad.process(frame)
            self._cursor_sample += SILERO_FRAME_SAMPLES
            chunk = self._advance(prob)
            if chunk is not None:
                yield from self._emit_via_merger(chunk)

        # Stash the trailing partial frame for the next call.
        consumed = n_full_frames * SILERO_FRAME_SAMPLES
        self._carry = buf[consumed:].copy()

        # Trim retained audio that's no longer reachable.
        self._trim_buffer()

    def finish(self) -> Iterator[SpeechChunk]:
        """Flush: process any carry, emit any in-progress speech, drain pending."""
        if len(self._carry) > 0:
            # Pad to a full frame and process so cursor advances accurately.
            frame = np.zeros(SILERO_FRAME_SAMPLES, dtype=np.float32)
            frame[: len(self._carry)] = self._carry
            self._vad.process(frame)
            # Cursor advances only by the *real* sample count we delivered.
            self._cursor_sample += len(self._carry)
            self._carry = np.zeros(0, dtype=np.float32)

        # If we're in confirmed speech, emit it as-is.
        if self._state == _State.SPEECH and self._speech_confirmed:
            end_sample = self._session_end_sample()
            chunk = self._build_chunk(
                self._speech_start_sample,
                end_sample,
                self._speech_samples_in_state,
            )
            self._reset_to_silence()
            yield from self._emit_via_merger(chunk)

        # Flush any merger-pending short chunk.
        if self._pending is not None:
            yield self._pending
            self._pending = None

    # ---- Internal: VAD state machine ----

    def _advance(self, prob: float) -> SpeechChunk | None:
        """Apply one frame's probability to the state machine. May produce a chunk."""
        if self._state == _State.SILENCE:
            if prob > self._positive_threshold:
                pad = self._pre_speech_pad_samples
                self._speech_start_sample = max(0, self._cursor_sample - pad - SILERO_FRAME_SAMPLES)
                # We just consumed this frame; count it as speech.
                self._speech_samples_in_state = SILERO_FRAME_SAMPLES
                self._silent_samples_in_state = 0
                self._speech_confirmed = False
                self._state = _State.SPEECH
            return None

        # state == SPEECH
        self._speech_samples_in_state += SILERO_FRAME_SAMPLES

        neg_threshold = self._adaptive_negative_threshold(self._speech_samples_in_state)
        if prob < neg_threshold:
            self._silent_samples_in_state += SILERO_FRAME_SAMPLES
        else:
            self._silent_samples_in_state = 0

        # Confirm speech once we've seen enough.
        if not self._speech_confirmed and self._speech_samples_in_state >= self._min_speech_samples:
            self._speech_confirmed = True

        # If we've had enough trailing silence, close the chunk.
        if self._silent_samples_in_state >= self._redemption_samples:
            if self._speech_confirmed:
                speech_end_sample = self._cursor_sample - self._silent_samples_in_state
                detected = max(
                    0,
                    self._speech_samples_in_state - self._silent_samples_in_state,
                )
                chunk = self._build_chunk(
                    self._speech_start_sample, speech_end_sample, detected
                )
                self._reset_to_silence()
                return chunk

            # Speech never confirmed — discard.
            self._reset_to_silence()
            return None

        return None

    def _adaptive_negative_threshold(self, speech_samples: int) -> float:
        """Interpolate neg threshold based on how long we've been in speech.

        Short utterances → high threshold (sticky, don't cut mid-sentence).
        Long utterances → base threshold (more eager to close).
        """
        if speech_samples < self._min_chunk_samples:
            return self._max_negative_threshold
        if speech_samples >= self._target_chunk_samples:
            return self._negative_threshold
        # Linear interpolation
        t = (speech_samples - self._min_chunk_samples) / (
            self._target_chunk_samples - self._min_chunk_samples
        )
        return self._max_negative_threshold - t * (
            self._max_negative_threshold - self._negative_threshold
        )

    def _reset_to_silence(self) -> None:
        self._state = _State.SILENCE
        self._speech_confirmed = False
        self._speech_samples_in_state = 0
        self._silent_samples_in_state = 0
        self._speech_start_sample = 0

    # ---- Internal: retained audio buffer ----

    def _session_end_sample(self) -> int:
        return self._retained_start_sample + self._retained_audio_len

    def _build_chunk(
        self, start_sample: int, end_sample: int, detected_speech_samples: int
    ) -> SpeechChunk:
        """Slice retained audio for [start_sample, end_sample)."""
        assert start_sample >= self._retained_start_sample, (
            f"start_sample {start_sample} < retained_start {self._retained_start_sample}"
        )
        assert end_sample <= self._session_end_sample()

        flat = self._flatten_retained()
        start_idx = start_sample - self._retained_start_sample
        end_idx = end_sample - self._retained_start_sample
        samples = flat[start_idx:end_idx].copy()

        return SpeechChunk(
            samples=samples,
            sample_start=start_sample,
            sample_end=end_sample,
            detected_speech_samples=detected_speech_samples,
        )

    def _flatten_retained(self) -> np.ndarray:
        """Concatenate retained_audio into a single array (cached lazily)."""
        if len(self._retained_audio) == 1:
            return self._retained_audio[0]
        flat = np.concatenate(self._retained_audio)
        self._retained_audio = [flat]
        return flat

    def _trim_buffer(self) -> None:
        """Drop retained audio we're guaranteed not to need anymore."""
        if self._state == _State.SILENCE:
            # When silence transitions to speech, _advance() will set
            # _speech_start_sample = cursor - pre_speech_pad - SILERO_FRAME_SAMPLES
            # (one extra frame back, because the current frame just confirmed
            # speech and we want everything from one frame before its start).
            # The trim must leave that much audio behind — anything less means
            # _build_chunk() asserts because start_sample < retained_start.
            # Add a small safety margin (one full frame) on top.
            keep_from = (
                self._session_end_sample()
                - self._pre_speech_pad_samples
                - SILERO_FRAME_SAMPLES * 2
            )
        else:
            # In speech: keep everything from the (padded) speech start.
            keep_from = self._speech_start_sample

        # Don't trim past the cursor — we need cursor-aligned audio for chunks
        # the state machine might still produce.
        keep_from = min(keep_from, self._cursor_sample)

        if keep_from <= self._retained_start_sample:
            return

        drop = keep_from - self._retained_start_sample
        flat = self._flatten_retained()
        self._retained_audio = [flat[drop:]]
        self._retained_audio_len = len(self._retained_audio[0])
        self._retained_start_sample = keep_from

    # ---- Internal: short-chunk merging ----

    def _emit_via_merger(self, chunk: SpeechChunk) -> Iterator[SpeechChunk]:
        """Coalesce sub-min_detected_speech chunks with their neighbour.

        Mirrors anarlog's NormalizerState: a "short" chunk is held back
        until either the next chunk is close enough to merge with, or
        a long enough gap forces it out on its own.
        """
        if self._pending is None:
            if chunk.detected_speech_samples < self._min_detected_speech_samples:
                self._pending = chunk
                return
            yield chunk
            return

        # We have a pending short chunk.
        gap = chunk.sample_start - self._pending.sample_end
        if gap <= self._merge_gap_samples:
            merged = _merge_chunks(self._pending, chunk)
            self._pending = None
            if merged.detected_speech_samples < self._min_detected_speech_samples:
                # Still short — keep merging.
                self._pending = merged
                return
            yield merged
            return

        # Gap too large — flush pending standalone, hold the new one if short.
        flushed = self._pending
        self._pending = None
        yield flushed
        if chunk.detected_speech_samples < self._min_detected_speech_samples:
            self._pending = chunk
        else:
            yield chunk


# ---------- Helpers ----------

def _ms_to_samples(ms: int) -> int:
    return (ms * SAMPLE_RATE) // 1000


def _merge_chunks(a: SpeechChunk, b: SpeechChunk) -> SpeechChunk:
    """Stitch two chunks together, zero-padding the gap between them."""
    gap = b.sample_start - a.sample_end
    if gap > 0:
        bridge = np.zeros(gap, dtype=np.float32)
        samples = np.concatenate([a.samples, bridge, b.samples])
    else:
        samples = np.concatenate([a.samples, b.samples])

    return SpeechChunk(
        samples=samples,
        sample_start=a.sample_start,
        sample_end=b.sample_end,
        detected_speech_samples=a.detected_speech_samples + b.detected_speech_samples,
    )
