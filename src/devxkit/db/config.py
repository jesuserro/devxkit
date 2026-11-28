"""Minimal, non-secret `.project.toml` configuration handling."""

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_EXCLUDED_SCHEMAS = ("information_schema", "pg_catalog")
ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ConfigError(RuntimeError):
    """Raised for invalid or missing project database configuration."""


@dataclass(frozen=True, slots=True)
class ProjectDbConfig:
    config_path: Path
    project_root: Path
    project_name: str
    engine: str
    url_env: str
    schemas: tuple[str, ...] | None
    exclude_schemas: tuple[str, ...]
    output_dir: Path
    include_issues: bool


def discover_project_config(start: Path) -> Path:
    """Search for `.project.toml` from start upward to the filesystem root."""
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    while True:
        candidate = current / ".project.toml"
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    raise ConfigError(f".project.toml not found from {start}")


def _string_list(value: Any, *, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"[db].{key} must be an array of non-empty strings")
    return tuple(sorted(set(value)))


def load_project_db_config(config_path: Path) -> ProjectDbConfig:
    """Parse the non-secret database contract from `.project.toml`."""
    try:
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"unable to read valid TOML from {config_path}") from error

    db = payload.get("db")
    if not isinstance(db, dict):
        raise ConfigError(".project.toml is missing [db]")

    engine = db.get("engine")
    if engine != "postgresql":
        displayed = engine if isinstance(engine, str) and engine else "<missing>"
        raise ConfigError(f"unsupported database engine: {displayed}")

    url_env = db.get("url_env")
    if not isinstance(url_env, str) or not ENVIRONMENT_NAME.fullmatch(url_env):
        raise ConfigError("[db].url_env must name a valid environment variable")

    schemas_value = db.get("schemas")
    schemas = None if schemas_value is None else _string_list(schemas_value, key="schemas")
    excluded_value = db.get("exclude_schemas", list(DEFAULT_EXCLUDED_SCHEMAS))
    exclude_schemas = _string_list(excluded_value, key="exclude_schemas")

    output_value = db.get("docs_output_dir", "docs/db")
    if not isinstance(output_value, str) or not output_value.strip():
        raise ConfigError("[db].docs_output_dir must be a non-empty path string")

    snapshot_config = db.get("snapshot", {})
    if not isinstance(snapshot_config, dict):
        raise ConfigError("[db].snapshot must be a table")
    outputs_config = snapshot_config.get("outputs", {})
    if not isinstance(outputs_config, dict):
        raise ConfigError("[db.snapshot].outputs must be a table")
    include_issues = outputs_config.get("issues", True)
    if not isinstance(include_issues, bool):
        raise ConfigError("[db.snapshot.outputs].issues must be a boolean")

    project = payload.get("project")
    project_name = project.get("name") if isinstance(project, dict) else None
    if not isinstance(project_name, str) or not project_name.strip():
        project_name = config_path.parent.name

    output_path = Path(output_value).expanduser()
    if not output_path.is_absolute():
        output_path = config_path.parent / output_path

    return ProjectDbConfig(
        config_path=config_path.resolve(),
        project_root=config_path.parent.resolve(),
        project_name=project_name,
        engine=engine,
        url_env=url_env,
        schemas=schemas,
        exclude_schemas=exclude_schemas,
        output_dir=output_path.resolve(),
        include_issues=include_issues,
    )


def resolve_database_dsn(
    config: ProjectDbConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Read the configured DSN without storing it in the project contract model."""
    effective_environ = os.environ if environ is None else environ
    dsn = effective_environ.get(config.url_env, "")
    if not dsn.strip():
        raise ConfigError(f"database environment variable is missing or empty: {config.url_env}")
    return dsn
