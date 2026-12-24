"""Tests for the read-only exact-identity delivery gate (issue #42)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

from devxkit.delivery.gate import (
    build_delivery_gate_json,
    build_delivery_gate_report,
    render_delivery_gate,
)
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
            return _pr(self.pr)
        if "required_status_checks" in text:
            if self.contexts_error:
                return _fail("resource not accessible")
            return _ok(self.contexts)
        if "/rules/branches/" in text:
            return _ok([])
        if "/status?" in text:
            sha = urlsplit(argv[-1]).path.split("/")[-2]
            return _ok({"sha": sha, "total_count": 0, "statuses": []})
        if "check-runs" in text:
            sha = argv[-1].split("/")[-2]
            return _ok(
                {
                    "total_count": len(self.runs.get(sha, [])),
                    "check_runs": [
                        {"head_sha": sha, "id": index, **item}
                        for index, item in enumerate(self.runs.get(sha, []), 1)
                    ],
                }
            )
        raise AssertionError(f"unexpected gh call: {argv}")


def _fail(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 1, stdout="", stderr=stderr)


def _ok(payload: Any, *, code: int = 200, headers: str = "") -> subprocess.CompletedProcess[str]:
    import json

    return subprocess.CompletedProcess(
        [],
        int(code != 200),
        stdout=f"HTTP/2.0 {code} Status\n{headers}\n{json.dumps(payload)}",
        stderr="",
    )


def _pr(payload: Any) -> subprocess.CompletedProcess[str]:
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
    assert payload["integrated_tree"]["sentinel"]["name"] == "main-sentinel"


@pytest.mark.parametrize("override, expected", [(None, "canary"), ("other", "other")])
@pytest.mark.parametrize("pr_error", [False, True])
def test_sentinel_name_before_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    override: str | None,
    expected: str,
    pr_error: bool,
) -> None:
    root = _setup_repo(tmp_path)
    with (root / ".project.toml").open("a", encoding="utf-8") as file:
        file.write('\n[devxkit.delivery.sentinel]\nname = "canary"\napp_id = 15368\n')
    fake = FakeGh(pr_error=pr_error)
    report = build_delivery_gate_report(root, pr_number=7, sentinel=override, runner=fake)
    assert report.verdict == ("hold" if pr_error else "pass")
    assert report.sentinel_name == expected
    assert report.sentinel_evidence is None
    assert build_delivery_gate_json(report)["integrated_tree"]["sentinel"]["name"] == expected
    assert f"Integrated tree ({expected})" in render_delivery_gate(report)
    assert all(MERGE not in " ".join(call) for call in fake.calls)
    if not pr_error:
        monkeypatch.setattr("devxkit.delivery.gate.find_open_pr_for_branch", lambda *_: None)
        missing = build_delivery_gate_report(root, sentinel=override, runner=fake)
        assert missing.verdict == "hold"
        assert missing.sentinel_name == expected


@pytest.mark.parametrize("declaration", ['name = " "', "app_id = false", "name = 1", "name = ["])
@pytest.mark.parametrize("pr", [PR_OPEN, PR_MERGED])
def test_malformed_sentinel_holds(tmp_path: Path, declaration: str, pr: dict[str, Any]) -> None:
    root = _setup_repo(tmp_path)
    with (root / ".project.toml").open("a", encoding="utf-8") as file:
        file.write(f"\n[devxkit.delivery.sentinel]\n{declaration}\n")
    report = build_delivery_gate_report(root, pr_number=7, runner=FakeGh(pr=pr))
    assert report.verdict == "hold"
    assert any("invalid sentinel" in reason for reason in report.reasons)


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
                return _pr(moved)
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
                return _pr({**PR_OPEN, "baseRefOid": OTHER})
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


def _ruleset(context: str, app_id: int = 15368) -> dict[str, Any]:
    return {
        "type": "required_status_checks",
        "ruleset_id": 42,
        "ruleset_source_type": "Organization",
        "ruleset_source": "example",
        "parameters": {
            "strict_required_status_checks_policy": True,
            "required_status_checks": [{"context": context, "integration_id": app_id}],
        },
    }


def test_ruleset_only_gate_can_pass_with_explicit_classic_absence(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(runs={HEAD: [{**PASS_RUNS[HEAD][0], "app": {"id": 15368}}]})

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if "required_status_checks" in argv[-1]:
            return _ok({"message": "Branch not protected"}, code=404)
        if "/rules/branches/" in argv[-1]:
            return _ok([_ruleset("validate")])
        return fake(argv, cwd)

    report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
    assert report.verdict == "pass"
    evidence = build_delivery_gate_json(report)["required_checks"]["evidence"]
    assert evidence["classic"] == "not_found"
    assert evidence["classic_absent"] is True
    assert evidence["requirements"][0]["ruleset_source_type"] == "Organization"


def test_classic_and_rulesets_are_cumulative_and_source_conflicts_hold(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(
        contexts={"checks": [{"context": "validate", "app_id": 15368}]},
        runs={HEAD: [{**item, "app": {"id": 15368}} for item in PASS_RUNS[HEAD]]},
    )

    for context, app_id, expected in (
        ("wheel-smoke", 15368, "pass"),
        ("third-check", 15368, "hold"),
        ("validate", 1, "hold"),
    ):
        rule = _ruleset(context, app_id)

        def scripted(argv: list[str], cwd: Path, rule=rule) -> subprocess.CompletedProcess[str]:
            if "/rules/branches/" in argv[-1]:
                return _ok([rule])
            return fake(argv, cwd)

        report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
        assert report.verdict == expected
        if app_id == 1:
            assert report.required_checks_known is False
            assert report.head_verdict == "unknown"


def test_required_policy_errors_are_typed_and_declared_fallback_is_inferred(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    with (root / ".project.toml").open("a", encoding="utf-8") as file:
        file.write(
            '\n[devxkit.delivery.fallback]\nbase_branch = "main"\n'
            'required_contexts = ["validate", "wheel-smoke"]\n'
        )
    fake = FakeGh()

    for code, headers, expected in (
        (403, "", "forbidden"),
        (403, "X-RateLimit-Remaining: 0\n", "rate_limited"),
        (429, "", "rate_limited"),
        (404, "", "not_found"),
        (503, "", "unavailable"),
        (200, "", "malformed"),
    ):
        response = _ok({"message": "private diagnostics"}, code=code, headers=headers)

        def scripted(
            argv: list[str], cwd: Path, response=response
        ) -> subprocess.CompletedProcess[str]:
            if "/rules/branches/" in argv[-1]:
                return response
            return fake(argv, cwd)

        report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
        assert report.verdict == "hold"
        assert report.head_verdict == "unknown"
        assert report.required_evidence is not None
        assert report.required_evidence.authority == "inferred"
        assert report.required_evidence.rulesets == expected
        assert "private diagnostics" not in repr(build_delivery_gate_json(report))


def test_unprotected_branch_and_an_opaque_classic_404_have_distinct_evidence(
    tmp_path: Path,
) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()

    for protected, known in ((False, True), (True, False)):

        def scripted(
            argv: list[str], cwd: Path, protected=protected
        ) -> subprocess.CompletedProcess[str]:
            if "required_status_checks" in argv[-1]:
                return _ok({"message": "Not Found"}, code=404)
            if argv[-1].endswith("/branches/main") and "/rules/" not in argv[-1]:
                return _ok({"name": "main", "protected": protected})
            return fake(argv, cwd)

        report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
        assert report.verdict == "hold"
        assert report.required_checks_known is known


def test_paginated_policy_and_checks_include_later_pages(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(contexts={"contexts": []})
    link = 'Link: <https://example.invalid/ignored>; rel="next"\n'
    checks = [
        {"id": index, "head_sha": HEAD, "name": f"other-{index}", "status": "queued"}
        for index in range(1, 101)
    ]

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        endpoint = argv[-1]
        if "/rules/branches/" in endpoint:
            if endpoint.endswith("&page=1"):
                rules = [{"type": "pull_request", "ruleset_id": index} for index in range(100)]
                return _ok(rules, headers=link)
            return _ok([_ruleset("validate")])
        if "check-runs" in endpoint:
            if endpoint.endswith("&page=1"):
                return _ok({"total_count": 101, "check_runs": checks}, headers=link)
            run = {"id": 101, "head_sha": HEAD, "app": {"id": 15368}, **PASS_RUNS[HEAD][0]}
            return _ok({"total_count": 101, "check_runs": [run]})
        return fake(argv, cwd)

    report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
    assert report.verdict == "pass"
    assert len(report.head_runs) == 101


def test_pagination_budget_is_bounded_and_never_uses_link_url(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()
    pages: list[str] = []

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        endpoint = argv[-1]
        if "/rules/branches/" in endpoint:
            pages.append(endpoint)
            return _ok(
                [_ruleset("validate")], headers='Link: <https://example.invalid>; rel="next"\n'
            )
        return fake(argv, cwd)

    report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
    assert report.verdict == "hold"
    assert report.required_evidence is not None
    assert report.required_evidence.rulesets == "incomplete"
    assert len(pages) == 10 and pages[-1].endswith("&page=10")


def test_legacy_status_and_check_run_are_independent_evidence(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    run = {**PASS_RUNS[HEAD][0], "app": {"id": 15368}}
    for runs, state, sha, pinned, expected in (
        ([], "success", HEAD, False, "pass"),
        ([run], "success", HEAD, False, "pass"),
        ([run], "failure", HEAD, False, "hold"),
        ([run], "success", OTHER, False, "hold"),
        ([], "success", HEAD, True, "hold"),
        ([run], "success", HEAD, True, "hold"),
        ([run, run], "success", HEAD, False, "hold"),
    ):
        classic = {"contexts": ["validate"]}
        if pinned:
            classic["checks"] = [{"context": "validate", "app_id": 15368}]
        fake = FakeGh(contexts=classic, runs={HEAD: runs})

        status = {"id": 1, "context": "validate", "state": state, "creator": {"id": 15368}}
        response = _ok({"sha": sha, "total_count": 1, "statuses": [status]})

        def scripted(
            argv: list[str], cwd: Path, response=response, fake=fake
        ) -> subprocess.CompletedProcess[str]:
            if "/status?" in argv[-1]:
                return response
            return fake(argv, cwd)

        report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
        assert report.verdict == expected
        data = build_delivery_gate_json(report)
        if sha == HEAD:
            status = data["head_checks"]["statuses"][0]
            assert status["source_id"] == 15368
            assert status["app_id"] is None


def test_sentinel_config_requires_exact_check_identity(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    with (root / ".project.toml").open("a", encoding="utf-8") as file:
        file.write('\n[devxkit.delivery.sentinel]\nname = "canary"\napp_id = 15368\n')
    for sha, app_id, expected in (
        (MERGE, 15368, "pass"),
        (MERGE, 1, "hold"),
        (OTHER, 15368, "hold"),
    ):
        canary = {**PASS_RUNS[MERGE][-1], "name": "canary", "app": {"id": app_id}, "head_sha": sha}
        fake = FakeGh(pr=PR_MERGED, runs={HEAD: PASS_RUNS[HEAD], MERGE: [canary]})
        report = build_delivery_gate_report(root, pr_number=7, runner=fake)
        assert report.verdict == expected
        assert report.sentinel_evidence is not None
        assert report.sentinel_evidence.sha == MERGE
        assert report.sentinel_evidence.app_id == 15368


def test_unreadable_commit_statuses_hold_even_with_green_check_runs(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh()

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if "/status?" in argv[-1]:
            return _ok({"message": "opaque diagnostic"}, code=403)
        return fake(argv, cwd)

    report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
    assert report.verdict == "hold"
    assert report.head_verdict == "unknown"
    assert report.head_sources == {"check_runs": "ok", "commit_statuses": "forbidden"}
    assert "opaque diagnostic" not in repr(report)


def test_pr_merge_identity_changes_during_sentinel_read(tmp_path: Path) -> None:
    root = _setup_repo(tmp_path)
    fake = FakeGh(pr=PR_MERGED)
    merged_read = False

    def scripted(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        nonlocal merged_read
        if MERGE in argv[-1] and "check-runs" in argv[-1]:
            merged_read = True
        if merged_read and argv[:3] == ["gh", "pr", "view"]:
            return _pr({**PR_MERGED, "mergeCommit": {"oid": OTHER}})
        return fake(argv, cwd)

    report = build_delivery_gate_report(root, pr_number=7, runner=scripted)
    assert report.verdict == "hold"
    assert report.integrated_verdict == "unknown"
    assert report.pr is not None and report.pr.merge_commit == MERGE


@pytest.mark.parametrize(
    ("final", "wait", "attempts", "expected", "integrated"),
    [
        ("success", True, 2, "pass", "pass"),
        (None, True, 3, "hold", "pending"),
        ("failure", True, 2, "hold", "fail"),
        ("success", False, 1, "hold", "pending"),
        ("skipped", True, 2, "hold", "skipped"),
    ],
)
def test_merged_sentinel_wait(tmp_path, final, wait, attempts, expected, integrated):
    root = _setup_repo(tmp_path)
    pending = {**PASS_RUNS[MERGE][-1], "status": "in_progress", "conclusion": None}
    fake = FakeGh(pr=PR_MERGED, runs=PASS_RUNS | {MERGE: [*PASS_RUNS[MERGE][:-1], pending]})
    sleeps = []

    def pause(seconds):
        sleeps.append(seconds)
        if final is not None:
            fake.runs = PASS_RUNS | {
                MERGE: [*PASS_RUNS[MERGE][:-1], {**PASS_RUNS[MERGE][-1], "conclusion": final}]
            }

    report = build_delivery_gate_report(
        root,
        pr_number=7,
        runner=fake,
        wait=wait,
        max_attempts=3,
        interval_seconds=5,
        sleep=pause,
    )
    assert report.verdict == expected
    assert report.integrated_verdict == integrated
    assert report.polling["attempts_used"] == attempts
    assert sleeps == [5] * (attempts - 1)
    assert sum(MERGE in call[-1] and "check-runs" in call[-1] for call in fake.calls) == attempts


@pytest.mark.parametrize(
    "drift", ["head", "base", "state", "merge", "unavailable", "policy", "app", "run", "sha"]
)
def test_merged_sentinel_wait_holds_on_drift(tmp_path, drift):
    root = _setup_repo(tmp_path)
    pending = {**PASS_RUNS[MERGE][-1], "status": "queued", "conclusion": None}
    fake = FakeGh(pr=PR_MERGED, runs=PASS_RUNS | {MERGE: [pending]})
    sleeps = []

    def pause(seconds):
        sleeps.append(seconds)
        final = {**PASS_RUNS[MERGE][-1], "id": 1}
        if drift == "head":
            fake.pr = {**PR_MERGED, "headRefOid": OTHER}
        elif drift == "base":
            fake.pr = {**PR_MERGED, "baseRefOid": OTHER}
        elif drift == "state":
            fake.pr = PR_OPEN
        elif drift == "merge":
            fake.pr = {**PR_MERGED, "mergeCommit": {"oid": OTHER}}
        elif drift == "unavailable":
            fake.pr_error = True
        elif drift == "policy":
            fake.contexts_error = True
        elif drift == "app":
            final["app"] = {"id": 999}
        elif drift == "run":
            final["id"] = 999
        elif drift == "sha":
            final["head_sha"] = OTHER
        fake.runs = PASS_RUNS | {MERGE: [final]}

    report = build_delivery_gate_report(
        root,
        pr_number=7,
        runner=fake,
        wait=True,
        max_attempts=5,
        interval_seconds=5,
        sleep=pause,
    )
    assert report.verdict == "hold"
    assert report.integrated_verdict == "unknown"
    assert report.polling["attempts_used"] == 2
    assert sleeps == [5]
    assert not any(OTHER in call[-1] for call in fake.calls)


@pytest.mark.parametrize(
    "status, conclusion",
    [
        ("completed", "failure"),
        ("completed", "success"),
        ("completed", "skipped"),
        ("completed", None),
        ("bogus", None),
        (None, None),
    ],
)
def test_merged_terminal_sentinel_does_not_wait(tmp_path, status, conclusion):
    root = _setup_repo(tmp_path)
    runs = (
        []
        if status is None
        else [{"name": "main-sentinel", "status": status, "conclusion": conclusion}]
    )
    fake = FakeGh(pr=PR_MERGED, runs=PASS_RUNS | {MERGE: runs})
    report = build_delivery_gate_report(
        root,
        pr_number=7,
        runner=fake,
        wait=True,
        max_attempts=5,
        sleep=lambda _: pytest.fail("terminal sentinel must not sleep"),
    )
    assert report.verdict == ("pass" if conclusion == "success" else "hold")
    assert report.polling["attempts_used"] == 1


def test_merged_wait_shares_head_and_sentinel_budget(tmp_path):
    root = _setup_repo(tmp_path)
    head = [{**item, "status": "queued", "conclusion": None} for item in PASS_RUNS[HEAD][:2]]
    sentinel = {**PASS_RUNS[MERGE][-1], "status": "queued", "conclusion": None}
    fake = FakeGh(pr=PR_MERGED, runs={HEAD: head, MERGE: [sentinel]})
    sleeps = []

    def pause(seconds):
        sleeps.append(seconds)
        fake.runs = {HEAD: PASS_RUNS[HEAD], MERGE: [sentinel]}

    report = build_delivery_gate_report(
        root, pr_number=7, runner=fake, wait=True, max_attempts=2, interval_seconds=5, sleep=pause
    )
    assert report.verdict == "hold"
    assert report.head_verdict == "pass"
    assert report.integrated_verdict == "pending"
    assert report.polling["attempts_used"] == 2
    assert sleeps == [5]


def test_cli_merged_wait(tmp_path, monkeypatch):
    import devxkit.delivery.gate as gate_module

    monkeypatch.chdir(_setup_repo(tmp_path))
    pending = {**PASS_RUNS[MERGE][-1], "status": "queued", "conclusion": None}
    fake = FakeGh(pr=PR_MERGED, runs=PASS_RUNS | {MERGE: [*PASS_RUNS[MERGE][:-1], pending]})
    monkeypatch.setattr(gate_module, "_run", fake)
    monkeypatch.setattr(gate_module, "_sleep", lambda _: setattr(fake, "runs", PASS_RUNS))
    result = runner.invoke(
        app,
        [
            "delivery",
            "gate",
            "--pr",
            "7",
            "--wait",
            "--max-attempts",
            "2",
            "--interval",
            "5",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.stdout
    import json

    assert json.loads(result.stdout)["polling"]["attempts_used"] == 2


@pytest.mark.parametrize("problem", ["head_failure", "policy_unknown", "wrong_sha", "unreadable"])
def test_pending_sentinel_does_not_wait_on_unverified_or_failed_gate(tmp_path, problem):
    root = _setup_repo(tmp_path)
    pending = {**PASS_RUNS[MERGE][-1], "status": "queued", "conclusion": None}
    head = PASS_RUNS[HEAD]
    if problem == "head_failure":
        head = [{**head[0], "conclusion": "failure"}, *head[1:]]
    if problem == "wrong_sha":
        pending["head_sha"] = OTHER
    fake = FakeGh(
        pr=PR_MERGED,
        contexts_error=problem == "policy_unknown",
        runs={HEAD: head, MERGE: [pending]},
    )

    def scripted(argv, cwd):
        if problem == "unreadable" and MERGE in argv[-1] and "check-runs" in argv[-1]:
            return _ok({}, code=403)
        return fake(argv, cwd)

    report = build_delivery_gate_report(
        root, pr_number=7, runner=scripted, wait=True, sleep=lambda _: pytest.fail("must not sleep")
    )
    assert report.verdict == "hold"
    assert report.polling["attempts_used"] == 1
