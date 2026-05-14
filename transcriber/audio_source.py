"""Live audio capture from a CoreAudio device via sounddevice (PortAudio).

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

To capture BOTH mic and system audio (so meetings work), the user sets
up a BlackHole virtual audio device + a CoreAudio Aggregate Device that
combines [mic, BlackHole]. This module reads from that aggregate device.
See setup_audio.sh for the one-time setup.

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


# Input device names we look for, in order of preference. The aggregate
# device created by setup_audio.sh is named "Meeting Input", but users
# can override via $MEETING_INPUT_DEVICE or --device. We also try a few
# common alternative names users tend to pick in Audio MIDI Setup.
DEFAULT_DEVICE_NAMES = (
    os.environ.get("MEETING_INPUT_DEVICE", ""),
    "Meeting Input",
    "Aggregate Device",       # Audio MIDI Setup's default name for a new aggregate
    "BlackHole 2ch",          # last-resort fallback (system audio only, no mic)
)


class SoundDeviceSource:
    """File-like Float32 PCM audio source backed by a sounddevice InputStream.

    Behaves like an open binary file for the consumer: `read(n)` blocks
    until `n` bytes of audio are available or the stream is closed.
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

        # Resolve the device. Prefer the user override, otherwise scan the
        # default list. We need a device that has at least one input channel.
        self._device_index, self._device_info = self._resolve_device(device)
        self._channels = max(1, int(self._device_info["max_input_channels"]))

        # Audio frames arrive on a callback thread; we hand them to the
        # main thread via this queue. Bounded so a slow consumer applies
        # back-pressure (and we log overflow rather than blowing memory).
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=128)

        self._stream: Optional[sd.InputStream] = None
        self._eof = threading.Event()
        self._partial = b""  # leftover bytes between read() calls
        self._overflow_count = 0

    # ---- File-like API ----

    def read(self, n: int) -> bytes:
        """Block until `n` bytes are available; return them.

        Returns fewer bytes only at EOF (matches BufferedReader.read).
        """
        out = bytearray()

        # Drain any leftover from the previous call first.
        if self._partial:
            take = self._partial[:n]
            out.extend(take)
            self._partial = self._partial[len(take):]

        while len(out) < n:
            if self._eof.is_set() and self._queue.empty():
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
        """Open the InputStream and begin pushing audio to the queue."""
        if self._stream is not None:
            return

        print(
            f"AudioSource: using device '{self._device_info['name']}' "
            f"(index {self._device_index}, {self._channels} ch in)",
            file=sys.stderr,
            flush=True,
        )

        self._stream = self._sd.InputStream(
            device=self._device_index,
            samplerate=self._sample_rate,
            channels=self._channels,
            dtype="float32",
            blocksize=self._block_samples,
            callback=self._on_audio,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._eof.set()
        if self._overflow_count:
            print(
                f"AudioSource: {self._overflow_count} input overflow event(s) during capture",
                file=sys.stderr,
                flush=True,
            )

    # ---- Internals ----

    def _on_audio(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        """sounddevice callback — runs on a PortAudio thread."""
        if status:
            # Common: input overflow when consumer falls behind. We don't
            # raise — just count and continue.
            if status.input_overflow:
                self._overflow_count += 1

        # indata shape: (frames, channels). Downmix to mono so the rest of
        # the pipeline (VAD + Whisper) sees a single-channel signal.
        if self._channels == 1:
            mono = indata[:, 0]
        else:
            mono = indata.mean(axis=1)

        # Float32 PCM bytes — matches what stdin used to deliver from the
        # Swift capture binary, so audio_reader.py doesn't need to change.
        pcm = mono.astype(np.float32, copy=False).tobytes()
        try:
            self._queue.put_nowait(pcm)
        except queue.Full:
            # Drop oldest, push newest. Better than blocking the audio thread.
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(pcm)
            except queue.Full:
                pass

    def _resolve_device(self, user_choice: Optional[str | int]) -> tuple[int, dict]:
        """Pick the input device, preferring the user's override."""
        all_devices = self._sd.query_devices()

        # 1. Explicit user choice — int index or substring match.
        if user_choice is not None:
            if isinstance(user_choice, int):
                if 0 <= user_choice < len(all_devices) and all_devices[user_choice]["max_input_channels"] > 0:
                    return user_choice, all_devices[user_choice]
                raise RuntimeError(f"Device index {user_choice} has no input channels or is out of range.")

            matches = [
                (i, d)
                for i, d in enumerate(all_devices)
                if user_choice.lower() in d["name"].lower() and d["max_input_channels"] > 0
            ]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                raise RuntimeError(f"No input device matching '{user_choice}'.\n{self.list_devices_text()}")
            raise RuntimeError(
                f"Multiple input devices matching '{user_choice}':\n"
                + "\n".join(f"  {i}: {d['name']}" for i, d in matches)
            )

        # 2. Auto-detect: try our preferred device names in order. We skip
        # empty entries (from an unset env-var override).
        for preferred in DEFAULT_DEVICE_NAMES:
            if not preferred:
                continue
            for i, d in enumerate(all_devices):
                if d["name"] == preferred and d["max_input_channels"] > 0:
                    return i, d

        # 3. No match. Give a useful error.
        raise RuntimeError(
            "No suitable audio input device found.\n"
            "Expected one of: " + ", ".join(DEFAULT_DEVICE_NAMES) + "\n\n"
            "Run ./setup_audio.sh to install BlackHole and configure an\n"
            "Aggregate Device named 'Meeting Input'.\n\n"
            + self.list_devices_text()
        )

    @staticmethod
    def list_devices_text() -> str:
        import sounddevice as sd
        lines = ["Available input devices:"]
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                lines.append(f"  {i}: {d['name']} ({d['max_input_channels']} ch in)")
        return "\n".join(lines)
