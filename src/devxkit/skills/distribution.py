"""Deterministic distribution of DevXKit-owned reusable skills."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..assets import skills_root
from .parse import parse_skill_file, validation_reason

MANIFEST_NAME = ".devxkit-skills-manifest.json"
LEGACY_MANIFEST_NAME = ".devx-skills-manifest.json"
MANIFEST_SCHEMA_VERSION = 1

DistributionStatus = Literal["created", "updated", "unchanged", "removed", "conflict"]


class DistributionError(ValueError):
    """Raised when reusable skill distribution cannot be planned safely."""


@dataclass(frozen=True, slots=True)
class DistributionAction:
    skill_id: str
    status: DistributionStatus
    destination: Path
    message: str = ""


@dataclass(frozen=True, slots=True)
class DistributionResult:
    source: Path
    target: Path
    actions: tuple[DistributionAction, ...]
    dry_run: bool = False

    @property
    def has_conflicts(self) -> bool:
        return any(action.status == "conflict" for action in self.actions)

    @property
    def applied(self) -> bool:
        return not self.dry_run and not self.has_conflicts


def canonical_devxkit_skills_root() -> Path:
    """Return the package-owned reusable DevXKit skill source root."""
    return (skills_root() / "devxkit").resolve()


def default_install_target() -> Path:
    """Return the standard user-level agent skill catalog."""
    return (Path.home() / ".agents" / "skills").resolve()


def sync_devxkit_skills(
    target: Path,
    *,
    dry_run: bool = False,
) -> DistributionResult:
    """Reconcile package-owned skills into a flat agent-compatible catalog."""
    return _sync_skills_from(canonical_devxkit_skills_root(), target, dry_run=dry_run)


def _sync_skills_from(source: Path, target: Path, *, dry_run: bool = False) -> DistributionResult:
    """Reconcile an explicit source root; isolated tests use this helper."""
    source_root = source.resolve()
    target_root = target.expanduser().resolve()
    sources = _load_sources(source_root)
    previous = _load_manifest(target_root)
    actions = _plan_actions(sources, target_root, previous)
    result = DistributionResult(
        source=source_root,
        target=target_root,
        actions=tuple(actions),
        dry_run=dry_run,
    )

    if dry_run or result.has_conflicts:
        return result

    target_root.mkdir(parents=True, exist_ok=True)
    for action in actions:
        if action.status in {"created", "updated"}:
            _replace_tree(sources[action.skill_id], action.destination)
        elif action.status == "removed":
            shutil.rmtree(action.destination)

    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "owner": "devxkit",
        "source": "packaged-devxkit-skills",
        "skills": {skill_id: _tree_digest(path) for skill_id, path in sources.items()},
    }
    _write_manifest(target_root, manifest)
    # Only after a successful, conflict-free reconciliation and canonical write.
    # Old directories are removed by the same digest guard as any retired skill.
    (target_root / LEGACY_MANIFEST_NAME).unlink(missing_ok=True)
    return result


def _load_sources(source_root: Path) -> dict[str, Path]:
    if not source_root.is_dir():
        raise DistributionError(f"DevXKit skill source is missing: {source_root}")

    sources: dict[str, Path] = {}
    for directory in sorted(source_root.iterdir(), key=lambda path: path.name):
        if not directory.is_dir() or directory.is_symlink():
            continue
        skill_file = directory / "SKILL.md"
        if not skill_file.is_file():
            continue
        parsed = parse_skill_file(skill_file)
        reason = validation_reason(parsed)
        if reason:
            raise DistributionError(f"Invalid packaged skill {directory.name}: {reason}")
        if parsed.skill_id != directory.name:
            raise DistributionError(
                f"Packaged skill id {parsed.skill_id!r} does not match directory {directory.name!r}"
            )
        sources[parsed.skill_id] = directory.resolve()

    if not sources:
        raise DistributionError(f"No reusable DevXKit skills found in {source_root}")
    return sources


def _load_manifest(target: Path) -> dict[str, str]:
    manifest_path = target / MANIFEST_NAME
    legacy_path = target / LEGACY_MANIFEST_NAME
    canonical_present = manifest_path.exists() or manifest_path.is_symlink()
    legacy_present = legacy_path.exists() or legacy_path.is_symlink()
    if canonical_present and legacy_present:
        raise DistributionError(
            "Both current and legacy skill manifests exist; reconcile explicitly"
        )
    owner = "devxkit"
    if not canonical_present:
        manifest_path = legacy_path
        owner = "devx"
    if not manifest_path.exists() and not manifest_path.is_symlink():
        return {}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DistributionError(f"Unreadable distribution manifest: {manifest_path}") from exc

    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != MANIFEST_SCHEMA_VERSION
        or payload.get("owner") != owner
        or not isinstance(payload.get("skills"), dict)
    ):
        raise DistributionError(f"Unsupported distribution manifest: {manifest_path}")

    skills = payload["skills"]
    if not all(isinstance(key, str) and isinstance(value, str) for key, value in skills.items()):
        raise DistributionError(f"Invalid skill hashes in distribution manifest: {manifest_path}")
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", key) for key in skills):
        raise DistributionError(f"Invalid skill ids in distribution manifest: {manifest_path}")
    return dict(skills)


def _plan_actions(
    sources: dict[str, Path],
    target: Path,
    previous: dict[str, str],
) -> list[DistributionAction]:
    actions: list[DistributionAction] = []
    if target.exists() and not target.is_dir():
        return [
            DistributionAction(
                skill_id="*",
                status="conflict",
                destination=target,
                message="target exists and is not a directory",
            )
        ]

    for skill_id, source in sources.items():
        destination = target / skill_id
        source_digest = _tree_digest(source)
        if not destination.exists():
            actions.append(DistributionAction(skill_id, "created", destination))
            continue
        if not destination.is_dir() or destination.is_symlink():
            actions.append(
                DistributionAction(
                    skill_id,
                    "conflict",
                    destination,
                    "destination is not a regular directory",
                )
            )
            continue

        destination_digest = _tree_digest(destination)
        if destination_digest == source_digest:
            actions.append(DistributionAction(skill_id, "unchanged", destination))
        elif skill_id not in previous:
            actions.append(
                DistributionAction(
                    skill_id,
                    "conflict",
                    destination,
                    "unmanaged destination differs from packaged source",
                )
            )
        elif destination_digest != previous[skill_id]:
            actions.append(
                DistributionAction(
                    skill_id,
                    "conflict",
                    destination,
                    "managed destination was modified locally",
                )
            )
        else:
            actions.append(DistributionAction(skill_id, "updated", destination))

    for skill_id, previous_digest in sorted(previous.items()):
        if skill_id in sources:
            continue
        destination = target / skill_id
        if not destination.exists():
            continue
        if (
            destination.is_dir()
            and not destination.is_symlink()
            and _tree_digest(destination) == previous_digest
        ):
            actions.append(DistributionAction(skill_id, "removed", destination))
        else:
            actions.append(
                DistributionAction(
                    skill_id,
                    "conflict",
                    destination,
                    "retired managed skill was modified locally",
                )
            )

    return sorted(actions, key=lambda action: action.skill_id)


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            digest.update(f"L:{relative}\0{path.readlink()}\0".encode())
        elif path.is_file():
            digest.update(f"F:{relative}\0".encode())
            digest.update(path.read_bytes())
            digest.update(b"\0")
        elif path.is_dir():
            digest.update(f"D:{relative}\0".encode())
    return digest.hexdigest()


def _replace_tree(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging_root = Path(tempfile.mkdtemp(prefix=".devxkit-skills-stage-", dir=destination.parent))
    staged = staging_root / destination.name
    backup = staging_root / ".previous"
    try:
        shutil.copytree(source, staged, symlinks=True)
        if destination.exists():
            destination.rename(backup)
        staged.rename(destination)
        if backup.exists():
            shutil.rmtree(backup)
    except Exception:
        if backup.exists() and not destination.exists():
            backup.rename(destination)
        raise
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def _write_manifest(target: Path, payload: Mapping[str, object]) -> None:
    rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    manifest_path = target / MANIFEST_NAME
    if manifest_path.is_file() and manifest_path.read_text(encoding="utf-8") == rendered:
        return
    descriptor, temporary_name = tempfile.mkstemp(prefix=".devxkit-skills-manifest-", dir=target)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(rendered)
        temporary.replace(manifest_path)
    finally:
        temporary.unlink(missing_ok=True)
