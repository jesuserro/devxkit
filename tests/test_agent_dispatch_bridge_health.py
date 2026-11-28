"""Focused singleton, health, and recovery tests for the resident DIL bridge."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.agent.bridge import (
    BRIDGE_ROLE,
    BridgeError,
    ensure_intended_bridges,
    ensure_resident_bridge,
    inspect_resident_bridge,
    register_bridge_identity,
    repo_fingerprint,
    report_bridge_heartbeat,
)
from devxkit.agent.closure import ClosureResult
from devxkit.agent.dispatch import DispatchError
from devxkit.main import app

runner = CliRunner()


class FakeHerdrBridgeRunner:
    def __init__(
        self,
        *,
        panes: list[dict[str, Any]],
        processes: dict[str, list[dict[str, Any]]],
        root: Path | None = None,
        launch_succeeds: bool = True,
    ):
        self.panes = panes
        self.processes = processes
        self.root = root
        self.launch_succeeds = launch_succeeds
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[1:3] == ["pane", "list"]:
            workspace = argv[argv.index("--workspace") + 1] if "--workspace" in argv else None
            panes = [
                pane
                for pane in self.panes
                if workspace is None or pane["workspace_id"] == workspace
            ]
            return _completed(argv, {"result": {"type": "pane_list", "panes": panes}})
        if argv[1:3] == ["pane", "process-info"]:
            assert len(argv) == 5
            assert argv[3] == "--pane"
            pane_id = argv[4]
            return _completed(
                argv,
                {
                    "result": {
                        "type": "pane_process_info",
                        "process_info": {
                            "pane_id": pane_id,
                            "foreground_processes": self.processes.get(pane_id, []),
                        },
                    }
                },
            )
        if argv[1:4] == ["plugin", "pane", "close"]:
            pane_id = argv[4]
            self.panes = [pane for pane in self.panes if pane.get("pane_id") != pane_id]
            self.processes.pop(pane_id, None)
            return _completed(argv, {"result": {"type": "plugin_pane_closed"}})
        if argv[1:4] == ["plugin", "pane", "open"]:
            workspace = argv[argv.index("--workspace") + 1]
            pane_id = f"{workspace}:p9"
            if self.launch_succeeds and self.root is not None:
                pane = _pane(self.root, pane_id, heartbeat="")
                pane["workspace_id"] = workspace
                pane["tab_id"] = f"{workspace}:t9"
                self.panes.append(pane)
                self.processes[pane_id] = [_process(self.root, 4949)]
            return _completed(
                argv,
                {"result": {"type": "plugin_pane_opened", "pane": {"pane_id": pane_id}}},
            )
        if argv[1:3] == ["pane", "report-metadata"]:
            # Herdr 0.9.1 reports success for this display-only command with
            # an empty stdout payload rather than a JSON response.
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected Herdr argv: {argv}")


def _completed(argv: list[str], payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr="")


def _env() -> dict[str, str]:
    return {
        "HERDR_ENV": "1",
        "HERDR_WORKSPACE_ID": "w1",
        "HERDR_TAB_ID": "w1:t1",
        "HERDR_PANE_ID": "w1:p1",
    }


def _pane(
    root: Path, pane_id: str = "w1:p2", *, heartbeat: str = "2026-09-27T10:00:00Z"
) -> dict[str, Any]:
    return {
        "pane_id": pane_id,
        "workspace_id": "w1",
        "tab_id": "w1:t2",
        "cwd": str(root),
        "foreground_cwd": str(root),
        "title": "🌉 DIL",
        "tokens": {
            "dil_bridge": BRIDGE_ROLE,
            "dil_repo": repo_fingerprint(root),
            "dil_heartbeat": heartbeat,
        },
    }


def _process(root: Path, pid: int = 4242) -> dict[str, Any]:
    return {
        "pid": pid,
        "name": "devxkit",
        "cwd": str(root),
        "argv": ["devxkit", "agent", "dispatch", "bridge"],
    }


def test_healthy_singleton_is_reused_and_exposes_bounded_liveness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(panes=[_pane(tmp_path)], processes={"w1:p2": [_process(tmp_path)]})

    health = inspect_resident_bridge(tmp_path, workspace_id="w1", command_runner=fake)
    ensured = ensure_resident_bridge(tmp_path, workspace_id="w1", env=_env(), command_runner=fake)

    assert health.state == "healthy"
    assert health.workspace_id == "w1"
    assert health.instances[0].pane_id == "w1:p2"
    assert health.instances[0].process_pid == 4242
    assert health.instances[0].last_heartbeat == "2026-09-27T10:00:00Z"
    assert health.observed_at.endswith("Z")
    assert ensured.action == "reused"
    assert [call for call in fake.calls if call[1:3] == ["pane", "process-info"]] == [
        ["herdr", "pane", "process-info", "--pane", "w1:p2"],
        ["herdr", "pane", "process-info", "--pane", "w1:p2"],
    ]
    assert not any(call[1:4] == ["plugin", "pane", "open"] for call in fake.calls)


def test_dead_tagged_pane_is_closed_exactly_and_recovered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(panes=[_pane(tmp_path)], processes={}, root=tmp_path)

    result = ensure_resident_bridge(tmp_path, workspace_id="w1", env=_env(), command_runner=fake)

    assert result.before.state == "dead"
    assert result.action == "recovered"
    assert ["herdr", "plugin", "pane", "close", "w1:p2"] in fake.calls
    open_call = next(call for call in fake.calls if call[1:4] == ["plugin", "pane", "open"])
    assert open_call[open_call.index("--workspace") + 1] == "w1"
    assert open_call[open_call.index("--cwd") + 1] == str(tmp_path)


def test_duplicate_bridge_is_ambiguous_and_never_multiplied(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    panes = [_pane(tmp_path, "w1:p2"), _pane(tmp_path, "w1:p3")]
    processes = {"w1:p2": [_process(tmp_path, 4242)], "w1:p3": [_process(tmp_path, 4343)]}
    fake = FakeHerdrBridgeRunner(panes=panes, processes=processes)

    result = ensure_resident_bridge(tmp_path, workspace_id="w1", env=_env(), command_runner=fake)

    assert result.before.state == "ambiguous"
    assert {item.pane_id for item in result.before.instances} == {"w1:p2", "w1:p3"}
    assert result.action == "diagnosed_duplicate"
    assert not any(
        call[1:4] in (["plugin", "pane", "open"], ["plugin", "pane", "close"])
        for call in fake.calls
    )


def test_missing_bridge_starts_once_and_repeated_ensure_reuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(
        panes=[
            {
                "pane_id": "w1:p1",
                "workspace_id": "w1",
                "tab_id": "w1:t1",
                "cwd": str(tmp_path),
                "tokens": {},
            }
        ],
        processes={},
        root=tmp_path,
    )

    first = ensure_resident_bridge(tmp_path, workspace_id="w1", env=_env(), command_runner=fake)
    assert first.action == "started"

    second = ensure_resident_bridge(tmp_path, workspace_id="w1", env=_env(), command_runner=fake)

    assert second.action == "reused"
    assert sum(call[1:4] == ["plugin", "pane", "open"] for call in fake.calls) == 1


def test_missing_bridge_fails_actionably_when_opened_pane_never_becomes_resident(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(
        panes=[
            {
                "pane_id": "w1:p1",
                "workspace_id": "w1",
                "tab_id": "w1:t1",
                "cwd": str(tmp_path),
                "tokens": {},
            }
        ],
        processes={},
        root=tmp_path,
        launch_succeeds=False,
    )

    with pytest.raises(BridgeError, match=r"did not become healthy.*bridge-health"):
        ensure_resident_bridge(
            tmp_path,
            workspace_id="w1",
            env=_env(),
            command_runner=fake,
            readiness_attempts=2,
            readiness_interval=0,
        )


def test_startup_ensure_reconciles_each_intended_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(
        panes=[
            {
                "pane_id": f"{workspace}:p1",
                "workspace_id": workspace,
                "tab_id": f"{workspace}:t1",
                "cwd": str(tmp_path),
                "tokens": {},
            }
            for workspace in ("w1", "w2")
        ],
        processes={},
        root=tmp_path,
    )

    results = ensure_intended_bridges(tmp_path, env=_env(), command_runner=fake)

    assert [item.before.workspace_id for item in results] == ["w1", "w2"]
    opened = [call for call in fake.calls if call[1:4] == ["plugin", "pane", "open"]]
    assert {call[call.index("--workspace") + 1] for call in opened} == {"w1", "w2"}


def test_resident_process_registers_identity_and_ttl_heartbeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(panes=[], processes={})

    register_bridge_identity(tmp_path, env=_env(), command_runner=fake)
    heartbeat = report_bridge_heartbeat(tmp_path, env=_env(), command_runner=fake)

    reports = [call for call in fake.calls if call[1:3] == ["pane", "report-metadata"]]
    assert len(reports) == 2
    assert f"dil_bridge={BRIDGE_ROLE}" in reports[0]
    assert f"dil_repo={repo_fingerprint(tmp_path)}" in reports[0]
    assert f"dil_heartbeat={heartbeat}" in reports[1]
    assert reports[1][reports[1].index("--ttl-ms") + 1] == "15000"


def test_resident_metadata_report_failure_still_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)

    def failing_runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv[1:3] == ["pane", "report-metadata"]
        return subprocess.CompletedProcess(
            argv,
            1,
            stdout="",
            stderr="metadata denied",
        )

    with pytest.raises(BridgeError, match="metadata denied"):
        register_bridge_identity(tmp_path, env=_env(), command_runner=failing_runner)


@pytest.mark.parametrize("env", [{}, {"HERDR_ENV": "0"}])
def test_ensure_refuses_non_herdr_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str]
) -> None:
    monkeypatch.setattr("devxkit.agent.bridge.github.git_root", lambda _cwd: tmp_path)
    fake = FakeHerdrBridgeRunner(panes=[], processes={})

    with pytest.raises(BridgeError, match="HERDR_ENV=1"):
        ensure_resident_bridge(tmp_path, workspace_id="w1", env=env, command_runner=fake)

    assert fake.calls == []


def test_resident_bridge_cli_fails_closed_on_wrong_context() -> None:
    result = runner.invoke(
        app,
        ["agent", "dispatch", "bridge", "--poll-seconds", "0.5"],
        env={"HERDR_ENV": "0"},
    )

    assert result.exit_code == 1
    assert "requires real HERDR_ENV=1" in result.stderr


def test_resident_bridge_remains_available_after_one_shot_sized_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scans = 0
    closure_path = tmp_path / "closure" / "request.json"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch_cli.register_bridge_identity", lambda *_args: None)
    monkeypatch.setattr("devxkit.agent.dispatch_cli.report_bridge_heartbeat", lambda *_args: "now")

    def scan(*_args: object, **_kwargs: object) -> tuple:
        nonlocal scans
        scans += 1
        if scans == 1:
            raise DispatchError("worker wait timed out")
        return ()

    closure_scans = 0

    def close(*_args: object, **_kwargs: object) -> tuple[ClosureResult, ...]:
        nonlocal closure_scans
        closure_scans += 1
        return (
            ClosureResult(
                issue_number=25,
                state="pending",
                request_path=closure_path,
            ),
        )

    sleeps = 0

    def sleep(_seconds: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr("devxkit.agent.dispatch_cli.run_bridge_once", scan)
    monkeypatch.setattr("devxkit.agent.dispatch_cli.run_pending_closures_once", close)
    monkeypatch.setattr("devxkit.agent.dispatch_cli.time.sleep", sleep)

    result = runner.invoke(app, ["agent", "dispatch", "bridge", "--poll-seconds", "0.5"])

    assert result.exit_code == 0, result.output
    assert scans == 2
    assert closure_scans == 1
    assert "scan failed; continuing resident loop" in result.stderr
    assert "Closure #25: pending" in result.stdout
