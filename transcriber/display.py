import sys
from datetime import datetime, timedelta

from config import SPEAKER_LABELS

# ANSI color codes for speaker differentiation
SPEAKER_COLORS = [
    "\033[36m",  # Cyan
    "\033[33m",  # Yellow
    "\033[32m",  # Green
    "\033[35m",  # Magenta
]


class Display:
    """Handles terminal output and markdown file writing for transcriptions."""

    BOLD = "\033[1m"
    RESET = "\033[0m"

    def __init__(self, output_path: str | None = None, meeting_name: str = "Meeting"):
        self._output_path = output_path
        self._file = None
        self._meeting_name = meeting_name
        self._start_time = datetime.now()

        if output_path:
            self._file = open(output_path, "w", encoding="utf-8")
            self._file.write(f"# {meeting_name}\n\n")
            self._file.write(f"**Date:** {self._start_time.strftime('%Y-%m-%d %H:%M')}\n\n")
            self._file.write("---\n\n")
            self._file.flush()

    def show(self, text: str, offset_seconds: float = 0, speaker: int | None = None):
        """Display a transcription chunk with timestamp and optional speaker label."""
        timestamp = self._format_timestamp(offset_seconds)

        if speaker is not None:
            label = SPEAKER_LABELS[speaker] if speaker < len(SPEAKER_LABELS) else f"Speaker {speaker + 1}"
            color = SPEAKER_COLORS[speaker % len(SPEAKER_COLORS)]
            # Terminal: colored speaker label
            print(f"{self.BOLD}[{timestamp}]{self.RESET} {color}{label}:{self.RESET} {text}", flush=True)
            # File: markdown with speaker label
            if self._file:
                self._file.write(f"**[{timestamp}] {label}:** {text}\n\n")
                self._file.flush()
        else:
            # No speaker — plain output
            print(f"{self.BOLD}[{timestamp}]{self.RESET} {text}", flush=True)
            if self._file:
                self._file.write(f"**[{timestamp}]** {text}\n\n")
                self._file.flush()

    def status(self, message: str):
        """Print a status message to stderr (doesn't go to transcript)."""
        print(f"  {message}", file=sys.stderr, flush=True)

    def close(self):
        """Close the output file and print final message."""
        if self._file:
            self._file.write("\n---\n\n")
            elapsed = datetime.now() - self._start_time
            minutes = int(elapsed.total_seconds() // 60)
            self._file.write(f"*Duration: {minutes} minutes*\n")
            self._file.flush()
            self._file.close()
            self._file = None

    def _format_timestamp(self, offset_seconds: float) -> str:
        """Format elapsed time as HH:MM:SS."""
        td = timedelta(seconds=int(offset_seconds))
        total_seconds = int(td.total_seconds())
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
