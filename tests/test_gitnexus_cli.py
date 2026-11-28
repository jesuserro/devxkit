import os
import stat
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app

runner = CliRunner()


def _write_profile_script(root: Path, name: str, body: str) -> Path:
    script = root / "scripts" / name
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def _write_gitnexus_script(root: Path, name: str, body: str) -> Path:
    return _write_profile_script(root, name, body)


def _run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DEVXKIT_DOTFILES_ROOT"] = str(root)
    return subprocess.run(
        [sys.executable, "-m", "devxkit.main", *args],
        check=False,
        capture_output=True,
        env=env,
        text=True,
    )


def test_gitnexus_help_lists_subcommands(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")

    result = runner.invoke(
        app, ["gitnexus", "--help"], env={"DEVXKIT_DOTFILES_ROOT": str(tmp_path)}
    )

    assert result.exit_code == 0
    assert "status" in result.stdout
    assert "mcp-status" in result.stdout
    assert "mcp-dedupe" in result.stdout
    assert "refresh-pending" in result.stdout
    assert "analyze" in result.stdout


def test_gitnexus_analyze_delegates_to_bash_script(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", 'printf "delegated-analyze\\n"')

    result = _run_cli(tmp_path, "gitnexus", "analyze", "--raw")

    assert result.returncode == 0
    assert result.stdout == "delegated-analyze\n"


def test_gitnexus_analyze_default_shows_clean_summary(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    body = r"""cat <<'EOF'
  Repository indexed successfully (1.0s)

  10 nodes | 20 edges | 3 clusters | 4 flows
  /tmp/example
EOF"""
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", body)

    result = _run_cli(tmp_path, "gitnexus", "analyze")

    assert result.returncode == 0
    assert "STEP  analyzing repository with GitNexus" in result.stdout
    assert "OK    repository indexed" in result.stdout
    assert "      nodes: 10" in result.stdout
    assert "Repository indexed successfully" not in result.stdout


def test_gitnexus_analyze_default_already_up_to_date_without_fallback(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    body = r"""cat <<'EOF'
  GitNexus Analyzer

  Already up to date
EOF"""
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", body)

    result = _run_cli(tmp_path, "gitnexus", "analyze")

    assert result.returncode == 0
    assert "OK    repository already up to date" in result.stdout
    assert "WARN  could not parse GitNexus summary" not in result.stdout
    assert "Already up to date" not in result.stdout


def test_gitnexus_analyze_verbose_already_up_to_date_without_fallback(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    body = r"""cat <<'EOF'
  GitNexus Analyzer

  Already up to date
EOF"""
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", body)

    result = _run_cli(tmp_path, "gitnexus", "analyze", "--verbose")

    assert result.returncode == 0
    assert "OK    repository already up to date" in result.stdout
    assert "      info: GitNexus reported no index changes" in result.stdout
    assert "WARN  could not parse GitNexus summary" not in result.stdout


def test_gitnexus_analyze_raw_already_up_to_date_passes_through(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    body = r"""printf '  GitNexus Analyzer\n\n  Already up to date\n'"""
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", body)

    result = _run_cli(tmp_path, "gitnexus", "analyze", "--raw")

    assert result.returncode == 0
    assert "Already up to date" in result.stdout
    assert "OK    repository already up to date" not in result.stdout


def test_gitnexus_analyze_verbose_shows_skipped_paths(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    body = r"""cat <<'EOF'
  Skipped 2 large files (>512KB, likely generated/vendored)
  - big/a.sql
  - big/b.sql

  Repository indexed successfully (2.0s)

  1 nodes | 2 edges | 1 clusters | 1 flows
  /tmp/example
EOF"""
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", body)

    result = _run_cli(tmp_path, "gitnexus", "analyze", "--verbose")

    assert result.returncode == 0
    assert "      skipped: big/a.sql" in result.stdout
    assert "WARN  skipped large files: 2 (use --verbose to list)" in result.stderr


def test_gitnexus_analyze_parse_fallback_keeps_success_exit_code(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", 'printf "unexpected-output\\n"')

    result = _run_cli(tmp_path, "gitnexus", "analyze")

    assert result.returncode == 0
    assert "WARN  could not parse GitNexus summary; showing raw output" in result.stdout
    assert "unexpected-output" in result.stdout


def test_gitnexus_analyze_raw_precedence_over_verbose(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", 'printf "raw-only\\n"')

    result = _run_cli(tmp_path, "gitnexus", "analyze", "--raw", "--verbose")

    assert result.returncode == 0
    assert result.stdout == "raw-only\n"
    assert "STEP  analyzing repository with GitNexus" not in result.stdout


def test_gitnexus_analyze_inherits_caller_cwd(monkeypatch, tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    script = _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", "exit 0")
    observed: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        observed["argv"] = argv
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(tmp_path))
    monkeypatch.setattr("devxkit.gitnexus.cli.subprocess.run", fake_run)

    from devxkit.gitnexus.cli import _run_gitnexus_analyze

    _run_gitnexus_analyze(verbose=False, raw=False)

    assert observed["argv"] == ["bash", str(script)]
    assert observed["cwd"] is None
    assert observed.get("shell") is False
    environment = observed.get("env")
    assert isinstance(environment, dict)
    assert environment["DEVXKIT_GITNEXUS_ANALYZE_QUIET"] == "1"


def test_gitnexus_analyze_failure_shows_full_captured_output(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(
        tmp_path,
        "gnx-analyze-here.sh",
        'printf "backend failure detail\\n" >&2; exit 11',
    )

    result = _run_cli(tmp_path, "gitnexus", "analyze")

    assert result.returncode == 11
    assert "FAIL  gitnexus analyze failed" in result.stderr
    assert "exit_code: 11" in result.stderr
    assert "backend failure detail" in result.stderr


def test_gitnexus_analyze_propagates_script_exit_code(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-analyze-here.sh", "exit 11")

    result = _run_cli(tmp_path, "gitnexus", "analyze")

    assert result.returncode == 11


def test_gitnexus_analyze_fails_clearly_when_script_is_missing(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")

    result = _run_cli(tmp_path, "gitnexus", "analyze")

    assert result.returncode == 2
    assert "ERROR:" in result.stderr
    assert "gnx-analyze-here.sh" in result.stderr


def test_gitnexus_mcp_status_delegates_to_bash_script(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-mcp-status.sh", 'printf "delegated-mcp-status\\n"')

    result = _run_cli(tmp_path, "gitnexus", "mcp-status")

    assert result.returncode == 0
    assert result.stdout == "delegated-mcp-status\n"


def test_gitnexus_mcp_dedupe_delegates_to_bash_script(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-mcp-dedupe.sh", 'printf "delegated-mcp-dedupe\\n"')

    result = _run_cli(tmp_path, "gitnexus", "mcp-dedupe")

    assert result.returncode == 0
    assert result.stdout == "delegated-mcp-dedupe\n"


def test_gitnexus_refresh_pending_delegates_to_bash_script(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(
        tmp_path,
        "gnx-refresh-pending.sh",
        'printf "delegated-refresh-pending\\n"',
    )

    result = _run_cli(tmp_path, "gitnexus", "refresh-pending")

    assert result.returncode == 0
    assert result.stdout == "delegated-refresh-pending\n"


def test_gitnexus_command_propagates_script_exit_code(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    _write_gitnexus_script(tmp_path, "gnx-mcp-status.sh", "exit 9")

    result = _run_cli(tmp_path, "gitnexus", "mcp-status")

    assert result.returncode == 9


def test_gitnexus_command_fails_clearly_when_script_is_missing(tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")

    result = _run_cli(tmp_path, "gitnexus", "mcp-status")

    assert result.returncode == 2
    assert "ERROR:" in result.stderr
    assert "gnx-mcp-status.sh" in result.stderr


def test_gitnexus_command_uses_bash_explicitly(monkeypatch, tmp_path: Path) -> None:
    _write_profile_script(tmp_path, "profile-current.sh", "exit 0")
    script = _write_gitnexus_script(tmp_path, "gnx-mcp-status.sh", "exit 0")
    observed: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        observed["argv"] = argv
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(tmp_path))
    monkeypatch.setattr("devxkit.shell.subprocess.run", fake_run)

    from devxkit.gitnexus.cli import mcp_status

    try:
        mcp_status()
    except SystemExit as error:
        assert error.code == 0

    assert observed["argv"] == ["bash", str(script)]
    assert observed["cwd"] == tmp_path.resolve()
    assert observed["shell"] is False


def test_top_level_help_includes_gitnexus() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "gitnexus" in result.stdout


def test_packaged_helpers_run_in_caller_repository(monkeypatch) -> None:
    observed: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        observed["argv"] = argv
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.delenv("DEVXKIT_DOTFILES_ROOT", raising=False)
    monkeypatch.setattr("devxkit.shell.subprocess.run", fake_run)

    from devxkit.assets import gitnexus_scripts_root
    from devxkit.gitnexus.cli import refresh_pending

    try:
        refresh_pending()
    except SystemExit as error:
        assert error.code == 0

    assert observed["argv"] == ["bash", str(gitnexus_scripts_root() / "gnx-refresh-pending.sh")]
    assert observed["cwd"] is None


def test_packaged_refresh_pending_targets_current_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    env = os.environ.copy()
    env.pop("DEVXKIT_DOTFILES_ROOT", None)

    result = subprocess.run(
        [sys.executable, "-m", "devxkit.main", "gitnexus", "refresh-pending"],
        cwd=repo,
        capture_output=True,
        env=env,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "No pending GitNexus refresh.\n"
