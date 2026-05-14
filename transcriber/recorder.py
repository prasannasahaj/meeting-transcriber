#!/usr/bin/env python3
"""Minimal audio recorder: mic + BlackHole loopback → audio.wav.

Designed to run during a meeting with as little resource cost as possible
— no ASR models loaded, no GPU activity, no VAD inference. Just two
sounddevice streams, a software mixer, a WAV writer, and a peak-meter
status line.

The recorded audio.wav is then transcribed offline by transcriber.py
after the meeting ends (see run.sh).

Usage:
    python recorder.py --output audio.wav

Stop with Ctrl+C. WAV is finalised cleanly on exit.
"""

from __future__ import annotations

import argparse
import os
import signal
import struct
import sys
import threading
import time
import wave
from typing import Optional

import numpy as np

SAMPLE_RATE = 16000
BLOCK_SAMPLES = 1024
BYTES_PER_SAMPLE = 4  # Float32 internally; we write Int16 to WAV

# Mic candidates: explicit env override wins, otherwise we use whatever macOS
# currently considers the default input device (so plugging in AirPods or a
# Bluetooth headset and selecting it in Sound settings "just works").
# "MacBook Pro Microphone" is a last-resort fallback if no default is set.
MIC_OVERRIDE = os.environ.get("MEETING_MIC_DEVICE", "")
MIC_FALLBACK_NAME = "MacBook Pro Microphone"

LOOPBACK_DEVICE_CANDIDATES = (
    os.environ.get("MEETING_LOOPBACK_DEVICE", ""),
    "BlackHole 2ch",
    "BlackHole 16ch",
)


def parse_args():
    p = argparse.ArgumentParser(description="Record meeting audio to WAV")
    p.add_argument("--output", required=True, help="Output WAV path")
    p.add_argument("--mic-device", default=None,
                   help="Mic device name substring or index (default: auto-detect)")
    p.add_argument("--loopback-device", default=None,
                   help="System-audio loopback device (default: BlackHole 2ch)")
    p.add_argument("--no-loopback", action="store_true",
                   help="Mic-only mode; don't try to open the loopback device")
    return p.parse_args()


def find_device(sd, candidates, override=None) -> Optional[tuple[int, dict]]:
    """Return (index, info) of the first matching input device, or None."""
    devs = sd.query_devices()
    if override is not None:
        if isinstance(override, int) or (isinstance(override, str) and override.isdigit()):
            i = int(override)
            if 0 <= i < len(devs) and devs[i]["max_input_channels"] > 0:
                return i, devs[i]
            return None
        matches = [(i, d) for i, d in enumerate(devs)
                   if override.lower() in d["name"].lower() and d["max_input_channels"] > 0]
        return matches[0] if matches else None
    for name in candidates:
        if not name:
            continue
        for i, d in enumerate(devs):
            if d["name"] == name and d["max_input_channels"] > 0:
                return i, d
    return None


def find_mic(sd, override=None) -> Optional[tuple[int, dict]]:
    """Pick the mic input device.

    Priority order:
      1. Explicit CLI/env override (a name substring or device index).
      2. The macOS default input device — whatever you've selected in
         System Settings → Sound → Input (AirPods, BlackHole, headset, …).
         This makes the recorder "just work" with whatever mic you've
         told the OS to use, without per-run config.
      3. Last-resort fallback: "MacBook Pro Microphone".
    """
    # 1. Explicit override
    if override:
        match = find_device(sd, [], override=override)
        if match:
            return match
        # If the user passed something explicit and we couldn't match it,
        # don't silently fall back — that hides bugs in their config.
        raise RuntimeError(f"No input device matching '{override}'.")

    devs = sd.query_devices()

    # 2. macOS default input device
    try:
        default_in_idx = sd.default.device[0]  # (input, output)
    except Exception:
        default_in_idx = None

    if isinstance(default_in_idx, int) and 0 <= default_in_idx < len(devs):
        d = devs[default_in_idx]
        if d["max_input_channels"] > 0:
            return default_in_idx, d

    # 3. Last-resort fallback by name
    for i, d in enumerate(devs):
        if d["name"] == MIC_FALLBACK_NAME and d["max_input_channels"] > 0:
            return i, d

    return None


class _Mixer:
    """Software mixer for two sounddevice streams.

    Each stream's callback appends its mono-downmixed samples to its own
    buffer. The main loop pops paired blocks, sums them with 0.5 gain
    each (to avoid clipping when both sides are loud), and writes Int16
    PCM to the WAV file.
    """

    def __init__(self, wav_file: wave.Wave_write, mic_only: bool):
        self._wav = wav_file
        self._mic_only = mic_only
        self._mic_buf = bytearray()
        self._lp_buf = bytearray()
        self._lock = threading.Lock()
        self._peak = 0.0  # for the status meter
        self._total_frames = 0
        self._overflow_count = 0

    def mic_cb(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        if status and status.input_overflow:
            self._overflow_count += 1
        mono = indata[:, 0] if indata.shape[1] == 1 else indata.mean(axis=1)
        with self._lock:
            self._mic_buf.extend(mono.astype(np.float32, copy=False).tobytes())

    def lp_cb(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        if status and status.input_overflow:
            self._overflow_count += 1
        mono = indata[:, 0] if indata.shape[1] == 1 else indata.mean(axis=1)
        with self._lock:
            self._lp_buf.extend(mono.astype(np.float32, copy=False).tobytes())

    def drain_once(self) -> int:
        """Pop one block of audio, write to WAV, update peak. Returns frames
        written (0 if neither buffer is ready).

        Mixing strategy:
          - If both streams have a full block ready, mix paired samples.
          - If only one side has a full block ready, emit it scaled by 0.5
            (the other side is silent or hasn't caught up yet — waiting
            would just accumulate latency).
        """
        block_bytes = BLOCK_SAMPLES * BYTES_PER_SAMPLE

        with self._lock:
            mic_len = len(self._mic_buf)
            lp_len = 0 if self._mic_only else len(self._lp_buf)

        if self._mic_only:
            if mic_len < block_bytes:
                return 0
            with self._lock:
                chunk = bytes(self._mic_buf[:block_bytes])
                del self._mic_buf[:block_bytes]
            return self._emit(chunk)

        # Dual stream — both ready: mix.
        if mic_len >= block_bytes and lp_len >= block_bytes:
            with self._lock:
                mic = bytes(self._mic_buf[:block_bytes])
                lp = bytes(self._lp_buf[:block_bytes])
                del self._mic_buf[:block_bytes]
                del self._lp_buf[:block_bytes]
            mixed = (np.frombuffer(mic, dtype=np.float32) +
                     np.frombuffer(lp, dtype=np.float32)) * 0.5
            return self._emit(mixed.astype(np.float32, copy=False).tobytes())

        # Only one side ready. To keep mic/loopback in time-alignment we
        # WAIT for the other side rather than emit unilaterally — emitting
        # both sides separately would double-write audio for the same
        # wall-clock interval and inflate duration.
        #
        # Exception: if the slow side falls more than 200 ms behind, it's
        # almost certainly silent (e.g. BlackHole when nothing plays).
        # Treat that side as zero samples and mix; the result is the loud
        # side scaled by 0.5, time-aligned with reality.
        max_lag_blocks = 3  # ~192 ms at block_size=1024 @ 16 kHz
        if mic_len >= block_bytes * (max_lag_blocks + 1) and lp_len < block_bytes:
            with self._lock:
                mic = bytes(self._mic_buf[:block_bytes])
                del self._mic_buf[:block_bytes]
            return self._emit_scaled(mic, 0.5)
        if lp_len >= block_bytes * (max_lag_blocks + 1) and mic_len < block_bytes:
            with self._lock:
                lp = bytes(self._lp_buf[:block_bytes])
                del self._lp_buf[:block_bytes]
            return self._emit_scaled(lp, 0.5)

        return 0

    def _emit(self, float_bytes: bytes) -> int:
        arr = np.frombuffer(float_bytes, dtype=np.float32)
        return self._write_arr(arr)

    def _emit_scaled(self, float_bytes: bytes, gain: float) -> int:
        arr = np.frombuffer(float_bytes, dtype=np.float32) * gain
        return self._write_arr(arr)

    def _write_arr(self, arr: np.ndarray) -> int:
        # Track peak for the status meter (decay slowly).
        cur_peak = float(np.abs(arr).max()) if arr.size else 0.0
        self._peak = max(cur_peak, self._peak * 0.85)
        # Float32 → Int16 PCM
        int16 = (arr * 32767).clip(-32768, 32767).astype(np.int16)
        self._wav.writeframes(int16.tobytes())
        self._total_frames += arr.size
        return arr.size

    def drain_final(self) -> None:
        """Flush remaining buffered samples on shutdown."""
        with self._lock:
            mic_tail = bytes(self._mic_buf)
            self._mic_buf.clear()
            lp_tail = bytes(self._lp_buf) if not self._mic_only else b""
            self._lp_buf.clear()
        if self._mic_only:
            if mic_tail:
                self._emit(mic_tail)
            return
        n = min(len(mic_tail), len(lp_tail))
        if n:
            mic_arr = np.frombuffer(mic_tail[:n], dtype=np.float32)
            lp_arr = np.frombuffer(lp_tail[:n], dtype=np.float32)
            mixed = (mic_arr + lp_arr) * 0.5
            self._write_arr(mixed.astype(np.float32, copy=False))
        if len(mic_tail) > n:
            self._emit_scaled(mic_tail[n:], 0.5)
        if len(lp_tail) > n:
            self._emit_scaled(lp_tail[n:], 0.5)

    @property
    def peak(self) -> float:
        return self._peak

    @property
    def total_seconds(self) -> float:
        return self._total_frames / SAMPLE_RATE

    @property
    def overflow_count(self) -> int:
        return self._overflow_count


def _format_status(elapsed_seconds: float, peak: float) -> str:
    h = int(elapsed_seconds // 3600)
    m = int((elapsed_seconds % 3600) // 60)
    s = int(elapsed_seconds % 60)
    timestamp = f"{h:02d}:{m:02d}:{s:02d}"
    # 10-segment meter, where peak 1.0 = full. Show a marker at the current
    # peak position rather than a filled bar — easier to read and doesn't
    # imply a sustained loud level.
    segments = 10
    pos = min(segments - 1, int(peak * segments))
    meter = "".join("o" if i == pos else "-" for i in range(segments))
    return f"\r● REC {timestamp}  [{meter}]"


def main():
    args = parse_args()
    import sounddevice as sd

    mic_override = args.mic_device or MIC_OVERRIDE or None
    try:
        mic = find_mic(sd, override=mic_override)
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    if not mic:
        print("Error: no microphone input device found.", file=sys.stderr)
        sys.exit(1)
    mic_index, mic_info = mic
    mic_channels = max(1, int(mic_info["max_input_channels"]))

    loopback = None
    if not args.no_loopback:
        loopback = find_device(sd, LOOPBACK_DEVICE_CANDIDATES, args.loopback_device)

    print(f"Recorder: mic = '{mic_info['name']}' ({mic_channels} ch)", file=sys.stderr)
    if loopback:
        lp_index, lp_info = loopback
        lp_channels = max(1, int(lp_info["max_input_channels"]))
        print(f"Recorder: loopback = '{lp_info['name']}' ({lp_channels} ch)", file=sys.stderr)
    else:
        print("Recorder: no loopback device; recording mic only.", file=sys.stderr)

    # Open WAV writer (Int16 mono @ 16 kHz).
    wav = wave.open(args.output, "wb")
    wav.setnchannels(1)
    wav.setsampwidth(2)
    wav.setframerate(SAMPLE_RATE)

    mixer = _Mixer(wav, mic_only=loopback is None)

    mic_stream = sd.InputStream(
        device=mic_index,
        samplerate=SAMPLE_RATE,
        channels=mic_channels,
        dtype="float32",
        blocksize=BLOCK_SAMPLES,
        callback=mixer.mic_cb,
    )
    lp_stream = None
    if loopback:
        lp_stream = sd.InputStream(
            device=lp_index,
            samplerate=SAMPLE_RATE,
            channels=lp_channels,
            dtype="float32",
            blocksize=BLOCK_SAMPLES,
            callback=mixer.lp_cb,
        )

    # Install signal handlers BEFORE opening streams, so a SIGINT during
    # stream startup (which can take a few hundred ms on first device open)
    # isn't lost. We set the handlers immediately on import-time effects
    # via the standard Python signal module.
    stop = threading.Event()
    def sigint(_signum, _frame):
        stop.set()
    signal.signal(signal.SIGINT, sigint)
    signal.signal(signal.SIGTERM, sigint)

    started_at = time.monotonic()
    mic_stream.start()
    if lp_stream:
        lp_stream.start()

    last_status = 0.0
    try:
        while not stop.is_set():
            # Drain ALL available blocks each pass. The callbacks deliver
            # blocks faster than one-per-iteration consumption, so this is
            # the difference between writing the full duration vs. half.
            drained_any = False
            while mixer.drain_once() > 0:
                drained_any = True

            now = time.monotonic()
            if now - last_status >= 0.2:
                sys.stderr.write(_format_status(now - started_at, mixer.peak))
                sys.stderr.flush()
                last_status = now

            if not drained_any:
                time.sleep(0.01)
    finally:
        mic_stream.stop(); mic_stream.close()
        if lp_stream:
            lp_stream.stop(); lp_stream.close()
        # Drain anything still buffered. Loop until both buffers are empty,
        # then flush the final partial block.
        while mixer.drain_once() > 0:
            pass
        mixer.drain_final()
        wav.close()
        # Clear status line.
        sys.stderr.write("\r" + " " * 60 + "\r")
        sys.stderr.flush()
        total_min = int(mixer.total_seconds // 60)
        total_sec = int(mixer.total_seconds % 60)
        print(f"Recorder: stopped. Captured {total_min}m {total_sec}s → {args.output}",
              file=sys.stderr)
        if mixer.overflow_count:
            print(f"Recorder: {mixer.overflow_count} input overflow event(s).",
                  file=sys.stderr)


if __name__ == "__main__":
    main()
