"""Read-only PostgreSQL catalog introspection."""

from collections.abc import Mapping, Sequence
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .config import ProjectDbConfig
from .models import (
    ColumnSnapshot,
    DatabaseSnapshot,
    ForeignKeySnapshot,
    SchemaSnapshot,
    TableSnapshot,
)

SCHEMAS_SQL = """
SELECT
    namespace.nspname AS schema_name
FROM pg_catalog.pg_namespace AS namespace
WHERE
    (%s::text[] IS NULL OR namespace.nspname = ANY(%s::text[]))
    AND NOT (namespace.nspname = ANY(%s::text[]))
    AND LEFT(namespace.nspname, 3) <> 'pg_'
ORDER BY
    namespace.nspname;
"""

TABLES_SQL = """
SELECT
    namespace.nspname AS schema_name,
    relation.relname AS table_name,
    CASE relation.relkind
        WHEN 'p' THEN 'partitioned_table'
        ELSE 'table'
    END AS table_kind
FROM pg_catalog.pg_class AS relation
JOIN pg_catalog.pg_namespace AS namespace
    ON namespace.oid = relation.relnamespace
WHERE
    relation.relkind IN ('r', 'p')
    AND (%s::text[] IS NULL OR namespace.nspname = ANY(%s::text[]))
    AND NOT (namespace.nspname = ANY(%s::text[]))
    AND LEFT(namespace.nspname, 3) <> 'pg_'
ORDER BY
    namespace.nspname,
    relation.relname;
"""

COLUMNS_SQL = """
SELECT
    namespace.nspname AS schema_name,
    relation.relname AS table_name,
    attribute.attname AS column_name,
    pg_catalog.format_type(attribute.atttypid, attribute.atttypmod) AS data_type,
    attribute.attnum AS ordinal_position,
    NOT attribute.attnotnull AS nullable,
    pg_catalog.pg_get_expr(default_value.adbin, default_value.adrelid) AS column_default
FROM pg_catalog.pg_class AS relation
JOIN pg_catalog.pg_namespace AS namespace
    ON namespace.oid = relation.relnamespace
JOIN pg_catalog.pg_attribute AS attribute
    ON attribute.attrelid = relation.oid
LEFT JOIN pg_catalog.pg_attrdef AS default_value
    ON default_value.adrelid = relation.oid
    AND default_value.adnum = attribute.attnum
WHERE
    relation.relkind IN ('r', 'p')
    AND attribute.attnum > 0
    AND NOT attribute.attisdropped
    AND (%s::text[] IS NULL OR namespace.nspname = ANY(%s::text[]))
    AND NOT (namespace.nspname = ANY(%s::text[]))
    AND LEFT(namespace.nspname, 3) <> 'pg_'
ORDER BY
    namespace.nspname,
    relation.relname,
    attribute.attnum;
"""

PRIMARY_KEYS_SQL = """
SELECT
    namespace.nspname AS schema_name,
    relation.relname AS table_name,
    ARRAY_AGG(attribute.attname ORDER BY key_column.position) AS column_names
FROM pg_catalog.pg_constraint AS constraint_record
JOIN pg_catalog.pg_class AS relation
    ON relation.oid = constraint_record.conrelid
JOIN pg_catalog.pg_namespace AS namespace
    ON namespace.oid = relation.relnamespace
JOIN LATERAL UNNEST(constraint_record.conkey) WITH ORDINALITY AS key_column(attnum, position)
    ON true
JOIN pg_catalog.pg_attribute AS attribute
    ON attribute.attrelid = relation.oid
    AND attribute.attnum = key_column.attnum
WHERE
    constraint_record.contype = 'p'
    AND (%s::text[] IS NULL OR namespace.nspname = ANY(%s::text[]))
    AND NOT (namespace.nspname = ANY(%s::text[]))
    AND LEFT(namespace.nspname, 3) <> 'pg_'
GROUP BY
    namespace.nspname,
    relation.relname
ORDER BY
    namespace.nspname,
    relation.relname;
"""

FOREIGN_KEYS_SQL = """
SELECT
    constraint_record.conname AS constraint_name,
    source_namespace.nspname AS source_schema,
    source_relation.relname AS source_table,
    ARRAY_AGG(source_attribute.attname ORDER BY source_key.position) AS source_columns,
    target_namespace.nspname AS target_schema,
    target_relation.relname AS target_table,
    ARRAY_AGG(target_attribute.attname ORDER BY source_key.position) AS target_columns
FROM pg_catalog.pg_constraint AS constraint_record
JOIN pg_catalog.pg_class AS source_relation
    ON source_relation.oid = constraint_record.conrelid
JOIN pg_catalog.pg_namespace AS source_namespace
    ON source_namespace.oid = source_relation.relnamespace
JOIN pg_catalog.pg_class AS target_relation
    ON target_relation.oid = constraint_record.confrelid
JOIN pg_catalog.pg_namespace AS target_namespace
    ON target_namespace.oid = target_relation.relnamespace
JOIN LATERAL UNNEST(constraint_record.conkey) WITH ORDINALITY AS source_key(attnum, position)
    ON true
JOIN LATERAL UNNEST(constraint_record.confkey) WITH ORDINALITY AS target_key(attnum, position)
    ON target_key.position = source_key.position
JOIN pg_catalog.pg_attribute AS source_attribute
    ON source_attribute.attrelid = source_relation.oid
    AND source_attribute.attnum = source_key.attnum
JOIN pg_catalog.pg_attribute AS target_attribute
    ON target_attribute.attrelid = target_relation.oid
    AND target_attribute.attnum = target_key.attnum
WHERE
    constraint_record.contype = 'f'
    AND (%s::text[] IS NULL OR source_namespace.nspname = ANY(%s::text[]))
    AND NOT (source_namespace.nspname = ANY(%s::text[]))
    AND LEFT(source_namespace.nspname, 3) <> 'pg_'
GROUP BY
    constraint_record.conname,
    source_namespace.nspname,
    source_relation.relname,
    target_namespace.nspname,
    target_relation.relname
ORDER BY
    source_namespace.nspname,
    source_relation.relname,
    constraint_record.conname;
"""


class DatabaseIntrospectionError(RuntimeError):
    """Raised without driver details so connection credentials cannot leak."""


def _query_parameters(config: ProjectDbConfig) -> tuple[object, object, list[str]]:
    included = list(config.schemas) if config.schemas is not None else None
    return included, included, list(config.exclude_schemas)


def _fetch_rows(connection, query: str, config: ProjectDbConfig) -> list[Mapping[str, Any]]:
    return list(connection.execute(query, _query_parameters(config)).fetchall())


def _foreign_key_from_row(row: Mapping[str, Any]) -> ForeignKeySnapshot:
    return ForeignKeySnapshot(
        constraint_name=str(row["constraint_name"]),
        source_schema=str(row["source_schema"]),
        source_table=str(row["source_table"]),
        source_columns=tuple(row["source_columns"]),
        target_schema=str(row["target_schema"]),
        target_table=str(row["target_table"]),
        target_columns=tuple(row["target_columns"]),
    )


def build_snapshot(
    *,
    project_name: str,
    generated_at: str,
    schema_rows: Sequence[Mapping[str, Any]],
    table_rows: Sequence[Mapping[str, Any]],
    column_rows: Sequence[Mapping[str, Any]],
    primary_key_rows: Sequence[Mapping[str, Any]],
    foreign_key_rows: Sequence[Mapping[str, Any]],
) -> DatabaseSnapshot:
    """Build the immutable model from catalog rows without a live connection."""
    table_metadata = {
        (str(row["schema_name"]), str(row["table_name"])): str(row["table_kind"])
        for row in table_rows
    }
    primary_keys = {
        (str(row["schema_name"]), str(row["table_name"])): tuple(row["column_names"])
        for row in primary_key_rows
    }
    foreign_keys: dict[tuple[str, str], list[ForeignKeySnapshot]] = {}
    column_references: dict[tuple[str, str, str], str] = {}
    for row in foreign_key_rows:
        foreign_key = _foreign_key_from_row(row)
        key = (foreign_key.source_schema, foreign_key.source_table)
        foreign_keys.setdefault(key, []).append(foreign_key)
        for source, target in zip(
            foreign_key.source_columns,
            foreign_key.target_columns,
            strict=True,
        ):
            column_references[(key[0], key[1], source)] = (
                f"{foreign_key.target_schema}.{foreign_key.target_table}.{target}"
            )

    columns: dict[tuple[str, str], list[ColumnSnapshot]] = {}
    for row in column_rows:
        key = (str(row["schema_name"]), str(row["table_name"]))
        name = str(row["column_name"])
        columns.setdefault(key, []).append(
            ColumnSnapshot(
                name=name,
                data_type=str(row["data_type"]),
                ordinal_position=int(row["ordinal_position"]),
                nullable=bool(row["nullable"]),
                default=None if row["column_default"] is None else str(row["column_default"]),
                is_primary_key=name in primary_keys.get(key, ()),
                foreign_key=column_references.get((key[0], key[1], name)),
            )
        )

    tables_by_schema: dict[str, list[TableSnapshot]] = {}
    for (schema_name, table_name), kind in sorted(table_metadata.items()):
        key = (schema_name, table_name)
        tables_by_schema.setdefault(schema_name, []).append(
            TableSnapshot(
                schema=schema_name,
                name=table_name,
                kind=kind,
                columns=tuple(sorted(columns.get(key, ()), key=lambda item: item.ordinal_position)),
                primary_key=primary_keys.get(key, ()),
                foreign_keys=tuple(
                    sorted(foreign_keys.get(key, ()), key=lambda item: item.constraint_name)
                ),
            )
        )

    schemas = tuple(
        SchemaSnapshot(
            name=str(row["schema_name"]),
            tables=tuple(tables_by_schema.get(str(row["schema_name"]), ())),
        )
        for row in sorted(schema_rows, key=lambda item: str(item["schema_name"]))
    )
    return DatabaseSnapshot(project_name, "postgresql", generated_at, schemas)


def introspect_database(
    *,
    dsn: str,
    config: ProjectDbConfig,
    project_name: str,
    generated_at: str,
) -> DatabaseSnapshot:
    """Query PostgreSQL catalogs inside a read-only transaction."""
    try:
        with (
            # psycopg stubs fix Row=tuple on connect(); dict_row is the supported runtime factory.
            psycopg.connect(
                dsn,
                connect_timeout=10,
                row_factory=dict_row,  # ty: ignore[invalid-argument-type]
            ) as connection,
            connection.transaction(),
        ):
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute(
                "SELECT pg_catalog.set_config('statement_timeout', %s, true)",
                ("10s",),
            )
            schema_rows = _fetch_rows(connection, SCHEMAS_SQL, config)
            table_rows = _fetch_rows(connection, TABLES_SQL, config)
            column_rows = _fetch_rows(connection, COLUMNS_SQL, config)
            primary_key_rows = _fetch_rows(connection, PRIMARY_KEYS_SQL, config)
            foreign_key_rows = _fetch_rows(connection, FOREIGN_KEYS_SQL, config)
    except psycopg.Error as error:
        raise DatabaseIntrospectionError("database connection or introspection failed") from error

    return build_snapshot(
        project_name=project_name,
        generated_at=generated_at,
        schema_rows=schema_rows,
        table_rows=table_rows,
        column_rows=column_rows,
        primary_key_rows=primary_key_rows,
        foreign_key_rows=foreign_key_rows,
    )
