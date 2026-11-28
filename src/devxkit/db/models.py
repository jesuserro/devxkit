"""Pure, deterministic database snapshot models."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ColumnSnapshot:
    name: str
    data_type: str
    ordinal_position: int
    nullable: bool
    default: str | None
    is_primary_key: bool
    foreign_key: str | None


@dataclass(frozen=True, slots=True)
class ForeignKeySnapshot:
    constraint_name: str
    source_schema: str
    source_table: str
    source_columns: tuple[str, ...]
    target_schema: str
    target_table: str
    target_columns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TableSnapshot:
    schema: str
    name: str
    kind: str
    columns: tuple[ColumnSnapshot, ...]
    primary_key: tuple[str, ...]
    foreign_keys: tuple[ForeignKeySnapshot, ...]


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    name: str
    tables: tuple[TableSnapshot, ...]


@dataclass(frozen=True, slots=True)
class DatabaseSnapshot:
    project_name: str
    engine: str
    generated_at: str
    schemas: tuple[SchemaSnapshot, ...]


def normalize_snapshot(snapshot: DatabaseSnapshot) -> DatabaseSnapshot:
    """Return a recursively sorted copy suitable for stable rendering."""
    schemas: list[SchemaSnapshot] = []
    for schema in sorted(snapshot.schemas, key=lambda item: item.name):
        tables: list[TableSnapshot] = []
        for table in sorted(schema.tables, key=lambda item: (item.schema, item.name)):
            tables.append(
                TableSnapshot(
                    schema=table.schema,
                    name=table.name,
                    kind=table.kind,
                    columns=tuple(
                        sorted(
                            table.columns,
                            key=lambda item: (item.ordinal_position, item.name),
                        )
                    ),
                    primary_key=table.primary_key,
                    foreign_keys=tuple(
                        sorted(
                            table.foreign_keys,
                            key=lambda item: (
                                item.constraint_name,
                                item.source_columns,
                                item.target_schema,
                                item.target_table,
                            ),
                        )
                    ),
                )
            )
        schemas.append(SchemaSnapshot(name=schema.name, tables=tuple(tables)))
    return DatabaseSnapshot(
        project_name=snapshot.project_name,
        engine=snapshot.engine,
        generated_at=snapshot.generated_at,
        schemas=tuple(schemas),
    )
