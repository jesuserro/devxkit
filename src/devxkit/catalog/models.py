"""Catalog data model."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class CommandEntry:
    path: str
    help: str
    effects: tuple[str, ...] = ()
    legacy: bool = False


@dataclass(frozen=True, slots=True)
class McpEntry:
    id: str
    description: str
    status: str
    availability: str
    use_when: tuple[str, ...]
    not_for: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CliEntry:
    id: str
    command: str
    status: str
    availability: str
    legacy: bool
    use_when: tuple[str, ...]
    not_for: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SkillEntry:
    id: str
    title: str
    description: str | None
    source: str
    status: str
    availability: str
    effective: bool
    invalid_reason: str | None


@dataclass(frozen=True, slots=True)
class RunbookEntry:
    id: str
    title: str
    source: str
    kind: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class Catalog:
    schema_version: int = 1
    generator: str = "devxkit catalog"
    commands: tuple[CommandEntry, ...] = ()
    mcps: tuple[McpEntry, ...] = ()
    cli: tuple[CliEntry, ...] = ()
    skills: tuple[SkillEntry, ...] = ()
    runbooks: tuple[RunbookEntry, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)
