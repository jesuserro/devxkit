from pathlib import Path

from typer.testing import CliRunner

from devxkit.db.introspect import DatabaseIntrospectionError
from devxkit.db.models import DatabaseSnapshot
from devxkit.main import app

runner = CliRunner()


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


def test_db_snapshot_cli_uses_mocked_introspection(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:secret@localhost/example")

    def fake_introspection(**kwargs) -> DatabaseSnapshot:
        assert kwargs["project_name"] == "example"
        assert kwargs["dsn"].startswith("postgresql://")
        return DatabaseSnapshot("example", "postgresql", kwargs["generated_at"], ())

    monkeypatch.setattr("devxkit.db.snapshot_run.introspect_database", fake_introspection)

    result = runner.invoke(app, ["db", "snapshot"])

    assert result.exit_code == 0
    assert "secret" not in result.stdout
    assert (tmp_path / "docs/db/snapshot.json").is_file()
    assert (tmp_path / "docs/db/snapshot.md").is_file()
    assert (tmp_path / "docs/db/erd.mmd").is_file()
    assert (tmp_path / "docs/db/issues.md").is_file()


def test_db_snapshot_cli_redacts_connection_errors(tmp_path: Path, monkeypatch) -> None:
    dsn = "postgresql://user:do-not-print@localhost/example"
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", dsn)

    def failed_introspection(**_kwargs) -> DatabaseSnapshot:
        raise DatabaseIntrospectionError("database connection or introspection failed")

    monkeypatch.setattr("devxkit.db.snapshot_run.introspect_database", failed_introspection)

    result = runner.invoke(app, ["db", "snapshot"])

    assert result.exit_code == 1
    assert "database connection or introspection failed" in result.stderr
    assert dsn not in result.stderr
    assert "do-not-print" not in result.stderr


def test_db_snapshot_cli_can_omit_issues_output(tmp_path: Path, monkeypatch) -> None:
    _write_config(tmp_path)
    with (tmp_path / ".project.toml").open("a", encoding="utf-8") as config:
        config.write("\n[db.snapshot.outputs]\nissues = false\n")
    output_dir = tmp_path / "docs" / "db"
    output_dir.mkdir(parents=True)
    (output_dir / "issues.md").write_text("stale\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test.invalid/example")
    monkeypatch.setattr(
        "devxkit.db.snapshot_run.introspect_database",
        lambda **kwargs: DatabaseSnapshot("example", "postgresql", kwargs["generated_at"], ()),
    )

    result = runner.invoke(app, ["db", "snapshot"])

    assert result.exit_code == 0
    assert not (output_dir / "issues.md").exists()
