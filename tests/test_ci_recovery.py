"""Exact-revision recovery fixtures using committed commands and private evidence."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from devxkit.ci import recovery, runner
from devxkit.delivery.gate import _build_local_evidence
from devxkit.ecosystem.models import Scrubber
from devxkit.ecosystem.repo import Options, collect_local_ci
from devxkit.events.sources import local_ci_outcome
from devxkit.gitnexus.inventory import RepoEntry
from devxkit.main import app
from devxkit.workers.policy import WorkerProfile
from devxkit.workers.runner import evaluate_receipt
from tests.test_ci_runner import _git, cli, make_repo


def _fixture(
    tmp_path: Path,
    *,
    gate: str = "test -f .ignored/ready",
    retry_safe: bool = True,
    metadata_independent: tuple[int, ...] = (),
    success: bool = False,
) -> tuple[Path, str, Path, runner.RunReport]:
    root, _ = make_repo(
        tmp_path,
        [
            "cat .ignored/input > .ignored/build",
            "cat .ignored/build > .ignored/package",
            gate,
            "test -s .ignored/package",
        ],
    )
    (root / ".gitignore").write_text(".ignored/\n")
    ignored = root / ".ignored"
    ignored.mkdir()
    (ignored / "input").write_text("content\n")
    tool = tmp_path / "fake-tool"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o700)
    config = root / ".project.toml"
    with config.open("a") as out:
        for index, inputs, outputs, tools in (
            (1, [".ignored/input"], [".ignored/build"], ["cat", str(tool)]),
            (2, [".ignored/build"], [".ignored/package"], ["cat"]),
            (3, [], [], []),
            (4, [".ignored/package"], [], []),
        ):
            out.write(
                "\n[[devxkit.agent.validation.recovery.steps]]\n"
                f"index = {index}\n"
                f"inputs = {json.dumps(inputs)}\noutputs = {json.dumps(outputs)}\n"
                f"tools = {json.dumps(tools)}\nretry_safe = {str(retry_safe).lower()}\n"
            )
            if index in metadata_independent:
                out.write("metadata_independent = true\n")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "declare recovery")
    head = _git(root, "rev-parse", "HEAD")
    base = tmp_path / "evidence"
    original = runner.run_ci(root, head, evidence_base=base)
    assert original.result == ("pass" if success else "fail")
    return root, head, base, original


def _plan(root: Path, base: Path, original: runner.RunReport) -> recovery.RecoveryPlan:
    return recovery.plan(
        runner.inspect_workspace(root), base, original.run_id, runner._child_env()[0]
    )


@pytest.mark.parametrize("tree_equivalent", [False, True])
def test_cli_recovers_verified_prefix_and_preserves_receipt(
    tmp_path: Path, monkeypatch, tree_equivalent: bool
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("MYSTERY", "never-persist-this-value")
    if tree_equivalent:
        root, old_head, base, original = _fixture(
            tmp_path,
            gate="git rev-parse HEAD > .ignored/executed-head",
            metadata_independent=(1, 2, 4),
            success=True,
        )
        assert (root / ".ignored/executed-head").read_text().strip() == old_head
        head = _amend(root)
    else:
        root, head, base, original = _fixture(
            tmp_path, gate='echo "$MYSTERY"; test -f .ignored/ready'
        )
        old_head = head
    monkeypatch.chdir(root)
    originals = {p.name: p.read_bytes() for p in original.evidence_dir.iterdir()}
    assert all(b"never-persist-this-value" not in data for data in originals.values())
    (root / ".ignored/ready").touch()
    opts = ["--expected-head", head, "--evidence-dir", str(base), "--json"]
    if tree_equivalent:
        assert cli.invoke(app, ["ci", "recover", original.run_id, *opts]).exit_code == 2
        assert cli.invoke(app, ["ci", "plan", "--tree-equivalent", *opts]).exit_code == 2
        assert cli.invoke(app, ["ci", "status", "--evidence-dir", str(base)]).exit_code == 1
        opts.append("--tree-equivalent")
    planned = cli.invoke(app, ["ci", "plan", "--recover-from", original.run_id, *opts])
    assert planned.exit_code == 0, planned.output
    assert json.loads(planned.stdout)["recovery"]["reuse"] == [1, 2]
    evidence = list(original.evidence_dir.parent.iterdir())
    assert evidence == [original.evidence_dir]

    build_time = (root / ".ignored/build").stat().st_mtime_ns
    result = cli.invoke(app, ["ci", "recover", original.run_id, *opts])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["kind"] == "local_ci_composite"
    assert report["mode"] == "composite"
    assert report["result"] == "covered"
    assert report["coverage"] == "full_contract"
    assert report["hosted_checks"] == "not_evaluated"
    assert report["head"] == report["expected_head"] == report["final_head"] == head
    assert report["recovery"]["source_head"] == old_head
    assert report["recovery"]["target_head"] == head
    assert report["recovery"]["source_tree"] == original.workspace.tree
    assert report["recovery"]["target_tree"] == report["tree"]
    assert report["recovery"]["tree_equivalent"] is tree_equivalent
    if tree_equivalent:
        assert (root / ".ignored/executed-head").read_text().strip() == head
    assert [s["status"] for s in report["steps"]] == ["reused", "reused", "pass", "pass"]
    provenance = report["steps"][0]["provenance"]
    assert provenance["receipt_sha256"] == hashlib.sha256(originals["result.json"]).hexdigest()
    assert provenance["log"] == original.steps[0].log
    assert provenance["head"] == old_head
    assert (root / ".ignored/build").stat().st_mtime_ns == build_time
    assert {p.name: p.read_bytes() for p in original.evidence_dir.iterdir()} == originals

    status = cli.invoke(app, ["ci", "status", "--evidence-dir", str(base), "--json"])
    assert status.exit_code == 1, status.output
    assert json.loads(status.stdout)["full_gate"] is False
    view = cli.invoke(app, ["ci", "observe", "--evidence-dir", str(base)])
    assert view.exit_code == 0, view.output
    snapshot = json.loads(view.stdout)
    current = snapshot["current"]
    assert current["mode"] == "composite" and current["result"] == "covered"
    assert current["reused_step_seconds"] == round(
        sum(s.duration_seconds for s in original.steps[:2]), 3
    )
    assert current["executed_step_seconds"] == round(
        sum(s["duration_seconds"] for s in report["steps"][2:]), 3
    )
    assert current["steps"][0]["source_run_id"] == original.run_id
    assert current["steps"][0]["executed_seconds"] is None
    assert current["steps"][2]["log_kind"] == "recovery_summary"
    assert snapshot["performance"]["comparison"] == "ineligible"

    observed = local_ci_outcome(root, base)
    assert observed.events == []
    assert observed.problems[0]["code"] == "composite_local_coverage"
    verdict, reasons, _ = evaluate_receipt(
        report,
        WorkerProfile("fixture", "local", str(root), None, "example/fixture"),
        head,
        report["tree"],
    )
    assert verdict == "unknown"
    assert "ci_composite_receipt_is_not_single_execution" in reasons
    ecosystem = collect_local_ci(
        RepoEntry("fixture", root, "main"), Scrubber(), head, Options(evidence_dir=base)
    )
    assert ecosystem["status"] == "unknown"
    assert ecosystem["data"]["historical"]["coverage"] == "full_contract"
    monkeypatch.setattr(runner, "default_evidence_base", lambda: base)
    local = _build_local_evidence(root, head)
    assert local is not None and local.mode == "composite" and local.result == "covered"


@pytest.mark.parametrize("mutate", ["missing", "different", "input", "tool", "environment"])
def test_changed_proof_invalidates_the_dependent_suffix(
    tmp_path: Path, monkeypatch, mutate: str
) -> None:
    root, head, base, original = _fixture(tmp_path)
    output = root / ".ignored/build"
    if mutate == "missing":
        output.unlink()
    elif mutate == "different":
        output.write_text("changed")
    elif mutate == "input":
        (root / ".ignored/input").write_text("changed")
    elif mutate == "tool":
        (tmp_path / "fake-tool").write_text("#!/bin/sh\nexit 1\n")
    else:
        monkeypatch.setenv("DXK_RECOVERY_TEST", "changed")
    plan = _plan(root, base, original)
    assert plan.reused == ()
    assert "step 1 proof" in plan.reason
    (root / ".ignored/ready").touch()
    report = runner.run_ci(root, head, evidence_base=base, recover_from=original.run_id)
    assert report.result == "covered"
    assert [step.status for step in report.steps] == ["pass"] * 4
    assert output.read_bytes() == (root / ".ignored/input").read_bytes()


@pytest.mark.parametrize(
    "change",
    [
        "receipt",
        "log",
        "malformed",
        "config",
        "new-sha",
        "symlink",
        "fifo",
        "hardlink",
        "log-symlink",
        "assume-unchanged",
        "selective",
        "incomplete",
        "timeout",
    ],
)
def test_refusal_precedes_worktree_or_evidence_mutation(tmp_path: Path, change: str) -> None:
    root, head, base, original = _fixture(tmp_path)
    receipt = original.evidence_dir / "result.json"
    log = original.evidence_dir / "step-01.log"
    artifact = root / ".ignored/build"
    outside = tmp_path / "outside"
    outside.write_text("untouched")
    if change == "config":
        with (root / ".project.toml").open("a") as handle:
            handle.write("# uncommitted drift\n")
    elif change == "new-sha":
        _git(root, "commit", "--allow-empty", "-m", "same tree, different commit")
        head = _git(root, "rev-parse", "HEAD")
    elif change == "log":
        log.write_text("different bytes")
    elif change in {"symlink", "fifo", "hardlink"}:
        artifact.unlink()
        if change == "symlink":
            artifact.symlink_to(outside)
        elif change == "fifo":
            os.mkfifo(artifact)
        else:
            artifact.hardlink_to(outside)
    elif change == "log-symlink":
        log.unlink()
        log.symlink_to(outside)
    elif change == "assume-unchanged":
        _git(root, "update-index", "--assume-unchanged", "tracked.txt")
        (root / "tracked.txt").write_text("dirty but hidden")
    elif change == "receipt":
        receipt.write_bytes(receipt.read_bytes() + b"\n")
    else:
        payload = original.as_json()
        if change == "malformed":
            payload["steps"] = [[], None, 42, {}]
        elif change == "selective":
            payload["mode"] = "selective"
        elif change == "incomplete":
            payload["state"] = "running"
        elif change == "timeout":
            payload["result"] = "timeout"
        runner.atomic_write_json(receipt, payload)
        runner.atomic_write_json(
            original.evidence_dir / "recovery-seal.json",
            {"sha256": hashlib.sha256(receipt.read_bytes()).hexdigest()},
        )
    with pytest.raises(runner.CiRefusal):
        runner.run_ci(root, head, evidence_base=base, recover_from=original.run_id)
    assert list(original.evidence_dir.parent.iterdir()) == [original.evidence_dir]
    assert outside.read_text() == "untouched"


@pytest.mark.parametrize("gate,retry_safe", [("false", False), ("rm .ignored/build; false", True)])
def test_failed_step_requires_explicit_retry_safety_and_unchanged_resources(
    tmp_path: Path, gate: str, retry_safe: bool
) -> None:
    root, _, base, original = _fixture(tmp_path, gate=gate, retry_safe=retry_safe)
    with pytest.raises(runner.CiRefusal, match="ambiguous cleanup"):
        _plan(root, base, original)


def test_failed_setup_executes_again_before_dependents(tmp_path: Path) -> None:
    root, head, base, _ = _fixture(tmp_path)
    config = root / ".project.toml"
    config.write_text(
        config.read_text().replace(
            "cat .ignored/input", "test -f .ignored/ready && cat .ignored/input"
        )
    )
    _git(root, "add", ".project.toml")
    _git(root, "commit", "-m", "require setup prerequisite")
    head = _git(root, "rev-parse", "HEAD")
    (root / ".ignored/build").unlink()
    (root / ".ignored/package").unlink()
    original = runner.run_ci(root, head, evidence_base=base)
    assert [step.status for step in original.steps] == ["fail", "not_run", "not_run", "not_run"]
    assert _plan(root, base, original).reused == ()
    (root / ".ignored/ready").touch()
    report = runner.run_ci(root, head, evidence_base=base, recover_from=original.run_id)
    assert report.result == "covered"
    assert (root / ".ignored/package").read_text() == "content\n"


def test_recovery_stops_when_a_fresh_step_removes_prerequisite(tmp_path: Path) -> None:
    root, head, base, original = _fixture(
        tmp_path, gate="test -f .ignored/ready && rm .ignored/build"
    )
    (root / ".ignored/ready").touch()
    report = runner.run_ci(root, head, evidence_base=base, recover_from=original.run_id)
    assert report.result == "drift"
    assert [s.status for s in report.steps] == ["reused", "reused", "drift", "not_run"]
    assert report.as_json()["coverage"] == "incomplete"
    (root / ".ignored/build").write_text("content\n")
    with pytest.raises(runner.CiRefusal, match="later run"):
        _plan(root, base, original)


def test_later_timeout_blocks_older_recovery_proof(tmp_path: Path) -> None:
    root, head, base, original = _fixture(tmp_path, gate="test -f .ignored/ready && sleep 4")
    (root / ".ignored/ready").touch()
    report = runner.run_ci(
        root, head, evidence_base=base, recover_from=original.run_id, timeout_seconds=0.1
    )
    assert report.result == "timeout"
    with pytest.raises(runner.CiRefusal, match="later run"):
        _plan(root, base, original)


def test_legacy_full_failure_has_no_recovery_proof(tmp_path: Path) -> None:
    root, head = make_repo(tmp_path, ["true", "false"])
    base = tmp_path / "evidence"
    original = runner.run_ci(root, head, evidence_base=base)
    with pytest.raises(runner.CiRefusal, match="lacks current recovery proof"):
        _plan(root, base, original)


def _amend(root: Path) -> str:
    _git(
        root, "commit", "--amend", "--no-edit", "--author", "Corrected <corrected@example.invalid>"
    )
    return _git(root, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    "change",
    [
        "tree",
        "parents",
        "branch",
        "detached",
        "refs",
        "replace",
        "dirty",
        "index",
        "seal",
        "receipt",
        "log",
        "missing-log",
        "legacy",
        "failed",
        "same-head",
    ],
)
def test_tree_equivalent_refuses_unverified_source_or_target(tmp_path: Path, change: str) -> None:
    success = change != "failed"
    root, old, base, original = _fixture(
        tmp_path,
        gate="true" if success else "false",
        metadata_independent=(1, 2, 3, 4),
        success=success,
    )
    if change == "tree":
        (root / "tracked.txt").write_text("different\n")
        _git(root, "add", "tracked.txt")
    if change == "parents":
        _git(root, "commit", "--allow-empty", "-m", "same tree but new parent")
    if change == "branch":
        _git(root, "switch", "-c", "different")
    if change == "detached":
        _git(root, "switch", "--detach")
    head = _git(root, "rev-parse", "HEAD") if change in {"same-head", "parents"} else _amend(root)
    if change == "refs":
        _git(root, "tag", "added", old)
    if change == "replace":
        _git(root, "replace", head, old)
    if change == "dirty":
        (root / "untracked.txt").touch()
    if change == "index":
        _git(root, "update-index", "--skip-worktree", "tracked.txt")
    seal = original.evidence_dir / "recovery-seal.json"
    receipt = original.evidence_dir / "result.json"
    log = original.evidence_dir / "step-04.log"
    if change == "seal":
        seal.unlink()
    if change == "receipt":
        receipt.write_bytes(receipt.read_bytes() + b"\n")
    if change == "log":
        log.write_text("changed suffix log")
    if change == "missing-log":
        log.unlink()
    if change == "legacy":
        payload = original.as_json()
        del payload["tree_proof"]
        runner.atomic_write_json(receipt, payload)
        runner.atomic_write_json(seal, {"sha256": hashlib.sha256(receipt.read_bytes()).hexdigest()})
    with pytest.raises(runner.CiRefusal):
        runner.run_ci(
            root, head, evidence_base=base, recover_from=original.run_id, tree_equivalent=True
        )
    assert list(original.evidence_dir.parent.iterdir()) == [original.evidence_dir]


@pytest.mark.parametrize("change", ["none", "input", "output", "tool", "environment", "undeclared"])
def test_tree_equivalent_revalidates_inputs_and_runtime(
    tmp_path: Path, monkeypatch, change: str
) -> None:
    root, _, base, original = _fixture(
        tmp_path,
        gate="true",
        metadata_independent=(2, 3, 4) if change == "undeclared" else (1, 2, 3, 4),
        success=True,
    )
    head = _amend(root)
    if change == "input":
        (root / ".ignored/input").write_text("changed")
    if change == "output":
        (root / ".ignored/package").unlink()
    if change == "tool":
        (tmp_path / "fake-tool").write_text("#!/bin/sh\nexit 1\n")
    if change == "environment":
        monkeypatch.setenv("DXK_RECOVERY_TEST", "changed")
    report = runner.run_ci(
        root, head, evidence_base=base, recover_from=original.run_id, tree_equivalent=True
    )
    assert report.result == "covered"
    count = {"none": 4, "output": 1}.get(change, 0)
    assert [step.status for step in report.steps] == ["reused"] * count + ["pass"] * (4 - count)
    assert report.as_json()["recovery"]["execute"] == list(range(count + 1, 5))


def test_tree_equivalent_rechecks_git_context_after_execution(tmp_path: Path) -> None:
    root, _, base, original = _fixture(
        tmp_path,
        gate="test ! -e .ignored/change-refs || git tag changed-during-recovery",
        metadata_independent=(1, 2, 4),
        success=True,
    )
    head = _amend(root)
    (root / ".ignored/change-refs").touch()
    report = runner.run_ci(
        root, head, evidence_base=base, recover_from=original.run_id, tree_equivalent=True
    )
    assert report.result == "drift"
    assert report.as_json()["coverage"] == "incomplete"
