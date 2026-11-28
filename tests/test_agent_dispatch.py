from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.dispatch import (
    DispatchError,
    build_dispatch_plan,
    consume_dispatch,
    create_dispatch_request,
    read_dispatch_record,
)
from devxkit.main import app

runner = CliRunner()


def _prepared_slice(root: Path, issue: int = 163) -> tuple[Path, Path]:
    run_dir = root / ".agent-runs" / str(issue)
    run_dir.mkdir(parents=True)
    branch = "feature/163-dil-add-neutral-herdr-execution-adapter"
    (run_dir / "metadata.toml").write_text(
        f"issue_number = {issue}\n"
        'issue_title = "DIL: add neutral Herdr execution adapter"\n'
        'issue_url = "https://github.com/example/repo/issues/163"\n'
        'base_branch = "main"\n'
        f'target_branch = "{branch}"\n'
        'status = "prepared"\n'
        'created_by = "test"\n',
        encoding="utf-8",
    )
    prompt = run_dir / "builder-prompt.md"
    prompt.write_text("Implement issue #163 exactly.\n", encoding="utf-8")
    return run_dir, prompt


def _git_identity(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr("devxkit.agent.dispatch.github.git_root", lambda _cwd: root)
    monkeypatch.setattr(
        "devxkit.agent.dispatch.github.current_branch",
        lambda _cwd: "feature/163-dil-add-neutral-herdr-execution-adapter",
    )
    monkeypatch.setattr(
        "devxkit.agent.dispatch._git_head",
        lambda _root: "0123456789abcdef0123456789abcdef01234567",
    )
    monkeypatch.setattr("devxkit.agent.dispatch._working_tree_dirty", lambda _root: False)


def _herdr_env() -> dict[str, str]:
    return {
        "HERDR_ENV": "1",
        "HERDR_WORKSPACE_ID": "w1",
        "HERDR_TAB_ID": "w1:t1",
        "HERDR_PANE_ID": "w1:p1",
    }


class FakeHerdrRunner:
    def __init__(self, prompt_returncode: int = 0, prompt_stderr: str = "") -> None:
        self.calls: list[tuple[list[str], Path]] = []
        self.prompt_returncode = prompt_returncode
        self.prompt_stderr = prompt_stderr

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, Path(str(kwargs["cwd"]))))
        if argv[:3] == ["herdr", "pane", "split"]:
            stdout = json.dumps({"result": {"pane": {"pane_id": "w1:p2"}}})
            return subprocess.CompletedProcess(argv, 0, stdout, "")
        if argv[:3] == ["herdr", "agent", "get"]:
            stdout = json.dumps({"result": {"agent": {"name": argv[3], "state": "idle"}}})
            return subprocess.CompletedProcess(argv, 0, stdout, "")
        if argv[:3] == ["herdr", "agent", "start"]:
            stdout = json.dumps({"result": {"agent": {"name": argv[3], "pane_id": "w1:p2"}}})
            return subprocess.CompletedProcess(argv, 0, stdout, "")
        if argv[:3] == ["herdr", "agent", "prompt"]:
            stdout = json.dumps({"result": {"agent": {"name": argv[3], "state": "done"}}})
            return subprocess.CompletedProcess(
                argv,
                self.prompt_returncode,
                stdout if self.prompt_returncode == 0 else "",
                self.prompt_stderr,
            )
        raise AssertionError(f"unexpected command: {argv}")


def test_build_dispatch_plan_is_dry_run_and_keeps_adapter_distinct_from_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_dir, prompt = _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)

    plan = build_dispatch_plan(tmp_path, 163, adapter_name="herdr", backend_name="codex")

    assert plan.preflight_ok
    assert plan.adapter.name == "herdr"
    assert plan.backend_name == "codex"
    assert plan.workspace == tmp_path.resolve()
    assert plan.expected_branch == "feature/163-dil-add-neutral-herdr-execution-adapter"
    assert plan.expected_head == "0123456789abcdef0123456789abcdef01234567"
    assert plan.prompt_path == prompt.resolve()
    assert plan.prompt_sha256
    assert plan.request_path == run_dir / "dispatch" / "herdr" / "request.json"
    assert not plan.request_path.exists()


def test_create_dispatch_request_persists_exact_identity_and_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)

    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))

    assert payload["adapter"] == "herdr"
    assert payload["backend"] == "codex"
    assert payload["issue_number"] == 163
    assert payload["workspace"] == str(tmp_path.resolve())
    assert payload["expected_branch"] == "feature/163-dil-add-neutral-herdr-execution-adapter"
    assert payload["expected_head"] == "0123456789abcdef0123456789abcdef01234567"
    assert payload["prompt_path"].endswith("/.agent-runs/163/builder-prompt.md")
    assert payload["prompt_sha256"]
    assert payload["state"] == "pending"
    assert payload["events"][-1]["state"] == "pending"


def test_dispatch_plan_blocks_when_head_does_not_identify_dirty_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch._working_tree_dirty", lambda _root: True)

    plan = build_dispatch_plan(tmp_path, 163, adapter_name="herdr", backend_name="codex")

    assert not plan.preflight_ok
    assert "working tree is dirty" in plan.blockers[0]


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "HERDR_ENV=1"),
        ({"HERDR_ENV": "1", "HERDR_WORKSPACE_ID": "w1"}, "caller context"),
    ],
)
def test_consume_refuses_outside_usable_herdr_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env: dict[str, str],
    message: str,
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    fake = FakeHerdrRunner()

    with pytest.raises(DispatchError, match=message):
        consume_dispatch(tmp_path, 163, env=env, command_runner=fake)

    assert fake.calls == []
    assert read_dispatch_record(tmp_path, 163).state == "pending"


def test_consume_uses_herdr_cli_shape_and_records_result_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, prompt = _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    fake = FakeHerdrRunner()

    record = consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=fake)

    assert record.state == "completed"
    assert [call[0] for call in fake.calls] == [
        [
            "herdr",
            "pane",
            "split",
            "--current",
            "--direction",
            "right",
            "--cwd",
            str(tmp_path.resolve()),
            "--no-focus",
        ],
        [
            "herdr",
            "agent",
            "start",
            "dil-163",
            "--kind",
            "codex",
            "--pane",
            "w1:p2",
            "--",
            "--profile",
            "dil",
        ],
        [
            "herdr",
            "agent",
            "prompt",
            "dil-163",
            prompt.read_text(encoding="utf-8"),
            "--wait",
            "--timeout",
            "900000",
        ],
    ]
    start_argv = fake.calls[1][0]
    assert "--dangerously-bypass-approvals-and-sandbox" not in start_argv
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    assert payload["caller"] == {
        "workspace_id": "w1",
        "tab_id": "w1:t1",
        "pane_id": "w1:p1",
    }
    assert payload["result"]["pane_id"] == "w1:p2"
    assert payload["result"]["agent_name"] == "dil-163"
    assert payload["result"]["settled_state"] == "done"
    assert [event["state"] for event in payload["events"]] == [
        "pending",
        "consuming",
        "pane_created",
        "agent_started",
        "prompt_submitted",
        "completed",
    ]


def test_consume_does_not_blindly_repeat_completed_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    first = FakeHerdrRunner()
    consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=first)
    second = FakeHerdrRunner()

    with pytest.raises(DispatchError, match="already completed"):
        consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=second)

    assert second.calls == []


def test_prompt_timeout_is_persisted_as_uncertain_without_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    fake = FakeHerdrRunner(prompt_returncode=1, prompt_stderr='{"error":"timeout"}')

    with pytest.raises(DispatchError, match="uncertain"):
        consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=fake)

    record = read_dispatch_record(tmp_path, 163)
    assert record.state == "uncertain"
    assert record.result["error_kind"] == "timeout"
    assert record.result["retry_allowed"] is False

    with pytest.raises(DispatchError, match="uncertain"):
        consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=FakeHerdrRunner())


def test_runner_process_error_is_persisted_as_uncertain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")

    def unavailable_runner(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise OSError("socket unavailable")

    with pytest.raises(DispatchError, match="uncertain"):
        consume_dispatch(
            tmp_path,
            163,
            env=_herdr_env(),
            command_runner=unavailable_runner,
        )

    record = read_dispatch_record(tmp_path, 163)
    assert record.state == "uncertain"
    assert record.result["error_kind"] == "herdr_process_error"
    assert record.result["retry_allowed"] is False


def test_dispatch_cli_help_and_dry_run_are_discoverable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)

    help_result = runner.invoke(app, ["agent", "dispatch", "--help"])
    dry_run = runner.invoke(
        app,
        [
            "agent",
            "dispatch",
            "create",
            "163",
            "--adapter",
            "herdr",
            "--backend",
            "codex",
            "--dry-run",
        ],
    )

    assert help_result.exit_code == 0
    assert "create" in help_result.stdout
    assert "consume" in help_result.stdout
    assert "status" in help_result.stdout
    assert "bridge" in help_result.stdout
    assert "reconcile" in help_result.stdout
    assert "continue" in help_result.stdout
    assert dry_run.exit_code == 0
    assert "Adapter: herdr" in dry_run.stdout
    assert "Backend: codex" in dry_run.stdout
    assert "Would write:" in dry_run.stdout
    assert not (tmp_path / ".agent-runs" / "163" / "dispatch").exists()


def test_dispatch_create_routes_normal_operation_to_resident_bridge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "dispatch", "create", "163"])

    assert result.exit_code == 0, result.output
    assert "legacy dil resident bridge" in result.stdout.lower()
    assert "manual diagnostics only" in result.stdout.lower()
    assert "devxkit agent dispatch bridge-health" in result.stdout
    assert "bridge --once" not in result.stdout


def test_explicit_target_agent_skips_pane_creation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, prompt = _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(
        tmp_path,
        163,
        adapter_name="herdr",
        backend_name="cursor",
        target_agent="dil-163-cursor",
    )
    fake = FakeHerdrRunner()

    record = consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=fake)

    assert record.state == "completed"
    assert record.target_agent == "dil-163-cursor"
    assert [call[0][:4] for call in fake.calls] == [
        ["herdr", "agent", "get", "dil-163-cursor"],
        ["herdr", "agent", "prompt", "dil-163-cursor"],
    ]
    assert fake.calls[1][0][4] == prompt.read_text(encoding="utf-8")
    assert not any(call[0][:3] == ["herdr", "agent", "start"] for call in fake.calls)
    assert not any("--profile" in call[0] for call in fake.calls)
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    assert payload["result"]["target_mode"] == "explicit"
    assert payload["result"]["agent_name"] == "dil-163-cursor"
    assert "pane_created" not in [event["state"] for event in payload["events"]]


def test_consume_created_cursor_agent_start_argv_omits_codex_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="cursor")
    fake = FakeHerdrRunner()

    record = consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=fake)

    assert record.state == "completed"
    start_argv = next(call[0] for call in fake.calls if call[0][:3] == ["herdr", "agent", "start"])
    assert start_argv == [
        "herdr",
        "agent",
        "start",
        "dil-163",
        "--kind",
        "cursor",
        "--pane",
        "w1:p2",
    ]
    assert "--" not in start_argv
    assert "--profile" not in start_argv
    assert "dil" not in start_argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in start_argv


def test_bridge_once_consumes_pending_and_skips_non_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from devxkit.agent.dispatch import run_bridge_once

    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    fake = FakeHerdrRunner()

    first = run_bridge_once(tmp_path, env=_herdr_env(), command_runner=fake)
    assert len(first) == 1
    assert first[0].state == "completed"

    second_runner = FakeHerdrRunner()
    second = run_bridge_once(tmp_path, env=_herdr_env(), command_runner=second_runner)
    assert second == ()
    assert second_runner.calls == []


def test_bridge_refuses_without_herdr_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from devxkit.agent.dispatch import run_bridge_once

    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")

    with pytest.raises(DispatchError, match="HERDR_ENV=1"):
        run_bridge_once(tmp_path, env={}, command_runner=FakeHerdrRunner())


def test_status_cli_is_read_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "dispatch", "status", "163", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["issue_number"] == 163
    assert payload["active"]["state"] == "pending"
    assert payload["active"]["backend"] == "codex"
    assert len(payload["chain"]) == 1
    # still pending — status did not consume
    assert read_dispatch_record(tmp_path, 163).state == "pending"


def test_find_state_prefers_agent_status_done_over_unknown() -> None:
    from devxkit.agent.dispatch import _find_state

    payload = {
        "result": {
            "agent": {"agent_status": "done", "name": "dil-9999"},
            "meta": {"status": "unknown"},
        }
    }
    assert _find_state(payload) == "done"
