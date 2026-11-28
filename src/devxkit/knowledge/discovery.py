"""Deterministic scoped discovery of docs, skills and context sources.

This module reports provenance and staleness without building indexes
implicitly. Callers must invoke `devxkit context build` or `devxkit skills
install` explicitly when they want to materialize derived artifacts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from devxkit.context.config import ContextConfigError, discover_project_root, load_context_config
from devxkit.context.models import CONTEXT_MANIFEST_FILENAME
from devxkit.skills.discovery import build_skills_index

KnowledgeKind = Literal["doc", "skill", "context"]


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


def _discover_docs(root: Path, now: float) -> list[KnowledgeSource]:
    sources: list[KnowledgeSource] = []
    for name in DOC_FILES:
        path = root / name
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
    if docs_dir.is_dir():
        for path in sorted(docs_dir.rglob("*.md")):
            if not path.is_file():
                continue
            exists, mtime, stale = _file_meta(path, now)
            relative = path.relative_to(root)
            sources.append(
                KnowledgeSource(
                    kind="doc",
                    id=str(relative),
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


def _discover_context(root: Path, now: float) -> list[KnowledgeSource]:
    sources: list[KnowledgeSource] = []
    try:
        config = load_context_config(root)
    except ContextConfigError:
        return sources
    manifest_path = config.output_dir / CONTEXT_MANIFEST_FILENAME
    exists, mtime, stale = _file_meta(manifest_path, now)
    generator: str | None = None
    if exists:
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            generator = payload.get("generator")
        except (OSError, json.JSONDecodeError):
            generator = "unreadable"
    sources.append(
        KnowledgeSource(
            kind="context",
            id=(
                str(manifest_path.relative_to(root))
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
    """
    if now is None:
        now = _now()
    root = discover_project_root(start or Path.cwd())
    sources: list[KnowledgeSource] = []
    sources.extend(_discover_docs(root, now))
    sources.extend(_discover_skills(root, now))
    sources.extend(_discover_context(root, now))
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
