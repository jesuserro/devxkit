import json
import os
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from typer.testing import CliRunner

from devxkit.main import app

pytestmark = pytest.mark.integration

FIXTURE_SCHEMA = "devxkit_snapshot_test"
FIXTURE_SQL = Path(__file__).parent / "fixtures" / "postgres" / "basic_schema.sql"


def _test_database_url() -> str:
    dsn = os.environ.get("DEVXKIT_TEST_DATABASE_URL", "")
    if not dsn:
        pytest.skip("DEVXKIT_TEST_DATABASE_URL is not set; PostgreSQL smoke skipped")
    return dsn


def _write_project_config(root: Path) -> None:
    (root / ".project.toml").write_text(
        f"""
[project]
name = "devxkit-postgres-smoke"

[db]
engine = "postgresql"
url_env = "DATABASE_URL"
schemas = ["{FIXTURE_SCHEMA}"]
docs_output_dir = "docs/db"

[db.snapshot.outputs]
issues = true
""".strip()
        + "\n",
        encoding="utf-8",
    )


def test_postgresql_snapshot_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dsn = _test_database_url()
    fixture_sql = FIXTURE_SQL.read_text(encoding="utf-8")
    cleanup_sql = f"DROP SCHEMA IF EXISTS {FIXTURE_SCHEMA} CASCADE"

    try:
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(cleanup_sql)
            connection.execute(fixture_sql)

        _write_project_config(tmp_path)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("DATABASE_URL", dsn)

        result = CliRunner().invoke(app, ["db", "snapshot"])
        if result.exit_code != 0:
            pytest.fail("devxkit db snapshot failed during PostgreSQL smoke")

        output_dir = tmp_path / "docs" / "db"
        expected_files = ("snapshot.json", "snapshot.md", "erd.mmd", "issues.md")
        for filename in expected_files:
            assert (output_dir / filename).is_file()

        payload = json.loads((output_dir / "snapshot.json").read_text(encoding="utf-8"))
        tables = payload["schemas"][0]["tables"]
        assert [table["name"] for table in tables] == ["authors", "book_authors", "books"]
        relationships = {
            foreign_key["constraint_name"]
            for table in tables
            for foreign_key in table["foreign_keys"]
        }
        assert relationships == {
            "fk_book_authors_author",
            "fk_book_authors_book",
            "fk_books_author",
        }

        markdown = (output_dir / "snapshot.md").read_text(encoding="utf-8")
        assert "devxkit_snapshot_test.authors" in markdown
        assert "devxkit_snapshot_test.book_authors" in markdown

        mermaid = (output_dir / "erd.mmd").read_text(encoding="utf-8")
        assert "DEVXKIT_SNAPSHOT_TEST_AUTHORS ||--o{" in mermaid
        assert "DEVXKIT_SNAPSHOT_TEST_BOOKS ||--o{" in mermaid

        artifacts = "".join(
            (output_dir / filename).read_text(encoding="utf-8") for filename in expected_files
        )
        password = conninfo_to_dict(dsn).get("password", "")
        if dsn in artifacts or (password and password in artifacts):
            pytest.fail("database credentials appeared in generated artifacts")

        check_result = CliRunner().invoke(app, ["db", "snapshot", "--check"])
        if check_result.exit_code != 0:
            pytest.fail("devxkit db snapshot --check failed during PostgreSQL smoke")
        assert "Result: PASS" in check_result.stdout
        assert dsn not in check_result.stdout
        if password:
            assert password not in check_result.stdout
    finally:
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(cleanup_sql)
