"""Deterministic scoped discovery of docs, skills and context sources.

This module reports provenance and staleness without building indexes
implicitly. Callers must invoke `devxkit context build` or `devxkit skills
install` explicitly when they want to materialize derived artifacts.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from devxkit.context.config import ContextConfigError, discover_project_root, load_context_config
from devxkit.context.models import CONTEXT_MANIFEST_FILENAME, ContextConfig
from devxkit.skills.discovery import build_skills_index

KnowledgeKind = Literal["doc", "skill", "context"]

MANIFEST_GENERATOR_MAX_LEN = 128


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    kind: KnowledgeKind
    id: str
    path: Path
    source: str
    exists: bool
    mtime: float | None
    staleness_seconds: float | None
    generator: str | None


SOURCES_SCHEMA_VERSION = 1
SOURCES_GENERATOR = "devxkit knowledge sources"

DOC_FILES = ("README.md", "AGENTS.md", "CLAUDE.md")


def _now() -> float:
    from time import time

    return time()


def _file_meta(path: Path, now: float) -> tuple[bool, float | None, float | None]:
    if not path.is_file():
        return False, None, None
    try:
        mtime = path.stat().st_mtime
        return True, mtime, max(0.0, now - mtime)
    except OSError:
        return False, None, None


def _path_inside_root(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _safe_project_file(root: Path, path: Path) -> bool:
    """Accept regular files inside root; refuse escaping symlinks."""
    try:
        if path.is_symlink():
            return _path_inside_root(root, path) and path.resolve().is_file()
        return path.is_file() and _path_inside_root(root, path)
    except OSError:
        return False


def _excluded_relative(relative: Path, exclude: frozenset[str]) -> bool:
    parts = relative.parts
    for index in range(len(parts)):
        prefix = Path(*parts[: index + 1]).as_posix()
        if prefix in exclude or parts[index] in exclude:
            return True
    return False


def _iter_scoped_markdown(root: Path, docs_dir: Path, exclude: frozenset[str]) -> list[Path]:
    """Walk docs without following directory symlinks; keep paths inside root."""
    found: list[Path] = []
    if not docs_dir.is_dir() or docs_dir.is_symlink():
        return found
    for dirpath, dirnames, filenames in os.walk(docs_dir, followlinks=False):
        current = Path(dirpath)
        try:
            relative_dir = current.relative_to(root)
        except ValueError:
            dirnames[:] = []
            continue
        if _excluded_relative(relative_dir, exclude):
            dirnames[:] = []
            continue
        # Prune symlinked subdirectories and excluded names in-place.
        keep: list[str] = []
        for name in sorted(dirnames):
            child = current / name
            if child.is_symlink():
                continue
            child_rel = relative_dir / name
            if _excluded_relative(child_rel, exclude) or name in exclude:
                continue
            keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            if not name.endswith(".md"):
                continue
            path = current / name
            if not _safe_project_file(root, path):
                continue
            found.append(path)
    return found


def _manifest_generator(payload: object) -> str | None:
    """Extract a short generator label; never echo arbitrary manifest content."""
    if not isinstance(payload, dict):
        return "unreadable"
    raw = payload.get("generator")
    if raw is None:
        return None
    if not isinstance(raw, str):
        return "unreadable"
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MANIFEST_GENERATOR_MAX_LEN:
        return "unreadable"
    if any(ch in cleaned for ch in "\n\r\t") or not cleaned.isprintable():
        return "unreadable"
    # Only surface known DevXKit generators; refuse arbitrary third-party labels.
    if not cleaned.startswith("devxkit "):
        return "unreadable"
    return cleaned


def _discover_docs(
    root: Path,
    now: float,
    *,
    exclude: frozenset[str],
) -> list[KnowledgeSource]:
    sources: list[KnowledgeSource] = []
    for name in DOC_FILES:
        path = root / name
        if path.exists() and not _safe_project_file(root, path):
            exists, mtime, stale = False, None, None
        else:
            exists, mtime, stale = _file_meta(path, now)
        sources.append(
            KnowledgeSource(
                kind="doc",
                id=name,
                path=path,
                source="project",
                exists=exists,
                mtime=mtime,
                staleness_seconds=stale,
                generator=None,
            )
        )
    docs_dir = root / "docs"
    for path in _iter_scoped_markdown(root, docs_dir, exclude):
        exists, mtime, stale = _file_meta(path, now)
        relative = path.relative_to(root)
        sources.append(
            KnowledgeSource(
                kind="doc",
                id=str(relative.as_posix()),
                path=path,
                source="project",
                exists=exists,
                mtime=mtime,
                staleness_seconds=stale,
                generator=None,
            )
        )
    return sources


def _discover_skills(root: Path, now: float) -> list[KnowledgeSource]:
    sources: list[KnowledgeSource] = []
    index = build_skills_index(root)
    for record in index.records:
        if not record.effective:
            continue
        exists, mtime, stale = _file_meta(record.path, now)
        sources.append(
            KnowledgeSource(
                kind="skill",
                id=record.id,
                path=record.path,
                source=record.source,
                exists=exists,
                mtime=mtime,
                staleness_seconds=stale,
                generator="devxkit skills discovery",
            )
        )
    return sources


def _discover_context(root: Path, now: float, config: ContextConfig) -> list[KnowledgeSource]:
    sources: list[KnowledgeSource] = []
    manifest_path = config.output_dir / CONTEXT_MANIFEST_FILENAME
    if not _path_inside_root(root, manifest_path):
        return sources
    exists, mtime, stale = _file_meta(manifest_path, now)
    generator: str | None = None
    if exists:
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            generator = _manifest_generator(payload)
        except (OSError, json.JSONDecodeError, UnicodeError, TypeError, ValueError):
            generator = "unreadable"
    sources.append(
        KnowledgeSource(
            kind="context",
            id=(
                str(manifest_path.relative_to(root).as_posix())
                if manifest_path.is_relative_to(root)
                else str(manifest_path)
            ),
            path=manifest_path,
            source="generated",
            exists=exists,
            mtime=mtime,
            staleness_seconds=stale,
            generator=generator,
        )
    )
    return sources


def discover_knowledge_sources(
    start: Path | None = None,
    *,
    now: float | None = None,
) -> tuple[list[KnowledgeSource], dict[str, Any]]:
    """Deterministically discover docs/skills/context sources for a project.

    No indexes are built or refreshed. Staleness is seconds since mtime.
    Docs and context stay inside the project root and respect declared
    ``[context.structure].exclude`` policy when available.
    """
    if now is None:
        now = _now()
    root = discover_project_root(start or Path.cwd())
    exclude: frozenset[str] = frozenset()
    context_config: ContextConfig | None = None
    try:
        context_config = load_context_config(root)
        exclude = frozenset(context_config.structure_exclude)
    except ContextConfigError:
        context_config = None

    sources: list[KnowledgeSource] = []
    sources.extend(_discover_docs(root, now, exclude=exclude))
    sources.extend(_discover_skills(root, now))
    if context_config is not None:
        sources.extend(_discover_context(root, now, context_config))
    by_kind: dict[str, int] = {}
    for source in sources:
        by_kind[source.kind] = by_kind.get(source.kind, 0) + 1
    aggregate = {
        "total": len(sources),
        "by_kind": by_kind,
        "missing": sum(1 for s in sources if not s.exists),
    }
    return sources, aggregate


def build_knowledge_sources_json(
    sources: list[KnowledgeSource],
    aggregate: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": SOURCES_SCHEMA_VERSION,
        "generator": SOURCES_GENERATOR,
        "aggregate": aggregate,
        "sources": [
            {
                "kind": source.kind,
                "id": source.id,
                "path": str(source.path),
                "source": source.source,
                "exists": source.exists,
                "mtime": source.mtime,
                "staleness_seconds": source.staleness_seconds,
                "generator": source.generator,
            }
            for source in sources
        ],
    }


def render_knowledge_sources(
    sources: list[KnowledgeSource],
    aggregate: dict[str, Any],
) -> str:
    lines = [
        "devxkit knowledge sources (read-only, no implicit indexing)",
        f"Total: {aggregate['total']}  missing={aggregate['missing']}",
        "",
    ]
    current_kind: KnowledgeKind | None = None
    for source in sources:
        if source.kind != current_kind:
            current_kind = source.kind
            lines.append(f"[{source.kind}]")
        exists = "ok" if source.exists else "missing"
        stale = (
            f"  stale={source.staleness_seconds:.0f}s"
            if source.staleness_seconds is not None
            else ""
        )
        gen = f"  gen={source.generator}" if source.generator else ""
        lines.append(f"  {exists:<7} {source.id:<40} src={source.source}{stale}{gen}")
    lines.append("")
    return "\n".join(lines)
