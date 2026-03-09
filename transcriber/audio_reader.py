import sys
import threading
import struct

import numpy as np

from config import SAMPLE_RATE, BYTES_PER_SAMPLE, CHUNK_SAMPLES, OVERLAP_SAMPLES


class AudioBuffer:
    """Thread-safe audio buffer that reads PCM Float32 from stdin.

    The reader thread continuously reads from stdin and appends to the buffer.
    The main thread pops chunks for transcription, retaining overlap for continuity.
    Optionally saves all incoming audio to a WAV file for post-processing.
    """

    def __init__(self, input_file=None, shutdown_event=None, save_audio_path=None):
        self._lock = threading.Lock()
        self._buffer = bytearray()
        self._input_file = input_file
        self._shutdown_event = shutdown_event or threading.Event()
        self._eof = threading.Event()
        self._reader_thread = None
        self._save_path = save_audio_path
        self._audio_file = None
        self._total_samples = 0

    def start_reader(self):
        """Start the background reader thread."""
        if self._save_path:
            import wave as _wave
            self._audio_file = _wave.open(self._save_path, "wb")
            self._audio_file.setnchannels(1)
            self._audio_file.setsampwidth(2)  # 16-bit WAV
            self._audio_file.setframerate(SAMPLE_RATE)
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

    @property
    def is_eof(self) -> bool:
        return self._eof.is_set()

    def _read_loop(self):
        """Read PCM data from stdin or file into the buffer."""
        source = self._input_file or sys.stdin.buffer
        read_size = SAMPLE_RATE * BYTES_PER_SAMPLE  # 1 second of audio per read

        try:
            while not self._shutdown_event.is_set():
                data = source.read(read_size)
                if not data:
                    # EOF — pipe closed or file ended
                    self._eof.set()
                    if not self._shutdown_event.is_set():
                        self._shutdown_event.set()
                    break
                # Save raw audio to WAV file if enabled
                if self._audio_file:
                    samples = np.frombuffer(data, dtype=np.float32)
                    int16 = (samples * 32767).clip(-32768, 32767).astype(np.int16)
                    self._audio_file.writeframes(int16.tobytes())
                    self._total_samples += len(samples)

                with self._lock:
                    self._buffer.extend(data)
        except Exception:
            self._eof.set()
            if not self._shutdown_event.is_set():
                self._shutdown_event.set()
        finally:
            self._close_audio_file()

    def _close_audio_file(self):
        if self._audio_file:
            try:
                self._audio_file.close()
            except Exception:
                pass
            self._audio_file = None

    def close(self):
        """Close the audio save file."""
        self._close_audio_file()

    def available_samples(self) -> int:
        """Number of complete Float32 samples available."""
        with self._lock:
            return len(self._buffer) // BYTES_PER_SAMPLE

    def pop_chunk(self) -> np.ndarray | None:
        """Pop a chunk of audio for transcription.

        Returns a numpy array of Float32 samples (CHUNK_SAMPLES long),
        retaining the last OVERLAP_SAMPLES for the next chunk.
        Returns None if not enough data is available.
        """
        with self._lock:
            available = len(self._buffer) // BYTES_PER_SAMPLE
            if available < CHUNK_SAMPLES:
                return None

            # Extract chunk
            chunk_bytes = CHUNK_SAMPLES * BYTES_PER_SAMPLE
            chunk_data = bytes(self._buffer[:chunk_bytes])

            # Retain overlap for next chunk
            retain_bytes = OVERLAP_SAMPLES * BYTES_PER_SAMPLE
            self._buffer = self._buffer[chunk_bytes - retain_bytes:]

        # Convert to numpy Float32 array
        samples = np.frombuffer(chunk_data, dtype=np.float32)
        return samples

    def pop_remaining(self) -> np.ndarray | None:
        """Pop all remaining audio (for final flush on shutdown)."""
        with self._lock:
            if len(self._buffer) < BYTES_PER_SAMPLE:
                return None
            # Align to sample boundary
            n_samples = len(self._buffer) // BYTES_PER_SAMPLE
            chunk_data = bytes(self._buffer[: n_samples * BYTES_PER_SAMPLE])
            self._buffer.clear()

        samples = np.frombuffer(chunk_data, dtype=np.float32)
        return samples if len(samples) > 0 else None
