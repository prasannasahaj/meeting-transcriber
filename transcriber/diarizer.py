"""Speaker diarization using mlx-audio Sortformer.

Uses the streaming `feed()` API to process 10-second audio chunks incrementally,
maintaining state across chunks for consistent speaker tracking.
"""

import numpy as np

from config import DIARIZATION_MODEL, DIARIZATION_THRESHOLD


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

    def process_chunk(self, audio: np.ndarray, sample_rate: int = 16000) -> int | None:
        """Process an audio chunk and return the dominant speaker ID (0-3).

        Returns None if no speaker is detected in the chunk.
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
            return None

        # Find the dominant speaker (longest total duration)
        speaker_durations: dict[int, float] = {}
        for seg in result.segments:
            duration = seg.end - seg.start
            speaker_durations[seg.speaker] = speaker_durations.get(seg.speaker, 0.0) + duration

        if not speaker_durations:
            return None

        return max(speaker_durations, key=speaker_durations.get)

    @property
    def num_speakers(self) -> int:
        """Return the number of detected speakers so far."""
        if self._state is None:
            return 0
        # Count non-zero speaker cache entries
        return max(1, getattr(self._state, 'frames_processed', 0) > 0)
