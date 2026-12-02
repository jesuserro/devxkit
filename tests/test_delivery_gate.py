"""Tests for the read-only exact-identity delivery gate (issue #42)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from devxkit.delivery.gate import build_delivery_gate_json, build_delivery_gate_report
from devxkit.main import app

runner = CliRunner()

HEAD = "a" * 40
BASE = "b" * 40
MERGE = "c" * 40
OTHER = "d" * 40

PASS_RUNS = {
    HEAD: [
        {"name": "validate", "status": "completed", "conclusion": "success"},
        {"name": "wheel-smoke", "status": "completed", "conclusion": "success"},
        {"name": "main-sentinel", "status": "completed", "conclusion": "skipped"},
    ],
    MERGE: [
        {"name": "validate", "status": "completed", "conclusion": "skipped"},
        {"name": "wheel-smoke", "status": "completed", "conclusion": "skipped"},
        {"name": "main-sentinel", "status": "completed", "conclusion": "success"},
    ],
}

PR_OPEN = {
    "number": 7,
    "url": "https://example.invalid/pr/7",
    "state": "OPEN",
    "isDraft": False,
    "mergedAt": None,
    "mergeCommit": None,
    "baseRefName": "main",
    "baseRefOid": BASE,
    "headRefName": "feature/7",
    "headRefOid": HEAD,
}
PR_MERGED = {
    "number": 7,
    "url": "https://example.invalid/pr/7",
    "state": "MERGED",
    "isDraft": False,
    "mergedAt": "2026-12-02T19:33:44Z",
    "mergeCommit": {"oid": MERGE},
    "baseRefName": "main",
    "baseRefOid": BASE,
    "headRefName": "feature/7",
    "headRefOid": HEAD,
}


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def _setup_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / ".project.toml").write_text(
        '[project]\nname = "test"\n\n[devxkit.agent.validation]\ncommands = ["true"]\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "test"\nversion = "0.9.19"\n', encoding="utf-8"
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "--quiet", "-m", "init")
    return tmp_path


class FakeGh:
    """Bounded read-only fake for the three gh endpoints the gate reads."""

    def __init__(
        self,
        *,
        pr: dict[str, Any] | None = None,
        contexts: dict[str, Any] | None = None,
        contexts_error: bool = False,
        runs: dict[str, list[dict[str, Any]]] | None = None,
        pr_error: bool = False,
    ) -> None:
        self.pr = pr if pr is not None else PR_OPEN
        self.contexts = (
            contexts if contexts is not None else {"contexts": ["validate", "wheel-smoke"]}
        )
        self.contexts_error = contexts_error
        self.runs = runs if runs is not None else PASS_RUNS
        self.pr_error = pr_error
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        text = " ".join(argv)
        if text.startswith("gh pr view"):
            if self.pr_error:
                return _fail("no pull requests match")
            return _ok(self.pr)
        if "required_status_checks" in text:
            if self.contexts_error:
                return _fail("resource not accessible")
            return _ok(self.contexts)
        if "check-runs" in text:
            sha = argv[-1].split("/")[-2]
            return _ok(
                {
                    "total_count": len(self.runs.get(sha, [])),
                    "check_runs": [{"head_sha": sha, **item} for item in self.runs.get(sha, [])],
                }
            )
        raise AssertionError(f"unexpected gh call: {argv}")


def _fail(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 1, stdout="", stderr=stderr)


def _ok(payload: Any) -> subprocess.CompletedProcess[str]:
    import json

    return subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr="")


# ------------------------------------------------------------------ pass


def test_open_pr_with_required_success_at_exact_head_passes(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()
    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "pass"
    assert report.pr is not None and report.pr.head == HEAD
    assert report.head_verdict == "pass"
    assert report.integrated_verdict == "not_applicable"
    assert report.required_contexts == ("validate", "wheel-smoke")
    payload = build_delivery_gate_json(report)
    assert payload["scope"] == "read_only"
    assert payload["local_evidence"] is None
    assert payload["integrated_tree"]["applicable"] is False


def test_merged_pr_requires_sentinel_success_at_exact_merge_commit(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(pr=PR_MERGED)
    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "pass"
    assert report.pr is not None and report.pr.merged
    assert report.integrated_verdict == "pass"
    # exact-SHA binding: check-runs were read for both the PR head and merge SHA
    shas = {call[-1].split("/")[-2] for call in fake.calls if "check-runs" in " ".join(call)}
    assert shas == {HEAD, MERGE}


# ------------------------------------------------------------------ holds


def test_pending_required_check_holds_and_bounded_polling_concludes(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    pending = {
        HEAD: [
            {"name": "validate", "status": "completed", "conclusion": "success"},
            {"name": "wheel-smoke", "status": "in_progress", "conclusion": None},
        ]
    }
    fake = FakeGh(runs=pending)
    sleeps: list[float] = []

    report = build_delivery_gate_report(
        root,
        pr_number=7,
        runner=fake,
        wait=True,
        max_attempts=3,
        interval_seconds=5.0,
        sleep=sleeps.append,
    )

    assert report.verdict == "hold"
    assert "required check 'wheel-smoke' is pending" in " ".join(report.unverified)
    assert report.polling["attempts_used"] == 3
    assert report.polling["max_attempts"] == 3
    assert sleeps == [5.0, 5.0]


def test_polling_stops_when_checks_conclude(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    pending_runs = {
        HEAD: [
            {"name": "validate", "status": "in_progress", "conclusion": None},
            {"name": "wheel-smoke", "status": "completed", "conclusion": "success"},
        ]
    }
    fake = FakeGh(runs=pending_runs)
    final = FakeGh(runs=PASS_RUNS)

    reads: list[int] = []

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if "check-runs" in " ".join(argv):
            reads.append(1)
            if len(reads) > 1:
                return final(argv, cwd)
        return fake(argv, cwd)

    report = build_delivery_gate_report(
        root,
        pr_number=7,
        runner=scripted,
        wait=True,
        max_attempts=10,
        interval_seconds=5.0,
        sleep=lambda _s: None,
    )

    assert report.verdict == "pass"
    assert report.polling["attempts_used"] == 2


def test_pr_head_change_during_polling_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    moved = dict(PR_OPEN)
    moved["headRefOid"] = OTHER
    moved["baseRefOid"] = BASE
    fake = FakeGh(runs=PASS_RUNS | {OTHER: []})

    reads: list[int] = []

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if " ".join(argv).startswith("gh pr view"):
            reads.append(1)
            if len(reads) > 1:
                return _ok(moved)
        return fake(argv, cwd)

    report = build_delivery_gate_report(
        root,
        pr_number=7,
        runner=scripted,
        wait=True,
        max_attempts=5,
        interval_seconds=5.0,
        sleep=lambda _s: None,
    )

    assert report.verdict == "hold"
    assert any("PR head changed during polling" in reason for reason in report.reasons)


def test_missing_required_check_at_exact_head_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(
        runs={HEAD: [{"name": "validate", "status": "completed", "conclusion": "success"}]}
    )

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert any(
        "required check 'wheel-smoke'" in reason and "missing" in reason
        for reason in report.reasons
    )


def test_skipped_required_check_is_never_a_pass(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(
        runs={
            HEAD: [
                {"name": "validate", "status": "completed", "conclusion": "success"},
                {"name": "wheel-smoke", "status": "completed", "conclusion": "skipped"},
            ]
        }
    )

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert any("skipped" in reason for reason in report.reasons)


def test_unreadable_required_contexts_hold_without_guessing(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(contexts_error=True)

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert report.required_checks_known is False
    assert any("required-check contexts unavailable" in item for item in report.unverified)


def test_no_required_checks_configured_holds_meaningless_pass(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(contexts={"contexts": []})

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert any("requires no checks" in reason for reason in report.reasons)


def test_merged_pr_without_sentinel_run_at_merge_commit_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(pr=PR_MERGED, runs={HEAD: PASS_RUNS[HEAD], MERGE: []})

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert report.integrated_verdict == "missing"
    assert any("sentinel 'main-sentinel'" in reason for reason in report.reasons)


def test_merged_pr_with_skipped_sentinel_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(
        pr=PR_MERGED,
        runs={
            HEAD: PASS_RUNS[HEAD],
            MERGE: [{"name": "main-sentinel", "status": "completed", "conclusion": "skipped"}],
        },
    )

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert report.integrated_verdict == "skipped"
    assert any("integrated tree" in reason for reason in report.reasons)


def test_draft_pr_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(pr={**PR_OPEN, "isDraft": True})

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert any("draft" in reason for reason in report.reasons)


def test_pr_view_failure_is_a_hold_not_a_crash(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(pr_error=True)

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "hold"
    assert report.pr is None
    assert any("gh pr view failed" in reason for reason in report.reasons)


# --------------------------------------------------------- idempotence


def test_repeated_invocation_is_idempotent(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()
    first = build_delivery_gate_report(root, pr_number=7, runner=fake)
    second = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert build_delivery_gate_json(first) == build_delivery_gate_json(second)
    assert fake.calls[: len(fake.calls) // 2] == fake.calls[len(fake.calls) // 2 :]


def test_invalid_attempts_and_interval_are_refused(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()
    for kwargs in ({"max_attempts": 0}, {"max_attempts": 61}, {"interval_seconds": 1.0}):
        try:
            build_delivery_gate_report(root, pr_number=7, runner=fake, **kwargs)  # type: ignore[arg-type]
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


# --------------------------------------------------------------- CLI


def test_cli_exit_codes_pass_and_hold(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    monkeypatch.chdir(root)
    import json as json_module

    import devxkit.delivery.gate as gate_module

    fake = FakeGh()
    monkeypatch.setattr(gate_module, "_run", lambda argv, cwd: fake(argv, cwd))
    ok = runner.invoke(app, ["delivery", "gate", "--pr", "7", "--json"])
    assert ok.exit_code == 0
    assert json_module.loads(ok.stdout)["verdict"] == "pass"

    failing = FakeGh(contexts_error=True)
    monkeypatch.setattr(gate_module, "_run", lambda argv, cwd: failing(argv, cwd))
    held = runner.invoke(app, ["delivery", "gate", "--pr", "7", "--json"])
    assert held.exit_code == 1
    assert json_module.loads(held.stdout)["verdict"] == "hold"


def test_branch_resolution_uses_the_open_pr_of_the_branch(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()

    import devxkit.delivery.gate as gate_module

    monkeypatch.setattr(gate_module, "find_open_pr_for_branch", lambda _root, _branch: 7)
    report = build_delivery_gate_report(root, branch="feature/7", runner=fake)
    assert report.pr_number == 7
    assert report.verdict == "pass"


def test_release_section_blocks_the_verdict_when_plan_blocked(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()

    report = build_delivery_gate_report(root, pr_number=7, query_release=True, runner=fake)

    assert report.verdict == "hold"
    assert report.release is not None and report.release["status"] == "blocked"
    assert any(reason.startswith("release:") and "origin" in reason for reason in report.reasons)


def test_local_receipt_is_context_only_and_selective_is_not_a_full_gate(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    import json as json_module

    root = _setup_repo(tmp_path).resolve()
    state = tmp_path / "state"
    repo_dir = state / "devxkit" / "ci" / hashlib.sha256(str(root).encode()).hexdigest()[:16]
    repo_dir.mkdir(parents=True, mode=0o700)
    run_dir = repo_dir / "run-1"
    run_dir.mkdir(mode=0o700)
    receipt = {
        "schema_version": 1,
        "kind": "local_ci_run",
        "run_id": "run-1",
        "state": "complete",
        "result": "pass",
        "mode": "selective",
        # a receipt counts only when it binds to the exact PR head under review
        "head": HEAD,
    }
    (run_dir / "result.json").write_text(json_module.dumps(receipt), encoding="utf-8")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    fake = FakeGh()

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.verdict == "pass"  # hosted evidence is complete regardless
    assert report.local_evidence is not None
    assert report.local_evidence.mode == "selective"
    assert report.local_evidence.head_matches is True
    assert "never counts as full or hosted evidence" in report.local_evidence.detail
    assert any("selective" in warning for warning in report.warnings)
    payload = build_delivery_gate_json(report)
    assert payload["local_evidence"]["counts_toward"] == "local_only"


def test_local_receipt_for_another_revision_is_flagged_unknown_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    import json as json_module

    root = _setup_repo(tmp_path).resolve()
    state = tmp_path / "state"
    repo_dir = state / "devxkit" / "ci" / hashlib.sha256(str(root).encode()).hexdigest()[:16]
    repo_dir.mkdir(parents=True, mode=0o700)
    run_dir = repo_dir / "run-2"
    run_dir.mkdir(mode=0o700)
    receipt = {
        "schema_version": 1,
        "kind": "local_ci_run",
        "run_id": "run-2",
        "state": "complete",
        "result": "pass",
        "mode": "full",
        "head": "e" * 40,
    }
    (run_dir / "result.json").write_text(json_module.dumps(receipt), encoding="utf-8")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    fake = FakeGh()

    report = build_delivery_gate_report(root, pr_number=7, runner=fake)

    assert report.local_evidence is not None
    assert report.local_evidence.head_matches is False
    assert "another revision" in report.local_evidence.detail


def test_required_app_identity_is_enforced(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    contexts = {"contexts": ["validate"], "checks": [{"context": "validate", "app_id": 15368}]}
    run = {"name": "validate", "status": "completed", "conclusion": "success"}
    for app_id, expected in [(None, "hold"), (999, "hold"), (15368, "pass")]:
        fake = FakeGh(contexts=contexts, runs={HEAD: [{**run, "app": {"id": app_id}}]})
        assert build_delivery_gate_report(root, pr_number=7, runner=fake).verdict == expected


def test_base_change_during_read_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()
    reads = 0

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        nonlocal reads
        if " ".join(argv).startswith("gh pr view"):
            reads += 1
            if reads > 1:
                return _ok({**PR_OPEN, "baseRefOid": OTHER})
        return fake(argv, cwd)

    report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
    assert report.verdict == "hold"
    assert any("PR base changed" in reason for reason in report.reasons)


def test_wrong_check_revision_holds(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(runs={HEAD: [{**item, "head_sha": OTHER} for item in PASS_RUNS[HEAD]]})
    assert build_delivery_gate_report(root, pr_number=7, runner=fake).verdict == "hold"


def test_incomplete_check_runs_hold(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if "check-runs" in " ".join(argv):
            return _ok({"total_count": 40, "check_runs": PASS_RUNS[HEAD]})
        return fake(argv, cwd)

    assert build_delivery_gate_report(root, pr_number=7, runner=scripted).verdict == "hold"
