"""Speaker diarization using mlx-audio Sortformer.

Uses the streaming `feed()` API to process 10-second audio chunks incrementally,
maintaining state across chunks for consistent speaker tracking.
"""

from dataclasses import dataclass

import numpy as np

from config import DIARIZATION_MODEL, DIARIZATION_THRESHOLD


@dataclass
class DiarizationResult:
    """Diarization result for a chunk, with per-segment speaker lookup."""

    segments: list  # list of DiarizationSegment from mlx-audio
    dominant_speaker: int | None  # fallback: most active speaker in the chunk

    def speaker_at(self, start: float, end: float) -> int | None:
        """Find the dominant speaker for a given time range within the chunk.

        start/end are in seconds relative to the chunk start.
        """
        if not self.segments:
            return self.dominant_speaker

        # Find overlapping diarization segments and pick the one with most overlap
        speaker_overlap: dict[int, float] = {}
        for seg in self.segments:
            overlap_start = max(seg.start, start)
            overlap_end = min(seg.end, end)
            if overlap_start < overlap_end:
                duration = overlap_end - overlap_start
                speaker_overlap[seg.speaker] = speaker_overlap.get(seg.speaker, 0.0) + duration

        if not speaker_overlap:
            return self.dominant_speaker

        return max(speaker_overlap, key=speaker_overlap.get)


class Diarizer:
    """Streaming speaker diarizer using Sortformer via mlx-audio."""

    def __init__(self, model_id: str = DIARIZATION_MODEL, threshold: float = DIARIZATION_THRESHOLD):
        self._model_id = model_id
        self._threshold = threshold
        self._model = None
        self._state = None

    def load(self):
        """Load the diarization model and initialize streaming state."""
        from mlx_audio.vad import load

        self._model = load(self._model_id)
        self._state = self._model.init_streaming_state()

    def process_chunk(self, audio: np.ndarray, sample_rate: int = 16000) -> DiarizationResult:
        """Process an audio chunk and return diarization result with per-segment info.

        Returns a DiarizationResult that supports both whole-chunk and per-segment
        speaker lookup.
        """
        if self._model is None:
            raise RuntimeError("Diarizer not loaded. Call load() first.")

        result, self._state = self._model.feed(
            audio,
            self._state,
            sample_rate=sample_rate,
            threshold=self._threshold,
        )

        if not result.segments:
            return DiarizationResult(segments=[], dominant_speaker=None)

        # Find the dominant speaker (longest total duration)
        speaker_durations: dict[int, float] = {}
        for seg in result.segments:
            duration = seg.end - seg.start
            speaker_durations[seg.speaker] = speaker_durations.get(seg.speaker, 0.0) + duration

        dominant = max(speaker_durations, key=speaker_durations.get) if speaker_durations else None

        return DiarizationResult(segments=result.segments, dominant_speaker=dominant)
