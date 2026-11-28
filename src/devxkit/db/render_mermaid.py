"""Stable Mermaid ERD rendering for database snapshots."""

import hashlib
import re

from .models import DatabaseSnapshot, TableSnapshot, normalize_snapshot

NON_IDENTIFIER = re.compile(r"[^A-Za-z0-9_]+")


def _sanitize(value: str, *, fallback: str) -> str:
    sanitized = NON_IDENTIFIER.sub("_", value).strip("_")
    if not sanitized:
        sanitized = fallback
    if sanitized[0].isdigit():
        sanitized = f"_{sanitized}"
    return sanitized


def _entity_base(table: TableSnapshot) -> str:
    return _sanitize(f"{table.schema}_{table.name}", fallback="TABLE").upper()


def _entity_names(tables: list[TableSnapshot]) -> dict[tuple[str, str], str]:
    bases: dict[str, list[TableSnapshot]] = {}
    for table in tables:
        bases.setdefault(_entity_base(table), []).append(table)

    names: dict[tuple[str, str], str] = {}
    for base, matching in bases.items():
        for table in matching:
            name = base
            if len(matching) > 1:
                qualified = f"{table.schema}.{table.name}".encode()
                suffix = hashlib.sha1(qualified, usedforsecurity=False).hexdigest()[:8]
                name = f"{base}_{suffix.upper()}"
            names[(table.schema, table.name)] = name
    return names


def render_mermaid(snapshot: DatabaseSnapshot) -> str:
    normalized = normalize_snapshot(snapshot)
    tables = [table for schema in normalized.schemas for table in schema.tables]
    if not tables:
        return "erDiagram\n    %% No tables found\n"

    entity_names = _entity_names(tables)
    lines = ["erDiagram", ""]
    for table in tables:
        entity = entity_names[(table.schema, table.name)]
        lines.append(f"    {entity} {{")
        for column in table.columns:
            data_type = _sanitize(column.data_type, fallback="unknown").lower()
            column_name = _sanitize(column.name, fallback="column")
            markers = []
            if column.is_primary_key:
                markers.append("PK")
            if column.foreign_key:
                markers.append("FK")
            marker = f" {','.join(markers)}" if markers else ""
            lines.append(f"        {data_type} {column_name}{marker}")
        lines.append("    }")
        lines.append("")

    for table in tables:
        source = entity_names[(table.schema, table.name)]
        for foreign_key in table.foreign_keys:
            target = entity_names.get((foreign_key.target_schema, foreign_key.target_table))
            if target is None:
                continue
            label = _sanitize(foreign_key.constraint_name, fallback="fk")[:64]
            lines.append(f"    {target} ||--o{{ {source} : {label}")
    return "\n".join(lines).rstrip() + "\n"
