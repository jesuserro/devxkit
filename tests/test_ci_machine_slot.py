"""Same-user host admission and fail-closed cleanup evidence."""

import json
import subprocess
import sys

import pytest

from devxkit.ci import parallel, runner
from devxkit.ci.observe import observe
from devxkit.main import app
from tests.test_ci_runner import cli, make_repo


@pytest.fixture
def projects(tmp_path, monkeypatch):
    locks = tmp_path / "locks"
    monkeypatch.setattr(runner, "_guard_directory", lambda: locks)
    repos = []
    for name in ("first", "second"):
        parent = tmp_path / name
        parent.mkdir()
        repos.append(make_repo(parent, ["true"]))
    return locks, *repos


def test_cross_repo_contention_and_release(projects, tmp_path, monkeypatch):
    locks, (first, head), (second, other_head) = projects
    evidence = tmp_path / "custom"
    other_evidence = tmp_path / "other"

    def probe(*step_args, **kwargs):
        with monkeypatch.context() as nested:
            nested.chdir(second)
            args = ["--expected-head", other_head, "--evidence-dir", str(other_evidence), "--json"]
            for command in (
                ["run"],
                ["run", "--selective", "--base", other_head],
                ["recover", "x"],
            ):
                result = cli.invoke(app, ["ci", *command, *args, "--machine-slot"])
                assert result.exit_code == 2, result.output
                assert (
                    "already running in the same-user host slot"
                    in json.loads(result.output)["reasons"][0]
                )
            assert not other_evidence.exists()
        return original(*step_args, **kwargs)

    original = runner._run_step
    with monkeypatch.context() as nested:
        nested.setattr(runner, "_run_step", probe)
        assert (
            runner.run_ci(first, head, evidence_base=evidence, machine_slot=True).result == "pass"
        )
    assert (locks / "machine.lock").read_bytes() == b""
    assert (
        runner.run_ci(second, other_head, evidence_base=other_evidence, machine_slot=True).result
        == "pass"
    )


def test_runner_crash_leaves_cross_repo_hold(projects, tmp_path):
    locks, (first, head), (second, other_head) = projects
    evidence = tmp_path / "crashed"
    script = """
import os
import sys
from pathlib import Path
from devxkit.ci import runner

runner._guard_directory = lambda: Path(sys.argv[1])
runner._run_step = lambda *args, **kwargs: os._exit(47)
runner.run_ci(Path(sys.argv[2]), sys.argv[3], evidence_base=Path(sys.argv[4]), machine_slot=True)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(locks), str(first), head, str(evidence)],
        timeout=10,
        check=False,
    )
    assert result.returncode == 47
    marker = (locks / "machine.lock").read_text().strip()
    assert marker.startswith(str(evidence))
    with pytest.raises(runner.CiRefusal, match=r"cleanup is unverified.*machine\.lock"):
        runner.run_ci(second, other_head, evidence_base=tmp_path / "other", machine_slot=True)
    assert runner.run_ci(second, other_head, evidence_base=tmp_path / "other").result == "pass"


def test_unknown_cleanup_cannot_pass_or_release_slot(projects, tmp_path, monkeypatch):
    _, (first, head), (second, other_head) = projects
    monkeypatch.setattr(parallel, "_group_exists", lambda _pid: True)
    evidence = tmp_path / "custom"
    report = runner.run_ci(first, head, evidence_base=evidence, machine_slot=True)
    assert report.result == "fail"
    assert report.steps[0].reason == runner._CLEANUP_UNKNOWN
    ws = runner.inspect_workspace(first, head)
    assert observe(ws, evidence, 10, None, None)["current"]["cleanup"] == "unknown"
    with pytest.raises(runner.CiRefusal, match=r"cleanup is unverified.*machine\.lock"):
        runner.run_ci(second, other_head, evidence_base=tmp_path / "other", machine_slot=True)
