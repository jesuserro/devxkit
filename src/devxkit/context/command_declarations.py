"""Load and validate `[commands]` declarations from `.project.toml`."""

from __future__ import annotations

from typing import Any

from .command_validation import normalize_command, validate_command
from .models import EMPTY_COMMAND_DECLARATIONS, CommandDeclarations


def _string_list(
    payload: dict[str, Any],
    name: str,
    warnings: list[str],
) -> tuple[str, ...]:
    value = payload.get(name)
    if value is None:
        return ()
    if not isinstance(value, list):
        warnings.append(f"Invalid [commands].{name}; entries were ignored")
        return ()
    entries: list[str] = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            entries.append(item)
            continue
        warnings.append(f"Invalid [commands].{name}[{index}]; entry skipped")
    return tuple(entries)


def load_command_declarations(
    payload: dict[str, Any],
    warnings: list[str],
) -> CommandDeclarations:
    """Parse optional `[commands]` without executing declared commands."""
    commands_payload = payload.get("commands")
    if commands_payload is None:
        return EMPTY_COMMAND_DECLARATIONS
    if not isinstance(commands_payload, dict):
        warnings.append("Invalid [commands] table; command declarations ignored")
        return EMPTY_COMMAND_DECLARATIONS

    human_only_raw = _string_list(commands_payload, "human_only", warnings)
    safe_raw = _string_list(commands_payload, "safe", warnings)
    notes_raw = _string_list(commands_payload, "notes", warnings)

    rejected: list[tuple[str, str]] = []
    human_only_accepted: list[str] = []
    human_only_seen: set[str] = set()

    for raw in human_only_raw:
        normalized = normalize_command(raw)
        if normalized is None:
            rejected.append((raw.strip() or raw, "empty_command"))
            continue
        if normalized in human_only_seen:
            continue
        accepted, reason = validate_command(normalized, mode="human_only")
        if accepted is not None:
            human_only_seen.add(accepted)
            human_only_accepted.append(accepted)
            continue
        rejected.append((normalized, reason or "unknown_command_form"))

    safe_accepted: list[str] = []
    safe_seen: set[str] = set()
    for raw in safe_raw:
        normalized = normalize_command(raw)
        if normalized is None:
            rejected.append((raw.strip() or raw, "empty_command"))
            continue
        if normalized in human_only_seen:
            rejected.append((normalized, "duplicate_human_only"))
            continue
        if normalized in safe_seen:
            continue
        accepted, reason = validate_command(normalized, mode="safe")
        if accepted is not None:
            safe_seen.add(accepted)
            safe_accepted.append(accepted)
            continue
        rejected.append((normalized, reason or "unknown_command_form"))

    declaration_warnings = tuple(
        warning for warning in warnings if warning.startswith("Invalid [commands]")
    )
    if rejected:
        warnings.append(
            f"Rejected {len(rejected)} command declaration(s); see commands.md for details"
        )

    return CommandDeclarations(
        safe=tuple(sorted(safe_accepted)),
        human_only=tuple(sorted(human_only_accepted)),
        rejected=tuple(sorted(rejected)),
        notes=tuple(note.strip() for note in notes_raw if note.strip()),
        warnings=declaration_warnings,
    )
