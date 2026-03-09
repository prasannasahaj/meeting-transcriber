import numpy as np

from config import (
    ENERGY_THRESHOLD,
    SAMPLE_RATE,
    WEBRTCVAD_AGGRESSIVENESS,
    WEBRTCVAD_FRAME_MS,
    WEBRTCVAD_SPEECH_RATIO,
)

_vad = None
_vad_available = None


def _get_vad():
    """Lazy-load webrtcvad. Falls back to energy-based VAD if unavailable."""
    global _vad, _vad_available
    if _vad_available is not None:
        return _vad

    try:
        import webrtcvad
        _vad = webrtcvad.Vad(WEBRTCVAD_AGGRESSIVENESS)
        _vad_available = True
    except ImportError:
        _vad_available = False
        _vad = None
    return _vad


def _has_speech_webrtcvad(audio_chunk: np.ndarray) -> bool:
    """WebRTC VAD-based speech detection. More accurate than energy-based."""
    vad = _get_vad()
    if vad is None:
        return _has_speech_energy(audio_chunk)

    # Convert Float32 to Int16 for webrtcvad
    int16_data = (audio_chunk * 32767).clip(-32768, 32767).astype(np.int16)
    raw_bytes = int16_data.tobytes()

    frame_size = int(SAMPLE_RATE * WEBRTCVAD_FRAME_MS / 1000)  # samples per frame
    frame_bytes = frame_size * 2  # 2 bytes per Int16 sample

    speech_frames = 0
    total_frames = 0

    for offset in range(0, len(raw_bytes) - frame_bytes + 1, frame_bytes):
        frame = raw_bytes[offset:offset + frame_bytes]
        total_frames += 1
        if vad.is_speech(frame, SAMPLE_RATE):
            speech_frames += 1

    if total_frames == 0:
        return False

    return (speech_frames / total_frames) >= WEBRTCVAD_SPEECH_RATIO


def _has_speech_energy(audio_chunk: np.ndarray, threshold: float = ENERGY_THRESHOLD) -> bool:
    """Energy-based voice activity detection (fallback)."""
    if len(audio_chunk) == 0:
        return False
    energy = np.sqrt(np.mean(audio_chunk**2))
    return float(energy) > threshold


def has_speech(audio_chunk: np.ndarray, threshold: float = ENERGY_THRESHOLD) -> bool:
    """Detect speech in an audio chunk.

    Uses webrtcvad if available (more accurate), falls back to energy-based.
    """
    if len(audio_chunk) == 0:
        return False
    return _has_speech_webrtcvad(audio_chunk)


def find_silence_split(audio: np.ndarray, min_silence_ms: int = 500) -> int | None:
    """Find a silence gap in audio suitable for splitting.

    Scans from the end of the audio backwards looking for a silence gap
    of at least min_silence_ms. Returns the sample index of the split point,
    or None if no suitable gap found.
    """
    vad = _get_vad()
    frame_size = int(SAMPLE_RATE * WEBRTCVAD_FRAME_MS / 1000)
    min_silence_frames = int(min_silence_ms / WEBRTCVAD_FRAME_MS)

    if vad is None:
        # Fallback: find low-energy region
        window = int(SAMPLE_RATE * min_silence_ms / 1000)
        step = frame_size
        best_pos = None
        best_energy = float("inf")
        # Scan last 30% of audio for silence
        start = int(len(audio) * 0.7)
        for pos in range(start, len(audio) - window, step):
            segment = audio[pos:pos + window]
            energy = float(np.sqrt(np.mean(segment**2)))
            if energy < ENERGY_THRESHOLD and energy < best_energy:
                best_energy = energy
                best_pos = pos + window // 2
        return best_pos

    # webrtcvad-based silence detection
    int16_data = (audio * 32767).clip(-32768, 32767).astype(np.int16)
    raw_bytes = int16_data.tobytes()
    frame_bytes = frame_size * 2

    # Build a list of (is_speech, sample_position) for each frame
    frames = []
    for i in range(0, len(raw_bytes) - frame_bytes + 1, frame_bytes):
        frame = raw_bytes[i:i + frame_bytes]
        is_speech = vad.is_speech(frame, SAMPLE_RATE)
        sample_pos = i // 2  # Int16 = 2 bytes per sample
        frames.append((is_speech, sample_pos))

    # Scan from the end backwards to find silence gap
    # Prefer splits in the last 40% of audio
    search_start = int(len(frames) * 0.6)
    for start_idx in range(len(frames) - 1, search_start, -1):
        # Count consecutive silence frames ending at start_idx
        silence_count = 0
        for j in range(start_idx, -1, -1):
            if not frames[j][0]:
                silence_count += 1
            else:
                break
        if silence_count >= min_silence_frames:
            # Return midpoint of the silence gap
            gap_start = start_idx - silence_count + 1
            mid = (gap_start + start_idx) // 2
            return frames[mid][1]

    return None
