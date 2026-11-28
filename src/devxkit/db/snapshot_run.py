"""Shared database snapshot orchestration for CLI commands."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .config import ProjectDbConfig, load_project_db_config, resolve_database_dsn
from .introspect import DatabaseIntrospectionError, introspect_database
from .render_issues import render_issues
from .render_json import render_json
from .render_markdown import render_markdown
from .render_mermaid import render_mermaid
from .write import write_snapshot_files


@dataclass(frozen=True, slots=True)
class DbSnapshotResult:
    project_root: Path
    output_dir: Path
    written: tuple[Path, ...]
    url_env: str


def _utc_timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _snapshot_filenames(config: ProjectDbConfig) -> tuple[str, ...]:
    names = ("snapshot.json", "snapshot.md", "erd.mmd")
    if config.include_issues:
        return (*names, "issues.md")
    return names


def plan_db_snapshot(
    config: ProjectDbConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> DbSnapshotResult:
    """Validate DB config and env, returning planned output paths without introspection."""
    resolve_database_dsn(config, environ=environ)
    written = tuple(config.output_dir / name for name in _snapshot_filenames(config))
    return DbSnapshotResult(
        project_root=config.project_root,
        output_dir=config.output_dir,
        written=written,
        url_env=config.url_env,
    )


def run_db_snapshot(
    config_path: Path,
    *,
    generated_at: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> DbSnapshotResult:
    """Introspect PostgreSQL and atomically write snapshot artifacts under docs/db/."""
    config = load_project_db_config(config_path)
    dsn = resolve_database_dsn(config, environ=environ)
    timestamp = generated_at or _utc_timestamp()

    database_snapshot = introspect_database(
        dsn=dsn,
        config=config,
        project_name=config.project_name,
        generated_at=timestamp,
    )
    rendered = {
        "snapshot.json": render_json(database_snapshot),
        "snapshot.md": render_markdown(database_snapshot),
        "erd.mmd": render_mermaid(database_snapshot),
    }
    if config.include_issues:
        rendered["issues.md"] = render_issues(database_snapshot)
    obsolete = () if config.include_issues else ("issues.md",)
    written = write_snapshot_files(config.output_dir, rendered, remove=obsolete)
    return DbSnapshotResult(
        project_root=config.project_root,
        output_dir=config.output_dir,
        written=tuple(written),
        url_env=config.url_env,
    )


__all__ = [
    "DatabaseIntrospectionError",
    "DbSnapshotResult",
    "plan_db_snapshot",
    "run_db_snapshot",
]
