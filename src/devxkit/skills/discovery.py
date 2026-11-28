"""Discover global and project-local skills."""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path

from ..assets import skills_root
from ..compat import canonical_skill_id, product_env
from ..context.config import discover_project_root
from ..paths import DotfilesRootError, resolve_dotfiles_root
from .config import load_skills_config
from .models import (
    SOURCE_PRIORITY,
    SkillRecord,
    SkillsIndex,
    SkillSource,
    SkillsPathsInfo,
)
from .parse import parse_skill_file, validation_reason

SKIP_DIR_NAMES = frozenset(
    {"references", "render", "templates", "assets", "examples", "scripts", ".venv"}
)


def build_skills_index(start: Path | None = None) -> SkillsIndex:
    """Build the full skills index from project and global sources."""
    project_root = discover_project_root(start or Path.cwd())
    dotfiles_root = _safe_dotfiles_root()
    paths = _build_paths_info(project_root, dotfiles_root)
    config = load_skills_config(project_root)

    raw_records: list[SkillRecord] = []

    for configured in config.paths:
        configured_root = (project_root / configured).resolve()
        raw_records.extend(
            _scan_skills_tree(
                configured_root,
                source="config",
                category=None,
                global_base=None,
            )
        )

    raw_records.extend(
        _scan_skills_tree(
            paths.local_skills,
            source="local",
            category=None,
            global_base=None,
        )
    )

    legacy_present = paths.legacy_local_skills.is_dir()
    if legacy_present:
        raw_records.extend(
            _scan_skills_tree(
                paths.legacy_local_skills,
                source="legacy_local",
                category=None,
                global_base=None,
            )
        )

    if paths.global_skills is not None:
        raw_records.extend(
            _scan_skills_tree(
                paths.global_skills,
                source="global",
                category=None,
                global_base=paths.global_skills,
            )
        )

    records, duplicate_ids = _apply_effective_flags(raw_records)
    return SkillsIndex(
        records=tuple(records),
        paths=paths,
        duplicate_ids=duplicate_ids,
        legacy_local_present=legacy_present,
    )


def resolve_effective_skill(index: SkillsIndex, skill_id: str) -> SkillRecord | None:
    """Return the effective skill for an id, honoring source priority."""
    matches = [record for record in index.records if record.id == skill_id and record.effective]
    if not matches:
        matches = [record for record in index.records if record.id == skill_id]
    canonical = canonical_skill_id(skill_id)
    if not matches and canonical != skill_id:
        return resolve_effective_skill(index, canonical)
    if not matches:
        return None
    return max(matches, key=lambda record: SOURCE_PRIORITY[record.source])


def filter_records(
    records: tuple[SkillRecord, ...],
    *,
    source: str | None = None,
    category: str | None = None,
) -> tuple[SkillRecord, ...]:
    filtered = records
    if source and source != "all":
        if source == "local":
            allowed: set[SkillSource] = {"config", "local", "legacy_local"}
            filtered = tuple(record for record in filtered if record.source in allowed)
        elif source == "global":
            filtered = tuple(record for record in filtered if record.source == "global")
    if category:
        filtered = tuple(record for record in filtered if record.category == category)
    return filtered


def display_path(path: Path, *, project_root: Path, dotfiles_root: Path | None) -> str:
    """Prefer project-relative paths, then dotfiles-relative, else absolute."""
    resolved = path.resolve()
    for base in (project_root, dotfiles_root):
        if base is None:
            continue
        try:
            return str(resolved.relative_to(base.resolve()))
        except ValueError:
            continue
    return str(resolved)


def _safe_dotfiles_root() -> Path | None:
    if not (
        product_env(os.environ, "DEVXKIT_DOTFILES_ROOT").strip()
        or os.environ.get("DOTFILES_ROOT", "").strip()
    ):
        return None
    try:
        return resolve_dotfiles_root()
    except DotfilesRootError:
        return None


def _build_paths_info(project_root: Path, dotfiles_root: Path | None) -> SkillsPathsInfo:
    global_skills = skills_root()
    if dotfiles_root is not None:
        candidate = dotfiles_root / "ai" / "assets" / "skills"
        if candidate.is_dir():
            global_skills = candidate

    home = Path.home()
    external = home / ".agents" / "skills"
    external_path = external if external.is_dir() else None

    config = load_skills_config(project_root)
    configured_paths = tuple((project_root / item).resolve() for item in config.paths)

    return SkillsPathsInfo(
        project_root=project_root.resolve(),
        dotfiles_root=dotfiles_root.resolve() if dotfiles_root else None,
        global_skills=global_skills,
        local_skills=(project_root / ".agents" / "skills").resolve(),
        legacy_local_skills=(project_root / ".agent" / "skills").resolve(),
        configured_paths=configured_paths,
        external_agents_skills=external_path,
    )


def _scan_skills_tree(
    root: Path,
    *,
    source: SkillSource,
    category: str | None,
    global_base: Path | None,
) -> list[SkillRecord]:
    if not root.is_dir():
        return []

    records: list[SkillRecord] = []
    for skill_md in sorted(root.rglob("SKILL.md")):
        try:
            relative_parts = skill_md.relative_to(root).parts
        except ValueError:
            continue
        if any(part in SKIP_DIR_NAMES for part in relative_parts[:-1]):
            continue
        parent = skill_md.parent
        if parent == root:
            continue

        inferred_category = category
        if global_base is not None:
            inferred_category = _infer_global_category(skill_md, global_base)

        parsed = parse_skill_file(skill_md)
        invalid_reason = validation_reason(parsed)
        records.append(
            SkillRecord(
                id=parsed.skill_id,
                title=parsed.title,
                description=parsed.description,
                source=source,
                path=skill_md.resolve(),
                category=inferred_category,
                invalid_reason=invalid_reason,
            )
        )
    return records


def _infer_global_category(skill_md: Path, global_base: Path) -> str | None:
    try:
        relative_parent = skill_md.parent.relative_to(global_base)
    except ValueError:
        return None
    parts = relative_parent.parts
    return parts[0] if parts else None


def _apply_effective_flags(records: list[SkillRecord]) -> tuple[list[SkillRecord], tuple[str, ...]]:
    grouped: dict[str, list[SkillRecord]] = defaultdict(list)
    for record in records:
        grouped[record.id].append(record)

    duplicate_ids = tuple(sorted(skill_id for skill_id, items in grouped.items() if len(items) > 1))
    updated: list[SkillRecord] = []

    for _skill_id, items in grouped.items():
        winner = max(items, key=lambda record: SOURCE_PRIORITY[record.source])
        overridden_paths = tuple(
            sorted(
                {record.path for record in items if record.path != winner.path},
                key=str,
            )
        )
        for record in items:
            updated.append(
                SkillRecord(
                    id=record.id,
                    title=record.title,
                    description=record.description,
                    source=record.source,
                    path=record.path,
                    category=record.category,
                    effective=record.path == winner.path,
                    overrides=overridden_paths if record.path == winner.path else (),
                    invalid_reason=record.invalid_reason,
                )
            )

    updated.sort(key=lambda record: (record.id, -SOURCE_PRIORITY[record.source], str(record.path)))
    return updated, duplicate_ids
