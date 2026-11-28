"""Static validation for `.project.toml` command declarations."""

from __future__ import annotations

import re
import shlex
from typing import Literal

from .command_detection import RISKY_TARGET_DENYLIST, filter_simple_make_targets

ValidationMode = Literal["safe", "human_only"]

SHELL_METACHARACTERS = ("&&", ";", "|", "`", "$(", "<", ">", "\n")
FORBIDDEN_PREFIXES = (
    "bash -c",
    "chezmoi",
    "chmod",
    "chown",
    "curl",
    "docker compose",
    "docker",
    "git",
    "rm",
    "sh -c",
    "sops",
    "sudo",
    "wget",
)
FORBIDDEN_PATH_TOKENS = (
    ".env",
    "age/keys",
    "keys.txt",
    "secrets.sops",
)
ALLOWED_SAFE_COMMANDS: frozenset[str] = frozenset(
    {
        "bun test",
        "devxkit context build --dry-run",
        "mypy",
        "npm test",
        "pnpm test",
        "pytest",
        "pytest -q",
        "python -m pytest",
        "python -m pytest -q",
        "ruff check",
        "ruff check .",
        "uv run mypy",
        "uv run pytest",
        "uv run pytest -q",
        "uv run ruff check",
    }
)
WHITESPACE_RE = re.compile(r"\s+")


def normalize_command(command: str) -> str | None:
    """Strip and collapse whitespace; return None for empty commands."""
    normalized = WHITESPACE_RE.sub(" ", command.strip())
    return normalized or None


def _contains_shell_metacharacter(command: str) -> bool:
    if "$" in command:
        return True
    return any(token in command for token in SHELL_METACHARACTERS)


def _contains_forbidden_path_token(command: str) -> bool:
    lowered = command.lower()
    return any(token in lowered for token in FORBIDDEN_PATH_TOKENS)


def _matches_forbidden_prefix(command: str) -> bool:
    lowered = command.lower()
    return any(
        lowered == prefix or lowered.startswith(f"{prefix} ") for prefix in FORBIDDEN_PREFIXES
    )


def _parse_tokens(command: str) -> tuple[tuple[str, ...] | None, str | None]:
    if _contains_shell_metacharacter(command):
        return None, "shell_metacharacter"
    if _contains_forbidden_path_token(command):
        return None, "forbidden_path_token"
    if _matches_forbidden_prefix(command):
        return None, "forbidden_prefix"
    try:
        tokens = tuple(shlex.split(command))
    except ValueError:
        return None, "invalid_syntax"
    if not tokens:
        return None, "empty_command"
    return tokens, None


def _validate_make_command(
    tokens: tuple[str, ...],
    *,
    mode: ValidationMode,
) -> str | None:
    if len(tokens) != 2 or tokens[0] != "make":
        return "unknown_command_form"
    target = tokens[1]
    simple_targets = filter_simple_make_targets((target,))
    if not simple_targets or simple_targets[0] != target:
        return "unknown_command_form"
    if mode == "safe" and target in RISKY_TARGET_DENYLIST:
        return "global_denylist"
    return None


def validate_command(command: str, *, mode: ValidationMode) -> tuple[str | None, str | None]:
    """Return `(accepted_command, reason_code)`; one of the tuple entries is always set."""
    normalized = normalize_command(command)
    if normalized is None:
        return None, "empty_command"

    tokens, reason = _parse_tokens(normalized)
    if reason is not None:
        return None, reason
    assert tokens is not None

    if tokens[0] == "make":
        make_reason = _validate_make_command(tokens, mode=mode)
        if make_reason is not None:
            return None, make_reason
        return normalized, None

    if mode == "safe" and normalized in ALLOWED_SAFE_COMMANDS:
        return normalized, None

    return None, "unknown_command_form"
