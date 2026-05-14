"""Live audio capture from mic + BlackHole loopback via sounddevice (PortAudio).

Replaces the previous Swift AudioCapture + ScreenCaptureKit pipeline.

Why this exists:
  - ScreenCaptureKit requires Screen Recording permission, which is
    keyed to a code-signature CDHash. Every `swift build` of the
    AudioCapture binary produced a new CDHash, so macOS treated each
    rebuild as a brand-new app and re-prompted for permission. Builds
    routinely ended up producing zero audio when the new CDHash was
    silently denied.
  - sounddevice/PortAudio uses only the standard CoreAudio APIs, which
    only need Microphone permission, granted once to your terminal app
    (Terminal/iTerm). No code signing, no per-rebuild prompts.

Why dual-stream instead of an aggregate device:
  - CoreAudio Aggregate Devices are notoriously fragile: clock source,
    drift correction, and sub-device "Use" checkboxes all need to be set
    correctly in Audio MIDI Setup, and a single misconfigured aggregate
    silently produces zero audio. We saw this firsthand.
  - Instead, we open TWO independent InputStreams (mic + BlackHole 2ch)
    and software-mix their callbacks. Each stream's clock is its native
    device. No aggregate required. The only Audio MIDI Setup work is the
    "Speakers + BlackHole" Multi-Output Device for routing system audio
    into BlackHole.

The class exposes a file-like `read(n)` interface so `audio_reader.py`
can consume it the same way it used to consume stdin from the Swift
binary — zero changes to the downstream VAD/Whisper pipeline.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
from typing import Optional

import numpy as np

SAMPLE_RATE = 16000
BYTES_PER_SAMPLE = 4  # Float32

# Candidate mic device names, in order of preference. First match wins.
MIC_DEVICE_CANDIDATES = (
    os.environ.get("MEETING_MIC_DEVICE", ""),
    "MacBook Pro Microphone",
)

# System-audio loopback device. We try the standard BlackHole names.
LOOPBACK_DEVICE_CANDIDATES = (
    os.environ.get("MEETING_LOOPBACK_DEVICE", ""),
    "BlackHole 2ch",
    "BlackHole 16ch",
)


class SoundDeviceSource:
    """File-like Float32 PCM audio source.

    Opens two InputStreams (mic + system-audio loopback) and software-mixes
    them into a single mono Float32 stream at SAMPLE_RATE. Exposes a
    blocking `read(n)` so the rest of the pipeline doesn't know or care
    that we're synthesising the stream rather than reading stdin.

    If the loopback device is missing, falls back to mic-only capture.
    """

    def __init__(
        self,
        device: Optional[str | int] = None,
        sample_rate: int = SAMPLE_RATE,
        block_samples: int = 1024,
    ):
        import sounddevice as sd

        self._sd = sd
        self._sample_rate = sample_rate
        self._block_samples = block_samples

        # Resolve devices. If the user passes --device, we treat that as a
        # mic-only override (no system audio) — explicit single-stream mode.
        self._mic_index, self._mic_info, self._loopback_index, self._loopback_info = (
            self._resolve_devices(device)
        )

        # Output queue of mixed Float32 PCM bytes. Bounded for back-pressure.
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=128)

        # Per-stream sample buffers used by the mixer. The audio callback
        # appends incoming samples here; the mixer thread consumes paired
        # samples and emits the mixed result. We don't try to align streams
        # by timestamp — each stream's clock is independent, so we just
        # consume samples as they arrive and let the small jitter (~10 ms)
        # smooth out in practice.
        self._mic_buffer = bytearray()
        self._loopback_buffer = bytearray()
        self._buf_lock = threading.Lock()

        self._mic_stream: Optional[sd.InputStream] = None
        self._loopback_stream: Optional[sd.InputStream] = None
        self._mixer_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._partial = b""  # leftover bytes between read() calls
        self._overflow_count = 0

    # ---- File-like API ----

    def read(self, n: int) -> bytes:
        """Block until `n` bytes are available; return them.

        Returns fewer bytes only at EOF (matches BufferedReader.read).
        """
        out = bytearray()

        if self._partial:
            take = self._partial[:n]
            out.extend(take)
            self._partial = self._partial[len(take):]

        while len(out) < n:
            if self._stop_event.is_set() and self._queue.empty():
                break
            try:
                chunk = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            needed = n - len(out)
            if len(chunk) <= needed:
                out.extend(chunk)
            else:
                out.extend(chunk[:needed])
                self._partial = chunk[needed:]

        return bytes(out)

    # ---- Lifecycle ----

    def start(self) -> None:
        """Open the InputStreams and begin pushing audio to the queue."""
        if self._mic_stream is not None:
            return

        sd = self._sd

        # Mic stream — always present.
        mic_channels = max(1, int(self._mic_info["max_input_channels"]))
        # We only ever want channel 0 of the mic (mono), but the device may
        # report >1 channels (rare on MacBook). Read with the device's native
        # channel count and downmix in the callback to match what users hear.
        print(
            f"AudioSource: mic = '{self._mic_info['name']}' "
            f"(index {self._mic_index}, {mic_channels} ch)",
            file=sys.stderr, flush=True,
        )
        self._mic_stream = sd.InputStream(
            device=self._mic_index,
            samplerate=self._sample_rate,
            channels=mic_channels,
            dtype="float32",
            blocksize=self._block_samples,
            callback=self._make_callback(self._mic_buffer, mic_channels),
        )
        self._mic_stream.start()

        # Loopback (system audio) stream — optional.
        if self._loopback_index is not None:
            lp_channels = max(1, int(self._loopback_info["max_input_channels"]))
            print(
                f"AudioSource: loopback = '{self._loopback_info['name']}' "
                f"(index {self._loopback_index}, {lp_channels} ch)",
                file=sys.stderr, flush=True,
            )
            self._loopback_stream = sd.InputStream(
                device=self._loopback_index,
                samplerate=self._sample_rate,
                channels=lp_channels,
                dtype="float32",
                blocksize=self._block_samples,
                callback=self._make_callback(self._loopback_buffer, lp_channels),
            )
            self._loopback_stream.start()
        else:
            print(
                "AudioSource: no system-audio loopback device found; "
                "recording mic only. (Other meeting participants' voices will "
                "NOT be transcribed.)",
                file=sys.stderr, flush=True,
            )

        # Background thread that pairs mic + loopback samples and emits
        # mixed bytes into the output queue.
        self._mixer_thread = threading.Thread(target=self._mix_loop, daemon=True)
        self._mixer_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        for stream in (self._mic_stream, self._loopback_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
        self._mic_stream = None
        self._loopback_stream = None
        if self._overflow_count:
            print(
                f"AudioSource: {self._overflow_count} input overflow event(s) during capture",
                file=sys.stderr, flush=True,
            )

    # ---- Internals: callbacks + mixer ----

    def _make_callback(self, target_buffer: bytearray, channels: int):
        """Build a PortAudio callback that downmixes to mono and appends bytes."""
        def cb(indata: np.ndarray, frames: int, time_info, status) -> None:
            if status and status.input_overflow:
                self._overflow_count += 1
            # Downmix to mono. indata is shape (frames, channels).
            if channels == 1:
                mono = indata[:, 0]
            else:
                mono = indata.mean(axis=1)
            pcm = mono.astype(np.float32, copy=False).tobytes()
            with self._buf_lock:
                target_buffer.extend(pcm)
        return cb

    def _mix_loop(self) -> None:
        """Pair mic + loopback samples, mix, push to output queue.

        Operates on per-block boundaries. When both streams have data,
        we pop the smaller of the two heads, mix (each scaled by 0.5 to
        leave headroom), and emit. When only one stream has data (e.g.
        no system audio is playing), we wait briefly for the other; if
        nothing comes, we emit the available stream unmixed so we never
        block on silent loopback.
        """
        mic_only = self._loopback_stream is None
        block_bytes = self._block_samples * BYTES_PER_SAMPLE

        while not self._stop_event.is_set():
            with self._buf_lock:
                mic_len = len(self._mic_buffer)
                lp_len = len(self._loopback_buffer) if not mic_only else 0

            if mic_only:
                if mic_len < block_bytes:
                    threading.Event().wait(0.005)
                    continue
                with self._buf_lock:
                    chunk = bytes(self._mic_buffer[:block_bytes])
                    del self._mic_buffer[:block_bytes]
                self._enqueue(chunk)
                continue

            # Dual-stream path. Wait until both buffers have at least one
            # block's worth, OR one side stays empty for long enough that
            # we should flush the other to avoid stalling the consumer.
            if mic_len >= block_bytes and lp_len >= block_bytes:
                with self._buf_lock:
                    mic_chunk = bytes(self._mic_buffer[:block_bytes])
                    lp_chunk = bytes(self._loopback_buffer[:block_bytes])
                    del self._mic_buffer[:block_bytes]
                    del self._loopback_buffer[:block_bytes]
                mixed = self._mix_blocks(mic_chunk, lp_chunk)
                self._enqueue(mixed)
                continue

            # If one side is way ahead of the other, the slow side is
            # probably silent (e.g. nothing playing through BlackHole).
            # Emit from the fast side scaled by 0.5 so levels stay in range.
            if mic_len >= block_bytes * 8 and lp_len < block_bytes:
                with self._buf_lock:
                    mic_chunk = bytes(self._mic_buffer[:block_bytes])
                    del self._mic_buffer[:block_bytes]
                self._enqueue(self._scale_block(mic_chunk, 0.5))
                continue
            if lp_len >= block_bytes * 8 and mic_len < block_bytes:
                with self._buf_lock:
                    lp_chunk = bytes(self._loopback_buffer[:block_bytes])
                    del self._loopback_buffer[:block_bytes]
                self._enqueue(self._scale_block(lp_chunk, 0.5))
                continue

            threading.Event().wait(0.005)

        # Drain whatever's left when stopping (so the final flush has
        # the last second of audio).
        with self._buf_lock:
            mic_tail = bytes(self._mic_buffer)
            self._mic_buffer.clear()
            lp_tail = bytes(self._loopback_buffer) if not mic_only else b""
            self._loopback_buffer.clear()
        if mic_only:
            if mic_tail:
                self._enqueue(mic_tail)
        else:
            n = min(len(mic_tail), len(lp_tail))
            if n:
                self._enqueue(self._mix_blocks(mic_tail[:n], lp_tail[:n]))
            if len(mic_tail) > n:
                self._enqueue(self._scale_block(mic_tail[n:], 0.5))
            if len(lp_tail) > n:
                self._enqueue(self._scale_block(lp_tail[n:], 0.5))

    def _mix_blocks(self, a: bytes, b: bytes) -> bytes:
        """Sum two equal-length Float32 PCM blocks, each scaled by 0.5."""
        arr_a = np.frombuffer(a, dtype=np.float32)
        arr_b = np.frombuffer(b, dtype=np.float32)
        mixed = (arr_a + arr_b) * 0.5
        return mixed.astype(np.float32, copy=False).tobytes()

    def _scale_block(self, b: bytes, gain: float) -> bytes:
        arr = np.frombuffer(b, dtype=np.float32) * gain
        return arr.astype(np.float32, copy=False).tobytes()

    def _enqueue(self, chunk: bytes) -> None:
        try:
            self._queue.put_nowait(chunk)
        except queue.Full:
            # Drop oldest, push newest. Better than blocking the audio thread.
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(chunk)
            except queue.Full:
                pass

    # ---- Internals: device resolution ----

    def _resolve_devices(self, user_choice: Optional[str | int]):
        """Return (mic_index, mic_info, loopback_index_or_None, loopback_info_or_None).

        - If `user_choice` is provided, it's a mic-only override: we use that
          device as mic and don't open a loopback stream.
        - Otherwise we auto-detect the first viable mic + first viable BlackHole.
        """
        all_devices = self._sd.query_devices()

        if user_choice is not None:
            idx, info = self._match_device(all_devices, user_choice)
            return idx, info, None, None

        mic_idx, mic_info = self._first_matching(all_devices, MIC_DEVICE_CANDIDATES)
        if mic_idx is None:
            raise RuntimeError(
                "No microphone input device found.\n"
                "Expected one of: " + ", ".join(n for n in MIC_DEVICE_CANDIDATES if n) + "\n\n"
                + self.list_devices_text()
            )

        lp_idx, lp_info = self._first_matching(all_devices, LOOPBACK_DEVICE_CANDIDATES)
        # Loopback is optional — missing is fine, just warns the user.
        return mic_idx, mic_info, lp_idx, lp_info

    @staticmethod
    def _match_device(all_devices, choice):
        """Resolve an explicit user choice (index or name substring)."""
        if isinstance(choice, int):
            if 0 <= choice < len(all_devices) and all_devices[choice]["max_input_channels"] > 0:
                return choice, all_devices[choice]
            raise RuntimeError(f"Device index {choice} has no input channels or is out of range.")
        matches = [
            (i, d)
            for i, d in enumerate(all_devices)
            if choice.lower() in d["name"].lower() and d["max_input_channels"] > 0
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise RuntimeError(f"No input device matching '{choice}'.")
        raise RuntimeError(
            f"Multiple input devices matching '{choice}':\n"
            + "\n".join(f"  {i}: {d['name']}" for i, d in matches)
        )

    @staticmethod
    def _first_matching(all_devices, candidates):
        """Return the first device whose name exactly matches any candidate."""
        for cand in candidates:
            if not cand:
                continue
            for i, d in enumerate(all_devices):
                if d["name"] == cand and d["max_input_channels"] > 0:
                    return i, d
        return None, None

    @staticmethod
    def list_devices_text() -> str:
        import sounddevice as sd
        lines = ["Available input devices:"]
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                lines.append(f"  {i}: {d['name']} ({d['max_input_channels']} ch in)")
        return "\n".join(lines)
