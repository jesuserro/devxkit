from pathlib import Path

import pytest

from devxkit.db.config import (
    ConfigError,
    discover_project_config,
    load_project_db_config,
    resolve_database_dsn,
)


def _write_config(path: Path, db_block: str) -> Path:
    config = path / ".project.toml"
    config.write_text(f'[project]\nname = "example"\n\n{db_block}\n', encoding="utf-8")
    return config


def test_project_config_discovery_walks_upward(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        '[db]\nengine = "postgresql"\nurl_env = "DATABASE_URL"',
    )
    nested = tmp_path / "src" / "service"
    nested.mkdir(parents=True)

    assert discover_project_config(nested) == config


def test_missing_project_config_fails_clearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "is_file", lambda _path: False)
    with pytest.raises(ConfigError, match=r"\.project\.toml not found"):
        discover_project_config(tmp_path)


def test_missing_db_section_fails_clearly(tmp_path: Path) -> None:
    config = _write_config(tmp_path, "")

    with pytest.raises(ConfigError, match=r"missing \[db\]"):
        load_project_db_config(config)


def test_unsupported_engine_fails_clearly(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        '[db]\nengine = "sqlite"\nurl_env = "DATABASE_URL"',
    )

    with pytest.raises(ConfigError, match="unsupported database engine: sqlite"):
        load_project_db_config(config)


def test_missing_url_environment_name_fails_clearly(tmp_path: Path) -> None:
    config = _write_config(tmp_path, '[db]\nengine = "postgresql"')

    with pytest.raises(ConfigError, match=r"\[db\]\.url_env"):
        load_project_db_config(config)


def test_missing_database_environment_variable_does_not_expose_values(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        '[db]\nengine = "postgresql"\nurl_env = "DATABASE_URL"',
    )

    loaded = load_project_db_config(config)
    with pytest.raises(ConfigError) as error:
        resolve_database_dsn(loaded, environ={"DATABASE_URL": ""})

    message = str(error.value)
    assert "DATABASE_URL" in message
    assert "postgresql://" not in message


def test_db_config_defaults_are_safe_and_project_relative(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        '[db]\nengine = "postgresql"\nurl_env = "DATABASE_URL"',
    )

    loaded = load_project_db_config(config)

    assert loaded.schemas is None
    assert loaded.exclude_schemas == ("information_schema", "pg_catalog")
    assert loaded.output_dir == tmp_path / "docs" / "db"
    assert loaded.url_env == "DATABASE_URL"
    assert loaded.include_issues is True
    assert "postgresql://" not in repr(loaded)


def test_db_config_can_disable_issues_output(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        """[db]
engine = "postgresql"
url_env = "DATABASE_URL"

[db.snapshot.outputs]
issues = false""",
    )

    assert load_project_db_config(config).include_issues is False


def test_db_config_rejects_non_boolean_issues_output(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        """[db]
engine = "postgresql"
url_env = "DATABASE_URL"

[db.snapshot.outputs]
issues = 'yes'""",
    )

    with pytest.raises(ConfigError, match=r"\[db\.snapshot\.outputs\]\.issues"):
        load_project_db_config(config)
