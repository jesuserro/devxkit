import re

from devxkit.db.introspect import (
    COLUMNS_SQL,
    FOREIGN_KEYS_SQL,
    PRIMARY_KEYS_SQL,
    SCHEMAS_SQL,
    TABLES_SQL,
    build_snapshot,
)


def test_catalog_rows_build_primary_and_foreign_key_model() -> None:
    snapshot = build_snapshot(
        project_name="example",
        generated_at="2026-06-20T10:00:00Z",
        schema_rows=[{"schema_name": "public"}],
        table_rows=[
            {"schema_name": "public", "table_name": "users", "table_kind": "table"},
            {"schema_name": "public", "table_name": "orders", "table_kind": "table"},
        ],
        column_rows=[
            {
                "schema_name": "public",
                "table_name": "orders",
                "column_name": "id",
                "data_type": "bigint",
                "ordinal_position": 1,
                "nullable": False,
                "column_default": None,
            },
            {
                "schema_name": "public",
                "table_name": "orders",
                "column_name": "user_id",
                "data_type": "bigint",
                "ordinal_position": 2,
                "nullable": False,
                "column_default": None,
            },
        ],
        primary_key_rows=[
            {"schema_name": "public", "table_name": "orders", "column_names": ["id"]}
        ],
        foreign_key_rows=[
            {
                "constraint_name": "orders_user_id_fkey",
                "source_schema": "public",
                "source_table": "orders",
                "source_columns": ["user_id"],
                "target_schema": "public",
                "target_table": "users",
                "target_columns": ["id"],
            }
        ],
    )

    orders = next(table for table in snapshot.schemas[0].tables if table.name == "orders")
    assert orders.primary_key == ("id",)
    assert orders.columns[0].is_primary_key is True
    assert orders.columns[1].foreign_key == "public.users.id"
    assert orders.foreign_keys[0].constraint_name == "orders_user_id_fkey"


def test_catalog_queries_are_select_only() -> None:
    forbidden = re.compile(r"\b(INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|VACUUM|ANALYZE)\b")

    for query in (SCHEMAS_SQL, TABLES_SQL, COLUMNS_SQL, PRIMARY_KEYS_SQL, FOREIGN_KEYS_SQL):
        assert query.lstrip().startswith("SELECT")
        assert forbidden.search(query) is None
