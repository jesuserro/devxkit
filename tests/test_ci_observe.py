"""Live and historical views of the local CI receipt stream."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest

from devxkit.ci import runner, telemetry
from devxkit.ci.observe import observe
from devxkit.main import app
from tests.test_ci_runner import cli, make_repo

TOP = Path(__file__).resolve().parents[1]
SCHEMAS = {
    version: json.loads(
        (TOP / f"src/devxkit/ci/schemas/observation.schema.v{version}.json").read_text()
    )
    for version in (1, 2)
}
SCHEMA = SCHEMAS[2]


def test_running_and_interrupted_receipt(tmp_path):
    if telemetry.process_identity(os.getpid()) is None:
        pytest.skip("Linux process identity unavailable")
    root, head = make_repo(tmp_path, [f"{sys.executable} -c 'import time; time.sleep(30)'"])
    base = tmp_path / "evidence"
    ws = runner.inspect_workspace(root)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; from devxkit.ci.runner import run_ci;"
            "import sys; run_ci(Path.cwd(), sys.argv[1], evidence_base=Path(sys.argv[2]))",
            head,
            str(base),
        ],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(TOP / "src")},
    )
    child_pid = None
    try:
        until = time.monotonic() + 10
        while time.monotonic() < until:
            view = observe(ws, base, 10, None, None)
            current = view["current"]
            if current and current["steps"][0]["process_state"] == "live":
                raw, _ = runner.load_latest(root, base, None)
                child_pid = raw["steps"][0]["observation"]["child"]["pid"]
                break
            assert process.poll() is None
            time.sleep(0.02)
        assert child_pid is not None
        assert current["state"] == "live"
        assert view["active"] == [current]
        assert current["elapsed_seconds"] >= 0
        assert current["wall_seconds"] is None
        assert current["steps"][0]["phase"] == "launched"
        assert current["steps"][0]["elapsed_seconds"] >= 0
        jsonschema.validate(view, SCHEMA)
        # Abruptly losing the runner does not erase the still-observed child.
        process.kill()
        process.wait(timeout=5)
        current = observe(ws, base, 10, None, None)["current"]
        assert current["state"] == "interrupted"
        assert current["steps"][0]["process_state"] == "live"
        os.kill(child_pid, signal.SIGKILL)
        child_pid = None
        until = time.monotonic() + 5
        while time.monotonic() < until:
            current = observe(ws, base, 10, None, None)["current"]
            if current["steps"][0]["state"] == "interrupted":
                break
            time.sleep(0.02)
        assert current["steps"][0]["state"] == "interrupted"
        assert current["steps"][0]["elapsed_seconds"] is None
    finally:
        if child_pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        process.wait(timeout=10)


def test_publication_order_and_launch_failure(tmp_path, monkeypatch):
    root, head = make_repo(tmp_path, ["true", "true"])
    base = tmp_path / "evidence"
    ws = runner.inspect_workspace(root)
    real_popen = runner.subprocess.Popen

    def fake_launch(*args, **kwargs):
        if not kwargs.get("start_new_session"):
            return real_popen(*args, **kwargs)
        step = observe(ws, base, 1, None, None)["current"]["steps"][0]
        assert step["phase"] == "launching"
        assert step["state"] == "running"
        assert step["process_state"] == "unknown"
        raise OSError("launch fixture")

    monkeypatch.setattr(runner.subprocess, "Popen", fake_launch)
    result = runner.run_ci(root, head, evidence_base=base)
    assert result.result == "fail"
    view = observe(ws, base, 1, None, None)
    assert [step["state"] for step in view["current"]["steps"]] == ["fail", "not_run"]
    assert view["current"]["steps"][0]["finished_at"] is not None
    assert view["performance"]["comparison"] == "ineligible"
    jsonschema.validate(view, SCHEMA)


def test_history_regressions_and_legacy(tmp_path, monkeypatch):
    root, head = make_repo(tmp_path, ["echo private-content"])
    base = tmp_path / "evidence"
    ws = runner.inspect_workspace(root)
    monkeypatch.setattr(telemetry, "runtime_scope", lambda _: "c" * 64)
    report = runner.run_ci(root, head, evidence_base=base)
    raw = report.as_json()
    for i, duration in enumerate((2.0, 3.0, 1.0)):
        run_id = f"20260101T00000{i}Z-{head[:12]}-000000"
        directory = runner.prepare_evidence_dir(base, root, run_id)
        payload = raw | {
            "run_id": run_id,
            "started_at": f"2026-01-01T00:00:0{i}+00:00",
            "duration_seconds": duration,
            "steps": [raw["steps"][0] | {"duration_seconds": duration / 2}],
        }
        if i == 2:
            payload = payload | {"started_at": "2025-01-01T00:00:00+00:00"}
            payload.pop("observation")
            payload.pop("mode")
            payload["steps"][0].pop("observation")
        runner.atomic_write_json(directory / "result.json", payload)
    # The real fixture run supplies the receipt structure, while controlled
    # durations make both regression types deterministic.
    shutil.rmtree(report.evidence_dir)

    monkeypatch.chdir(root)
    result = cli.invoke(
        app,
        [
            "ci",
            "observe",
            "--evidence-dir",
            str(base),
            "--limit",
            "2",
            "--wall-budget-seconds",
            "2.5",
        ],
    )
    assert result.exit_code == 0, result.output
    assert str(root) not in result.output
    assert "private-content" not in result.output
    view = json.loads(result.output)
    jsonschema.validate(view, SCHEMA)
    assert view["history_truncated"]
    assert view["performance"]["baseline_run_id"] == view["history"][1]["run_id"]
    assert view["performance"]["metrics"]["wall_seconds"]["delta"] == 1
    assert {row["type"] for row in view["performance"]["regressions"]} == {
        "baseline_increase",
        "budget_exceeded",
    }
    legacy = observe(ws, base, 10, None, None)["history"][-1]
    assert legacy["mode"] == "full"
    assert legacy["steps"][0]["started_at"] is None
    assert legacy["steps"][0]["log_kind"] is None
    assert legacy["dag_critical_path_seconds"] is None

    current_ref = view["current"]["receipt_ref"]
    current_path = base / view["worktree_id"] / current_ref
    payload = json.loads(current_path.read_text())
    payload["observation"]["runtime_scope"] = "d" * 64
    runner.atomic_write_json(current_path, payload)
    comparison = observe(ws, base, 10, None, None)["performance"]
    assert comparison["comparison"] == "no_comparable_baseline"
    assert comparison["regressions"] == []


def test_private_and_malformed_receipts(tmp_path):
    root, head = make_repo(tmp_path, ["true"])
    base = tmp_path / "evidence"
    ws = runner.inspect_workspace(root)
    report = runner.run_ci(root, head, evidence_base=base)
    receipt = report.evidence_dir / "result.json"
    payload = report.as_json()
    payload["steps"][0]["log"]["file"] = "../../private-content"
    runner.atomic_write_json(receipt, payload)
    snapshot = observe(ws, base, 10, None, None)
    assert snapshot["current"]["steps"][0]["log_ref"] is None
    assert "private-content" not in json.dumps(snapshot)
    receipt.chmod(0o644)
    assert observe(ws, base, 10, None, None)["problems"] == {"unusable_receipt": 1}
    runner.atomic_write_json(receipt, payload | {"steps": ["bogus"]})
    assert observe(ws, base, 10, None, None)["current"] is None
    receipt.unlink()
    secret = tmp_path / "secret.json"
    runner.atomic_write_json(secret, payload)
    receipt.symlink_to(secret)
    assert observe(ws, base, 10, None, None)["problems"] == {"unusable_receipt": 1}
    base.chmod(0o755)
    assert observe(ws, base, 10, None, None)["problems"] == {"unusable_evidence_directory": 1}


def test_cancelled_execution_keeps_terminal_evidence(tmp_path, monkeypatch):
    from devxkit.events import handler, sources

    root, head = make_repo(tmp_path, ["sleep 30", "true"])
    base = tmp_path / "evidence"
    real_popen = runner.subprocess.Popen

    def interrupt_wait(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        if kwargs.get("start_new_session"):
            real_wait = process.wait

            def wait(*_args, **_kwargs):
                process.wait = real_wait
                raise KeyboardInterrupt

            process.wait = wait
        return process

    monkeypatch.setattr(runner.subprocess, "Popen", interrupt_wait)
    report = runner.run_ci(root, head, evidence_base=base)
    assert runner.exit_code_for(report) == 130
    current = observe(report.workspace, base, 1, None, None)["current"]
    assert current["state"] == "complete" and current["result"] == "cancelled"
    assert [step["state"] for step in current["steps"]] == ["cancelled", "not_run"]
    (event,) = sources.local_ci_outcome(root, base).events
    assert handler.derive_action(event.source, event.state) == "local_gate_cancelled"


def test_replaced_process_never_matches():
    identity = telemetry.process_identity(os.getpid())
    if identity is None:
        pytest.skip("Linux process identity unavailable")
    assert telemetry.process_state(identity) == "live"
    assert (
        telemetry.process_state(identity | {"start_ticks": identity["start_ticks"] + 1}) == "stale"
    )
    assert telemetry.process_state(identity | {"namespace": identity["namespace"] + 1}) == "unknown"


def test_documented_fixture_matches_schema():
    for version, schema in SCHEMAS.items():
        path = TOP / f"docs/examples/local-ci-observation.v{version}.json"
        fixture = json.loads(path.read_text())
        jsonschema.validate(
            fixture, schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
        )
