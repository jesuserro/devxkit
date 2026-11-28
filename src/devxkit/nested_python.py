"""Bounded discovery of nested Python/uv project contracts.

Read-only: never mutates files or installs tools. Discovery is depth-capped and
skips vendor/generated/cache trees plus common example/fixture path segments.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Directory names skipped entirely while walking (vendor / generated / caches).
_IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".gitnexus",
        ".agents",
        ".claude",
        ".codex",
        ".cursor",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".serena",
        ".tox",
        ".venv",
        ".opencode",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "vendor",
        "site-packages",
        ".uv",
        ".nox",
        "htmlcov",
        "coverage",
    }
)

# Path segments that mark example/fixture trees (not first-class project tooling).
_FALSE_POSITIVE_SEGMENTS = frozenset(
    {
        "examples",
        "example",
        "fixtures",
        "fixture",
        "testdata",
        "test_data",
        "samples",
        "sample",
        "demos",
        "demo",
        "third_party",
        "third-party",
    }
)

_MAX_DEPTH = 4
_MAX_PROJECTS = 32
_MAX_DIRS_VISITED = 2_000

_MARKER_PYPROJECT = "pyproject.toml"
_MARKER_UV_LOCK = "uv.lock"
_MARKER_PYTHON_VERSION = ".python-version"


@dataclass(frozen=True, slots=True)
class NestedPythonProject:
    """A nested Python/uv contract discovered under a mixed repository root."""

    path: str
    markers: tuple[str, ...]
    has_uv: bool
    python_version: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "markers": list(self.markers),
            "has_uv": self.has_uv,
            "python_version": self.python_version,
        }


def _relative_posix(root: Path, current: Path) -> str:
    return current.relative_to(root).as_posix()


def _path_has_false_positive_segment(relative: str) -> bool:
    if not relative or relative == ".":
        return False
    return any(part in _FALSE_POSITIVE_SEGMENTS for part in relative.split("/"))


def _read_python_version(project_dir: Path) -> str | None:
    path = project_dir / _MARKER_PYTHON_VERSION
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not raw:
        return None
    first = raw.splitlines()[0].strip()
    return first or None


def _pyproject_has_tool_uv(project_dir: Path) -> bool:
    path = project_dir / _MARKER_PYPROJECT
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    if not isinstance(payload, dict):
        return False
    tool = payload.get("tool")
    return isinstance(tool, dict) and isinstance(tool.get("uv"), dict)


def _is_first_class_nested_contract(project_dir: Path) -> bool:
    """Require pyproject.toml plus a durable uv/Python ownership signal."""
    if not (project_dir / _MARKER_PYPROJECT).is_file():
        return False
    if (project_dir / _MARKER_UV_LOCK).is_file():
        return True
    if (project_dir / _MARKER_PYTHON_VERSION).is_file():
        return True
    return _pyproject_has_tool_uv(project_dir)


def _collect_markers(project_dir: Path) -> tuple[str, ...]:
    markers: list[str] = []
    if (project_dir / _MARKER_PYPROJECT).is_file():
        markers.append(_MARKER_PYPROJECT)
    if (project_dir / _MARKER_UV_LOCK).is_file():
        markers.append(_MARKER_UV_LOCK)
    if (project_dir / _MARKER_PYTHON_VERSION).is_file():
        markers.append(_MARKER_PYTHON_VERSION)
    if _pyproject_has_tool_uv(project_dir) and _MARKER_UV_LOCK not in markers:
        markers.append("[tool.uv]")
    return tuple(markers)


def _build_project(root: Path, project_dir: Path) -> NestedPythonProject:
    relative = _relative_posix(root, project_dir)
    markers = _collect_markers(project_dir)
    has_uv = _MARKER_UV_LOCK in markers or "[tool.uv]" in markers
    return NestedPythonProject(
        path=relative,
        markers=markers,
        has_uv=has_uv,
        python_version=_read_python_version(project_dir),
    )


def discover_nested_python_projects(root: Path) -> tuple[NestedPythonProject, ...]:
    """Discover first-class nested Python/uv projects under ``root``.

    Bounds:
    - max depth ``_MAX_DEPTH`` from the repository root
    - max ``_MAX_PROJECTS`` results
    - max ``_MAX_DIRS_VISITED`` directories examined
    - skip ignored vendor/generated/cache directory names
    - skip common example/fixture path segments
    - stop descending into a directory once a nested project is accepted
    """
    if not root.is_dir():
        return ()

    found: list[NestedPythonProject] = []
    dirs_visited = 0

    for current_str, dir_names, file_names in os.walk(root, followlinks=False):
        current = Path(current_str)
        try:
            relative = _relative_posix(root, current)
        except ValueError:
            dir_names[:] = []
            continue

        depth = 0 if relative in {"", "."} else relative.count("/") + 1
        dirs_visited += 1
        if dirs_visited > _MAX_DIRS_VISITED:
            dir_names[:] = []
            break

        dir_names[:] = sorted(
            name
            for name in dir_names
            if name not in _IGNORED_DIR_NAMES
            and name not in _FALSE_POSITIVE_SEGMENTS
            and depth < _MAX_DEPTH
        )

        if depth == 0:
            continue
        if _path_has_false_positive_segment(relative):
            dir_names[:] = []
            continue
        if _MARKER_PYPROJECT not in file_names:
            continue
        if not _is_first_class_nested_contract(current):
            # Still stop descending: a non-first-class pyproject owns this subtree.
            dir_names[:] = []
            continue

        found.append(_build_project(root, current))
        dir_names[:] = []
        if len(found) >= _MAX_PROJECTS:
            break

    return tuple(sorted(found, key=lambda item: item.path))


def iter_nested_python_project_dicts(root: Path) -> Iterator[dict[str, Any]]:
    for project in discover_nested_python_projects(root):
        yield project.to_dict()
