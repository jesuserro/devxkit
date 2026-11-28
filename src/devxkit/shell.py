"""Small subprocess helpers with no shell interpolation."""

import subprocess
from collections.abc import Sequence
from pathlib import Path


def run_command(argv: Sequence[str], *, cwd: Path | None = None) -> int:
    """Run explicit argv with inherited streams and return the child exit code."""
    completed = subprocess.run(list(argv), cwd=cwd, check=False, shell=False)
    return completed.returncode
