"""Stable JSON rendering for database snapshots."""

import json

from .models import DatabaseSnapshot, normalize_snapshot


def render_json(snapshot: DatabaseSnapshot) -> str:
    normalized = normalize_snapshot(snapshot)
    payload = {
        "project": normalized.project_name,
        "engine": normalized.engine,
        "generated_at": normalized.generated_at,
        "schemas": [
            {
                "name": schema.name,
                "tables": [
                    {
                        "schema": table.schema,
                        "name": table.name,
                        "kind": table.kind,
                        "columns": [
                            {
                                "name": column.name,
                                "data_type": column.data_type,
                                "ordinal_position": column.ordinal_position,
                                "nullable": column.nullable,
                                "default": column.default,
                                "is_primary_key": column.is_primary_key,
                                "foreign_key": column.foreign_key,
                            }
                            for column in table.columns
                        ],
                        "primary_key": list(table.primary_key),
                        "foreign_keys": [
                            {
                                "constraint_name": foreign_key.constraint_name,
                                "source_schema": foreign_key.source_schema,
                                "source_table": foreign_key.source_table,
                                "source_columns": list(foreign_key.source_columns),
                                "target_schema": foreign_key.target_schema,
                                "target_table": foreign_key.target_table,
                                "target_columns": list(foreign_key.target_columns),
                            }
                            for foreign_key in table.foreign_keys
                        ],
                    }
                    for table in schema.tables
                ],
            }
            for schema in normalized.schemas
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
