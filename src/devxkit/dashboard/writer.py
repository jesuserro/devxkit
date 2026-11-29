"""Owner-only atomic output for the private dashboard HTML.

The dashboard file is private by construction: it is created with mode 0o600,
written through a fresh temporary file in the destination directory and moved
into place with one atomic rename. Symlinked targets and non-regular files are
refused rather than written through, and a path that traverses a symlinked
directory is refused as an unsafe target.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any

OWNER_ONLY_MODE = 0o600


class OutputError(ValueError):
    """The requested output target is unsafe or unwritable (usage error, exit 2)."""


def default_output_path() -> Path:
    """Default private location: the DevXKit XDG state directory."""
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local" / "state"
    return base / "devxkit" / "dashboard.html"


def _absolute_unresolved(path: Path) -> Path:
    """Absolute path without resolving symlinks; the caller refuses those."""
    target = path.expanduser()
    return target if target.is_absolute() else Path.cwd() / target


def _refuse_symlinked_components(path: Path) -> None:
    """Refuse a path whose existing components are symlinks (unsafe target)."""
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except OSError:
            continue  # not created yet; mkdir will make a real directory
        if stat.S_ISLNK(info.st_mode):
            raise OutputError(f"refusing unsafe output target: {parent} is a symlink")


def _refuse_target(path: Path) -> None:
    try:
        info = path.lstat()
    except OSError:
        return  # nothing there yet; the atomic rename creates a regular file
    if stat.S_ISLNK(info.st_mode):
        raise OutputError(f"refusing to write through a symlink: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise OutputError(f"refusing unsafe output target: {path} is not a regular file")


def write_owner_only(path: Path, text: str) -> dict[str, Any]:
    """Write ``text`` to ``path`` atomically with owner-only permissions.

    Returns ``{"path": str, "bytes": n}``. Raises :class:`OutputError` for a
    symlink, a non-regular target or an unwritable directory.
    """
    target = _absolute_unresolved(path)
    _refuse_symlinked_components(target)
    _refuse_target(target)
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise OutputError(f"cannot create output directory {parent}: {error}") from None
    if not parent.is_dir():
        raise OutputError(f"output directory is not a directory: {parent}")

    payload = text.encode("utf-8")
    temp_name: str | None = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".dashboard.", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fchmod(stream.fileno(), OWNER_ONLY_MODE)
                os.fsync(stream.fileno())
            Path(temp_name).replace(target)
            temp_name = None
        finally:
            if temp_name is not None:
                Path(temp_name).unlink(missing_ok=True)
    except OSError as error:
        raise OutputError(f"cannot write {target}: {error}") from None
    return {"path": str(target), "bytes": len(payload)}


__all__ = ["OWNER_ONLY_MODE", "OutputError", "default_output_path", "write_owner_only"]
