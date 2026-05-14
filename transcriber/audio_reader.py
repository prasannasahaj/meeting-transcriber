"""Audio buffer that streams stdin/file → Silero VAD → speech-bounded chunks.

The reader thread continuously pulls PCM Float32 audio off stdin (or a
file in test mode) and feeds it through a VadSession. Whenever the
session emits a SpeechChunk (a complete utterance bounded by silence),
it goes onto a queue that the transcription loop drains.

Optionally also writes a copy of the raw audio to a WAV file.
"""

from __future__ import annotations

import queue
import sys
import threading
from typing import Iterator

import numpy as np

from config import BYTES_PER_SAMPLE, SAMPLE_RATE
from silero_vad import SpeechChunk, VadSession


class AudioBuffer:
    """Threaded reader that emits speech-bounded SpeechChunks."""

    def __init__(
        self,
        input_file=None,
        shutdown_event: threading.Event | None = None,
        save_audio_path: str | None = None,
    ):
        self._input_file = input_file
        self._shutdown_event = shutdown_event or threading.Event()
        self._eof = threading.Event()
        self._reader_thread: threading.Thread | None = None

        self._save_path = save_audio_path
        self._audio_file = None

        self._vad = VadSession()
        # Bounded queue so a slow consumer doesn't blow memory.
        self._chunk_queue: queue.Queue[SpeechChunk | None] = queue.Queue(maxsize=16)

    # ---- Lifecycle ----

    def start_reader(self) -> None:
        if self._save_path:
            import wave as _wave
            self._audio_file = _wave.open(self._save_path, "wb")
            self._audio_file.setnchannels(1)
            self._audio_file.setsampwidth(2)
            self._audio_file.setframerate(SAMPLE_RATE)

        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

    def close(self) -> None:
        self._close_audio_file()

    @property
    def is_eof(self) -> bool:
        return self._eof.is_set()

    # ---- Consumer API ----

    def speech_chunks(self) -> Iterator[SpeechChunk]:
        """Yield SpeechChunks as the reader produces them.

        Stops when EOF + queue drained, or shutdown_event is set.
        """
        while True:
            if self._shutdown_event.is_set() and self._chunk_queue.empty():
                return
            try:
                item = self._chunk_queue.get(timeout=0.2)
            except queue.Empty:
                if self._eof.is_set() and self._chunk_queue.empty():
                    return
                continue

            if item is None:
                # Reader signalled EOF / flush complete.
                return
            yield item

    # ---- Internal ----

    def _read_loop(self) -> None:
        source = self._input_file or sys.stdin.buffer
        read_size = SAMPLE_RATE * BYTES_PER_SAMPLE  # 1 second of audio per read

        try:
            while not self._shutdown_event.is_set():
                data = source.read(read_size)
                if not data:
                    break

                samples = np.frombuffer(data, dtype=np.float32)

                # Save WAV copy if requested.
                if self._audio_file:
                    int16 = (samples * 32767).clip(-32768, 32767).astype(np.int16)
                    self._audio_file.writeframes(int16.tobytes())

                # Feed VAD; enqueue any completed speech chunks.
                for chunk in self._vad.process(samples):
                    self._enqueue(chunk)
        except Exception as e:
            # Surface the error — silent swallowing here previously caused a
            # bug where a VAD-buffer-trim assertion truncated long transcripts
            # at ~half the audio length with no visible failure.
            import traceback
            print(
                f"\nAudioBuffer reader thread crashed: {type(e).__name__}: {e}",
                file=sys.stderr, flush=True,
            )
            traceback.print_exc(file=sys.stderr)
        finally:
            # Flush any in-progress speech.
            try:
                for chunk in self._vad.finish():
                    self._enqueue(chunk)
            except Exception as e:
                print(
                    f"AudioBuffer finish() failed: {type(e).__name__}: {e}",
                    file=sys.stderr, flush=True,
                )

            self._eof.set()
            if not self._shutdown_event.is_set():
                self._shutdown_event.set()
            # Sentinel so consumers blocked on the queue can exit promptly.
            try:
                self._chunk_queue.put_nowait(None)
            except queue.Full:
                pass
            self._close_audio_file()

    def _enqueue(self, chunk: SpeechChunk) -> None:
        # If the consumer is way behind, block briefly to apply back-pressure.
        # But if shutting down, drop the chunk.
        while not self._shutdown_event.is_set():
            try:
                self._chunk_queue.put(chunk, timeout=0.5)
                return
            except queue.Full:
                continue

    def _close_audio_file(self) -> None:
        if self._audio_file:
            try:
                self._audio_file.close()
            except Exception:
                pass
            self._audio_file = None
