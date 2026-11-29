"""Typed event model. Event identity is deterministic; nothing is guessed.

An event is one observation: ``source`` saw ``identity`` in ``repo`` reach
``state``, with exact structured ``evidence``. The event ID is a pure function
of those four components, so replaying the same source data always dedupes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

EVENTS_SCHEMA_VERSION = 1
EVENTS_GENERATOR = "devxkit event"

SOURCE_GITHUB_ACTIONS = "github-actions"
SOURCE_TASK_INVENTORY = "task-inventory"
SOURCE_LOCAL_CI = "local-ci"
SOURCE_WORKER_RECEIPTS = "worker-receipts"
ALL_SOURCES = (
    SOURCE_GITHUB_ACTIONS,
    SOURCE_TASK_INVENTORY,
    SOURCE_LOCAL_CI,
    SOURCE_WORKER_RECEIPTS,
)

CLAIM = (
    "Private durable event ledger for this worktree only. Events carry exact "
    "source evidence and are historical observations, not live readiness. The "
    "built-in handler records outcomes (worker receipts stay self-reports) and "
    "never merges, launches or publishes anything."
)


def event_id_for(source: str, repo: str, identity: str, state: str) -> str:
    """Stable deterministic event ID from source/repo/identity/state (no time)."""
    raw = "\x1f".join((source, repo, identity, state))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class Event:
    """One normalized observation with exact evidence."""

    source: str
    repo: str  # lower-case scope identity (owner/repo, local:<repo-key>, ...)
    identity: str  # stable per-source identity; never a timestamp
    state: str  # normalized meaningful state (completion is always explicit)
    title: str | None
    evidence: dict[str, Any]

    @property
    def event_id(self) -> str:
        return event_id_for(self.source, self.repo, self.identity, self.state)


@dataclass(slots=True)
class SourceOutcome:
    """What one bounded source read produced during one poll."""

    source: str
    repo: str | None  # scope label (owner/repo, local:<repo-key> or None)
    outcome: str  # "ok" | "error"; errors are explicit, never silent
    observed: int = 0
    non_terminal: int = 0
    malformed: int = 0
    events: list[Event] = field(default_factory=list)
    detail: str | None = None
    problems: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class EventRow:
    """A ledger row as re-read inside a processing transaction."""

    event_id: str
    source: str
    repo: str
    identity: str
    state: str
    title: str | None
    evidence: dict[str, Any]
    status: str
    attempts: int
    error: str | None
