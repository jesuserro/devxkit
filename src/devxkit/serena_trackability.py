"""Read-only Git trackability checks for the versioned Serena contract."""

from __future__ import annotations

import subprocess
from pathlib import Path

SERENA_CONTRACT_PATH = ".serena/project.yml"
_GIT_TIMEOUT_SECONDS = 5


def _run_git(
    root: Path, *args: str, input_text: str | None = None
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=False,
            capture_output=True,
            input=input_text,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def serena_contract_ignore_source(root: Path) -> str | None:
    """Return Git's source, line, and pattern when an untracked contract is ignored."""
    if not (root / SERENA_CONTRACT_PATH).is_file():
        return None

    worktree = _run_git(root, "rev-parse", "--is-inside-work-tree")
    if worktree is None or worktree.returncode != 0 or worktree.stdout.strip() != "true":
        return None

    tracked = _run_git(root, "ls-files", "--error-unmatch", "--", SERENA_CONTRACT_PATH)
    if tracked is None or tracked.returncode == 0:
        return None

    ignored = _run_git(
        root,
        "check-ignore",
        "-v",
        "-z",
        "--stdin",
        input_text=f"{SERENA_CONTRACT_PATH}\0",
    )
    if ignored is None or ignored.returncode != 0:
        return None

    fields = ignored.stdout.split("\0")
    if len(fields) < 4 or not all(fields[:3]):
        return None
    source, line_number, pattern = fields[:3]
    return f"{source}:{line_number}:{pattern}"
