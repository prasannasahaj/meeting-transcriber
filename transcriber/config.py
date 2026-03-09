# Audio settings
SAMPLE_RATE = 16000
CHANNELS = 1
BYTES_PER_SAMPLE = 4  # Float32
CHUNK_DURATION = 20  # seconds per transcription chunk (20s gives Whisper better context)
OVERLAP_DURATION = 2  # seconds of overlap between chunks

# Derived
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_DURATION
OVERLAP_SAMPLES = SAMPLE_RATE * OVERLAP_DURATION
CHUNK_BYTES = CHUNK_SAMPLES * BYTES_PER_SAMPLE

# Model settings
WHISPER_MODEL = "mlx-community/distil-whisper-large-v3"
# Fallback for lower memory: "mlx-community/distil-whisper-medium.en"

# Whisper quality settings
WHISPER_NO_SPEECH_THRESHOLD = 0.6  # Skip segments where P(no_speech) > this
WHISPER_COMPRESSION_RATIO_THRESHOLD = 2.4  # Skip segments with high compression (hallucination)
WHISPER_HALLUCINATION_SILENCE_THRESHOLD = 2.0  # Skip if >2s silence in segment (likely hallucination)
WHISPER_INITIAL_PROMPT_LENGTH = 200  # Max chars from previous text to use as prompt context

# VAD settings
ENERGY_THRESHOLD = 0.01  # RMS energy threshold for speech detection (fallback)
WEBRTCVAD_AGGRESSIVENESS = 3  # 0-3, higher = more aggressive filtering (3 = least false positives)
WEBRTCVAD_FRAME_MS = 30  # Frame size in ms (must be 10, 20, or 30)
WEBRTCVAD_SPEECH_RATIO = 0.3  # Fraction of frames that must be speech to consider chunk as speech

# Hallucination filtering
HALLUCINATION_PATTERNS = [
    r"(?i)thank(s| you)[\s,.!]*(?:for watching|for listening)?[\s,.!]*$",
    r"(?i)^(please )?subscribe",
    r"(?i)^(please )?like and subscribe",
    r"(?i)^see you (next time|in the next)",
    r"(?i)^goodbye[\s,.!]*$",
    r"(?i)^bye[\s,.!]*$",
    r"(?i)^you$",
    r"(?i)^\.+$",
]
HALLUCINATION_REPEAT_THRESHOLD = 3  # Max allowed consecutive repetitions of the same phrase
HALLUCINATION_MIN_LENGTH = 2  # Segments shorter than this (chars) are filtered

# Diarization settings
DIARIZATION_MODEL = "mlx-community/diar_streaming_sortformer_4spk-v2.1-fp16"
DIARIZATION_THRESHOLD = 0.5  # Speaker activity threshold (0-1)
SPEAKER_LABELS = ["Speaker 1", "Speaker 2", "Speaker 3", "Speaker 4"]

# Memory monitoring
MEMORY_WARNING_GB = 12.0
