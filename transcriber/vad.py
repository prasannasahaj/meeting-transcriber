import numpy as np

from config import ENERGY_THRESHOLD


def has_speech(audio_chunk: np.ndarray, threshold: float = ENERGY_THRESHOLD) -> bool:
    """Energy-based voice activity detection.

    Returns True if the RMS energy of the audio chunk exceeds the threshold.
    This prevents Whisper from hallucinating text on silent chunks.
    """
    if len(audio_chunk) == 0:
        return False
    energy = np.sqrt(np.mean(audio_chunk**2))
    return float(energy) > threshold
