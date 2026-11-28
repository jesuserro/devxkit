"""Data models for skill discovery."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

SkillSource = Literal["config", "local", "legacy_local", "global"]

SOURCE_PRIORITY: dict[SkillSource, int] = {
    "global": 0,
    "legacy_local": 1,
    "local": 2,
    "config": 3,
}


@dataclass(frozen=True, slots=True)
class SkillRecord:
    id: str
    title: str
    description: str | None
    source: SkillSource
    path: Path
    category: str | None = None
    effective: bool = True
    overrides: tuple[Path, ...] = ()
    invalid_reason: str | None = None


@dataclass(frozen=True, slots=True)
class SkillsPathsInfo:
    project_root: Path
    dotfiles_root: Path | None
    global_skills: Path | None
    local_skills: Path
    legacy_local_skills: Path
    configured_paths: tuple[Path, ...] = ()
    external_agents_skills: Path | None = None


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    name: str
    state: Literal["OK", "WARN", "INFO", "FAIL"]
    message: str


@dataclass(frozen=True, slots=True)
class DoctorReport:
    checks: tuple[DoctorCheck, ...] = ()
    duplicate_ids: tuple[str, ...] = ()
    invalid_skills: tuple[SkillRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillsIndex:
    records: tuple[SkillRecord, ...]
    paths: SkillsPathsInfo
    duplicate_ids: tuple[str, ...] = field(default_factory=tuple)
    legacy_local_present: bool = False
