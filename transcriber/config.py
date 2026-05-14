# Audio settings
SAMPLE_RATE = 16000
CHANNELS = 1
BYTES_PER_SAMPLE = 4  # Float32

# Chunking is now driven by Silero VAD (see silero_vad.py): chunks are
# speech-bounded and variable-length (typically 3-20s, ending on silence).
# Tunables for the VAD live in VadSession.__init__.

# Model settings
WHISPER_MODEL = "mlx-community/distil-whisper-medium.en"
# Larger (more accurate, ~3x memory): "mlx-community/distil-whisper-large-v3"
# Smaller (lower memory, faster): "mlx-community/distil-whisper-small.en"

# Live loop: clear Metal GPU cache every N chunks to bound memory growth
METAL_CACHE_CLEAR_INTERVAL = 5

# Whisper quality settings
WHISPER_NO_SPEECH_THRESHOLD = 0.6  # Skip segments where P(no_speech) > this
WHISPER_COMPRESSION_RATIO_THRESHOLD = 2.4  # Skip segments with high compression (hallucination)
WHISPER_HALLUCINATION_SILENCE_THRESHOLD = 2.0  # Skip if >2s silence in segment (likely hallucination)
WHISPER_INITIAL_PROMPT_LENGTH = 200  # Max chars from previous text to use as prompt context
# Reject low-confidence segments. mlx-whisper default is -1.0 (very permissive).
# Stricter values reduce hallucinations on silent / noisy chunks.
WHISPER_LOGPROB_THRESHOLD = -0.8
# "-1" tells Whisper to suppress its built-in non-speech token set (punctuation,
# music symbols, etc.). This is what kills "Thanks for watching" / "♪"-style
# hallucinations at the decoder rather than via post-hoc regex.
WHISPER_SUPPRESS_TOKENS = "-1"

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
