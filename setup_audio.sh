#!/usr/bin/env bash
# One-time audio capture setup.
#
# Why: macOS does not let an app capture both mic and system audio out of
# the box. ScreenCaptureKit can capture system audio but requires Screen
# Recording permission keyed to a code-signature CDHash, which made every
# rebuild of our old Swift AudioCapture binary re-prompt for permission
# (and silently drop audio when denied).
#
# Solution: install BlackHole (a free virtual audio loopback driver),
# then create an Aggregate Device that combines [your mic, BlackHole]
# and a Multi-Output Device that sends speaker audio to both [your real
# speakers, BlackHole]. Then we capture audio with a normal CoreAudio
# input read — no Screen Recording permission, no code signing.
#
# This script is idempotent. Run it once and then `./run.sh <meeting>`
# works.

set -uo pipefail

print_section() {
    echo
    echo "─── $* ───"
}

# ---- 1. Verify Homebrew is present ----
print_section "Checking Homebrew"
if ! command -v brew >/dev/null 2>&1; then
    echo "Homebrew is required. Install from https://brew.sh and re-run." >&2
    exit 1
fi
echo "✓ Homebrew found at $(command -v brew)"

# ---- 2. Install BlackHole 2ch ----
print_section "Installing BlackHole 2ch"
if brew list --cask blackhole-2ch >/dev/null 2>&1; then
    echo "✓ blackhole-2ch already installed."
else
    echo "Installing blackhole-2ch (you'll be prompted for your sudo password)..."
    brew install blackhole-2ch
    echo
    echo "⚠️  BlackHole was just installed. You MUST reboot for the audio"
    echo "    driver to load. After reboot, re-run this script to continue setup."
    exit 0
fi

# ---- 2b. Install SwitchAudioSource so run.sh can auto-toggle output ----
print_section "Installing SwitchAudioSource (for auto Output toggling)"
if brew list switchaudio-osx >/dev/null 2>&1; then
    echo "✓ switchaudio-osx already installed."
else
    brew install switchaudio-osx
    echo "✓ switchaudio-osx installed."
fi

# ---- 3. Check that BlackHole is actually loaded ----
print_section "Checking BlackHole driver"
if ! system_profiler SPAudioDataType 2>/dev/null | grep -q "BlackHole 2ch"; then
    echo "⚠️  BlackHole is installed but the audio driver isn't loaded."
    echo "    Please reboot your Mac and re-run this script."
    exit 1
fi
echo "✓ BlackHole driver is loaded."

# ---- 4. Check for our Aggregate Device ----
print_section "Checking for 'Meeting Input' aggregate device"
SP_OUTPUT=$(system_profiler SPAudioDataType 2>/dev/null)

if echo "$SP_OUTPUT" | grep -q "Meeting Input:"; then
    echo "✓ Aggregate device 'Meeting Input' exists."
else
    cat <<'INSTR'
✗ The 'Meeting Input' aggregate device is not set up yet.

  One-time setup in Audio MIDI Setup (we'll open it for you):

  1. Click the [+] button at the bottom-left → "Create Aggregate Device"
  2. Rename it to:           Meeting Input
  3. In the right panel, check both:
       ☑ MacBook Pro Microphone  (or your preferred mic)
       ☑ BlackHole 2ch
  4. Make sure "Drift Correction" is checked on BlackHole 2ch
  5. Set Sample Rate to:     16,000 Hz   (preferred — matches Whisper)
                              or 48,000 Hz if 16k isn't offered;
                              we'll resample automatically.

  Then create a Multi-Output Device so audio still reaches your speakers:

  6. Click [+] again → "Create Multi-Output Device"
  7. Rename it to:           Speakers + BlackHole
  8. Check both:
       ☑ MacBook Pro Speakers  (or your preferred output)
       ☑ BlackHole 2ch
  9. Tick "Drift Correction" on BlackHole 2ch.

 10. CLOSE Audio MIDI Setup.

 11. System Settings → Sound → Output: select "Speakers + BlackHole"
     (do this whenever you want to record a meeting; switch back to
      "MacBook Pro Speakers" afterwards).

  Re-run ./setup_audio.sh to verify. Opening Audio MIDI Setup now...
INSTR
    open -a "Audio MIDI Setup"
    exit 1
fi

# ---- 5. Optional: check Multi-Output Device exists ----
print_section "Checking for 'Speakers + BlackHole' multi-output device"
if echo "$SP_OUTPUT" | grep -q "Speakers + BlackHole:"; then
    echo "✓ Multi-output 'Speakers + BlackHole' exists."
else
    echo "ℹ Multi-output 'Speakers + BlackHole' not found."
    echo "  Without it, system audio (other meeting participants' voices) won't"
    echo "  be routed into BlackHole, so transcripts will only contain YOUR voice."
    echo "  Create it in Audio MIDI Setup (see steps 6-9 above)."
fi

# ---- 6. Sanity-check the device shows up to sounddevice ----
print_section "Verifying Python can see 'Meeting Input'"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
uv run --project "$SCRIPT_DIR/transcriber" python -c "
import sys, sounddevice as sd
devices = sd.query_devices()
match = [d for d in devices if d['name'] == 'Meeting Input' and d['max_input_channels'] > 0]
if match:
    d = match[0]
    print(f\"✓ 'Meeting Input' visible to sounddevice: {d['max_input_channels']} ch in, default sr {int(d['default_samplerate'])} Hz\")
else:
    print('✗ Python sounddevice does not see Meeting Input. Restart your terminal and re-run.')
    sys.exit(1)
"

print_section "Done"
cat <<'DONE'
You're set up. To record a meeting:

  ./run.sh my-meeting-name

That's it. run.sh automatically flips Sound Output to 'Speakers + BlackHole'
when recording starts and restores your previous output device when you
Ctrl+C, so BlackHole isn't in your audio path the rest of the time.

If you need to flip manually:
  ./record-mode.sh on      # switch to capture device
  ./record-mode.sh off     # restore previous device
  ./record-mode.sh status  # show current state
DONE
