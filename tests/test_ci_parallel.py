"""Integration coverage for the committed local parallel contract."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from devxkit.ci import parallel, runner, telemetry
from devxkit.ci.observe import observe
from devxkit.events import sources
from devxkit.main import app
from tests.test_ci_runner import _git, cli, make_repo


def _node(index, name, *, needs=(), group="checks", resources=()):
    return (
        f'{{index={index}, id="{name}", group="{group}", '
        f"needs={json.dumps(list(needs))}, resources={json.dumps(list(resources))}}}"
    )


def _repo(tmp_path, commands, nodes, limits=2, groups=None, resources=None):
    if groups is None:
        groups = {"checks": 2}
    if resources is None:
        resources = {}

    def table(values):
        return "{" + ", ".join(f"{key}={value}" for key, value in values.items()) + "}"

    root, _ = make_repo(tmp_path, commands)
    config = root / ".project.toml"
    with config.open("a") as stream:
        stream.write(
            "\n[devxkit.agent.validation.parallel]\n"
            f"max_parallel = {limits}\ngroups = {table(groups)}\nresources = {table(resources)}\n"
            f"steps = [{', '.join(nodes)}]\n"
        )
    _git(root, "add", ".project.toml")
    _git(root, "commit", "-m", "graph")
    return root, _git(root, "rev-parse", "HEAD")


def _python(code):
    return "exec " + shlex.join([sys.executable, "-c", code])


def _start(root, head, base, *flags):
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "devxkit.main",
            "ci",
            "run",
            "--expected-head",
            head,
            "--evidence-dir",
            str(base),
            "--json",
            *flags,
        ],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _snapshot(root, head, base, condition):
    ws = runner.inspect_workspace(root, head)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        view = observe(ws, base, 10, None, None)
        current = view["current"]
        if current and condition(current):
            return view
        time.sleep(0.02)
    pytest.fail("expected observation state did not appear")


def _remove_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.communicate(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()


def test_live_overlap_limits_mutex_dependencies_and_worktree_guard(tmp_path, monkeypatch):
    nodes = [
        _node(1, "setup", group="serial", resources=("state",)),
        _node(2, "writer", resources=("state",)),
        _node(3, "format", group="serial"),
        _node(4, "lint"),
        _node(5, "smoke", needs=("setup", "lint")),
    ]
    script = (
        "import pathlib, sys, time\n"
        "release = pathlib.Path(sys.argv[1])\n"
        "while not release.exists(): time.sleep(0.01)\n"
    )
    releases = [tmp_path / f"release-{i}" for i in range(1, 6)]
    commands = [shlex.join([sys.executable, "-c", script, str(release)]) for release in releases]
    root, head = _repo(
        tmp_path, commands, nodes, groups={"checks": 2, "serial": 1}, resources={"state": 1}
    )
    base = tmp_path / "evidence"
    process = _start(root, head, base, "--parallel")
    try:
        monitored = _snapshot(
            root,
            head,
            base,
            lambda run: (
                [s["state"] for s in run["steps"]].count("running") == 2
                and run["steps"][4]["wait_reason"] == "dependency"
            ),
        )
        current = monitored["current"]
        assert monitored["active"] == [current]
        assert [s["step_id"] for s in current["steps"] if s["state"] == "running"] == [
            "setup",
            "lint",
        ]
        assert [s["wait_reason"] for s in current["steps"]] == [
            None,
            "resource",
            "slot",
            None,
            "dependency",
        ]
        assert all(
            s["process_state"] == "live" for s in current["steps"] if s["state"] == "running"
        )

        other = _start(root, head, tmp_path / "other-evidence")
        stdout, stderr = other.communicate(timeout=8)
        assert other.returncode == 2, stderr
        assert "already running" in json.loads(stdout)["reasons"][0]
        assert not (tmp_path / "other-evidence").exists()

        releases[0].touch()
        _snapshot(
            root,
            head,
            base,
            lambda run: (
                run["steps"][1]["state"] == "running" and run["steps"][4]["state"] == "not_run"
            ),
        )
        releases[3].touch()
        _snapshot(
            root,
            head,
            base,
            lambda run: (
                run["steps"][2]["state"] == "running" and run["steps"][4]["wait_reason"] == "slot"
            ),
        )
        for release in releases:
            release.touch()
        stdout, stderr = process.communicate(timeout=8)
        assert process.returncode == 0, (stdout, stderr)
    finally:
        _remove_process(process)
    receipt = json.loads(stdout)
    assert receipt["head"] == receipt["expected_head"] == receipt["final_head"] == head
    assert receipt["tree"] == receipt["final_tree"]
    assert receipt["mode"] == "full"
    assert receipt["observation"]["cleanup"] == "verified"
    assert all(s["status"] == "pass" and s["exit_code"] == 0 for s in receipt["steps"])
    entries = receipt["steps"]
    assert entries[1]["observation"]["started_ns"] >= entries[0]["observation"]["finished_ns"]
    assert entries[4]["observation"]["started_ns"] >= entries[3]["observation"]["finished_ns"]
    current = observe(runner.inspect_workspace(root), base, 10, None, None)["current"]
    assert current["steps"][1]["resource_wait_seconds"] > 0
    assert current["steps"][2]["slot_wait_seconds"] > 0
    assert current["steps"][4]["dependency_wait_seconds"] > 0
    assert current["executed_step_seconds"] == pytest.approx(
        sum(s["duration_seconds"] for s in entries), abs=0.000002
    )
    assert current["dag_critical_path_seconds"] == pytest.approx(
        max(
            max(entries[0]["duration_seconds"], entries[3]["duration_seconds"])
            + entries[4]["duration_seconds"],
            entries[1]["duration_seconds"],
            entries[2]["duration_seconds"],
        ),
        abs=0.000002,
    )
    assert current["observed_critical_path_seconds"] is None
    monkeypatch.chdir(root)
    assert cli.invoke(app, ["ci", "status", "--evidence-dir", str(base)]).exit_code == 0
    (event,) = sources.local_ci_outcome(root, base).events
    assert event.state == "pass"
    receipt_path = Path(receipt["evidence_dir"]) / "result.json"
    receipt["steps"].pop()
    runner.atomic_write_json(receipt_path, receipt)
    assert cli.invoke(app, ["ci", "status", "--evidence-dir", str(base)]).exit_code == 1
    assert not sources.local_ci_outcome(root, base).events


def test_resource_capacity_greater_than_one(tmp_path):
    root, head = _repo(
        tmp_path,
        ["sleep 30"] * 3,
        [_node(i, f"step-{i}", resources=("pool",)) for i in range(1, 4)],
        limits=3,
        groups={"checks": 3},
        resources={"pool": 2},
    )
    base = tmp_path / "evidence"
    process = _start(root, head, base, "--parallel")
    try:
        _snapshot(root, head, base, lambda run: run["steps"][2]["wait_reason"] == "resource")
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=8)
        assert process.returncode == 130, (stdout, stderr)
        receipt = json.loads(stdout)
        assert [s["status"] for s in receipt["steps"]] == ["cancelled", "cancelled", "not_run"]
        assert receipt["observation"]["cleanup"] == "verified"
        for step in receipt["steps"][:2]:
            assert not parallel._group_exists(step["observation"]["child"]["pid"])
    finally:
        _remove_process(process)


@pytest.mark.parametrize(
    ("command", "result"),
    [
        ("sleep 0.2; exit 7", "fail"),
        ("sleep 30", "timeout"),
        ("sleep 0.2; printf changed > tracked.txt; sleep 30", "drift"),
    ],
)
def test_abort_reaps_owned_groups_without_admitting_dependents(tmp_path, command, result):
    # exec ensures the direct child owns its process group. The non-exec
    # drift command uses Python to keep the fixture free of orphaned sleeps.
    if result == "drift":
        command = _python(
            "import time; from pathlib import Path; time.sleep(0.2); "
            "Path('tracked.txt').write_text('drift'); time.sleep(30)"
        )
    root, head = _repo(
        tmp_path,
        [
            "sleep 30",
            command,
            "true",
        ],
        [_node(1, "peer"), _node(2, "trigger"), _node(3, "dependent", needs=("peer", "trigger"))],
    )
    report = runner.run_ci(
        root,
        head,
        parallel=True,
        evidence_base=tmp_path / "evidence",
        timeout_seconds=0.4 if result == "timeout" else 15,
    )
    assert report.result == result
    assert report.steps[2].status == "not_run"
    assert report.observation["cleanup"] == "verified"
    for entry in report.steps[:2]:
        assert not parallel._group_exists(entry.observation["child"]["pid"])


def test_drift_at_publication_stops_admission(tmp_path, monkeypatch):
    root, head = _repo(tmp_path, ["true"], [_node(1, "check")])
    publish = runner.atomic_write_json

    def change_on_launch(path, data):
        publish(path, data)
        if data["state"] == "running" and data["steps"][0]["status"] == "running":
            (root / "tracked.txt").write_text("drift")

    monkeypatch.setattr(runner, "atomic_write_json", change_on_launch)
    report = runner.run_ci(root, head, parallel=True, evidence_base=tmp_path / "evidence")
    assert report.result == "drift"
    assert report.steps[0].status == "not_run"
    assert not (report.evidence_dir / "step-01.log").exists()


def test_failure_between_admission_decision_and_spawn(tmp_path, monkeypatch):
    release = tmp_path / "fail-now"
    code = (
        "import pathlib, sys, time\n"
        f"release = pathlib.Path({str(release)!r})\n"
        "while not release.exists(): time.sleep(0.01)\n"
        "sys.exit(7)\n"
    )
    root, head = _repo(tmp_path, [_python(code), "true"], [_node(1, "first"), _node(2, "second")])
    publish = runner.atomic_write_json

    def fail_peer_on_admission(path, data):
        publish(path, data)
        first, second = data["steps"]
        if first["status"] == "running" and (
            second["observation"].get("phase") == "launching" and second["status"] == "running"
        ):
            release.touch()
            child = first["observation"]["child"]
            deadline = time.monotonic() + 3
            while telemetry.process_state(child) == "live" and time.monotonic() < deadline:
                time.sleep(0.01)
            assert telemetry.process_state(child) == "stale"

    monkeypatch.setattr(runner, "atomic_write_json", fail_peer_on_admission)
    report = runner.run_ci(root, head, parallel=True, evidence_base=tmp_path / "evidence")
    assert report.result == "fail"
    assert report.steps[0].exit_code == 7
    assert report.steps[1].status == "not_run"
    assert not (report.evidence_dir / "step-02.log").exists()


def test_uncertain_group_cleanup_holds_worktree_after_leader_exit(tmp_path, monkeypatch):
    root, head = _repo(
        tmp_path, ["true", "true"], [_node(1, "first"), _node(2, "second", needs=("first",))]
    )
    base = tmp_path / "evidence"
    # Inject a persistent group identity after the leader exits. No unrelated
    # process is spawned or signalled by this test.
    monkeypatch.setattr(parallel, "_group_has_followers", lambda _: True)
    monkeypatch.setattr(runner, "KILL_GRACE_SECONDS", 0.01)
    report = runner.run_ci(root, head, parallel=True, evidence_base=base)
    assert report.result == "fail"
    assert report.observation["cleanup"] == "unknown"
    assert report.observation["executed_step_seconds"] is None
    assert report.steps[1].status == "not_run"
    with pytest.raises(runner.CiRefusal, match="HOLD"):
        runner.run_ci(root, head, evidence_base=tmp_path / "unrelated-evidence")


@pytest.mark.parametrize(
    "nodes, limits, resources",
    [
        ([_node(1, "first")], 2, {}),
        ([_node(2, "first"), _node(1, "second")], 2, {}),
        ([_node(1, "first"), _node(2, "first")], 2, {}),
        ([_node(1, "first", needs=("first",)), _node(2, "second")], 2, {}),
        ([_node(1, "first", needs=("second",)), _node(2, "second", needs=("first",))], 2, {}),
        ([_node(1, "first", needs=("absent",)), _node(2, "second")], 2, {}),
        ([_node(1, "first", group="absent"), _node(2, "second")], 2, {}),
        ([_node(1, "first", resources=("absent",)), _node(2, "second")], 2, {}),
        ([_node(1, "first", resources=("pool", "pool")), _node(2, "second")], 2, {"pool": 2}),
        ([_node(1, "first"), _node(2, "second")], 0, {}),
        ([_node(1, "first"), _node(2, "second")], "true", {}),
        ([_node(1, "first"), _node(2, "second")], 2, {"pool": "-1"}),
    ],
)
def test_invalid_graph_refuses_before_execution(tmp_path, nodes, limits, resources):
    root, head = _repo(tmp_path, ["true", "true"], nodes, limits, resources=resources)
    base = tmp_path / "evidence"
    for requested in (False, True):
        with pytest.raises(runner.CiRefusal, match="invalid_parallel_config"):
            runner.run_ci(root, head, parallel=requested, evidence_base=base)
    assert not base.exists()


def test_same_contract_sequential_default_and_parallel_compatibility(tmp_path, monkeypatch):
    nodes = [_node(1, "first"), _node(2, "second")]
    root, head = _repo(tmp_path, ["sleep 0.2", "sleep 0.2"], nodes)
    base = tmp_path / "evidence"
    monkeypatch.chdir(root)
    result = cli.invoke(app, ["ci", "plan", "--parallel", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["graph"]["steps"][0]["id"] == "first"
    with pytest.raises(runner.CiRefusal, match="without selection or recovery"):
        runner.run_ci(root, head, parallel=True, selective=True, base=head, evidence_base=base)
    with pytest.raises(runner.CiRefusal, match="without selection or recovery"):
        runner.run_ci(root, head, parallel=True, recover_from="source", evidence_base=base)
    sequential = runner.run_ci(root, head, evidence_base=base)
    concurrent = runner.run_ci(root, head, parallel=True, evidence_base=base)
    assert sequential.result == concurrent.result == "pass"
    assert sequential.workspace.config_sha256 == concurrent.workspace.config_sha256
    assert (
        sequential.steps[1].observation["started_at"]
        >= sequential.steps[0].observation["finished_at"]
    )
    seen = observe(concurrent.workspace, base, 10, None, None)
    assert [row["execution"] for row in seen["history"]] == ["parallel", "sequential"]
    assert seen["performance"]["comparison"] == "no_comparable_baseline"
    with pytest.raises(runner.CiRefusal, match="parallel receipts"):
        runner.run_ci(root, head, recover_from=concurrent.run_id, evidence_base=base)


def test_missing_graph_refuses(tmp_path):
    root, head = make_repo(tmp_path, ["true"])
    with pytest.raises(runner.CiRefusal, match="committed validation graph"):
        runner.run_ci(root, head, parallel=True, evidence_base=tmp_path / "evidence")


def test_timeout_waits_for_group_and_reaps_leader(tmp_path):
    started = tmp_path / "started"
    child_code = (
        "import os,time; from pathlib import Path; "
        f"Path({str(started)!r}).write_text(str(os.getpid())); time.sleep(30)"
    )
    leader_code = (
        "import signal, subprocess, sys\n"
        "signal.signal(signal.SIGTERM, lambda *_: None)\n"
        f"child = subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "sys.exit(child.wait())\n"
    )
    root, head = _repo(tmp_path, [_python(leader_code)], [_node(1, "check")])
    report = runner.run_ci(
        root, head, parallel=True, evidence_base=tmp_path / "evidence", timeout_seconds=0.75
    )
    assert report.result == "timeout"
    assert report.observation["cleanup"] == "verified"
    leader = report.steps[0].observation["child"]["pid"]
    assert not parallel._group_exists(leader)
    with pytest.raises(ProcessLookupError):
        os.kill(int(started.read_text()), 0)


def test_kill_escalation_is_bounded_and_only_signals_owned_group(tmp_path, monkeypatch):
    command = _python(
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
    )
    root, head = _repo(tmp_path, [command], [_node(1, "check")])
    unrelated = subprocess.Popen(["sleep", "30"], start_new_session=True)
    monkeypatch.setattr(runner, "KILL_GRACE_SECONDS", 0.1)
    try:
        report = runner.run_ci(
            root, head, parallel=True, evidence_base=tmp_path / "evidence", timeout_seconds=0.5
        )
        assert report.result == "timeout"
        assert report.steps[0].exit_code == -signal.SIGKILL
        assert report.observation["cleanup"] == "verified"
        assert unrelated.poll() is None
    finally:
        _remove_process(unrelated)


def test_launch_failure_stops_admissions(tmp_path):
    root, head = _repo(
        tmp_path,
        ["no-such-devxkit-fixture-executable", "true"],
        [_node(1, "missing"), _node(2, "other")],
    )
    report = runner.run_ci(root, head, parallel=True, evidence_base=tmp_path / "evidence")
    assert report.result == "fail"
    assert [step.status for step in report.steps] == ["fail", "not_run"]
    assert report.observation["executed_step_seconds"] == 0


def test_receipt_io_failure_drains_child_and_holds_worktree(tmp_path, monkeypatch):
    root, head = _repo(tmp_path, ["sleep 30"], [_node(1, "check")])
    base = tmp_path / "evidence"
    publish = runner.atomic_write_json
    group = None

    def fail_after_spawn(path, data):
        nonlocal group
        group = data["steps"][0]["observation"].get("process_group")
        if group is not None:
            raise OSError("fixture evidence error")
        publish(path, data)

    monkeypatch.chdir(root)
    monkeypatch.setattr(runner, "atomic_write_json", fail_after_spawn)
    result = cli.invoke(
        app,
        ["ci", "run", "--parallel", "--expected-head", head, "--evidence-dir", str(base), "--json"],
    )
    assert result.exit_code == 1, result.output
    assert json.loads(result.output)["executed"] is None
    assert group is not None and not parallel._group_exists(group)
    with pytest.raises(runner.CiRefusal, match="HOLD"):
        runner.run_ci(root, head, evidence_base=base)


def test_machine_slot_preserves_parallel_graph(tmp_path, monkeypatch):
    locks = tmp_path / "locks"
    monkeypatch.setattr(runner, "_guard_directory", lambda: locks)
    root, head = _repo(tmp_path, ["true", "true"], [_node(1, "one"), _node(2, "two")])
    report = runner.run_ci(
        root, head, evidence_base=tmp_path / "evidence", parallel=True, machine_slot=True
    )
    assert report.result == "pass"
    assert report.observation["cleanup"] == "verified"
    assert [step.status for step in report.steps] == ["pass", "pass"]
    assert (locks / "machine.lock").read_bytes() == b""
