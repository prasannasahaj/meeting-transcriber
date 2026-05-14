# Mac Meeting Transcriber

A local, privacy-first meeting transcription tool for macOS. Captures system audio and microphone, provides live transcription with speaker identification, and generates polished post-meeting transcripts — all running entirely on your Mac with no cloud APIs.

## Features

- **Record then transcribe** — captures meeting audio to disk during the meeting (minimal CPU/RAM), runs Whisper transcription afterwards (no resource contention with your call)
- **Live recording indicator** — `● REC 00:04:12 [meter]` status line so you know audio is flowing
- **Speaker diarization** (opt-in via `--diarize`) — identifies up to 4 speakers, off by default to keep CPU/GPU load light
- **System audio + mic capture** — records both sides of the conversation (what you hear and what you say) via BlackHole virtual audio loopback
- **Smart transcript cleanup** — merges fragmented lines into readable speaker-turn paragraphs
- **Auto-summary** — generates meeting summary with action items using Claude Code
- **Hallucination filtering** + speech-bounded chunking via Silero VAD (offline pass)
- **100% local** — all processing happens on-device on Apple Silicon GPU. No data leaves your machine.

## How It Works

```
PHASE 1 — Recording (during the meeting, ~50 MB RAM, no models loaded)
┌──────────────────────────────────────────────────────┐
│  recorder.py: open 2 sounddevice InputStreams         │
│    - mic                                              │
│    - BlackHole 2ch loopback (system audio)            │
│  → software-mix, write 16-bit mono WAV @ 16 kHz       │
│  → live "● REC 00:04:12 [meter]" status line          │
└──────────────────────┬───────────────────────────────┘
                       │ Ctrl+C
                       ▼
PHASE 2 — Transcription (after the meeting, full GPU available)
┌──────────────────────────────────────────────────────┐
│  transcriber.py --input-file audio.wav                │
│    → Silero VAD (speech-bounded chunks)               │
│    → mlx-whisper                                      │
│    → Sortformer diarisation (opt-in)                  │
│    → Hallucination filtering                          │
│    → Markdown transcript                              │
└──────────────────────┬───────────────────────────────┘
                       ▼
PHASE 3 — Cleanup + Summary (instant)
┌──────────────────────────────────────────────────────┐
│  merge speaker turns → claude -p for meeting summary  │
└──────────────────────────────────────────────────────┘
```

## Prerequisites

### Hardware
- **Mac with Apple Silicon** (M1, M2, M3, M4 — any variant)
- **16 GB RAM** recommended (8 GB works with the small-en model)

### Software
1. **Homebrew** — https://brew.sh
2. **uv** — `brew install uv`
3. **ffmpeg** — `brew install ffmpeg`
4. **BlackHole 2ch** — installed by `setup_audio.sh` below

### macOS Permissions

Just one: **Microphone** access for your terminal app (Terminal, iTerm, Warp…). You probably already have it; if not, macOS will prompt on first run. **No Screen Recording permission needed** — we don't use ScreenCaptureKit.

## Quick Start

```bash
# 1. Clone the repo
git clone <repo-url>
cd meeting-transcriber

# 2. One-time audio setup (installs BlackHole + SwitchAudioSource and
#    walks you through creating the aggregate + multi-output devices in
#    Audio MIDI Setup)
./setup_audio.sh

# 3. Record. run.sh automatically flips Output to "Speakers + BlackHole"
#    for the meeting and restores your previous device on exit, so
#    BlackHole isn't in your audio path the rest of the time.
./run.sh my-meeting
```

That's it. The first run will download the AI models (~1.5GB for Whisper, ~200MB for Sortformer) which takes a few minutes. Subsequent runs start in seconds.

## Usage

### Basic Usage

```bash
# Start transcribing (creates timestamped name automatically)
./run.sh

# Start with a custom meeting name
./run.sh "weekly-standup"

# Start with a custom meeting name
./run.sh "client-review-2024"
```

### What Happens

1. **Live phase** — transcription appears in your terminal in real-time:
   ```
   [00:00:05] Speaker 1: Let's start with the status update.
   [00:00:12] Speaker 2: Sure, the API work is on track.
   [00:00:18] Speaker 2: We should have it done by Friday.
   [00:00:24] Speaker 1: Great. What about the frontend?
   ```

2. **Ctrl+C** — stops recording, saves the live transcript

3. **Cleanup** — automatically merges fragmented lines into readable speaker-turn paragraphs (instant, no models)

4. **Summary** — generates a meeting summary using `claude -p`

5. **Done** — all files saved to `~/Documents/Transcripts/<meeting-name>/`

### Output Files

After a meeting, you'll find these files:

```
~/Documents/Transcripts/my-meeting/
├── transcript.md         # Live transcript (raw, per-segment output)
├── transcript_clean.md   # Cleaned transcript (merged speaker turns, filtered)
├── audio.wav             # Full meeting audio (~115 MB/hour)
└── summary.md            # AI-generated meeting summary
```

Use `transcript_clean.md` as your primary reference — it has merged speaker turns and filtered hallucinations.

### Advanced Usage

**Run the transcriber directly (without run.sh):**
```bash
uv run --project transcriber python transcriber/transcriber.py \
  --output /path/to/transcript.md \
  --meeting-name "My Meeting"
```

**List available audio input devices:**
```bash
uv run --project transcriber python transcriber/transcriber.py --list-devices
```

**Use a specific input device** (live mode only; offline mode reads from the WAV file):
```bash
uv run --project transcriber python transcriber/transcriber.py \
  --device "MacBook Pro Microphone" \
  --output transcript.md
```

**Transcribe a pre-recorded WAV file (no live capture):**
```bash
uv run --project transcriber python transcriber/transcriber.py \
  --input-file recording.wav \
  --output transcript.md
```

**Enable speaker diarization (off by default to reduce CPU/GPU load):**
```bash
uv run --project transcriber python transcriber/transcriber.py \
  --diarize --output transcript.md
```

**Re-run transcript cleanup:**
```bash
uv run --project transcriber python transcriber/cleanup_transcript.py \
  --input ~/Documents/Transcripts/my-meeting/transcript.md \
  --output ~/Documents/Transcripts/my-meeting/transcript_clean.md
```

## CLI Reference

### transcriber.py

| Flag | Default | Description |
|------|---------|-------------|
| `--output <path>` | none | Transcript output file (.md) |
| `--meeting-name <name>` | "Meeting" | Meeting name for header |
| `--device <name\|idx>` | macOS default input | Audio input device (live mode only) |
| `--list-devices` | — | List input devices and exit |
| `--input-file <wav>` | — | Read a WAV file instead of capturing live audio |
| `--model <id>` | `mlx-community/distil-whisper-medium.en` | Whisper model (use `distil-whisper-large-v3` for higher accuracy on 16GB+ machines, `distil-whisper-small.en` for less memory) |
| `--diarize` | off | Enable speaker identification (adds ~200MB model + extra GPU load) |
| `--no-save-audio` | — | Don't save audio.wav |

### cleanup_transcript.py

| Flag | Default | Description |
|------|---------|-------------|
| `--input <path>` | required | Path to live transcript (.md) |
| `--output <path>` | required | Output cleaned transcript path (.md) |
| `--pause-threshold <f>` | `15.0` | Seconds of pause to start new paragraph |

## Models Used

| Model | Purpose | Size | Source |
|-------|---------|------|--------|
| [distil-whisper-medium.en](https://huggingface.co/mlx-community/distil-whisper-medium.en) | Speech-to-text (default) | ~500 MB | MLX Community |
| [distil-whisper-large-v3](https://huggingface.co/mlx-community/distil-whisper-large-v3) | Speech-to-text (opt-in via `--model`) | ~1.5 GB | MLX Community |
| [Sortformer v2.1](https://huggingface.co/mlx-community/diar_streaming_sortformer_4spk-v2.1-fp16) | Speaker diarization (opt-in via `--diarize`) | ~200 MB | MLX Community (NVIDIA) |

Both models run locally on Apple Silicon GPU via [MLX](https://github.com/ml-explore/mlx). Models are downloaded automatically on first run and cached in `~/.cache/huggingface/`.

## Project Structure

```
meeting-transcriber/
├── transcriber/                     # Python transcription pipeline
│   ├── pyproject.toml               # Python dependencies (uv)
│   ├── transcriber.py               # Main live pipeline
│   ├── audio_source.py              # sounddevice (PortAudio) capture
│   ├── audio_reader.py              # Threaded audio buffer + Silero VAD driver
│   ├── silero_vad.py                # Speech-bounded chunking
│   ├── cleanup_transcript.py        # Lightweight text cleanup (no models)
│   ├── diarizer.py                  # Sortformer speaker diarization (opt-in)
│   ├── display.py                   # Terminal + markdown output
│   ├── config.py                    # Configuration constants
│   ├── post_process.py              # Offline re-transcription (optional)
│   ├── models/silero_vad.onnx       # Bundled Silero VAD weights (~2 MB)
│   └── summary_prompt.md            # LLM summary prompt template
├── setup_audio.sh                   # One-time BlackHole + aggregate device setup
└── run.sh                           # One-command runner
```

## Limitations

- **Speaker limit** — Sortformer supports up to 4 simultaneous speakers
- **English only** — configured for English transcription (change `language` parameter for others)
- **Apple Silicon required** — MLX models only run on Apple Silicon Macs
- **macOS 13+** — required for sounddevice + recent CoreAudio
- **Memory** — ~2-4 GB RAM during live transcription (Whisper + audio buffers)

## Troubleshooting

**"No suitable audio input device found"**
- Run `./setup_audio.sh` to install BlackHole and walk through the Audio MIDI Setup steps.
- Make sure you rebooted after installing BlackHole.
- The recorder follows your macOS default input device; check System Settings → Sound → Input.
- Use `--list-devices` to confirm what your Mac can see.

**Wrong microphone is being recorded**
- The recorder auto-follows your **macOS default input device**. Change it in System Settings → Sound → Input (or in Control Center → Sound → click the chevron next to Input) before starting the recording. Bluetooth headsets, AirPods, USB mics all work.
- To override per-run: pass `--mic "WH-CH720N"` to recorder, or set `MEETING_MIC_DEVICE` env var.

**Transcript only has my voice, not the other meeting participants**
- System audio isn't being routed through BlackHole. `run.sh` normally flips Output for you, but if you stopped it with `kill -9` instead of Ctrl+C the toggle may not have run. Try `./record-mode.sh status` to check, or manually set Output to "Speakers + BlackHole" in System Settings.

**My audio is going through BlackHole even when I'm not recording**
- `run.sh` should restore your previous output device on Ctrl+C. If it didn't, run `./record-mode.sh off` to restore it manually.

**"No module named 'mlx_audio.vad'"**
- The diarization module requires the git version of mlx-audio. Run: `cd transcriber && uv sync`

**"[Errno 2] No such file or directory: 'ffmpeg'"**
- Install ffmpeg: `brew install ffmpeg`

**High memory usage**
- The transcriber monitors memory and warns above 12 GB
- Diarization is off by default; only pass `--diarize` if you need speaker labels
- Use an even smaller Whisper model: `--model mlx-community/distil-whisper-small.en`

## License

MIT
