import json
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.db.compare import (
    SnapshotLoadError,
    compare_snapshots,
    format_diff_summary,
    load_snapshot_from_json,
)
from devxkit.db.models import (
    ColumnSnapshot,
    DatabaseSnapshot,
    ForeignKeySnapshot,
    SchemaSnapshot,
    TableSnapshot,
)
from devxkit.db.render_json import render_json
from devxkit.main import app

runner = CliRunner()

SECRET_MARKERS = (
    "postgresql://admin:secret@localhost/db",
    "admin:secret",
    "must-not-leak",
)


def _write_config(root: Path) -> None:
    (root / ".project.toml").write_text(
        """
[project]
name = "example"

[db]
engine = "postgresql"
url_env = "DATABASE_URL"
schemas = ["public"]
docs_output_dir = "docs/db"
""".strip()
        + "\n",
        encoding="utf-8",
    )


def _users_table(*, extra_column: str | None = None) -> TableSnapshot:
    columns = [
        ColumnSnapshot("id", "bigint", 1, False, None, True, None),
    ]
    if extra_column:
        columns.append(ColumnSnapshot(extra_column, "text", 2, True, None, False, None))
    return TableSnapshot(
        schema="public",
        name="users",
        kind="table",
        columns=tuple(columns),
        primary_key=("id",),
        foreign_keys=(),
    )


def _orders_table(*, include_fk: bool = True) -> TableSnapshot:
    foreign_keys: tuple[ForeignKeySnapshot, ...] = ()
    user_fk: str | None = None
    if include_fk:
        foreign_keys = (
            ForeignKeySnapshot(
                constraint_name="orders_user_id_fkey",
                source_schema="public",
                source_table="orders",
                source_columns=("user_id",),
                target_schema="public",
                target_table="users",
                target_columns=("id",),
            ),
        )
        user_fk = "public.users.id"
    return TableSnapshot(
        schema="public",
        name="orders",
        kind="table",
        columns=(
            ColumnSnapshot("id", "bigint", 1, False, None, True, None),
            ColumnSnapshot("user_id", "bigint", 2, False, None, False, user_fk),
        ),
        primary_key=("id",),
        foreign_keys=foreign_keys,
    )


def _snapshot(
    *,
    generated_at: str = "2026-06-20T10:00:00Z",
    users: TableSnapshot | None = None,
    orders: TableSnapshot | None = None,
) -> DatabaseSnapshot:
    tables: list[TableSnapshot] = []
    if users is not None:
        tables.append(users)
    if orders is not None:
        tables.append(orders)
    return DatabaseSnapshot(
        project_name="example",
        engine="postgresql",
        generated_at=generated_at,
        schemas=(SchemaSnapshot("public", tuple(tables)),),
    )


def _assert_no_secrets(output: str) -> None:
    for marker in SECRET_MARKERS:
        assert marker not in output


def test_compare_ignores_generated_at() -> None:
    left = _snapshot(generated_at="2026-06-20T10:00:00Z")
    right = _snapshot(generated_at="2026-06-21T12:00:00Z")
    assert compare_snapshots(left, right) is None


def test_compare_ignores_schema_ordering() -> None:
    users = _users_table()
    orders = _orders_table()
    left = DatabaseSnapshot(
        "example",
        "postgresql",
        "2026-06-20T10:00:00Z",
        (
            SchemaSnapshot("public", (users, orders)),
            SchemaSnapshot("audit", ()),
        ),
    )
    right = DatabaseSnapshot(
        "other",
        "postgresql",
        "2026-06-21T12:00:00Z",
        (
            SchemaSnapshot("audit", ()),
            SchemaSnapshot("public", (orders, users)),
        ),
    )
    assert compare_snapshots(left, right) is None


def test_compare_detects_added_table() -> None:
    committed = _snapshot(users=_users_table())
    current = _snapshot(users=_users_table(), orders=_orders_table())
    diff = compare_snapshots(committed, current)
    assert diff is not None
    assert diff.added_tables == ("public.orders",)
    assert "Added tables" in "\n".join(format_diff_summary(diff))


def test_compare_detects_removed_table() -> None:
    committed = _snapshot(users=_users_table(), orders=_orders_table())
    current = _snapshot(users=_users_table())
    diff = compare_snapshots(committed, current)
    assert diff is not None
    assert diff.removed_tables == ("public.orders",)


def test_compare_detects_changed_column() -> None:
    committed = _snapshot(users=_users_table())
    changed_users = replace(_users_table().columns[0], data_type="integer")
    current = _snapshot(users=replace(_users_table(), columns=(changed_users,)))
    diff = compare_snapshots(committed, current)
    assert diff is not None
    assert diff.changed_columns == ("public.users.id",)
    assert diff.changed_tables == ("public.users",)


def test_load_snapshot_from_json_roundtrip() -> None:
    original = _snapshot(users=_users_table(), orders=_orders_table())
    loaded = load_snapshot_from_json(render_json(original))
    assert compare_snapshots(original, loaded) is None


def test_load_snapshot_from_json_rejects_invalid_payload() -> None:
    with pytest.raises(SnapshotLoadError):
        load_snapshot_from_json("{not-json")


def test_db_snapshot_check_missing_snapshot_file(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost/example")

    result = runner.invoke(app, ["db", "snapshot", "--check"])

    assert result.exit_code == 1
    assert "Database snapshot check: FAIL" in result.stdout
    assert "Missing snapshot file: docs/db/snapshot.json" in result.stdout
    assert "Run: devxkit db snapshot" in result.stdout
    _assert_no_secrets(result.stdout + result.stderr)


def test_db_snapshot_check_invalid_snapshot_json(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    output_dir = tmp_path / "docs" / "db"
    output_dir.mkdir(parents=True)
    (output_dir / "snapshot.json").write_text("{invalid", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost/example")

    result = runner.invoke(app, ["db", "snapshot", "--check"])

    assert result.exit_code == 1
    assert "Invalid snapshot file: docs/db/snapshot.json" in result.stdout
    _assert_no_secrets(result.stdout + result.stderr)


def test_db_snapshot_check_passes_when_schema_matches(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    snapshot = _snapshot(users=_users_table(), orders=_orders_table())
    output_dir = tmp_path / "docs" / "db"
    output_dir.mkdir(parents=True)
    (output_dir / "snapshot.json").write_text(render_json(snapshot), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost/example")
    monkeypatch.setattr(
        "devxkit.db.check.introspect_database",
        lambda **_kwargs: _snapshot(users=_users_table(), orders=_orders_table()),
    )

    result = runner.invoke(app, ["db", "snapshot", "--check"])

    assert result.exit_code == 0
    assert "Database snapshot check: OK" in result.stdout
    assert "Current schema matches docs/db/snapshot.json" in result.stdout
    assert "Result: PASS" in result.stdout
    _assert_no_secrets(result.stdout + result.stderr)


def test_db_snapshot_check_reports_drift(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    committed = _snapshot(users=_users_table())
    output_dir = tmp_path / "docs" / "db"
    output_dir.mkdir(parents=True)
    (output_dir / "snapshot.json").write_text(render_json(committed), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost/example")
    monkeypatch.setattr(
        "devxkit.db.check.introspect_database",
        lambda **_kwargs: _snapshot(users=_users_table(), orders=_orders_table()),
    )

    result = runner.invoke(app, ["db", "snapshot", "--check"])

    assert result.exit_code == 1
    assert "Database snapshot check: FAIL" in result.stdout
    assert "Current schema differs from docs/db/snapshot.json" in result.stdout
    assert "Added tables" in result.stdout
    assert "`public.orders`" in result.stdout
    assert "Run: devxkit db snapshot" in result.stdout


def test_db_snapshot_check_does_not_write_files(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    output_dir = tmp_path / "docs" / "db"
    output_dir.mkdir(parents=True)
    committed = _snapshot(users=_users_table())
    snapshot_json = render_json(committed)
    (output_dir / "snapshot.json").write_text(snapshot_json, encoding="utf-8")
    for filename, content in {
        "snapshot.md": "# stale\n",
        "erd.mmd": "graph TD\n",
        "issues.md": "# stale issues\n",
    }.items():
        path = output_dir / filename
        path.write_text(content, encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:must-not-leak@localhost/example")
    monkeypatch.setattr(
        "devxkit.db.check.introspect_database",
        lambda **_kwargs: committed,
    )

    result = runner.invoke(app, ["db", "snapshot", "--check"])

    assert result.exit_code == 0
    assert (output_dir / "snapshot.json").read_text(encoding="utf-8") == snapshot_json
    for filename in ("snapshot.md", "erd.mmd", "issues.md"):
        path = output_dir / filename
        assert (
            path.read_text(encoding="utf-8")
            == {
                "snapshot.md": "# stale\n",
                "erd.mmd": "graph TD\n",
                "issues.md": "# stale issues\n",
            }[filename]
        )
    _assert_no_secrets(result.stdout + result.stderr)


def test_db_snapshot_check_dsn_not_leaked(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    output_dir = tmp_path / "docs" / "db"
    output_dir.mkdir(parents=True)
    (output_dir / "snapshot.json").write_text(
        render_json(_snapshot(users=_users_table())), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://admin:secret@localhost/db")
    monkeypatch.setattr(
        "devxkit.db.check.introspect_database",
        lambda **_kwargs: _snapshot(users=_users_table()),
    )

    result = runner.invoke(app, ["db", "snapshot", "--check"])

    assert result.exit_code == 0
    _assert_no_secrets(result.stdout + result.stderr)


def test_db_snapshot_normal_mode_still_writes_files(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost/example")
    monkeypatch.setattr(
        "devxkit.db.snapshot_run.introspect_database",
        lambda **_kwargs: _snapshot(users=_users_table()),
    )

    result = runner.invoke(app, ["db", "snapshot"])

    assert result.exit_code == 0
    assert (tmp_path / "docs/db/snapshot.json").is_file()
    payload = json.loads((tmp_path / "docs/db/snapshot.json").read_text(encoding="utf-8"))
    assert payload["schemas"][0]["tables"][0]["name"] == "users"
