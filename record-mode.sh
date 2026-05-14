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

CAPTURE_DEVICE="Speakers + BlackHole"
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

cmd="${1:-status}"

case "$cmd" in
    on)
        mkdir -p "$STATE_DIR"
        current=$(current_output)
        if [ "$current" = "$CAPTURE_DEVICE" ]; then
            echo "Already on $CAPTURE_DEVICE. Nothing to do."
            exit 0
        fi
        # Save the device we're about to override so 'off' can restore it.
        echo "$current" > "$STATE_FILE"
        if set_output "$CAPTURE_DEVICE"; then
            echo "Output: $current → $CAPTURE_DEVICE"
        else
            echo "Error: failed to switch output to '$CAPTURE_DEVICE'." >&2
            echo "       Run ./setup_audio.sh first to create it." >&2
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
