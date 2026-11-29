"""Typed task-inventory model. GitHub stays the only authority; nothing is cached."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

SCHEMA_VERSION = 1
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.-]{1,100}$")

Readiness = Literal["ready", "blocked", "unknown", "closed"]
DepState = Literal["open", "closed", "unknown"]


def make_ref(repo: str, number: int) -> str:
    """Stable cross-repo reference ``owner/repo#number`` (lower-cased repo)."""
    return f"{repo.lower()}#{number}"


@dataclass(frozen=True, slots=True)
class Milestone:
    number: int
    title: str
    state: str


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """One native ``blocked_by`` edge as reported by GitHub for a task."""

    ref: str
    state: DepState


@dataclass(frozen=True, slots=True)
class PullRequest:
    ref: str
    number: int
    title: str
    url: str
    draft: bool
    head_sha: str
    head_ref: str
    base_ref: str
    checks: dict[str, object] | None = None


@dataclass(slots=True)
class Task:
    repo: str
    number: int
    title: str
    url: str
    state: str
    milestone: Milestone | None
    labels: tuple[str, ...]
    updated_at: str
    # None => the dependency list could not be established (fail closed).
    dependencies: tuple[DependencyEdge, ...] | None = ()
    dependency_error: str | None = None
    readiness: Readiness = "unknown"
    reasons: list[str] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return make_ref(self.repo, self.number)


@dataclass(slots=True)
class RepoSource:
    repo: str
    repo_source: str
    state_filter: str
    issues_fetched: int = 0
    pull_requests_skipped: int = 0
    truncated: bool = False
    api_calls: int = 0
    dependency_calls: int = 0
    dependency_calls_skipped: int = 0


@dataclass(slots=True)
class Inventory:
    fetched_at: str
    sources: list[RepoSource]
    tasks: list[Task]
    pull_requests: list[PullRequest] | None
    problems: list[dict[str, str]] = field(default_factory=list)
    cycles: list[list[str]] = field(default_factory=list)
