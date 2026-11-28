import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.context.build import build_context
from devxkit.context.models import (
    CONTEXT_GENERATOR,
    CONTEXT_MANIFEST_FILENAME,
    CONTEXT_SCHEMA_VERSION,
    LEGACY_CONTEXT_OUTPUT_DIR,
)
from devxkit.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def _minimal_project(root: Path, *, project_toml: str | None = None) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    if project_toml is not None:
        (root / ".project.toml").write_text(project_toml, encoding="utf-8")


def _manifest_path(tmp_path: Path) -> Path:
    return tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME


def test_context_build_generates_context_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build"])

    assert result.exit_code == 0
    assert _manifest_path(tmp_path).is_file()


def test_context_json_contains_schema_version_and_generator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(_manifest_path(tmp_path).read_text(encoding="utf-8"))

    assert payload["schema_version"] == CONTEXT_SCHEMA_VERSION
    assert payload["generator"] == CONTEXT_GENERATOR


def test_context_json_lists_expected_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(_manifest_path(tmp_path).read_text(encoding="utf-8"))

    from devxkit.context.schema import validate_context_manifest

    validate_context_manifest(payload)
    assert "README.md" in payload["files"]
    assert "agent.md" in payload["files"]
    assert "commands.md" in payload["files"]
    assert CONTEXT_MANIFEST_FILENAME in payload["files"]
    assert payload["files"] == sorted(payload["files"])


def test_context_json_has_no_timestamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    raw = _manifest_path(tmp_path).read_text(encoding="utf-8")

    assert "Generated at" not in raw
    assert "generated_at" not in raw


def test_context_json_has_no_home_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    raw = _manifest_path(tmp_path).read_text(encoding="utf-8")

    assert "/home/" not in raw
    assert str(Path.home()) not in raw


def test_context_json_is_byte_identical_between_builds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    build_context(tmp_path)
    first = _manifest_path(tmp_path).read_text(encoding="utf-8")
    build_context(tmp_path)
    second = _manifest_path(tmp_path).read_text(encoding="utf-8")

    assert first == second


def test_readme_lists_context_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    readme = (tmp_path / ".agents" / "context" / "README.md").read_text(encoding="utf-8")

    assert "`context.json`" in readme
    assert "1. `context.json`" in readme
    assert "Context contract: `context.json`" in readme


def test_dry_run_lists_context_json_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build", "--dry-run"])

    assert result.exit_code == 0
    assert ".agents/context/context.json" in result.stdout
    assert not (tmp_path / ".agents").exists()


def test_context_json_includes_project_toml_commands_feature_when_declared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(
        tmp_path,
        project_toml='[commands]\nsafe = ["uv run pytest"]\n',
    )
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(_manifest_path(tmp_path).read_text(encoding="utf-8"))

    assert "project_toml_commands" in payload["features"]
    assert payload["features"] == sorted(payload["features"])


def test_context_json_uses_relative_output_dir_for_custom_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(
        tmp_path,
        project_toml=f'[context]\noutput_dir = "{LEGACY_CONTEXT_OUTPUT_DIR}"\n',
    )
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(
        (tmp_path / LEGACY_CONTEXT_OUTPUT_DIR / CONTEXT_MANIFEST_FILENAME).read_text()
    )

    assert payload["output_dir"] == LEGACY_CONTEXT_OUTPUT_DIR
    assert "/home/" not in json.dumps(payload)


def test_context_json_does_not_leak_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _minimal_project(tmp_path)
    (tmp_path / ".env").write_text("SECRET=must-not-appear\n", encoding="utf-8")
    (tmp_path / "secrets.sops.yaml").write_text("token: ENC[...]\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    raw = _manifest_path(tmp_path).read_text(encoding="utf-8")

    assert "must-not-appear" not in raw
    assert "ENC[...]" not in raw
