import subprocess
from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app

runner = CliRunner()
TOOL_PATHS = {
    "chezmoi": "/usr/bin/chezmoi",
    "sops": "/usr/bin/sops",
    "mise": "/usr/bin/mise",
    "make": "/usr/bin/make",
    "bats": "/usr/bin/bats",
}


def _valid_dotfiles_root(tmp_path: Path) -> Path:
    root = tmp_path / "dotfiles"
    for path in (
        root / "Makefile",
        root / "tools" / "devxkit" / "pyproject.toml",
        root / "bin" / "devxkit",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    profile_script = root / "scripts" / "profile-current.sh"
    profile_script.parent.mkdir(parents=True, exist_ok=True)
    profile_script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    profile_script.chmod(0o700)
    return root


def _invoke_doctor(root: Path, home: Path, *args: str):
    return runner.invoke(
        app,
        ["dotfiles", "doctor", *args],
        env={"DEVXKIT_DOTFILES_ROOT": str(root), "HOME": str(home)},
    )


def _mock_tools(monkeypatch, available: set[str]) -> None:
    monkeypatch.setattr(
        "devxkit.dotfiles.doctor.shutil.which",
        lambda name: TOOL_PATHS[name] if name in available else None,
    )


def _mock_chezmoi_source(monkeypatch, source: Path | str, returncode: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        assert kwargs == {
            "capture_output": True,
            "check": False,
            "shell": False,
            "text": True,
        }
        return subprocess.CompletedProcess(argv, returncode, stdout=f"{source}\n", stderr="")

    monkeypatch.setattr("devxkit.dotfiles.doctor.subprocess.run", fake_run)
    return calls


def test_root_help_includes_dotfiles() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "dotfiles" in result.stdout


def test_dotfiles_help_includes_doctor() -> None:
    result = runner.invoke(app, ["dotfiles", "--help"])

    assert result.exit_code == 0
    assert "doctor" in result.stdout


def test_doctor_allows_warnings_without_strict(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "WARN" in result.stdout
    assert "Summary:" in result.stdout


def test_doctor_strict_fails_on_warnings(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, tmp_path / "home", "--strict")

    assert result.exit_code == 1
    assert "WARN" in result.stdout


def test_valid_dotfiles_root_is_ok(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert f"OK    Dotfiles root looks valid: {root.resolve()}" in result.stdout


def test_invalid_dotfiles_root_is_fail(monkeypatch, tmp_path: Path) -> None:
    root = tmp_path / "not-dotfiles"
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 1
    assert "FAIL  WorkstationKit compatibility backend is unavailable:" in result.stdout
    assert "WORKSTATIONKIT_ROOT" in result.stdout
    assert "Traceback" not in result.stdout


def test_missing_tools_do_not_raise(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    for tool in TOOL_PATHS:
        assert f"WARN  {tool} not found in PATH" in result.stdout
    assert result.exception is None


def test_missing_chezmoi_does_not_run_subprocess(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set(TOOL_PATHS) - {"chezmoi"})

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("subprocess must not run without chezmoi")

    monkeypatch.setattr("devxkit.dotfiles.doctor.subprocess.run", unexpected_run)

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "WARN  chezmoi not found in PATH; source alignment cannot be checked" in result.stdout


def test_chezmoi_source_path_aligned_is_ok(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    calls = _mock_chezmoi_source(monkeypatch, root)

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "OK    Chezmoi source path is aligned" in result.stdout
    assert f"      expected: {root.resolve()}" in result.stdout
    assert f"      actual:   {root.resolve()}" in result.stdout
    assert calls == [[TOOL_PATHS["chezmoi"], "source-path"]]


def test_chezmoi_source_path_mismatch_is_warn(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    actual = tmp_path / "other-dotfiles"
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    _mock_chezmoi_source(monkeypatch, actual)

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "WARN  Chezmoi source path is not aligned with this dotfiles checkout" in result.stdout
    assert f"      expected: {root.resolve()}" in result.stdout
    assert f"      actual:   {actual.resolve()}" in result.stdout
    assert "risk: chezmoi may apply templates from a different source tree" in result.stdout
    assert "next: inspect manually before running chezmoi apply" in result.stdout


def test_chezmoi_source_path_mismatch_fails_in_strict_mode(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    home = tmp_path / "home"
    age_key = home / ".config" / "sops" / "age" / "keys.txt"
    age_key.parent.mkdir(parents=True)
    age_key.touch()
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    _mock_chezmoi_source(monkeypatch, tmp_path / "other-dotfiles")

    result = _invoke_doctor(root, home, "--strict")

    assert result.exit_code == 1
    assert "WARN  Chezmoi source path is not aligned" in result.stdout
    assert "0 FAIL" in result.stdout


def test_chezmoi_source_path_ignores_trailing_separator(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    _mock_chezmoi_source(monkeypatch, f"{root}/")

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "OK    Chezmoi source path is aligned" in result.stdout


def test_chezmoi_source_path_resolves_symlink(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    source_link = tmp_path / "dotfiles-link"
    source_link.symlink_to(root, target_is_directory=True)
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    _mock_chezmoi_source(monkeypatch, source_link)

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "OK    Chezmoi source path is aligned" in result.stdout
    assert f"      actual:   {root.resolve()}" in result.stdout


def test_chezmoi_source_path_failure_is_safe(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    calls = _mock_chezmoi_source(monkeypatch, root, returncode=7)

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "WARN  chezmoi source-path failed; source alignment cannot be checked" in result.stdout
    assert "      command: chezmoi source-path" in result.stdout
    assert "      exit_code: 7" in result.stdout
    assert "Traceback" not in result.stdout
    assert calls == [[TOOL_PATHS["chezmoi"], "source-path"]]


def test_missing_age_key_is_warn(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert "WARN  Age key path is missing" in result.stdout


def test_present_age_key_is_ok_without_printing_content(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    home = tmp_path / "home"
    age_key = home / ".config" / "sops" / "age" / "keys.txt"
    age_key.parent.mkdir(parents=True)
    age_key.write_text("must-not-leak", encoding="utf-8")
    _mock_tools(monkeypatch, set())

    result = _invoke_doctor(root, home)

    assert result.exit_code == 0
    assert "OK    Age key path exists" in result.stdout
    assert "must-not-leak" not in result.stdout


def test_doctor_only_runs_allowed_external_command(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_tools(monkeypatch, set(TOOL_PATHS))
    calls = _mock_chezmoi_source(monkeypatch, root)

    result = _invoke_doctor(root, tmp_path / "home")

    assert result.exit_code == 0
    assert calls == [[TOOL_PATHS["chezmoi"], "source-path"]]
    forbidden = {"apply", "init", "install", "update"}
    assert not forbidden.intersection(arg for call in calls for arg in call)
