# Mac Meeting Transcriber

A local, privacy-first meeting transcription tool for macOS. Captures system audio and microphone, provides live transcription with speaker identification, and generates polished post-meeting transcripts — all running entirely on your Mac with no cloud APIs.

## Features

- **Live transcription** — real-time speech-to-text displayed in your terminal as the meeting happens
- **Speaker diarization** — identifies up to 4 speakers with color-coded labels in the terminal
- **System audio + mic capture** — records both sides of the conversation (what you hear and what you say) using ScreenCaptureKit and AVAudioEngine
- **Sentence-level output** — each sentence appears on its own line with a precise timestamp
- **Post-processing** — after the meeting, automatically re-processes the full audio for significantly better speaker identification and sentence boundaries
- **Audio recording** — saves the full meeting audio as a WAV file for reference or re-processing
- **Markdown transcripts** — outputs clean, readable markdown files with timestamps and speaker labels
- **100% local** — all processing happens on-device using Apple Silicon GPU acceleration. No data leaves your machine.

## How It Works

```
┌──────────────────────────────────────────────┐
│              Swift CLI (AudioCapture)         │
│  ScreenCaptureKit (system audio)             │
│  + AVAudioEngine (mic)                       │
│  → Mixed PCM Float32 16kHz mono → stdout     │
└─────────────────────┬────────────────────────┘
                      │ raw audio pipe
                      ▼
┌──────────────────────────────────────────────┐
│            Python Pipeline (transcriber)      │
│                                              │
│  Audio Buffer → VAD → mlx-whisper (ASR)      │
│                     → Sortformer (speakers)   │
│                     → Live terminal display   │
│                     → Markdown transcript     │
│                     → WAV file recording      │
└─────────────────────┬────────────────────────┘
                      │ on Ctrl+C
                      ▼
┌──────────────────────────────────────────────┐
│         Post-Processing (post_process.py)     │
│                                              │
│  Full-audio Whisper re-transcription         │
│  + Full-audio Sortformer re-diarization      │
│  → Aligned, speaker-labeled final transcript │
└──────────────────────────────────────────────┘
```

## Prerequisites

### Hardware

- **Mac with Apple Silicon** (M1, M2, M3, M4 — any variant)
- **16GB RAM** recommended (8GB may work with the smaller model)

### Software

Install these before running:

1. **Xcode Command Line Tools** (for Swift compilation)
   ```bash
   xcode-select --install
   ```

2. **Homebrew** (if not already installed)
   ```bash
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   ```

3. **uv** (Python package manager)
   ```bash
   brew install uv
   ```

4. **ffmpeg** (required by mlx-whisper)
   ```bash
   brew install ffmpeg
   ```

### macOS Permissions

On first run, macOS will prompt for these permissions. You can also grant them in advance:

1. **Screen Recording** — required for system audio capture
   - System Settings → Privacy & Security → Screen Recording
   - Add your terminal app (Terminal, iTerm2, Warp, etc.)
   - **Restart your terminal after granting**

2. **Microphone** — required for mic capture
   - System Settings → Privacy & Security → Microphone
   - Will be prompted automatically on first run

## Quick Start

```bash
# Clone the repo
git clone <repo-url>
cd meeting-assistant

# Build the Swift audio capture CLI (first time only)
cd AudioCapture && swift build -c release && cd ..

# Run a meeting transcription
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

3. **Post-processing** — automatically re-processes the full audio for better accuracy

4. **Done** — all files saved to `~/Documents/Transcripts/<meeting-name>/`

### Output Files

After a meeting, you'll find these files:

```
~/Documents/Transcripts/my-meeting/
├── transcript.md         # Live transcript (real-time, approximate speakers)
├── audio.wav             # Full meeting audio (~115 MB/hour)
└── transcript_final.md   # Post-processed (accurate speakers, clean sentences)
```

Use `transcript_final.md` as your primary reference — it has the best speaker identification.

### Generating a Summary

The transcriber doesn't generate summaries automatically (to avoid requiring API keys). Instead, use any LLM:

**With Claude Code:**
```bash
claude
# Then ask: "Please summarize the transcript at ~/Documents/Transcripts/my-meeting/transcript_final.md"
```

A ready-to-paste prompt template is available at `transcriber/summary_prompt.md`.

### Advanced Usage

**Run the transcriber directly (without run.sh):**
```bash
# Pipe audio capture to transcriber
./AudioCapture/.build/release/AudioCapture --output stdout 2>/dev/null | \
  uv run --project transcriber python transcriber/transcriber.py \
    --output /path/to/transcript.md \
    --meeting-name "My Meeting"
```

**Re-run post-processing on a saved audio file:**
```bash
uv run --project transcriber python transcriber/post_process.py \
  --audio ~/Documents/Transcripts/my-meeting/audio.wav \
  --output ~/Documents/Transcripts/my-meeting/transcript_v2.md \
  --meeting-name "My Meeting"
```

**Transcribe a pre-recorded WAV file (no live capture):**
```bash
uv run --project transcriber python transcriber/transcriber.py \
  --input-file recording.wav \
  --output transcript.md
```

**Disable speaker diarization:**
```bash
./AudioCapture/.build/release/AudioCapture --output stdout 2>/dev/null | \
  uv run --project transcriber python transcriber/transcriber.py \
    --no-diarize --output transcript.md
```

**Don't save audio (saves disk space):**
```bash
./AudioCapture/.build/release/AudioCapture --output stdout 2>/dev/null | \
  uv run --project transcriber python transcriber/transcriber.py \
    --no-save-audio --output transcript.md
```

**List available microphone devices:**
```bash
./AudioCapture/.build/release/AudioCapture --list-devices
```

**Select a specific microphone:**
```bash
./AudioCapture/.build/release/AudioCapture --mic-device "MacBook Pro Microphone" --output stdout
```

## CLI Reference

### AudioCapture (Swift)

| Flag | Default | Description |
|------|---------|-------------|
| `--output <mode>` | `stdout` | Output mode: `stdout` or `pipe` |
| `--sample-rate <hz>` | `16000` | Audio sample rate |
| `--list-devices` | — | List available input devices |
| `--mic-device <name>` | system default | Select microphone by name |
| `--help` | — | Show help |

### transcriber.py (Python)

| Flag | Default | Description |
|------|---------|-------------|
| `--output <path>` | none | Transcript output file (.md) |
| `--meeting-name <name>` | "Meeting" | Meeting name for header |
| `--input-file <path>` | stdin | Read WAV file instead of stdin |
| `--model <id>` | `mlx-community/distil-whisper-large-v3` | Whisper model |
| `--energy-threshold <f>` | `0.01` | VAD sensitivity (lower = more sensitive) |
| `--no-diarize` | — | Disable speaker identification |
| `--no-save-audio` | — | Don't save audio WAV file |

### post_process.py (Python)

| Flag | Default | Description |
|------|---------|-------------|
| `--audio <path>` | required | Path to meeting WAV file |
| `--output <path>` | required | Output transcript path (.md) |
| `--meeting-name <name>` | "Meeting" | Meeting name for header |
| `--model <id>` | `mlx-community/distil-whisper-large-v3` | Whisper model |
| `--no-diarize` | — | Skip speaker identification |

## Models Used

| Model | Purpose | Size | Source |
|-------|---------|------|--------|
| [distil-whisper-large-v3](https://huggingface.co/mlx-community/distil-whisper-large-v3) | Speech-to-text | ~1.5 GB | MLX Community |
| [Sortformer v2.1](https://huggingface.co/mlx-community/diar_streaming_sortformer_4spk-v2.1-fp16) | Speaker diarization | ~200 MB | MLX Community (NVIDIA) |

Both models run locally on Apple Silicon GPU via [MLX](https://github.com/ml-explore/mlx). Models are downloaded automatically on first run and cached in `~/.cache/huggingface/`.

## Project Structure

```
meeting-assistant/
├── AudioCapture/                    # Swift CLI for audio capture
│   ├── Package.swift                # Swift package config
│   └── Sources/AudioCapture/
│       ├── main.swift               # Entry point, signal handling
│       ├── SystemAudioCapture.swift  # ScreenCaptureKit system audio
│       ├── MicCapture.swift          # AVAudioEngine mic input
│       ├── AudioMixer.swift          # Dual-buffer mixing + output
│       └── CLIArguments.swift        # CLI argument parsing
├── transcriber/                     # Python transcription pipeline
│   ├── pyproject.toml               # Python dependencies (uv)
│   ├── transcriber.py               # Main live pipeline
│   ├── post_process.py              # Offline post-processing
│   ├── audio_reader.py              # Threaded audio buffer
│   ├── diarizer.py                  # Sortformer speaker diarization
│   ├── display.py                   # Terminal + markdown output
│   ├── vad.py                       # Voice activity detection
│   ├── config.py                    # Configuration constants
│   └── summary_prompt.md            # LLM summary prompt template
└── run.sh                           # One-command runner
```

## Limitations

- **Speaker limit** — Sortformer supports up to 4 simultaneous speakers
- **English only** — configured for English transcription (change `language` parameter for others)
- **Apple Silicon required** — MLX models only run on Apple Silicon Macs
- **macOS 13+** — ScreenCaptureKit requires macOS Ventura or later
- **Memory** — uses ~4-6 GB RAM during live transcription (Whisper + Sortformer + audio buffers)

## Troubleshooting

**"Screen Recording permission denied"**
- Grant permission in System Settings → Privacy & Security → Screen Recording
- Add your terminal app and **restart it** (not just the tab — quit and reopen)

**"No module named 'mlx_audio.vad'"**
- The diarization module requires the git version of mlx-audio. Run: `cd transcriber && uv sync`

**"[Errno 2] No such file or directory: 'ffmpeg'"**
- Install ffmpeg: `brew install ffmpeg`

**No audio captured / silent transcript**
- Check that your terminal has both Screen Recording and Microphone permissions
- Try `./AudioCapture/.build/release/AudioCapture --list-devices` to verify audio devices
- Test with: `./AudioCapture/.build/release/AudioCapture --output stdout 2>/dev/null | head -c 64000 > test.pcm`

**High memory usage**
- The transcriber monitors memory and warns above 12 GB
- Use `--no-diarize` to skip the diarization model (~1-2 GB savings)
- Use the smaller Whisper model: `--model mlx-community/distil-whisper-medium.en`

**Post-processing takes too long**
- Processing time is roughly 1/3 of meeting duration on M1 Pro
- Use `--no-diarize` on post_process.py to skip diarization (faster but no speaker labels)

## License

MIT
