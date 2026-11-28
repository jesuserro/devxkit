"""Result types shared by dotfiles diagnostics."""

from dataclasses import dataclass
from enum import StrEnum


class CheckState(StrEnum):
    """Stable states emitted by a dotfiles check."""

    OK = "OK"
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True)
class CheckResult:
    """One non-secret diagnostic result."""

    name: str
    message: str
    state: CheckState
    detail: str | None = None
