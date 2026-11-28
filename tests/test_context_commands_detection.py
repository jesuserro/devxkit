from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.context.build import build_context
from devxkit.context.command_detection import (
    classify_safe_make_targets,
    detect_risky_targets,
    filter_simple_make_targets,
)
from devxkit.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def _project(root: Path, makefile: str | None = None) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    if makefile is not None:
        (root / "Makefile").write_text(makefile, encoding="utf-8")


def _build_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0
    return (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")


def test_filter_simple_make_targets_skips_pattern_targets() -> None:
    targets = filter_simple_make_targets(("test", "%.o", "path/target", "lint"))

    assert targets == ("lint", "test")


def test_classify_safe_targets_groups_by_category() -> None:
    categories = dict(
        classify_safe_make_targets(
            ("test-ci", "lint", "deploy", "devxkit-check", "bats-docs", "install")
        )
    )

    assert categories["Project validation"] == ("devxkit-check",)
    assert categories["Project tests"] == ("test-ci",)
    assert categories["Project linting"] == ("lint",)
    assert categories["Documentation checks"] == ("bats-docs",)


def test_detect_risky_targets_uses_denylist() -> None:
    risky = detect_risky_targets(
        ("install", "update", "deploy", "release", "apply", "secrets-check", "restore", "test")
    )

    assert risky == ("apply", "deploy", "install", "release", "restore", "secrets-check", "update")


def test_commands_md_without_makefile_does_not_invent_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    commands = _build_commands(tmp_path, monkeypatch)

    assert "No Makefile detected." in commands
    assert "`make test-ci`" not in commands
    assert "`make lint`" not in commands


def test_commands_md_lists_safe_targets_by_category(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        "test-ci:\n\t@true\nlint:\n\t@true\nbats-docs:\n\t@true\n",
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Makefile-detected safe commands" in commands
    assert "### Project tests" in commands
    assert "### Project linting" in commands
    assert "### Documentation checks" in commands
    assert "- `make test-ci`" in commands
    assert "- `make lint`" in commands
    assert "- `make bats-docs`" in commands


def test_commands_md_excludes_risky_targets_from_safe_sections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        "\n".join(
            (
                "test:",
                "\t@true",
                "install:",
                "\t@true",
                "update:",
                "\t@true",
                "deploy:",
                "\t@true",
                "release:",
                "\t@true",
                "apply:",
                "\t@true",
                "secrets-check:",
                "\t@true",
                "restore:",
                "\t@true",
            )
        )
        + "\n",
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `make test`" in commands
    for risky in (
        "install",
        "update",
        "deploy",
        "release",
        "apply",
        "secrets-check",
        "restore",
    ):
        assert f"`make {risky}`" not in commands


def test_commands_md_lists_excluded_risky_targets_detected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, "install:\n\t@true\ndeploy:\n\t@true\n")
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Excluded risky targets detected" in commands
    assert "- `install`" in commands
    assert "- `deploy`" in commands


def test_commands_md_orders_safe_targets_deterministically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, "test-fast:\n\t@true\ntest:\n\t@true\ntest-ci:\n\t@true\n")
    commands = _build_commands(tmp_path, monkeypatch)

    tests_section = commands.split("### Project tests", maxsplit=1)[1].split("###", maxsplit=1)[0]
    assert tests_section.index("`make test`") < tests_section.index("`make test-ci`")
    assert tests_section.index("`make test-ci`") < tests_section.index("`make test-fast`")


def test_commands_md_has_no_timestamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _project(tmp_path, "test:\n\t@true\n")
    commands = _build_commands(tmp_path, monkeypatch)

    assert "Generated at:" not in commands


def test_commands_md_is_identical_between_consecutive_builds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, "test-ci:\n\t@true\nlint:\n\t@true\ninstall:\n\t@true\n")
    monkeypatch.chdir(tmp_path)

    build_context(tmp_path)
    first = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")
    build_context(tmp_path)
    second = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")

    assert first == second


def test_commands_md_documents_conservative_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, "test:\n\t@true\n")
    commands = _build_commands(tmp_path, monkeypatch)

    assert "Static conservative detection" in commands
    assert "Commands are not executed to build this list." in commands


def test_commands_md_references_agent_and_project_docs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    commands = _build_commands(tmp_path, monkeypatch)

    assert "`agent.md`" in commands
    assert "Prefer project docs" in commands
    assert "not absolute authorization for agents" in commands


def test_commands_md_includes_human_only_categories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path)
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Human-only / excluded command categories" in commands
    assert "install/update/apply/deploy/release/secrets/restore/migrate" in commands
