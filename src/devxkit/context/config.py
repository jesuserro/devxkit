"""Optional `.project.toml` context configuration."""

import tomllib
from pathlib import Path
from typing import Any

from .command_declarations import load_command_declarations
from .models import (
    DEFAULT_CONTEXT_OUTPUT_DIR,
    DEFAULT_STRUCTURE_COLLAPSED_DIRS,
    DEFAULT_STRUCTURE_EXCLUDE,
    DEFAULT_STRUCTURE_MAX_DEPTH,
    DEFAULT_STRUCTURE_MAX_ENTRIES,
    ContextConfig,
)

PROJECT_MARKERS = ("pyproject.toml", "Makefile", "README.md", "tests")
CONTEXT_FLAGS = (
    "include_structure",
    "include_db",
    "include_python",
    "include_tests",
    "include_make",
    "include_config",
    "include_fastapi",
    "include_docker",
)


class ContextConfigError(RuntimeError):
    """Raised for an invalid context configuration without exposing values."""


def discover_project_root(start: Path) -> Path:
    """Find a repository/config root, falling back to the nearest project marker."""
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent

    resolved_start = current
    marker_root: Path | None = None
    explicit_root: Path | None = None

    while True:
        if explicit_root is None and (
            (current / ".project.toml").is_file() or (current / ".git").exists()
        ):
            explicit_root = current
        if marker_root is None and any((current / marker).exists() for marker in PROJECT_MARKERS):
            marker_root = current
        if current.parent == current:
            break
        current = current.parent

    if explicit_root and marker_root and marker_root != explicit_root:
        try:
            marker_root.relative_to(explicit_root)
            return marker_root
        except ValueError:
            pass

    return explicit_root or marker_root or resolved_start


def _context_flag(payload: dict[str, Any], name: str, warnings: list[str]) -> bool:
    value = payload.get(name, True)
    if isinstance(value, bool):
        return value
    warnings.append(f"Invalid [context].{name}; default true was used")
    return True


def _positive_integer(
    payload: dict[str, Any],
    name: str,
    default: int,
    warnings: list[str],
) -> int:
    value = payload.get(name, default)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    warnings.append(f"Invalid [context.structure].{name}; default {default} was used")
    return default


def _structure_exclude(payload: dict[str, Any], warnings: list[str]) -> tuple[str, ...]:
    value = payload.get("exclude", list(DEFAULT_STRUCTURE_EXCLUDE))
    if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
        return tuple(sorted({item.strip().rstrip("/") for item in value}))
    warnings.append("Invalid [context.structure].exclude; default exclusions were used")
    return DEFAULT_STRUCTURE_EXCLUDE


def _structure_collapsed_dirs(payload: dict[str, Any], warnings: list[str]) -> tuple[str, ...]:
    value = payload.get("collapsed_dirs", list(DEFAULT_STRUCTURE_COLLAPSED_DIRS))
    if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
        return tuple(sorted({item.strip().strip("/").rstrip("/") for item in value}))
    warnings.append("Invalid [context.structure].collapsed_dirs; default collapsed dirs were used")
    return DEFAULT_STRUCTURE_COLLAPSED_DIRS


def load_context_config(start: Path) -> ContextConfig:
    """Load context settings without requiring `.project.toml`."""
    root = discover_project_root(start)
    config_path = root / ".project.toml"
    payload: dict[str, Any] = {}
    if config_path.is_file():
        try:
            with config_path.open("rb") as handle:
                payload = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise ContextConfigError(f"unable to read valid TOML from {config_path}") from error

    warnings: list[str] = []
    context_payload = payload.get("context", {})
    if not isinstance(context_payload, dict):
        warnings.append("Invalid [context] table; defaults were used")
        context_payload = {}
    flags = {name: _context_flag(context_payload, name, warnings) for name in CONTEXT_FLAGS}

    structure_payload = context_payload.get("structure", {})
    if not isinstance(structure_payload, dict):
        warnings.append("Invalid [context.structure] table; defaults were used")
        structure_payload = {}
    max_depth = _positive_integer(
        structure_payload,
        "max_depth",
        DEFAULT_STRUCTURE_MAX_DEPTH,
        warnings,
    )
    max_entries = _positive_integer(
        structure_payload,
        "max_entries",
        DEFAULT_STRUCTURE_MAX_ENTRIES,
        warnings,
    )
    structure_exclude = _structure_exclude(structure_payload, warnings)
    structure_collapsed_dirs = _structure_collapsed_dirs(structure_payload, warnings)

    output_value = context_payload.get("output_dir", DEFAULT_CONTEXT_OUTPUT_DIR)
    if not isinstance(output_value, str) or not output_value.strip():
        warnings.append(
            f"Invalid [context].output_dir; default {DEFAULT_CONTEXT_OUTPUT_DIR} was used"
        )
        output_value = DEFAULT_CONTEXT_OUTPUT_DIR
    output_dir = Path(output_value).expanduser()
    if not output_dir.is_absolute():
        output_dir = root / output_dir
    output_dir = output_dir.resolve()
    try:
        output_dir.relative_to(root)
    except ValueError:
        warnings.append("Invalid [context].output_dir outside project; default was used")
        output_dir = (root / DEFAULT_CONTEXT_OUTPUT_DIR).resolve()
    if output_dir == root:
        warnings.append("Invalid [context].output_dir at project root; default was used")
        output_dir = (root / DEFAULT_CONTEXT_OUTPUT_DIR).resolve()

    project_payload = payload.get("project", {})
    project_name = project_payload.get("name") if isinstance(project_payload, dict) else None
    if not isinstance(project_name, str) or not project_name.strip():
        project_name = root.name

    command_declarations = load_command_declarations(payload, warnings)

    return ContextConfig(
        project_root=root,
        project_config=config_path if config_path.is_file() else None,
        project_name=project_name,
        output_dir=output_dir,
        structure_max_depth=max_depth,
        structure_max_entries=max_entries,
        structure_exclude=structure_exclude,
        structure_collapsed_dirs=structure_collapsed_dirs,
        has_db_config=isinstance(payload.get("db"), dict),
        warnings=tuple(warnings),
        command_declarations=command_declarations,
        **flags,
    )
