"""Read-only, deterministic and bounded project tree inspection."""

from dataclasses import dataclass
from pathlib import Path

from .models import (
    DEFAULT_STRUCTURE_COLLAPSED_DIRS,
    DEFAULT_STRUCTURE_EXCLUDE,
    DEFAULT_STRUCTURE_MAX_DEPTH,
    DEFAULT_STRUCTURE_MAX_ENTRIES,
)
from .pack_stability import agents_dir_contains_only_generated_context

COLLAPSED_DIR_SUFFIX = "  # collapsed; contents omitted from structure budget"


@dataclass(frozen=True, slots=True)
class StructureInspection:
    rendered: str
    truncated: bool
    entry_count: int


def _normalize_relative_path(relative: str) -> str:
    return relative.strip("/").rstrip("/")


def inspect_structure(root: Path, output_dir: Path) -> str:
    """Render with safe defaults, preserving the BUILD 5 string interface."""
    return inspect_structure_result(root, output_dir).rendered


def inspect_structure_result(
    root: Path,
    output_dir: Path,
    *,
    max_depth: int = DEFAULT_STRUCTURE_MAX_DEPTH,
    max_entries: int = DEFAULT_STRUCTURE_MAX_ENTRIES,
    exclude: tuple[str, ...] = DEFAULT_STRUCTURE_EXCLUDE,
    collapsed_dirs: tuple[str, ...] = DEFAULT_STRUCTURE_COLLAPSED_DIRS,
) -> StructureInspection:
    """Render bounded paths without following symlinked directories."""
    paths: list[str] = []
    truncated = False
    entry_limit_reached = False
    excluded = {item.rstrip("/") for item in exclude}
    collapsed = {_normalize_relative_path(item) for item in collapsed_dirs}

    def walk(directory: Path, depth: int) -> None:
        nonlocal entry_limit_reached, truncated
        for entry in sorted(directory.iterdir(), key=lambda item: item.name.casefold()):
            if entry_limit_reached:
                return
            known_context_dirs = (
                output_dir,
                root / ".agent" / "context",
                root / ".agents" / "context",
            )
            relative = entry.relative_to(root).as_posix()
            if entry in known_context_dirs or relative in excluded or entry.name in excluded:
                continue
            if (
                entry.is_dir()
                and entry.name == ".agents"
                and agents_dir_contains_only_generated_context(root, output_dir)
            ):
                continue
            if len(paths) >= max_entries:
                truncated = True
                entry_limit_reached = True
                return
            if entry.is_symlink() or entry.is_file():
                paths.append(relative)
            elif entry.is_dir():
                normalized = _normalize_relative_path(relative)
                if normalized in collapsed:
                    paths.append(f"{relative}/{COLLAPSED_DIR_SUFFIX}")
                    continue
                paths.append(f"{relative}/")
                entry_depth = depth + 1
                if entry_depth < max_depth:
                    walk(entry, entry_depth)
                elif any(entry.iterdir()):
                    truncated = True

    walk(root, 0)
    body = "\n".join(paths) if paths else "(empty repository)"
    status = "truncated" if truncated else "complete"
    collapsed_note = (
        f"- Collapsed directories: {', '.join(f'`{item}/`' for item in sorted(collapsed))}\n"
        if collapsed
        else ""
    )
    rendered = (
        "# Repository Structure\n\n"
        f"- Maximum depth: {max_depth}\n"
        f"- Maximum entries: {max_entries}\n"
        f"- Entries shown: {len(paths)}\n"
        f"- Status: {status}\n"
        f"{collapsed_note}\n"
        f"```text\n{body}\n```\n"
    )
    return StructureInspection(rendered, truncated, len(paths))
