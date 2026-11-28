import json
from dataclasses import replace

from devxkit.db.models import (
    ColumnSnapshot,
    DatabaseSnapshot,
    ForeignKeySnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from devxkit.db.render_issues import render_issues
from devxkit.db.render_json import render_json
from devxkit.db.render_markdown import render_markdown
from devxkit.db.render_mermaid import render_mermaid


def sample_snapshot() -> DatabaseSnapshot:
    foreign_key = ForeignKeySnapshot(
        constraint_name="orders_user_id_fkey",
        source_schema="sales ops",
        source_table="order-items",
        source_columns=("user_id",),
        target_schema="public",
        target_table="user accounts",
        target_columns=("id",),
    )
    orders = TableSnapshot(
        schema="sales ops",
        name="order-items",
        kind="table",
        columns=(
            ColumnSnapshot("user_id", "bigint", 2, False, None, False, "public.user accounts.id"),
            ColumnSnapshot("id", "bigint", 1, False, None, True, None),
        ),
        primary_key=("id",),
        foreign_keys=(foreign_key,),
    )
    users = TableSnapshot(
        schema="public",
        name="user accounts",
        kind="table",
        columns=(ColumnSnapshot("id", "bigint", 1, False, None, True, None),),
        primary_key=("id",),
        foreign_keys=(),
    )
    return DatabaseSnapshot(
        project_name="example",
        engine="postgresql",
        generated_at="2026-06-20T10:00:00Z",
        schemas=(
            SchemaSnapshot("sales ops", (orders,)),
            SchemaSnapshot("public", (users,)),
        ),
    )


def test_json_renderer_produces_stable_nested_order() -> None:
    payload = json.loads(render_json(sample_snapshot()))

    assert list(payload) == ["project", "engine", "generated_at", "schemas"]
    assert [schema["name"] for schema in payload["schemas"]] == ["public", "sales ops"]
    columns = payload["schemas"][1]["tables"][0]["columns"]
    assert [column["name"] for column in columns] == ["id", "user_id"]


def test_json_renderer_sorts_tables_and_foreign_keys() -> None:
    original = sample_snapshot().schemas[0].tables[0]
    first_foreign_key = replace(original.foreign_keys[0], constraint_name="a_constraint")
    last_foreign_key = replace(original.foreign_keys[0], constraint_name="z_constraint")
    last_table = replace(
        original,
        schema="public",
        name="z_table",
        foreign_keys=(last_foreign_key, first_foreign_key),
    )
    first_table = replace(original, schema="public", name="a_table", foreign_keys=())
    snapshot = DatabaseSnapshot(
        "example",
        "postgresql",
        "2026-06-20T10:00:00Z",
        (SchemaSnapshot("public", (last_table, first_table)),),
    )

    tables = json.loads(render_json(snapshot))["schemas"][0]["tables"]

    assert [table["name"] for table in tables] == ["a_table", "z_table"]
    assert [key["constraint_name"] for key in tables[1]["foreign_keys"]] == [
        "a_constraint",
        "z_constraint",
    ]


def test_markdown_renderer_includes_metadata_tables_and_foreign_keys() -> None:
    rendered = render_markdown(sample_snapshot())

    assert "# Database Snapshot" in rendered
    assert "## Metadata" in rendered
    assert "### sales ops.order-items" in rendered
    assert "| user_id | bigint | No |" in rendered
    assert "## Foreign Keys" in rendered
    assert "orders_user_id_fkey" in rendered
    assert "public.user accounts(id)" in rendered


def test_mermaid_renderer_emits_valid_erd_and_relationship() -> None:
    rendered = render_mermaid(sample_snapshot())

    assert rendered.startswith("erDiagram\n")
    assert "PUBLIC_USER_ACCOUNTS ||--o{ SALES_OPS_ORDER_ITEMS" in rendered
    assert "orders_user_id_fkey" in rendered


def test_mermaid_renderer_sanitizes_entity_names() -> None:
    rendered = render_mermaid(sample_snapshot())

    assert "SALES_OPS_ORDER_ITEMS {" in rendered
    assert "PUBLIC_USER_ACCOUNTS {" in rendered
    assert "sales ops" not in rendered
    assert "order-items" not in rendered


def test_mermaid_renderer_handles_empty_snapshot() -> None:
    snapshot = DatabaseSnapshot("empty", "postgresql", "2026-06-20T10:00:00Z", ())

    assert render_mermaid(snapshot) == "erDiagram\n    %% No tables found\n"


def test_issues_renderer_reports_tables_without_primary_keys() -> None:
    table = replace(sample_snapshot().schemas[1].tables[0], primary_key=())
    snapshot = replace(sample_snapshot(), schemas=(SchemaSnapshot("public", (table,)),))

    rendered = render_issues(snapshot)

    assert "# Database Snapshot Issues" in rendered
    assert "Table without primary key: `public.user accounts`" in rendered
