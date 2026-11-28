"""Read-only comparison of database snapshots."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .models import (
    ColumnSnapshot,
    DatabaseSnapshot,
    ForeignKeySnapshot,
    SchemaSnapshot,
    TableSnapshot,
    normalize_snapshot,
)

SUMMARY_LIMIT = 20


class SnapshotLoadError(ValueError):
    """Raised when a committed snapshot file cannot be parsed."""


@dataclass(frozen=True, slots=True)
class SnapshotDiff:
    added_schemas: tuple[str, ...] = ()
    removed_schemas: tuple[str, ...] = ()
    added_tables: tuple[str, ...] = ()
    removed_tables: tuple[str, ...] = ()
    changed_tables: tuple[str, ...] = ()
    added_columns: tuple[str, ...] = ()
    removed_columns: tuple[str, ...] = ()
    changed_columns: tuple[str, ...] = ()
    added_foreign_keys: tuple[str, ...] = ()
    removed_foreign_keys: tuple[str, ...] = ()

    def has_changes(self) -> bool:
        return any(
            (
                self.added_schemas,
                self.removed_schemas,
                self.added_tables,
                self.removed_tables,
                self.changed_tables,
                self.added_columns,
                self.removed_columns,
                self.changed_columns,
                self.added_foreign_keys,
                self.removed_foreign_keys,
            )
        )


def _require_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SnapshotLoadError(f"{label} must be an object")
    return value


def _require_string(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SnapshotLoadError(f"{label} must be a non-empty string")
    return value


def _require_bool(value: Any, *, label: str) -> bool:
    if not isinstance(value, bool):
        raise SnapshotLoadError(f"{label} must be a boolean")
    return value


def _require_int(value: Any, *, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise SnapshotLoadError(f"{label} must be an integer")
    return value


def _require_string_list(value: Any, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SnapshotLoadError(f"{label} must be an array of strings")
    return tuple(value)


def _parse_foreign_key(value: Any) -> ForeignKeySnapshot:
    payload = _require_mapping(value, label="foreign key")
    return ForeignKeySnapshot(
        constraint_name=_require_string(payload.get("constraint_name"), label="constraint_name"),
        source_schema=_require_string(payload.get("source_schema"), label="source_schema"),
        source_table=_require_string(payload.get("source_table"), label="source_table"),
        source_columns=_require_string_list(payload.get("source_columns"), label="source_columns"),
        target_schema=_require_string(payload.get("target_schema"), label="target_schema"),
        target_table=_require_string(payload.get("target_table"), label="target_table"),
        target_columns=_require_string_list(payload.get("target_columns"), label="target_columns"),
    )


def _parse_column(value: Any) -> ColumnSnapshot:
    payload = _require_mapping(value, label="column")
    default = payload.get("default")
    if default is not None and not isinstance(default, str):
        raise SnapshotLoadError("column.default must be a string or null")
    foreign_key = payload.get("foreign_key")
    if foreign_key is not None and not isinstance(foreign_key, str):
        raise SnapshotLoadError("column.foreign_key must be a string or null")
    return ColumnSnapshot(
        name=_require_string(payload.get("name"), label="column.name"),
        data_type=_require_string(payload.get("data_type"), label="column.data_type"),
        ordinal_position=_require_int(payload.get("ordinal_position"), label="ordinal_position"),
        nullable=_require_bool(payload.get("nullable"), label="column.nullable"),
        default=default,
        is_primary_key=_require_bool(payload.get("is_primary_key"), label="is_primary_key"),
        foreign_key=foreign_key,
    )


def _parse_table(value: Any) -> TableSnapshot:
    payload = _require_mapping(value, label="table")
    columns = payload.get("columns")
    if not isinstance(columns, list):
        raise SnapshotLoadError("table.columns must be an array")
    foreign_keys = payload.get("foreign_keys")
    if not isinstance(foreign_keys, list):
        raise SnapshotLoadError("table.foreign_keys must be an array")
    return TableSnapshot(
        schema=_require_string(payload.get("schema"), label="table.schema"),
        name=_require_string(payload.get("name"), label="table.name"),
        kind=_require_string(payload.get("kind"), label="table.kind"),
        columns=tuple(_parse_column(item) for item in columns),
        primary_key=_require_string_list(payload.get("primary_key"), label="primary_key"),
        foreign_keys=tuple(_parse_foreign_key(item) for item in foreign_keys),
    )


def _parse_schema(value: Any) -> SchemaSnapshot:
    payload = _require_mapping(value, label="schema")
    tables = payload.get("tables")
    if not isinstance(tables, list):
        raise SnapshotLoadError("schema.tables must be an array")
    return SchemaSnapshot(
        name=_require_string(payload.get("name"), label="schema.name"),
        tables=tuple(_parse_table(item) for item in tables),
    )


def load_snapshot_from_json(text: str) -> DatabaseSnapshot:
    """Parse a committed snapshot JSON file into the internal model."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise SnapshotLoadError("snapshot JSON is invalid") from error
    root = _require_mapping(payload, label="snapshot")
    schemas = root.get("schemas")
    if not isinstance(schemas, list):
        raise SnapshotLoadError("snapshot.schemas must be an array")
    generated_at = root.get("generated_at")
    if generated_at is not None and not isinstance(generated_at, str):
        raise SnapshotLoadError("generated_at must be a string")
    project = root.get("project")
    if project is not None and not isinstance(project, str):
        raise SnapshotLoadError("project must be a string")
    engine = root.get("engine")
    if engine is not None and not isinstance(engine, str):
        raise SnapshotLoadError("engine must be a string")
    return DatabaseSnapshot(
        project_name=project or "",
        engine=engine or "postgresql",
        generated_at=generated_at or "",
        schemas=tuple(_parse_schema(item) for item in schemas),
    )


def load_snapshot_file(path) -> DatabaseSnapshot:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SnapshotLoadError("snapshot file is unreadable") from error
    return load_snapshot_from_json(text)


def _column_comparable(column: ColumnSnapshot) -> dict[str, Any]:
    return {
        "name": column.name,
        "data_type": column.data_type,
        "ordinal_position": column.ordinal_position,
        "nullable": column.nullable,
        "default": column.default,
        "is_primary_key": column.is_primary_key,
        "foreign_key": column.foreign_key,
    }


def _foreign_key_identity(foreign_key: ForeignKeySnapshot) -> str:
    source = ".".join((foreign_key.source_schema, foreign_key.source_table))
    target = ".".join((foreign_key.target_schema, foreign_key.target_table))
    source_columns = ",".join(foreign_key.source_columns)
    target_columns = ",".join(foreign_key.target_columns)
    return f"{source}::{foreign_key.constraint_name}({source_columns})->{target}({target_columns})"


def _table_map(snapshot: DatabaseSnapshot) -> dict[str, TableSnapshot]:
    normalized = normalize_snapshot(snapshot)
    mapping: dict[str, TableSnapshot] = {}
    for schema in normalized.schemas:
        for table in schema.tables:
            mapping[f"{table.schema}.{table.name}"] = table
    return mapping


def _schema_names(snapshot: DatabaseSnapshot) -> set[str]:
    return {schema.name for schema in normalize_snapshot(snapshot).schemas}


def compare_snapshots(
    committed: DatabaseSnapshot, current: DatabaseSnapshot
) -> SnapshotDiff | None:
    """Return a diff when schema metadata differs; otherwise None."""
    committed_schemas = _schema_names(committed)
    current_schemas = _schema_names(current)
    added_schemas = tuple(sorted(current_schemas - committed_schemas))
    removed_schemas = tuple(sorted(committed_schemas - current_schemas))

    committed_tables = _table_map(committed)
    current_tables = _table_map(current)
    committed_table_names = set(committed_tables)
    current_table_names = set(current_tables)

    added_tables = tuple(sorted(current_table_names - committed_table_names))
    removed_tables = tuple(sorted(committed_table_names - current_table_names))

    added_columns: list[str] = []
    removed_columns: list[str] = []
    changed_columns: list[str] = []
    changed_tables: set[str] = set()
    added_foreign_keys: list[str] = []
    removed_foreign_keys: list[str] = []

    for table_name in sorted(committed_table_names & current_table_names):
        committed_table = committed_tables[table_name]
        current_table = current_tables[table_name]
        table_changed = False

        if committed_table.primary_key != current_table.primary_key:
            table_changed = True

        committed_columns = {column.name: column for column in committed_table.columns}
        current_columns = {column.name: column for column in current_table.columns}

        for column_name in sorted(current_columns.keys() - committed_columns.keys()):
            added_columns.append(f"{table_name}.{column_name}")
            table_changed = True
        for column_name in sorted(committed_columns.keys() - current_columns.keys()):
            removed_columns.append(f"{table_name}.{column_name}")
            table_changed = True
        for column_name in sorted(committed_columns.keys() & current_columns.keys()):
            if _column_comparable(committed_columns[column_name]) != _column_comparable(
                current_columns[column_name]
            ):
                changed_columns.append(f"{table_name}.{column_name}")
                table_changed = True

        committed_fks = {
            _foreign_key_identity(foreign_key) for foreign_key in committed_table.foreign_keys
        }
        current_fks = {
            _foreign_key_identity(foreign_key) for foreign_key in current_table.foreign_keys
        }
        for identity in sorted(current_fks - committed_fks):
            added_foreign_keys.append(identity)
            table_changed = True
        for identity in sorted(committed_fks - current_fks):
            removed_foreign_keys.append(identity)
            table_changed = True

        if table_changed:
            changed_tables.add(table_name)

    diff = SnapshotDiff(
        added_schemas=added_schemas,
        removed_schemas=removed_schemas,
        added_tables=added_tables,
        removed_tables=removed_tables,
        changed_tables=tuple(sorted(changed_tables)),
        added_columns=tuple(added_columns),
        removed_columns=tuple(removed_columns),
        changed_columns=tuple(changed_columns),
        added_foreign_keys=tuple(added_foreign_keys),
        removed_foreign_keys=tuple(removed_foreign_keys),
    )
    return None if not diff.has_changes() else diff


def _format_category(
    title: str, items: tuple[str, ...], *, limit: int = SUMMARY_LIMIT
) -> list[str]:
    if not items:
        return []
    lines = [f"- {title}:"]
    visible = items[:limit]
    lines.extend(f"  - `{item}`" for item in visible)
    remaining = len(items) - len(visible)
    if remaining > 0:
        lines.append(f"  - ... and {remaining} more")
    return lines


def format_diff_summary(diff: SnapshotDiff, *, limit: int = SUMMARY_LIMIT) -> list[str]:
    """Render a concise human-readable diff summary."""
    sections = [
        _format_category("Added schemas", diff.added_schemas, limit=limit),
        _format_category("Removed schemas", diff.removed_schemas, limit=limit),
        _format_category("Added tables", diff.added_tables, limit=limit),
        _format_category("Removed tables", diff.removed_tables, limit=limit),
        _format_category("Changed tables", diff.changed_tables, limit=limit),
        _format_category("Added columns", diff.added_columns, limit=limit),
        _format_category("Removed columns", diff.removed_columns, limit=limit),
        _format_category("Changed columns", diff.changed_columns, limit=limit),
        _format_category("Added foreign keys", diff.added_foreign_keys, limit=limit),
        _format_category("Removed foreign keys", diff.removed_foreign_keys, limit=limit),
    ]
    return [line for section in sections for line in section]
