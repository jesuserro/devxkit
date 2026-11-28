import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.run import RunError, build_run_plan, render_run_plan
from devxkit.main import app
from tests.cli_assertions import assert_command_options

runner = CliRunner()


def _write_slice(
    tmp_path: Path,
    *,
    issue_number: int = 81,
    target_branch: str = "feature/81-example",
    with_builder_prompt: bool = True,
    with_ops_prompt: bool = True,
) -> Path:
    run_dir = tmp_path / ".agent-runs" / str(issue_number)
    run_dir.mkdir(parents=True)
    write_metadata(
        run_dir,
        SliceMetadata(
            issue_number=issue_number,
            issue_title="Example slice",
            issue_url=f"https://example.test/{issue_number}",
            base_branch="dev",
            target_branch=target_branch,
            status="prepared",
            created_by="test",
        ),
    )
    if with_builder_prompt:
        (run_dir / "builder-prompt.md").write_text("# Builder\n", encoding="utf-8")
    if with_ops_prompt:
        (run_dir / "ops-prompt.md").write_text("# Ops\n", encoding="utf-8")
    return run_dir


def _init_git_repo(tmp_path: Path, branch: str = "feature/81-example") -> None:
    import subprocess

    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True
    )
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-b", branch], cwd=tmp_path, check=True, capture_output=True)


def _prepare_cli_repo(monkeypatch, tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)


def test_build_run_plan_ok(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="build", current_branch="feature/81-example")

    assert plan.preflight_ok is True
    assert plan.blockers == ()
    assert plan.backend.name == "codex"
    assert plan.prompt_path.name == "builder-prompt.md"
    assert plan.log_dir.name == "codex"
    assert plan.timeout_seconds == 900
    assert plan.prompt_bytes == len(b"# Builder\n")
    assert plan.auto_switch is False
    assert plan.confirmation_required is True


def test_build_run_plan_wrong_branch_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path, branch="dev")
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="build", current_branch="dev")

    assert plan.preflight_ok is False
    assert any("current branch is dev" in blocker for blocker in plan.blockers)


def test_build_run_plan_missing_metadata_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="build", current_branch="feature/81-example")

    assert plan.preflight_ok is False
    assert any("metadata not found" in blocker for blocker in plan.blockers)


def test_build_run_plan_missing_prompt_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path, with_builder_prompt=False)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="build", current_branch="feature/81-example")

    assert plan.preflight_ok is False
    assert any("prompt file not found" in blocker for blocker in plan.blockers)


def test_ops_run_with_build_backend_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="ops", current_branch="feature/81-example")

    assert plan.preflight_ok is False
    assert any("has role build" in blocker for blocker in plan.blockers)


def test_build_run_with_ops_backend_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    run_dir = _write_slice(tmp_path)
    (run_dir / "ops-prompt.md").write_text("# Ops\n", encoding="utf-8")
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.backends.big_pickle]\nenabled = true\n",
        encoding="utf-8",
    )

    plan = build_run_plan(
        tmp_path, 81, "big_pickle", role="build", current_branch="feature/81-example"
    )

    assert plan.preflight_ok is False
    assert any("has role ops" in blocker for blocker in plan.blockers)


def test_disabled_backend_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(
        tmp_path, 81, "big_pickle", role="ops", current_branch="feature/81-example"
    )

    assert plan.preflight_ok is False
    assert any("disabled" in blocker for blocker in plan.blockers)


def test_unknown_backend_raises(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    with pytest.raises(RunError, match="unknown backend"):
        build_run_plan(tmp_path, 1, "missing", role="build", current_branch="dev")


def test_missing_backend_blocks_when_explicit_backend_required(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    with pytest.raises(RunError, match="Backend must be selected explicitly"):
        build_run_plan(tmp_path, 81, None, role="build", current_branch="feature/81-example")


def test_backend_auto_blocks(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    with pytest.raises(RunError, match="--backend auto is not enabled"):
        build_run_plan(tmp_path, 81, "auto", role="build", current_branch="feature/81-example")


def test_cursor_plan_reports_api_key_presence_without_value(monkeypatch, tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    plan = build_run_plan(tmp_path, 81, "cursor", role="build", current_branch="feature/81-example")
    rendered = render_run_plan(plan, dry_run=True)

    assert plan.api_key_env == "CURSOR_API_KEY"
    assert plan.api_key_env_status == "CURSOR_API_KEY_SET"
    assert plan.api_key_confirmation_required is True
    assert "CURSOR_API_KEY_SET" in rendered
    assert "secret-value" not in rendered


def test_api_key_backend_confirmation_is_generic_for_future_backends(
    tmp_path: Path,
) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.cost]\n"
        "require_confirm_for_real_run = false\n"
        "require_confirmation_for_api_key_backends = true\n"
        "\n"
        "[devxkit.agent.backends.custom]\n"
        'role = "build"\n'
        'command = "custom-agent"\n'
        'prompt_mode = "stdin"\n'
        'prompt_file = "builder-prompt.md"\n'
        'logs_dir = "logs/custom"\n'
        'api_key_env = "CUSTOM_AGENT_API_KEY"\n',
        encoding="utf-8",
    )

    plan = build_run_plan(tmp_path, 81, "custom", role="build", current_branch="feature/81-example")

    assert plan.api_key_env == "CUSTOM_AGENT_API_KEY"
    assert plan.api_key_confirmation_required is True
    assert plan.confirmation_required is True


def test_prompt_warn_bytes_generates_warning(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    run_dir = _write_slice(tmp_path)
    (run_dir / "builder-prompt.md").write_text("x" * 60_000, encoding="utf-8")
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="build", current_branch="feature/81-example")

    assert plan.preflight_ok is True
    assert any("may increase token usage" in warning for warning in plan.warnings)


def test_prompt_max_bytes_blocks_preflight(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    run_dir = _write_slice(tmp_path)
    (run_dir / "builder-prompt.md").write_text("x" * 120_001, encoding="utf-8")
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "codex", role="build", current_branch="feature/81-example")

    assert plan.preflight_ok is False
    assert any("exceeds max_prompt_bytes=120000" in blocker for blocker in plan.blockers)


def test_render_run_plan_blocked_shows_blockers() -> None:
    from devxkit.agent.backend_contract import RunPlan
    from devxkit.agent.backends import default_backends

    backend = default_backends()["codex"]
    rendered = render_run_plan(
        RunPlan(
            issue_number=81,
            backend=backend,
            role="build",
            root=Path("/repo"),
            run_dir=Path("/repo/.agent-runs/81"),
            prompt_path=Path("/repo/.agent-runs/81/builder-prompt.md"),
            log_dir=Path("/repo/.agent-runs/81/logs/codex"),
            command_preview=("codex", "exec"),
            current_branch="dev",
            target_branch="feature/81-example",
            preflight_ok=False,
            blockers=("current branch is dev; expected feature/81-example",),
            warnings=(),
        ),
        dry_run=True,
    )

    assert "Preflight: BLOCKED" in rendered
    assert "No backend was executed." in rendered
    assert "current branch is dev" in rendered


def test_run_help() -> None:
    result = runner.invoke(app, ["agent", "run", "--help"])
    assert result.exit_code == 0
    assert_command_options(
        app,
        ("agent", "run"),
        includes=("--backend", "--dry-run", "--confirm", "--allow-costly-backend"),
    )


def test_ops_run_help() -> None:
    result = runner.invoke(app, ["agent", "ops", "run", "--help"])
    assert result.exit_code == 0
    assert_command_options(
        app,
        ("agent", "ops", "run"),
        includes=("--backend", "--dry-run", "--confirm", "--allow-costly-backend"),
    )


def test_run_dry_run_prints_plan(monkeypatch, tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "codex", "--dry-run"])

    assert result.exit_code == 0
    assert "Backend execution plan" in result.stdout
    assert "Dry-run: yes" in result.stdout
    assert "Real execution: no" in result.stdout
    assert "Timeout: 900s" in result.stdout
    assert "Auto-switch: disabled" in result.stdout
    assert "Confirmation required: yes" in result.stdout
    assert "Preflight: OK" in result.stdout
    assert "No backend was executed." in result.stdout


def test_run_dry_run_without_backend_blocks(monkeypatch, tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "run", "81", "--dry-run"])

    assert result.exit_code == 1
    assert "Backend must be selected explicitly" in (result.stdout + result.stderr)
    assert "devxkit agent run 81 --backend codex --dry-run" in (result.stdout + result.stderr)


def test_run_without_dry_run_requires_confirm(monkeypatch, tmp_path: Path) -> None:
    _prepare_cli_repo(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "codex"])
    assert result.exit_code == 1
    assert "Real backend execution requires explicit confirmation" in (
        result.stdout + result.stderr
    )


def test_run_with_confirm_codex_not_implemented(monkeypatch, tmp_path: Path) -> None:
    _prepare_cli_repo(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "codex", "--confirm"])
    assert result.exit_code == 1
    assert "only implemented for cursor" in (result.stdout + result.stderr)


def test_ops_run_without_dry_run_requires_confirm(monkeypatch, tmp_path: Path) -> None:
    _prepare_cli_repo(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agent", "ops", "run", "81", "--backend", "big_pickle"])
    assert result.exit_code == 1
    assert "Real backend execution requires explicit confirmation" in (
        result.stdout + result.stderr
    )


def test_ops_run_with_confirm_not_implemented(monkeypatch, tmp_path: Path) -> None:
    _prepare_cli_repo(monkeypatch, tmp_path)

    result = runner.invoke(
        app, ["agent", "ops", "run", "81", "--backend", "big_pickle", "--confirm"]
    )
    assert result.exit_code == 1
    assert "OPS backend execution is not implemented" in (result.stdout + result.stderr)


def test_build_run_plan_dirty_tree_warning(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / "dirty.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "cursor", role="build", current_branch="feature/81-example")

    assert plan.preflight_ok is True
    assert any("dirty" in warning for warning in plan.warnings)


def test_execute_run_cursor_writes_logs(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import CURSOR_HEADLESS_PREFLIGHT_PROMPT, execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    calls = []

    def fake_runner(argv, **kwargs):
        calls.append((argv, kwargs))
        assert argv[0] == "cursor-agent"
        if argv[-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT:
            assert kwargs["stdin"] == subprocess.DEVNULL
            assert kwargs["timeout"] == 30
            assert kwargs["shell"] is False
            assert "pty" not in kwargs
            return subprocess.CompletedProcess(argv, 0, stdout="OK_HEADLESS_TEST", stderr="")
        assert argv[-1].startswith("# Builder")
        assert "stdin" not in kwargs
        return subprocess.CompletedProcess(argv, 0, stdout='{"result":"done"}', stderr="")

    result = execute_run(
        tmp_path,
        81,
        "cursor",
        role="build",
        subprocess_runner=fake_runner,
        confirmed=True,
        allow_costly_backend=True,
    )

    assert [call[0][-1] for call in calls] == [CURSOR_HEADLESS_PREFLIGHT_PROMPT, "# Builder\n"]
    assert result.exit_code == 0
    assert result.stdout_log.is_file()
    assert result.stderr_log.is_file()
    assert result.agent_run_json.is_file()
    payload = json.loads(result.agent_run_json.read_text(encoding="utf-8"))
    assert payload["backend"] == "cursor"
    assert payload["pre_run_dirty"] is True
    assert payload["command"][-1] == "<prompt>"
    assert payload["timeout_seconds"] == 900
    assert payload["confirmed"] is True
    assert payload["auto_switch"] is False
    assert payload["prompt_bytes"] == len(b"# Builder\n")
    assert payload["api_key_env"] == "CURSOR_API_KEY_SET"
    assert payload["headless_preflight"]["status"] == "passed"
    assert payload["headless_preflight"]["command"][-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT
    assert payload["headless_preflight"]["exit_code"] == 0
    assert payload["headless_preflight"]["detected_interactive_signin"] is False
    assert "Builder" not in json.dumps(payload)
    assert "secret-value" not in json.dumps(payload)
    assert "usage" not in payload


def test_execute_run_cursor_captures_usage_in_agent_run_json(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import CURSOR_HEADLESS_PREFLIGHT_PROMPT, execute_run
    from tests.test_agent_usage import CURSOR_USAGE_STDOUT

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    def fake_runner(argv, **_kwargs):
        if argv[-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT:
            return subprocess.CompletedProcess(argv, 0, stdout="OK_HEADLESS_TEST", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout=CURSOR_USAGE_STDOUT, stderr="")

    result = execute_run(
        tmp_path,
        81,
        "cursor",
        role="build",
        subprocess_runner=fake_runner,
        confirmed=True,
        allow_costly_backend=True,
    )

    payload = json.loads(result.agent_run_json.read_text(encoding="utf-8"))
    assert payload["usage"]["input_tokens"] == 66321
    assert payload["usage"]["output_tokens"] == 39
    assert payload["usage"]["cache_read_tokens"] == 5824
    assert payload["usage"]["cache_write_tokens"] == 0
    assert payload["usage"]["duration_ms"] == 10559
    assert payload["usage"]["duration_api_ms"] == 10559
    assert payload["usage"]["raw_usage"]["inputTokens"] == 66321
    assert "OK_HEADLESS_TEST" not in json.dumps(payload["usage"])
    assert "result" not in payload["usage"]
    assert "secret-value" not in json.dumps(payload)


def test_execute_run_nonzero_exit_still_captures_usage(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import CURSOR_HEADLESS_PREFLIGHT_PROMPT, execute_run
    from tests.test_agent_usage import CURSOR_USAGE_STDOUT

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    def fake_runner(argv, **_kwargs):
        if argv[-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT:
            return subprocess.CompletedProcess(argv, 0, stdout="OK_HEADLESS_TEST", stderr="")
        return subprocess.CompletedProcess(argv, 2, stdout=CURSOR_USAGE_STDOUT, stderr="boom")

    with pytest.raises(RunError, match="exited with code 2"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=fake_runner,
            confirmed=True,
            allow_costly_backend=True,
        )

    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    payload = json.loads((log_dir / "agent-run.json").read_text(encoding="utf-8"))
    assert payload["exit_code"] == 2
    assert payload["usage"]["input_tokens"] == 66321


def test_execute_run_without_confirm_blocks_before_subprocess(tmp_path: Path) -> None:
    from devxkit.agent.run import execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    def unexpected_runner(*_args, **_kwargs):
        raise AssertionError("runner must not be called without confirmation")

    with pytest.raises(RunError, match="requires explicit confirmation"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=unexpected_runner,
        )


def test_execute_run_missing_cursor_api_key_blocks_before_subprocess(
    monkeypatch, tmp_path: Path
) -> None:
    from devxkit.agent.run import execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)

    def unexpected_runner(*_args, **_kwargs):
        raise AssertionError("runner must not be called without CURSOR_API_KEY")

    with pytest.raises(RunError, match="CURSOR_API_KEY is not configured"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=unexpected_runner,
            confirmed=True,
            allow_costly_backend=True,
        )

    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    payload = json.loads((log_dir / "agent-run.json").read_text(encoding="utf-8"))
    assert payload["status"] == "blocked"
    assert payload["blocker"] == "cursor_headless_preflight"
    assert payload["backend_executed"] is False
    assert payload["api_key_env"] == "CURSOR_API_KEY_NOT_SET"
    assert payload["headless_preflight"]["status"] == "failed"
    assert payload["headless_preflight"]["exit_code"] is None
    assert "No backend was executed" in (log_dir / "stderr.log").read_text(encoding="utf-8")


def test_execute_run_cursor_smoke_failure_blocks_prompt(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import CURSOR_HEADLESS_PREFLIGHT_PROMPT, execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")
    calls = []

    def fake_runner(argv, **_kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 7, stdout="", stderr="nope")

    with pytest.raises(RunError, match="headless preflight failed"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=fake_runner,
            confirmed=True,
            allow_costly_backend=True,
        )

    assert len(calls) == 1
    assert calls[0][-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT
    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    payload = json.loads((log_dir / "agent-run.json").read_text(encoding="utf-8"))
    assert payload["status"] == "blocked"
    assert payload["backend_executed"] is False
    assert payload["headless_preflight"]["status"] == "failed"
    assert payload["headless_preflight"]["exit_code"] == 7


def test_execute_run_cursor_smoke_timeout_blocks_prompt(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import CURSOR_HEADLESS_PREFLIGHT_PROMPT, execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    def fake_runner(argv, **_kwargs):
        raise subprocess.TimeoutExpired(argv, 30, output="", stderr="slow")

    with pytest.raises(RunError, match="headless preflight failed"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=fake_runner,
            confirmed=True,
            allow_costly_backend=True,
        )

    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    payload = json.loads((log_dir / "agent-run.json").read_text(encoding="utf-8"))
    assert payload["headless_preflight"]["status"] == "failed"
    assert payload["headless_preflight"]["exit_code"] == 124
    assert payload["headless_preflight"]["command"][-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT


def test_execute_run_cursor_smoke_signin_detected(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import SIGN_IN_MARKER, execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    def fake_runner(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout=SIGN_IN_MARKER, stderr="")

    with pytest.raises(RunError, match="interactive sign-in"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=fake_runner,
            confirmed=True,
            allow_costly_backend=True,
        )

    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    payload = json.loads((log_dir / "agent-run.json").read_text(encoding="utf-8"))
    assert payload["headless_preflight"]["detected_interactive_signin"] is True
    assert "interactive sign-in" in (log_dir / "stderr.log").read_text(encoding="utf-8")


def test_execute_run_nonzero_exit_raises(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from devxkit.agent.run import CURSOR_HEADLESS_PREFLIGHT_PROMPT, execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")

    def fake_runner(argv, **_kwargs):
        if argv[-1] == CURSOR_HEADLESS_PREFLIGHT_PROMPT:
            return subprocess.CompletedProcess(argv, 0, stdout="OK_HEADLESS_TEST", stderr="")
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr="boom")

    with pytest.raises(RunError, match="exited with code 2"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=fake_runner,
            confirmed=True,
            allow_costly_backend=True,
        )

    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    assert (log_dir / "stderr.log").read_text(encoding="utf-8") == "boom"
    assert (log_dir / "agent-run.json").is_file()


def test_execute_run_codex_blocked() -> None:
    from devxkit.agent.run import execute_run

    with pytest.raises(RunError, match="only implemented for cursor"):
        execute_run(Path("/tmp"), 81, "codex", role="build")


def test_run_cursor_real_uses_fake_runner(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.backend_contract import RunResult

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = build_run_plan(tmp_path, 81, "cursor", role="build", current_branch="feature/81-example")
    log_dir = plan.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    stdout_log = log_dir / "stdout.log"
    stderr_log = log_dir / "stderr.log"
    agent_run_json = log_dir / "agent-run.json"
    stdout_log.write_text("ok\n", encoding="utf-8")
    stderr_log.write_text("", encoding="utf-8")
    agent_run_json.write_text("{}\n", encoding="utf-8")

    fake_result = RunResult(
        plan=plan,
        command=("cursor-agent", "-p", "--output-format", "json", "<prompt>"),
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:01Z",
        duration_seconds=1.0,
        exit_code=0,
        pre_run_dirty=True,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=agent_run_json,
    )

    def fake_execute_run(*_args, **kwargs):
        assert kwargs["confirmed"] is True
        assert kwargs["allow_costly_backend"] is True
        return fake_result

    monkeypatch.setattr("devxkit.agent.cli.execute_run", fake_execute_run)

    result = runner.invoke(
        app,
        [
            "agent",
            "run",
            "81",
            "--backend",
            "cursor",
            "--confirm",
            "--allow-costly-backend",
        ],
    )
    assert result.exit_code == 0
    assert "Backend run complete" in result.stdout
    assert "devxkit agent validate 81" in result.stdout


def test_opencode_real_blocked_after_confirm(monkeypatch, tmp_path: Path) -> None:
    _prepare_cli_repo(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "opencode", "--confirm"])
    assert result.exit_code == 1
    assert "only implemented for cursor" in (result.stdout + result.stderr)


def test_ops_run_role_mismatch_is_clear(monkeypatch, tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "ops", "run", "81", "--backend", "codex", "--dry-run"])

    assert result.exit_code == 1
    assert "has role build" in result.stdout


def test_dry_run_does_not_invoke_backend_subprocess(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    real_run = subprocess.run

    def guarded_run(argv, *args, **kwargs):
        executable = argv[0] if argv else ""
        if executable in {"codex", "cursor-agent", "opencode"}:
            raise AssertionError("backend subprocess must not run")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr("subprocess.run", guarded_run)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "codex", "--dry-run"])
    assert result.exit_code == 0


def test_cursor_dry_run_reports_headless_preflight_skipped(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    real_run = subprocess.run

    def guarded_run(argv, *args, **kwargs):
        executable = argv[0] if argv else ""
        if executable == "cursor-agent":
            raise AssertionError("cursor smoke test must not run in dry-run")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr("subprocess.run", guarded_run)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "cursor", "--dry-run"])
    assert result.exit_code == 0
    assert "Headless preflight: skipped in dry-run" in result.stdout
    assert "Cost profile: high" in result.stdout
    assert "Manual/costly backend: yes" in result.stdout
    assert "Real execution enabled by default: no" in result.stdout
    assert "Costly backend opt-in required: yes" in result.stdout
    assert "No backend was executed." in result.stdout


def test_cursor_plan_marks_costly_opt_in_required(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    plan = build_run_plan(tmp_path, 81, "cursor", role="build", current_branch="feature/81-example")

    assert plan.costly_backend_opt_in_required is True


def test_cursor_confirm_without_allow_costly_backend_blocks_before_subprocess(
    monkeypatch, tmp_path: Path
) -> None:
    import subprocess

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    real_run = subprocess.run

    def guarded_run(argv, *args, **kwargs):
        if argv and argv[0] == "cursor-agent":
            raise AssertionError("cursor subprocess must not run without costly opt-in")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr("subprocess.run", guarded_run)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "cursor", "--confirm"])

    assert result.exit_code == 1
    combined = result.stdout + result.stderr
    assert "costly/manual" in combined
    assert "~66k input tokens" in combined
    assert "--allow-costly-backend" in combined
    log_dir = tmp_path / ".agent-runs" / "81" / "logs" / "cursor"
    payload = json.loads((log_dir / "agent-run.json").read_text(encoding="utf-8"))
    assert payload["status"] == "blocked"
    assert payload["blocker"] == "costly_backend_opt_in_required"
    assert payload["backend_executed"] is False
    assert payload["cost_profile"] == "high"
    assert payload["manual_only"] is True
    assert payload["allow_costly_backend"] is False
    assert "usage" not in payload
    assert payload.get("api_key_env") in {None, "CURSOR_API_KEY_NOT_SET", "CURSOR_API_KEY_SET"}


def test_cursor_confirm_with_allow_costly_backend_reaches_execute_run_mock(
    monkeypatch, tmp_path: Path
) -> None:
    from devxkit.agent.backend_contract import RunResult

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    plan = build_run_plan(tmp_path, 81, "cursor", role="build", current_branch="feature/81-example")
    log_dir = plan.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    stdout_log = log_dir / "stdout.log"
    stderr_log = log_dir / "stderr.log"
    agent_run_json = log_dir / "agent-run.json"
    stdout_log.write_text("ok\n", encoding="utf-8")
    stderr_log.write_text("", encoding="utf-8")
    agent_run_json.write_text("{}\n", encoding="utf-8")

    fake_result = RunResult(
        plan=plan,
        command=("cursor-agent", "-p", "--output-format", "json", "<prompt>"),
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:01Z",
        duration_seconds=1.0,
        exit_code=0,
        pre_run_dirty=False,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=agent_run_json,
    )
    called = {"execute_run": False}

    def fake_execute_run(*_args, **kwargs):
        called["execute_run"] = True
        assert kwargs["allow_costly_backend"] is True
        return fake_result

    monkeypatch.setattr("devxkit.agent.cli.execute_run", fake_execute_run)

    result = runner.invoke(
        app,
        [
            "agent",
            "run",
            "81",
            "--backend",
            "cursor",
            "--confirm",
            "--allow-costly-backend",
        ],
    )

    assert result.exit_code == 0
    assert called["execute_run"] is True


def test_execute_run_costly_block_before_smoke(tmp_path: Path) -> None:
    from devxkit.agent.run import execute_run

    _init_git_repo(tmp_path)
    _write_slice(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "dotfiles"\n', encoding="utf-8")

    def unexpected_runner(*_args, **_kwargs):
        raise AssertionError("subprocess must not run when costly opt-in is missing")

    with pytest.raises(RunError, match="costly/manual"):
        execute_run(
            tmp_path,
            81,
            "cursor",
            role="build",
            subprocess_runner=unexpected_runner,
            confirmed=True,
            allow_costly_backend=False,
        )


def test_codex_confirm_does_not_require_allow_costly_backend(monkeypatch, tmp_path: Path) -> None:
    _prepare_cli_repo(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agent", "run", "81", "--backend", "codex", "--confirm"])

    assert result.exit_code == 1
    assert "only implemented for cursor" in (result.stdout + result.stderr)
    assert "costly/manual" not in (result.stdout + result.stderr)
