"""Clipboard readers for agent slice handoffs."""

import shutil
import subprocess


class ClipboardError(RuntimeError):
    """Raised when no supported clipboard backend can be read."""


def read_clipboard() -> str:
    """Read clipboard text using the first available local backend."""
    candidates = (
        ("powershell.exe", ["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard"]),
        ("wl-paste", ["wl-paste"]),
        ("xclip", ["xclip", "-selection", "clipboard", "-o"]),
        ("xsel", ["xsel", "--clipboard", "--output"]),
    )
    for executable, argv in candidates:
        if shutil.which(executable) is None:
            continue
        completed = subprocess.run(argv, check=False, shell=False, text=True, capture_output=True)
        if completed.returncode == 0 and completed.stdout.strip():
            return completed.stdout
    raise ClipboardError("unable to read clipboard; use --handoff handoff.md or pipe with --body -")
