from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.context.build import build_context
from devxkit.context.command_declarations import load_command_declarations
from devxkit.context.command_validation import validate_command
from devxkit.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def _project(
    root: Path,
    *,
    makefile: str | None = None,
    project_toml: str | None = None,
) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")
    if makefile is not None:
        (root / "Makefile").write_text(makefile, encoding="utf-8")
    if project_toml is not None:
        (root / ".project.toml").write_text(project_toml, encoding="utf-8")


def _build_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["context", "build"])
    assert result.exit_code == 0
    return (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")


def test_without_commands_section_preserves_makefile_only_behavior(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, makefile="test-ci:\n\t@true\n")
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Makefile-detected safe commands" in commands
    assert "### Project tests" in commands
    assert "- `make test-ci`" in commands
    assert "## Project-declared safe commands" not in commands


def test_safe_valid_appears_in_project_declared_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = ["uv run pytest", "make custom-check"]\n',
        makefile="custom-check:\n\t@true\n",
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Project-declared safe commands" in commands
    assert "- `uv run pytest`" in commands
    assert "- `make custom-check`" in commands


def test_human_only_valid_appears_in_project_declared_human_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, project_toml='[commands]\nhuman_only = ["make install"]\n')
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Project-declared human-only commands" in commands
    assert "Require explicit human instruction" in commands
    assert "- `make install`" in commands


def test_safe_make_install_is_rejected_not_listed_as_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, project_toml='[commands]\nsafe = ["make install"]\n')
    commands = _build_commands(tmp_path, monkeypatch)

    assert "## Rejected project command declarations" in commands
    assert "- `make install` — global_denylist" in commands
    assert "## Project-declared safe commands" not in commands


def test_shell_metacharacters_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, project_toml='[commands]\nsafe = ["make test && make lint"]\n')
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `make test && make lint` — shell_metacharacter" in commands


def test_git_chezmoi_and_sops_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml=(
            "[commands]\n"
            'safe = ["git status", "chezmoi apply", "sops --decrypt secrets.sops.yaml"]\n'
        ),
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `git status` — forbidden_prefix" in commands
    assert "- `chezmoi apply` — forbidden_prefix" in commands
    assert (
        "- `sops --decrypt secrets.sops.yaml` — forbidden_prefix" in commands
        or "- `sops --decrypt secrets.sops.yaml` — forbidden_path_token" in commands
    )


def test_makefile_and_toml_deduplicate_make_test_ci(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        makefile="test-ci:\n\t@true\n",
        project_toml='[commands]\nsafe = ["make test-ci"]\n',
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert commands.count("`make test-ci`") == 1
    assert "## Project-declared safe commands" in commands
    makefile_section = commands.split("## Makefile-detected safe commands", maxsplit=1)[1]
    assert "`make test-ci`" not in makefile_section.split("## Excluded risky targets detected")[0]


def test_commands_md_orders_declarations_deterministically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = ["uv run pytest", "make lint", "make test-ci"]\n',
        makefile="lint:\n\t@true\ntest-ci:\n\t@true\n",
    )
    commands = _build_commands(tmp_path, monkeypatch)

    safe_section = commands.split("## Project-declared safe commands", maxsplit=1)[1].split(
        "##", maxsplit=1
    )[0]
    assert safe_section.index("`make lint`") < safe_section.index("`make test-ci`")
    assert safe_section.index("`make test-ci`") < safe_section.index("`uv run pytest`")


def test_commands_md_is_identical_with_project_toml_between_builds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        makefile="test-ci:\n\t@true\ninstall:\n\t@true\n",
        project_toml=(
            "[commands]\n"
            'safe = ["make test-ci", "make install"]\n'
            'human_only = ["make install"]\n'
            'notes = ["Run make test-ci before PR."]\n'
        ),
    )
    monkeypatch.chdir(tmp_path)

    build_context(tmp_path)
    first = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")
    build_context(tmp_path)
    second = (tmp_path / ".agents" / "context" / "commands.md").read_text(encoding="utf-8")

    assert first == second


def test_invalid_safe_entry_type_does_not_crash_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = [1, "make test-ci"]\n',
        makefile="test-ci:\n\t@true\n",
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `make test-ci`" in commands
    issues = (tmp_path / ".agents" / "context" / "issues.md").read_text(encoding="utf-8")
    assert "Invalid [commands].safe[0]" in issues


def test_project_notes_appear_in_notes_section(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nnotes = ["Run make test-ci before opening a PR."]\n',
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "Run make test-ci before opening a PR." in commands


def test_build_does_not_invoke_subprocess_for_command_declarations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = ["make test-ci"]\n',
        makefile="test-ci:\n\t@true\n",
    )

    def unexpected_subprocess(*_args, **_kwargs):
        raise AssertionError("command declarations must not invoke subprocess")

    monkeypatch.setattr("devxkit.context.build.subprocess.run", unexpected_subprocess)
    _build_commands(tmp_path, monkeypatch)


def test_command_declarations_do_not_leak_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = ["make test-ci"]\n',
        makefile="test-ci:\n\t@true\n",
    )
    (tmp_path / ".env").write_text("SECRET=must-not-appear\n", encoding="utf-8")
    (tmp_path / "secrets.sops.yaml").write_text("token: ENC[...]\n", encoding="utf-8")
    commands = _build_commands(tmp_path, monkeypatch)

    assert "must-not-appear" not in commands
    assert "ENC[...]" not in commands


def test_safe_toml_works_without_makefile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, project_toml='[commands]\nsafe = ["uv run pytest"]\n')
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `uv run pytest`" in commands
    assert "No Makefile detected." in commands


def test_unknown_command_form_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, project_toml='[commands]\nsafe = ["./scripts/check.sh"]\n')
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `./scripts/check.sh` — unknown_command_form" in commands


def test_devxkit_context_build_dry_run_allowed_in_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = ["devxkit context build --dry-run"]\n',
    )
    commands = _build_commands(tmp_path, monkeypatch)

    declared = commands.split("## Project-declared safe commands", maxsplit=1)[1].split(
        "##", maxsplit=1
    )[0]
    assert "`devxkit context build --dry-run`" in declared


def test_docker_compose_up_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, project_toml='[commands]\nsafe = ["docker compose up"]\n')
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `docker compose up` — forbidden_prefix" in commands


def test_duplicate_in_safe_and_human_only_rejects_safe_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(
        tmp_path,
        project_toml='[commands]\nsafe = ["make install"]\nhuman_only = ["make install"]\n',
    )
    commands = _build_commands(tmp_path, monkeypatch)

    assert "- `make install` — duplicate_human_only" in commands
    assert "## Project-declared human-only commands" in commands


def test_load_command_declarations_unit() -> None:
    warnings: list[str] = []
    declarations = load_command_declarations(
        {"commands": {"safe": ["make test-ci"], "human_only": ["make install"]}},
        warnings,
    )

    assert declarations.safe == ("make test-ci",)
    assert declarations.human_only == ("make install",)


def test_validate_command_unit_cases() -> None:
    assert validate_command("make install", mode="safe") == (None, "global_denylist")
    assert validate_command("make install", mode="human_only") == ("make install", None)
    assert validate_command("git status", mode="safe") == (None, "forbidden_prefix")
