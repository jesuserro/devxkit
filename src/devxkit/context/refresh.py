"""Orchestrate DB snapshot refresh and context pack rebuild."""

from dataclasses import dataclass
from pathlib import Path

from devxkit.db.config import ConfigError, load_project_db_config
from devxkit.db.introspect import DatabaseIntrospectionError
from devxkit.db.snapshot_run import plan_db_snapshot, run_db_snapshot

from .build import build_context
from .config import ContextConfigError, load_context_config
from .models import ContextBuildResult


@dataclass(frozen=True, slots=True)
class ContextRefreshResult:
    project_root: Path
    db_enabled: bool
    url_env: str | None
    db_written: tuple[Path, ...]
    db_dry_run: bool
    context: ContextBuildResult


def refresh_context(start: Path, *, dry_run: bool = False) -> ContextRefreshResult:
    """Refresh docs/db when configured, then rebuild `.agents/context/`."""
    config = load_context_config(start)
    db_written: tuple[Path, ...] = ()
    url_env: str | None = None
    db_enabled = config.has_db_config

    if db_enabled:
        if config.project_config is None:
            raise ContextConfigError(
                "[db] is configured but `.project.toml` was not found at the project root"
            )
        db_config = load_project_db_config(config.project_config)
        url_env = db_config.url_env
        if dry_run:
            planned = plan_db_snapshot(db_config)
            db_written = planned.written
        else:
            snapshot = run_db_snapshot(config.project_config)
            db_written = snapshot.written

    context = build_context(
        start,
        dry_run=dry_run,
        skip_live_db=db_enabled,
    )
    return ContextRefreshResult(
        project_root=config.project_root,
        db_enabled=db_enabled,
        url_env=url_env,
        db_written=db_written,
        db_dry_run=dry_run and db_enabled,
        context=context,
    )


__all__ = [
    "ConfigError",
    "ContextConfigError",
    "ContextRefreshResult",
    "DatabaseIntrospectionError",
    "refresh_context",
]
