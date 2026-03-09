# Audio settings
SAMPLE_RATE = 16000
CHANNELS = 1
BYTES_PER_SAMPLE = 4  # Float32
CHUNK_DURATION = 10  # seconds per transcription chunk
OVERLAP_DURATION = 1  # seconds of overlap between chunks

# Derived
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_DURATION
OVERLAP_SAMPLES = SAMPLE_RATE * OVERLAP_DURATION
CHUNK_BYTES = CHUNK_SAMPLES * BYTES_PER_SAMPLE

# Model settings
WHISPER_MODEL = "mlx-community/distil-whisper-large-v3"
# Fallback for lower memory: "mlx-community/distil-whisper-medium.en"

# VAD settings
ENERGY_THRESHOLD = 0.01  # RMS energy threshold for speech detection

# Memory monitoring
MEMORY_WARNING_GB = 12.0
