from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.db.introspect import DatabaseIntrospectionError
from devxkit.db.models import DatabaseSnapshot
from devxkit.main import app
from tests.cli_assertions import assert_command_options

runner = CliRunner()
SECRET_DSN = "postgresql://user:must-not-leak@localhost/example"


def _minimal_project(root: Path) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")


def _db_project_config(root: Path) -> None:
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


def _assert_no_secrets(output: str) -> None:
    assert SECRET_DSN not in output
    assert "must-not-leak" not in output


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def test_context_help_shows_refresh() -> None:
    result = runner.invoke(app, ["context", "--help"])

    assert result.exit_code == 0
    assert "refresh" in result.stdout
    assert "build" in result.stdout


def test_context_refresh_help_shows_project_root_and_dry_run() -> None:
    result = runner.invoke(app, ["context", "refresh", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("context", "refresh"),
        includes=("--project-root", "--dry-run"),
    )


def test_context_refresh_fails_when_db_env_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "refresh"])

    assert result.exit_code == 2
    assert "ERROR: database environment variable is missing or empty: DATABASE_URL" in result.stderr
    _assert_no_secrets(result.stderr)
    assert not (tmp_path / "docs" / "db").exists()
    assert not (tmp_path / ".agents").exists()


def test_context_refresh_runs_db_snapshot_before_context_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", SECRET_DSN)
    call_order: list[str] = []

    def fake_snapshot(_config_path: Path, **_kwargs):
        call_order.append("snapshot")
        from devxkit.db.snapshot_run import DbSnapshotResult

        output_dir = tmp_path / "docs" / "db"
        output_dir.mkdir(parents=True)
        for name in ("snapshot.json", "snapshot.md", "erd.mmd", "issues.md"):
            (output_dir / name).write_text(f"{name}\n", encoding="utf-8")
        return DbSnapshotResult(
            project_root=tmp_path,
            output_dir=output_dir,
            written=tuple(
                output_dir / name
                for name in ("snapshot.json", "snapshot.md", "erd.mmd", "issues.md")
            ),
            url_env="DATABASE_URL",
        )

    def fake_build(_start: Path, *, dry_run: bool = False, skip_live_db: bool = False):  # noqa: ARG001
        call_order.append("build")
        assert skip_live_db is True
        from devxkit.context.models import ContextBuildResult

        output_dir = tmp_path / ".agents" / "context"
        output_dir.mkdir(parents=True)
        (output_dir / "README.md").write_text("# context\n", encoding="utf-8")
        return ContextBuildResult(
            project_root=tmp_path,
            output_dir=output_dir,
            written=(output_dir / "README.md",),
            warnings=(),
        )

    monkeypatch.setattr("devxkit.context.refresh.run_db_snapshot", fake_snapshot)
    monkeypatch.setattr("devxkit.context.refresh.build_context", fake_build)

    result = runner.invoke(app, ["context", "refresh"])

    assert result.exit_code == 0
    assert call_order == ["snapshot", "build"]
    assert "DB snapshot: enabled ([db].url_env = DATABASE_URL)" in result.stdout
    _assert_no_secrets(result.stdout)


def test_context_refresh_db_failure_does_not_run_context_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", SECRET_DSN)
    build_called = False

    def fail_snapshot(_config_path: Path, **_kwargs):
        raise DatabaseIntrospectionError("database connection or introspection failed")

    def fake_build(*_args, **_kwargs):
        nonlocal build_called
        build_called = True
        raise AssertionError("build_context should not run after DB failure")

    monkeypatch.setattr("devxkit.context.refresh.run_db_snapshot", fail_snapshot)
    monkeypatch.setattr("devxkit.context.refresh.build_context", fake_build)

    result = runner.invoke(app, ["context", "refresh"])

    assert result.exit_code == 1
    assert "database connection or introspection failed" in result.stderr
    assert build_called is False
    _assert_no_secrets(result.stderr)


def test_context_refresh_project_root_option(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "repo"
    nested = project / "src" / "pkg"
    nested.mkdir(parents=True)
    _minimal_project(project)
    monkeypatch.chdir(nested)

    result = runner.invoke(app, ["context", "refresh", "--project-root", str(project), "--dry-run"])

    assert result.exit_code == 0
    assert f"Refreshing context for: {project.resolve()}" in result.stdout
    assert "DB snapshot: skipped ([db] not configured)" in result.stdout


def test_context_refresh_dry_run_writes_nothing_from_clean_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", SECRET_DSN)

    assert not (tmp_path / "docs" / "db").exists()
    assert not (tmp_path / ".agents").exists()

    result = runner.invoke(app, ["context", "refresh", "--dry-run"])

    assert result.exit_code == 0
    assert "DB snapshot: would run ([db].url_env = DATABASE_URL)" in result.stdout
    assert "Database snapshot would write (read-only introspection):" in result.stdout
    assert "Context plan validated:" in result.stdout
    assert not (tmp_path / "docs" / "db").exists()
    assert not (tmp_path / ".agents").exists()
    _assert_no_secrets(result.stdout)


def _write_canonical_db_docs(root: Path) -> None:
    db_dir = root / "docs" / "db"
    db_dir.mkdir(parents=True)
    (db_dir / "snapshot.json").write_text('{"schemas":[]}\n', encoding="utf-8")
    (db_dir / "snapshot.md").write_text("# Snapshot\n", encoding="utf-8")
    (db_dir / "erd.mmd").write_text("erDiagram\n", encoding="utf-8")
    (db_dir / "issues.md").write_text("# Issues\n", encoding="utf-8")


def test_build_context_packages_canonical_db_docs_with_skip_live_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    _write_canonical_db_docs(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    def fail_introspect(**_kwargs) -> DatabaseSnapshot:
        raise AssertionError("introspect_database must not run when skip_live_db=True")

    monkeypatch.setattr("devxkit.context.build.introspect_database", fail_introspect)

    from devxkit.context.build import build_context

    build_context(tmp_path, skip_live_db=True)

    db_dir = tmp_path / ".agents" / "context" / "db"
    for filename in ("README.md", "snapshot.json", "snapshot.md", "erd.mmd", "issues.md"):
        assert (db_dir / filename).is_file(), filename
    assert (db_dir / "snapshot.md").read_text(encoding="utf-8") == "# Snapshot\n"


def test_context_build_without_skip_live_db_does_not_package_canonical_docs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    _write_canonical_db_docs(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    db_dir = tmp_path / ".agents" / "context" / "db"
    assert (db_dir / "README.md").is_file()
    assert not (db_dir / "snapshot.json").exists()
    assert not (db_dir / "snapshot.md").exists()


def test_context_refresh_skips_live_db_during_build_when_db_configured(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", SECRET_DSN)
    introspect_calls = 0

    def count_introspect(**kwargs) -> DatabaseSnapshot:
        nonlocal introspect_calls
        introspect_calls += 1
        return DatabaseSnapshot("example", "postgresql", kwargs["generated_at"], ())

    monkeypatch.setattr("devxkit.db.snapshot_run.introspect_database", count_introspect)

    result = runner.invoke(app, ["context", "refresh"])

    assert result.exit_code == 0
    assert introspect_calls == 1
    db_dir = tmp_path / ".agents" / "context" / "db"
    for filename in ("README.md", "snapshot.json", "snapshot.md", "erd.mmd", "issues.md"):
        assert (db_dir / filename).is_file(), filename
    db_readme = (db_dir / "README.md").read_text(encoding="utf-8")
    assert "canonical docs under `docs/db/` were packaged" in db_readme


def test_context_build_still_works_without_database_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    _db_project_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    issues = (tmp_path / ".agents" / "context" / "issues.md").read_text(encoding="utf-8")
    assert "DATABASE_URL" in issues
    assert "DB snapshot skipped" in issues
