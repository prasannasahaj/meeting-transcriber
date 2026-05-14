#!/usr/bin/env bash
# Toggle macOS Sound Output between your normal speakers and the
# "Speakers + BlackHole" multi-output device used for capture.
#
# Why this exists:
#   BlackHole works by routing macOS's system audio through a virtual
#   loopback. To capture meeting audio we need "Speakers + BlackHole"
#   selected as Output, but leaving it that way the rest of the time
#   means every notification ding, Spotify track, and YouTube clip also
#   loops through BlackHole — annoying and ocassionally causes audio
#   weirdness (level mismatch, drift). So this script flips Output to
#   the capture device just for the duration of a recording, and
#   restores your previous device when you stop.
#
# Usage:
#   ./record-mode.sh on    # remember current device, switch to capture device
#   ./record-mode.sh off   # restore the previous device
#   ./record-mode.sh status

set -uo pipefail

# The multi-output device to switch to while recording. Override via
# $MEETING_CAPTURE_OUTPUT if your Audio MIDI Setup uses a different name.
# We also try common alternatives if the configured one doesn't exist.
CAPTURE_DEVICE="${MEETING_CAPTURE_OUTPUT:-Speakers + BlackHole}"
CAPTURE_DEVICE_FALLBACKS=("Speakers + BlackHole" "Headset + BH" "Headset + BlackHole" "Multi-Output Device")
STATE_DIR="$HOME/.config/meeting-transcriber"
STATE_FILE="$STATE_DIR/previous_output_device"

if ! command -v SwitchAudioSource >/dev/null 2>&1; then
    echo "Error: SwitchAudioSource not found." >&2
    echo "       Install via: brew install switchaudio-osx" >&2
    exit 1
fi

current_output() {
    SwitchAudioSource -t output -c
}

set_output() {
    SwitchAudioSource -t output -s "$1" >/dev/null
}

# Find the first existing capture device — env-var-configured one first,
# then the well-known fallbacks. Echoes the name, or empty if none exist.
resolve_capture_device() {
    local available
    available=$(SwitchAudioSource -a -t output 2>/dev/null)
    local candidate
    for candidate in "$CAPTURE_DEVICE" "${CAPTURE_DEVICE_FALLBACKS[@]}"; do
        if echo "$available" | grep -Fxq "$candidate"; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

cmd="${1:-status}"

case "$cmd" in
    on)
        mkdir -p "$STATE_DIR"
        # Resolve the capture device against what's actually available.
        target=$(resolve_capture_device || true)
        if [ -z "$target" ]; then
            echo "Error: no capture multi-output device found." >&2
            echo "       Looked for: $CAPTURE_DEVICE${CAPTURE_DEVICE_FALLBACKS[*]/#/, }" >&2
            echo "       Either create one in Audio MIDI Setup, or set" >&2
            echo "       MEETING_CAPTURE_OUTPUT='Your Device Name' before running." >&2
            exit 1
        fi
        current=$(current_output)
        if [ "$current" = "$target" ]; then
            echo "Already on $target. Nothing to do."
            exit 0
        fi
        # Save the device we're about to override so 'off' can restore it.
        echo "$current" > "$STATE_FILE"
        if set_output "$target"; then
            echo "Output: $current → $target"
        else
            echo "Error: failed to switch output to '$target'." >&2
            rm -f "$STATE_FILE"
            exit 1
        fi
        ;;

    off)
        if [ ! -f "$STATE_FILE" ]; then
            echo "No previous output device saved. Skipping restore."
            exit 0
        fi
        previous=$(cat "$STATE_FILE")
        current=$(current_output)
        if [ "$current" = "$previous" ]; then
            rm -f "$STATE_FILE"
            echo "Output is already $previous. Nothing to do."
            exit 0
        fi
        if set_output "$previous"; then
            echo "Output: $current → $previous"
        else
            echo "Warning: failed to restore '$previous'. Current output: $current" >&2
        fi
        rm -f "$STATE_FILE"
        ;;

    status)
        echo "Current output: $(current_output)"
        if [ -f "$STATE_FILE" ]; then
            echo "Previous output (saved): $(cat "$STATE_FILE")"
            echo "Recording mode: ON"
        else
            echo "Recording mode: OFF"
        fi
        ;;

    *)
        echo "Usage: $0 {on|off|status}" >&2
        exit 1
        ;;
esac
