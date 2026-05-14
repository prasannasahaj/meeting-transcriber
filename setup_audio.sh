#!/usr/bin/env bash
# One-time audio capture setup.
#
# Why: macOS does not let an app capture both mic and system audio out of
# the box. ScreenCaptureKit can capture system audio but requires Screen
# Recording permission keyed to a code-signature CDHash, which made every
# rebuild of our old Swift AudioCapture binary re-prompt for permission
# (and silently drop audio when denied).
#
# Solution: install BlackHole (a free virtual audio loopback driver) and
# create a Multi-Output Device that sends speaker audio to both [your real
# speakers, BlackHole]. Our Python capture opens TWO independent
# InputStreams (mic + BlackHole 2ch) and software-mixes them — no
# aggregate input device needed, because aggregate devices are fragile
# (clock source / drift correction / sub-device "Use" checkboxes all have
# to be right or the aggregate silently produces zero audio).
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

SP_OUTPUT=$(system_profiler SPAudioDataType 2>/dev/null)

# ---- 4. Multi-Output Device (system audio routing) ----
print_section "Checking for 'Speakers + BlackHole' multi-output device"
if echo "$SP_OUTPUT" | grep -q "Speakers + BlackHole:"; then
    echo "✓ Multi-output 'Speakers + BlackHole' exists."
else
    cat <<'INSTR'
✗ The 'Speakers + BlackHole' multi-output device is not set up yet.

  We need this so macOS sends system audio (other meeting participants'
  voices) to both your real speakers AND BlackHole. Without it the
  transcript will only have YOUR mic.

  One-time setup in Audio MIDI Setup (we'll open it for you):

  1. Click the [+] button at the bottom-left → "Create Multi-Output Device"
  2. Rename it to:           Speakers + BlackHole
  3. In the right panel, check both:
       ☑ MacBook Pro Speakers  (or your preferred output)
       ☑ BlackHole 2ch
  4. Tick "Drift Correction" on the BlackHole 2ch row.
  5. CLOSE Audio MIDI Setup.

  run.sh auto-selects "Speakers + BlackHole" as Output before each
  recording and restores your previous device when you Ctrl+C, so you
  don't have to flip it manually.

  Re-run ./setup_audio.sh to verify. Opening Audio MIDI Setup now...
INSTR
    open -a "Audio MIDI Setup"
    exit 1
fi

# ---- 5. Sanity-check Python sees the mic AND BlackHole ----
print_section "Verifying Python can see mic + BlackHole"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
uv run --project "$SCRIPT_DIR/transcriber" python -c "
import sys, sounddevice as sd
devs = sd.query_devices()
mic = next((d for d in devs if d['name'] == 'MacBook Pro Microphone' and d['max_input_channels'] > 0), None)
bh  = next((d for d in devs if d['name'] == 'BlackHole 2ch' and d['max_input_channels'] > 0), None)
if not mic:
    print('✗ MacBook Pro Microphone not visible. Restart your terminal and re-run.')
    sys.exit(1)
print(f\"✓ Mic visible: {mic['name']} ({mic['max_input_channels']} ch in)\")
if not bh:
    print('✗ BlackHole 2ch not visible — reboot if you just installed it.')
    sys.exit(1)
print(f\"✓ BlackHole visible: {bh['name']} ({bh['max_input_channels']} ch in)\")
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
