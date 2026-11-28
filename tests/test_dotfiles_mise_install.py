from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from tests.backend_mock import is_full_backend_call, is_summary_backend_call, patch_make_backend
from tests.cli_assertions import assert_command_options

runner = CliRunner()

ALLOWED_BACKEND_TARGET = "mise-install"
PREFLIGHT_BACKEND_TARGET = "mise-check"

FORBIDDEN_BACKEND_TARGETS = {
    "install",
    "update",
    "install-mise",
    "apply",
    "init",
    "secrets-check",
    "mise-check",
}

FORBIDDEN_COMMAND_PREFIXES = (
    ("chezmoi",),
    ("sops",),
    ("dotfiles-apply",),
)


def _valid_dotfiles_root(tmp_path: Path) -> Path:
    root = tmp_path / "dotfiles"
    (root / "scripts").mkdir(parents=True)
    profile_script = root / "scripts" / "profile-current.sh"
    profile_script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    profile_script.chmod(0o700)
    (root / "Makefile").touch()
    return root


def _invoke(root: Path, *args: str):
    return runner.invoke(app, ["dotfiles", "mise", *args], env={"DEVXKIT_DOTFILES_ROOT": str(root)})


def _mock_backend(
    monkeypatch,
    *,
    stdout: str = "backend stdout sentinel\n",
    stderr: str = "backend stderr sentinel\n",
    returncode: int = 0,
) -> list[tuple[list[str], dict]]:
    return patch_make_backend(
        monkeypatch,
        stdout=stdout,
        stderr=stderr,
        returncode=returncode,
    )


def _mock_backend_sequence(
    monkeypatch,
    *,
    returncodes: list[int],
    stdout: str = "backend stdout sentinel\n",
    stderr: str = "backend stderr sentinel\n",
) -> list[tuple[list[str], dict]]:
    return patch_make_backend(
        monkeypatch,
        stdout=stdout,
        stderr=stderr,
        returncodes=returncodes,
    )


def test_mise_help_shows_install() -> None:
    result = runner.invoke(app, ["dotfiles", "mise", "--help"])

    assert result.exit_code == 0
    assert "install" in result.stdout


def test_mise_install_help_shows_dry_run_yes_full_preflight() -> None:
    result = runner.invoke(app, ["dotfiles", "mise", "install", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("dotfiles", "mise", "install"),
        includes=("--dry-run", "--yes", "--full", "--preflight"),
    )


@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_mise_install_default_and_dry_run_invoke_make_with_dry_run_env(
    monkeypatch, tmp_path: Path, args: tuple[str, ...]
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    monkeypatch.setenv("DRY_RUN", "must-not-leak-to-yes")
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "install", *args)

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", ALLOWED_BACKEND_TARGET]
    assert kwargs["cwd"] == root.resolve()
    assert kwargs["shell"] is False
    assert kwargs["env"]["DRY_RUN"] == "1"


def test_mise_install_full_uses_dry_run_and_streams_output(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "install", "--full")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", ALLOWED_BACKEND_TARGET]
    assert kwargs["env"]["DRY_RUN"] == "1"
    assert is_full_backend_call(kwargs)


def test_mise_install_yes_invokes_make_without_dry_run(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    monkeypatch.setenv("DRY_RUN", "1")
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "install", "--yes")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["make", ALLOWED_BACKEND_TARGET]
    assert "DRY_RUN" not in kwargs["env"]


def test_mise_install_yes_full_streams_output_without_dry_run(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "install", "--yes", "--full")

    assert result.exit_code == 0
    assert calls[0][0] == ["make", ALLOWED_BACKEND_TARGET]
    assert "DRY_RUN" not in calls[0][1]["env"]
    assert is_full_backend_call(calls[0][1])


def test_mise_install_dry_run_and_yes_fails_without_backend(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("mutually exclusive flags must not invoke backend")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)

    result = _invoke(root, "install", "--dry-run", "--yes")

    assert result.exit_code == 2
    assert "`--dry-run` and `--yes` are mutually exclusive." in result.stderr


@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_mise_install_dry_run_preserves_backend_failure(
    monkeypatch, tmp_path: Path, args: tuple[str, ...]
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch, returncode=6)

    result = _invoke(root, "install", *args)

    assert result.exit_code == 6
    assert calls[0][0] == ["make", ALLOWED_BACKEND_TARGET]
    assert calls[0][1]["env"]["DRY_RUN"] == "1"


def test_mise_install_yes_preserves_backend_failure(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch, returncode=9)

    result = _invoke(root, "install", "--yes")

    assert result.exit_code == 9
    assert calls[0][0] == ["make", ALLOWED_BACKEND_TARGET]
    assert "DRY_RUN" not in calls[0][1]["env"]


def test_mise_install_summary_hides_success_backend_output(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "install")

    assert result.exit_code == 0
    assert (
        "OK    Backend completed (dry-run; no real installation): make mise-install"
        in result.stdout
    )
    assert "output: hidden; use --full to show backend output" in result.stdout
    assert "backend stdout sentinel" not in result.stdout
    assert is_summary_backend_call(calls[0][1])


def test_mise_install_only_invokes_allowed_make_target(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch)

    result = _invoke(root, "install", "--yes")

    assert result.exit_code == 0
    assert len(calls) == 1
    argv = calls[0][0]
    assert argv == ["make", ALLOWED_BACKEND_TARGET]
    assert argv[1] not in FORBIDDEN_BACKEND_TARGETS
    for prefix in FORBIDDEN_COMMAND_PREFIXES:
        assert argv[0] != prefix[0]


@pytest.mark.parametrize("args", [("--preflight",), ("--dry-run", "--preflight")])
def test_mise_install_preflight_invokes_check_then_install_with_dry_run(
    monkeypatch, tmp_path: Path, args: tuple[str, ...]
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    monkeypatch.setenv("DRY_RUN", "must-not-leak-to-check")
    calls = _mock_backend_sequence(monkeypatch, returncodes=[0, 0])

    result = _invoke(root, "install", *args)

    assert result.exit_code == 0
    assert len(calls) == 2
    assert calls[0][0] == ["make", PREFLIGHT_BACKEND_TARGET]
    assert "DRY_RUN" not in calls[0][1]["env"]
    assert calls[1][0] == ["make", ALLOWED_BACKEND_TARGET]
    assert calls[1][1]["env"]["DRY_RUN"] == "1"


def test_mise_install_yes_preflight_invokes_check_then_install_without_dry_run(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    monkeypatch.setenv("DRY_RUN", "1")
    calls = _mock_backend_sequence(monkeypatch, returncodes=[0, 0])

    result = _invoke(root, "install", "--yes", "--preflight")

    assert result.exit_code == 0
    assert len(calls) == 2
    assert calls[0][0] == ["make", PREFLIGHT_BACKEND_TARGET]
    assert "DRY_RUN" not in calls[0][1]["env"]
    assert calls[1][0] == ["make", ALLOWED_BACKEND_TARGET]
    assert "DRY_RUN" not in calls[1][1]["env"]


def test_mise_install_preflight_failure_skips_install_backend(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend_sequence(monkeypatch, returncodes=[3])

    result = _invoke(root, "install", "--preflight")

    assert result.exit_code == 3
    assert len(calls) == 1
    assert calls[0][0] == ["make", PREFLIGHT_BACKEND_TARGET]


def test_mise_install_preflight_failure_preserves_exit_code(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend(monkeypatch, returncode=5)

    result = _invoke(root, "install", "--preflight")

    assert result.exit_code == 5
    assert len(calls) == 1


def test_mise_install_preflight_pass_action_failure_preserves_action_exit_code(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend_sequence(monkeypatch, returncodes=[0, 8])

    result = _invoke(root, "install", "--preflight")

    assert result.exit_code == 8
    assert len(calls) == 2
    assert calls[1][0] == ["make", ALLOWED_BACKEND_TARGET]


def test_mise_install_preflight_full_streams_both_backends(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend_sequence(monkeypatch, returncodes=[0, 0])

    result = _invoke(root, "install", "--preflight", "--full")

    assert result.exit_code == 0
    assert len(calls) == 2
    assert is_full_backend_call(calls[0][1])
    assert is_full_backend_call(calls[1][1])


def test_mise_install_dry_run_yes_preflight_fails_without_backend(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("mutually exclusive flags must not invoke backend")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)

    result = _invoke(root, "install", "--dry-run", "--yes", "--preflight")

    assert result.exit_code == 2
    assert "`--dry-run` and `--yes` are mutually exclusive." in result.stderr


def test_mise_install_preflight_summary_shows_preflight_and_backend(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_backend_sequence(monkeypatch, returncodes=[0, 0])

    result = _invoke(root, "install", "--preflight")

    assert result.exit_code == 0
    assert "OK    Preflight completed: make mise-check" in result.stdout
    assert (
        "OK    Backend completed (dry-run; no real installation): make mise-install"
        in result.stdout
    )


def test_mise_install_preflight_failure_summary_notes_install_not_executed(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_backend(monkeypatch, returncode=4)

    result = _invoke(root, "install", "--preflight")

    assert result.exit_code == 4
    assert "FAIL  Preflight failed: make mise-check" in result.stderr
    assert "exit_code: 4" in result.stderr
    assert "install backend not executed" in result.stderr


def test_mise_install_preflight_only_invokes_allowed_targets(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    calls = _mock_backend_sequence(monkeypatch, returncodes=[0, 0])

    result = _invoke(root, "install", "--yes", "--preflight")

    assert result.exit_code == 0
    assert [call[0] for call in calls] == [
        ["make", PREFLIGHT_BACKEND_TARGET],
        ["make", ALLOWED_BACKEND_TARGET],
    ]
    for argv in (call[0] for call in calls):
        assert argv[1] in {PREFLIGHT_BACKEND_TARGET, ALLOWED_BACKEND_TARGET}
        forbidden_without_preflight = FORBIDDEN_BACKEND_TARGETS - {PREFLIGHT_BACKEND_TARGET}
        assert argv[1] not in forbidden_without_preflight
        for prefix in FORBIDDEN_COMMAND_PREFIXES:
            assert argv[0] != prefix[0]
