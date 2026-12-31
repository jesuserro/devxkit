"""Fixture tests for the bounded durable event runner (no network)."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.catalog.discovery import build_catalog
from devxkit.ci import runner as ci_runner
from devxkit.events import runner as event_runner
from devxkit.events import sources as event_sources
from devxkit.events.handler import derive_action
from devxkit.events.ledger import Ledger, LedgerError, ledger_path
from devxkit.events.models import SOURCE_WORKER_RECEIPTS, event_id_for
from devxkit.main import app
from tests.test_ci_runner import IDENT, make_repo

cli = CliRunner()
R = "o/r"
P = "p/q"
H1 = "a" * 40
H2 = "b" * 40
NOW = "2026-11-29T00:00:00Z"


def _fix_now() -> str:
    return NOW


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *IDENT, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def gh_run(
    run_id: int,
    *,
    attempt: int = 1,
    head: str = H1,
    status: str = "completed",
    conclusion: str | None = "success",
) -> dict[str, Any]:
    return {
        "id": run_id,
        "run_attempt": attempt,
        "head_sha": head,
        "status": status,
        "conclusion": conclusion,
        "updated_at": "2026-11-29T01:02:03Z",
        "html_url": f"https://github.com/{R}/actions/runs/{run_id}",
        "name": "test",
        "event": "push",
    }


def actions_page(runs: list[dict[str, Any]]) -> dict[str, Any]:
    return {"total_count": len(runs), "workflow_runs": runs}


def issue(n: int, deps: int = 0, repo: str = R) -> dict[str, Any]:
    return {
        "number": n,
        "state": "open",
        "title": f"T{n}",
        "html_url": f"https://github.com/{repo}/issues/{n}",
        "updated_at": "2026-01-01T00:00:00Z",
        "labels": [],
        "issue_dependencies_summary": {"total_blocked_by": deps},
    }


class Fake:
    """A fetcher over canned routes (single-page dict or paginated shapes)."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes

    def __call__(self, path: str, _params: dict[str, str]) -> Any:
        value = self.routes[path]
        if isinstance(value, Exception):
            raise value
        return value


def options(**kwargs: Any) -> event_runner.PollOptions:
    defaults: dict[str, Any] = {
        "repos": [R],
        "sources": [event_runner.SOURCE_GITHUB_ACTIONS],
        "now": _fix_now,
        "ledger_base": None,
    }
    defaults.update(kwargs)
    return event_runner.PollOptions(**defaults)


def receipt_file(path: Path, **overrides: Any) -> Path:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "worker": "opencode",
        "repo": R,
        "task": 21,
        "head": H1,
        "result": "pass",
        "completed_at": "2026-11-29T02:03:04Z",
        "run_id": "run-9",
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)
    return path


def run_gate(tmp_path: Path, commands: list[str]) -> tuple[Path, str, ci_runner.RunReport, Path]:
    """Create a fixture repo, run the real local gate, return (root, head, report, base)."""
    root, head = make_repo(tmp_path, commands)
    base = tmp_path / "ci-evidence"
    report = ci_runner.run_ci(root, head, evidence_base=base)
    return root, head, report, base


def _latest_evidence(report: ci_runner.RunReport) -> dict[str, Any]:
    payload = json.loads((report.evidence_dir / "result.json").read_text(encoding="utf-8"))
    return payload


def _rewrite_evidence(report: ci_runner.RunReport, **changes: Any) -> None:
    payload = _latest_evidence(report)
    payload.update(changes)
    ci_runner.atomic_write_json(report.evidence_dir / "result.json", payload)


# ------------------------------------------------------------- event identity


def test_event_ids_are_deterministic_and_state_sensitive() -> None:
    first = event_id_for("github-actions", R, "run:1:1", "completed:success")
    again = event_id_for("github-actions", R, "run:1:1", "completed:success")
    other_state = event_id_for("github-actions", R, "run:1:1", "completed:failure")
    other_head = event_id_for("worker-receipts", R, f"opencode#21@{H2}", "pass")
    assert first == again and first != other_state
    assert len(first) == 32
    assert other_head != event_id_for("worker-receipts", R, f"opencode#21@{H1}", "pass")


def test_attempt_is_part_of_the_identity() -> None:
    outcome = event_sources.github_actions_outcome(
        R, Fake({f"/repos/{R}/actions/runs": actions_page([gh_run(7)])})
    )
    rerun = event_sources.github_actions_outcome(
        R, Fake({f"/repos/{R}/actions/runs": actions_page([gh_run(7, attempt=2)])})
    )
    assert outcome.events[0].identity == "run:7:1"
    assert outcome.events[0].event_id != rerun.events[0].event_id


# ----------------------------------------------------------- github actions


def test_github_completed_runs_become_events_queued_never_do() -> None:
    fake = Fake(
        {
            f"/repos/{R}/actions/runs": actions_page(
                [gh_run(1), gh_run(2, conclusion="failure"), gh_run(3, status="in_progress")]
            )
        }
    )
    outcome = event_sources.github_actions_outcome(R, fake)
    states = {e.identity: e.state for e in outcome.events}
    assert states == {
        "run:1:1": "completed:success",
        "run:2:1": "completed:failure",
    }
    assert outcome.non_terminal == 1
    assert outcome.observed == 3
    evidence = outcome.events[0].evidence
    assert evidence["head_sha"] == H1 and evidence["attempt"] == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": True},  # a bool is not a run id
        {"id": 0},
        {"id": -11},
        {"run_attempt": True},
        {"run_attempt": 0},
        {"head_sha": "short"},
    ],
)
def test_invalid_run_identity_is_rejected_never_inferred(overrides: dict) -> None:
    runs = actions_page([{**gh_run(5), **overrides}])
    outcome = event_sources.github_actions_outcome(R, Fake({f"/repos/{R}/actions/runs": runs}))
    assert outcome.events == [] and outcome.malformed == 1
    assert outcome.problems[0]["code"] == "malformed_run_entries"


def test_github_unknown_conclusion_is_explicit_not_success() -> None:
    outcome = event_sources.github_actions_outcome(
        R,
        Fake({f"/repos/{R}/actions/runs": actions_page([gh_run(4, conclusion=None)])}),
    )
    assert outcome.events[0].state == "completed:unknown"


def test_github_source_error_is_explicit() -> None:
    from devxkit.tasks.github_source import TaskSourceError

    with pytest.raises(event_sources.EventSourceError):
        event_sources.github_actions_outcome(
            R, Fake({f"/repos/{R}/actions/runs": TaskSourceError("403")})
        )


def test_actions_fetcher_is_single_page_get_only(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any):
        seen.update(argv=argv, **kw)

        class Done:
            returncode, stdout, stderr = 0, "{}", ""

        return Done()

    monkeypatch.setattr(event_sources.shutil, "which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(event_sources.subprocess, "run", fake_run)
    argv = event_sources.gh_actions_argv(f"/repos/{R}/actions/runs", {"per_page": "20"})
    assert argv[:3] == ["gh", "api", "--method", "GET"][:3]
    assert "--paginate" not in argv and "--slurp" not in argv
    assert event_sources.bounded_gh_fetcher(9)(f"/repos/{R}/actions/runs", {"per_page": "20"}) == {}
    assert seen["timeout"] == 9 and seen["shell"] is False


# ------------------------------------------------------------ task inventory


def test_task_inventory_readiness_states_become_events() -> None:
    fake = Fake(
        {
            f"/repos/{R}/issues": [[issue(1), issue(2, deps=1), issue(3, deps=1)]],
            f"/repos/{R}/issues/2/dependencies/blocked_by": [
                [
                    {
                        "number": 1,
                        "state": "open",
                        "repository_url": f"https://api.github.com/repos/{R}",
                    }
                ]
            ],
            f"/repos/{R}/issues/3/dependencies/blocked_by": [
                [
                    {
                        "number": 9,
                        "state": "closed",
                        "repository_url": f"https://api.github.com/repos/{R}",
                    }
                ]
            ],
        }
    )
    outcome = event_sources.task_inventory_outcome(R, fake)
    states = {e.identity: e.state for e in outcome.events}
    assert states == {"issue:1": "ready", "issue:2": "blocked", "issue:3": "ready"}


def test_incomplete_inventory_never_emits_task_ready() -> None:
    fake = Fake(
        {
            f"/repos/{R}/issues": [[issue(1), issue(2, deps=1)]],
            f"/repos/{R}/issues/2/dependencies/blocked_by": [
                [
                    {
                        "number": 1,
                        "state": "open",
                        "repository_url": f"https://api.github.com/repos/{R}",
                    }
                ]
            ],
        }
    )
    outcome = event_sources.task_inventory_outcome(R, fake, max_dependency_calls=0)
    assert outcome.outcome == "error"
    assert outcome.problems[0]["code"] == "incomplete_inventory"
    states = [e.state for e in outcome.events]
    assert "ready" not in states
    assert all(event_runner.SOURCE_TASK_INVENTORY for _ in outcome.events)


# ---------------------------------------------------------- local CI evidence


def test_real_successful_gate_becomes_a_current_pass_event(tmp_path: Path) -> None:
    root, head, report, base = run_gate(tmp_path, ["true"])
    assert report.result == "pass"
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.outcome == "ok" and outcome.problems == []
    event = outcome.events[0]
    assert event.state == "pass" and event.identity == f"run:{report.run_id}"
    assert event.evidence["head"] == head
    assert event.evidence["tree"] == _git(root, "rev-parse", "HEAD^{tree}")
    assert event.evidence["config_sha256"] == outcome.events[0].evidence["config_sha256"]


def test_real_failed_gate_is_a_current_failure_observation(tmp_path: Path) -> None:
    root, head, report, base = run_gate(tmp_path, ["sh -c 'exit 7'"])
    assert report.result == "fail"
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.outcome == "ok" and outcome.problems == []
    event = outcome.events[0]
    assert event.state == "fail" and event.evidence["head"] == head


def test_stale_pass_evidence_after_moved_head_is_an_explicit_problem(tmp_path: Path) -> None:
    root, _head, _report, base = run_gate(tmp_path, ["true"])
    # An empty commit moves HEAD but keeps the tree: the head check fires alone.
    _git(root, "commit", "--quiet", "--allow-empty", "-m", "drift")
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    codes = {p["code"] for p in outcome.problems}
    assert codes == {"evidence_head_mismatch"}


def test_changed_tree_makes_stale_evidence_an_explicit_problem(tmp_path: Path) -> None:
    root, _head, _report, base = run_gate(tmp_path, ["true"])
    (root / "tracked.txt").write_text("changed\n", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "--quiet", "-m", "tree change")
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    codes = {p["code"] for p in outcome.problems}
    assert "evidence_tree_mismatch" in codes
    assert "evidence_head_mismatch" in codes


def test_dirty_worktree_blocks_a_current_pass(tmp_path: Path) -> None:
    root, _head, _report, base = run_gate(tmp_path, ["true"])
    (root / "untracked.txt").write_text("dirt\n", encoding="utf-8")
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    codes = {p["code"] for p in outcome.problems}
    assert "worktree_blocked" in codes


def test_changed_validation_config_is_an_explicit_problem(tmp_path: Path) -> None:
    root, _head, _report, base = run_gate(tmp_path, ["true"])
    (root / ".project.toml").write_text(
        '[project]\nname = "fixture"\n\n[devxkit.agent.validation]\ncommands = ["false"]\n',
        encoding="utf-8",
    )
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    codes = {p["code"] for p in outcome.problems}
    assert "evidence_config_mismatch" in codes


def test_inconsistent_claimed_pass_is_malformed(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["sh -c 'exit 3'"])
    assert report.result == "fail"
    _rewrite_evidence(report, result="pass")
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    assert outcome.problems[0]["code"] == "malformed_evidence"
    assert outcome.malformed == 1


def test_running_evidence_is_non_terminal_never_a_result(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["true"])
    _rewrite_evidence(report, state="running")
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == [] and outcome.non_terminal == 1


def test_internal_head_conflict_is_an_explicit_problem(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["true"])
    _rewrite_evidence(report, final_head=H2)
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    assert outcome.problems[0]["code"] == "head_conflict"


def test_malformed_evidence_is_an_explicit_problem(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["true"])
    _rewrite_evidence(report, schema_version=99)
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == [] and outcome.malformed == 1
    assert outcome.problems[0]["code"] == "malformed_evidence"


def test_local_ci_without_evidence_is_an_empty_ok_source(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    outcome = event_sources.local_ci_outcome(root, tmp_path / "missing")
    assert outcome.outcome == "ok" and outcome.events == []
    assert "no local CI evidence" in (outcome.detail or "")


# ------------------------------------------------------------- worker receipts


def test_valid_receipt_becomes_a_self_report_event(tmp_path: Path) -> None:
    path = receipt_file(tmp_path / "receipt.json")
    outcome = event_sources.worker_receipts_outcome([path])
    assert outcome.events[0].identity == f"opencode#21@{H1}"
    assert outcome.events[0].state == "pass"
    evidence = outcome.events[0].evidence
    assert evidence["worker"] == "opencode" and evidence["run_id"] == "run-9"


def test_receipt_action_is_non_actionable_self_report() -> None:
    assert derive_action("worker-receipts", "pass") == "worker_reported"
    assert derive_action("worker-receipts", "fail") == "worker_failed"
    from devxkit.events.handler import _ACTIONABLE

    assert "worker_reported" not in _ACTIONABLE and "worker_failed" not in _ACTIONABLE


@pytest.mark.parametrize(
    "overrides",
    [
        {"schema_version": 2},
        {"worker": "bad worker!"},
        {"repo": "not a repo"},
        {"task": 0},
        {"task": True},
        {"task": "21"},
        {"head": "abc"},
        {"result": "maybe"},
        {"completed_at": ""},
        {"run_id": ""},
    ],
)
def test_malformed_receipts_are_refused_never_inferred(tmp_path: Path, overrides: dict) -> None:
    path = receipt_file(tmp_path / "receipt.json", **overrides)
    outcome = event_sources.worker_receipts_outcome([path])
    assert outcome.events == [] and outcome.malformed == 1
    assert outcome.problems[0]["code"] == "malformed_receipt"


def test_receipt_must_be_owner_only_regular_and_bounded(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_text("x" * (event_sources.RECEIPT_MAX_BYTES + 1), encoding="utf-8")
    big.chmod(0o600)
    shared = receipt_file(tmp_path / "shared.json")
    shared.chmod(0o644)
    linked_target = tmp_path / "real.json"
    linked_target.write_text("{}", encoding="utf-8")
    linked = tmp_path / "linked.json"
    linked.symlink_to(linked_target)
    for path in (big, shared, linked):
        outcome = event_sources.worker_receipts_outcome([path])
        assert outcome.events == []
        assert outcome.problems[0]["code"] == "malformed_receipt"


def test_no_receipts_is_an_explicit_empty_source() -> None:
    outcome = event_sources.worker_receipts_outcome([])
    assert outcome.outcome == "ok" and outcome.events == []
    assert outcome.detail == "no --receipt paths given"


# ------------------------------------------------------- ledger: dedupe/restart


def _routes(*repos: str, runs_per_repo: int = 2) -> Fake:
    routes: dict[str, Any] = {}
    for repo in repos or [R]:
        routes[f"/repos/{repo}/actions/runs"] = actions_page(
            [gh_run(index, head=H1 if index % 2 else H2) for index in range(1, runs_per_repo + 1)]
        )
        routes[f"/repos/{repo}/issues"] = [[issue(1, repo=repo)]]
    return Fake(routes)


def test_poll_is_idempotent_and_dedupes_on_replay(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(
        ledger_base=tmp_path / "ledger",
        sources=["github-actions", "task-inventory"],
        fetch_factory=lambda: _routes(),
    )
    first = event_runner.poll(root, opts)
    assert first.per_outcome[("github-actions", R)]["new"] == 2
    second = event_runner.poll(root, opts)
    assert second.per_outcome[("github-actions", R)]["new"] == 0
    assert second.per_outcome[("github-actions", R)]["already_recorded"] == 2
    assert first.ledger is not None
    assert first.ledger.counts()["total"] == 3
    first.ledger.close()
    second.ledger.close()


def test_multi_repo_counts_and_checkpoints_do_not_overwrite(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(
        ledger_base=tmp_path / "ledger",
        repos=[R, P],
        sources=["github-actions"],
        fetch_factory=lambda: _routes(R, P),
    )
    result = event_runner.poll(root, opts)
    assert result.per_outcome[("github-actions", R)]["new"] == 2
    assert result.per_outcome[("github-actions", P)]["new"] == 2
    payload = event_runner.poll_payload(result, opts)
    # Aggregate totals count every repo exactly once.
    assert payload["events"]["new"] == 4
    assert [entry["repo"] for entry in payload["sources"]] == [R, P]
    assert result.ledger is not None
    checkpoints = result.ledger.checkpoints()
    result.ledger.close()
    assert {(c["source"], c["repo"]) for c in checkpoints} == {
        ("github-actions", R),
        ("github-actions", P),
    }
    # Repeated poll keeps per-repo counters separate and idempotent.
    again = event_runner.poll(root, opts)
    assert again.per_outcome[("github-actions", R)]["already_recorded"] == 2
    assert again.per_outcome[("github-actions", P)]["already_recorded"] == 2
    again.ledger.close()


def test_processed_events_survive_replay_and_restart(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(ledger_base=tmp_path / "ledger", fetch_factory=lambda: _routes())
    _result, report, _remaining = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert report.processed == 2
    # A second pass (fresh SQLite connection = process restart) is a no-op.
    _again, again_report, again_remaining = event_runner.run_once(
        root, opts, max_events=10, max_attempts=3
    )
    assert again_report.attempted == 0 and again_report.processed == 0
    assert again_remaining == 0
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        assert ledger.counts() == {"total": 2, "pending": 0, "processed": 2, "error": 0}
    finally:
        ledger.close()


def test_pending_work_survives_a_closed_connection(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(ledger_base=tmp_path / "ledger", fetch_factory=lambda: _routes())
    poll_one = event_runner.poll(root, opts)
    assert poll_one.ledger is not None
    poll_one.ledger.close()  # simulated crash before any processing
    result, report, _remaining = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert report.processed == 2
    assert result.complete is True


def test_record_poll_is_atomic_per_pass(tmp_path: Path) -> None:
    from devxkit.events import ledger as ledger_module

    root, _head = make_repo(tmp_path, ["true"])
    opts = options(ledger_base=tmp_path / "ledger", fetch_factory=lambda: _routes())
    result = event_runner.poll(root, opts)
    assert result.ledger is not None
    ledger = result.ledger
    with pytest.raises(sqlite3.IntegrityError), ledger_module.transaction(ledger.conn):
        ledger.conn.execute(
            "INSERT INTO events (event_id, source, repo, identity, state, evidence, "
            "first_seen_at, last_seen_at) VALUES ('x','s','r','i','st','{}','t','t')"
        )
        ledger.conn.execute(
            "INSERT INTO events (event_id, source, repo, identity, state, evidence, "
            "first_seen_at, last_seen_at) VALUES ('x','s','r','i','st','{}','t','t')"
        )
    assert ledger.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
    ledger.close()


def test_dry_run_writes_nothing_and_reports_dedupe(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    base = tmp_path / "ledger"
    opts = options(ledger_base=base, fetch_factory=lambda: _routes(), dry_run=True)
    dry = event_runner.poll(root, opts)
    assert dry.ledger is None and dry.created is False
    assert dry.per_outcome[("github-actions", R)]["new"] == 2
    assert not ledger_path(base, root).exists()
    real = event_runner.poll(root, dataclasses.replace(opts, dry_run=False))
    dry_again = event_runner.poll(root, opts)
    assert dry_again.per_outcome[("github-actions", R)]["already_recorded"] == 2
    assert dry_again.per_outcome[("github-actions", R)]["new"] == 0
    assert real.ledger is not None
    real.ledger.close()


def test_dry_run_refuses_an_unsafe_ledger_instead_of_reporting_new(
    tmp_path: Path,
) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    base = tmp_path / "ledger"
    opts = options(ledger_base=base, fetch_factory=lambda: _routes())
    real = event_runner.poll(root, opts)
    real.ledger.close()
    ledger_dir = ledger_path(base, root).parent
    ledger_dir.chmod(0o755)
    with pytest.raises(LedgerError):
        event_runner.poll(root, dataclasses.replace(opts, dry_run=True))


def test_incompatible_ledger_schema_is_refused_explicitly(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    base = tmp_path / "ledger"
    opts = options(ledger_base=base, fetch_factory=lambda: _routes())
    real = event_runner.poll(root, opts)
    real.ledger.close()
    db = ledger_path(base, root)
    stale = sqlite3.connect(str(db))
    stale.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    stale.commit()
    stale.close()
    with pytest.raises(LedgerError) as exc_info:
        Ledger.open_existing(db)
    assert any("ledger_incompatible" in reason for reason in exc_info.value.reasons)


# ------------------------------------------------------- handler and retries


def _receipt_options(tmp_path: Path, receipts: list[Path]) -> event_runner.PollOptions:
    return options(
        ledger_base=tmp_path / "ledger",
        sources=[SOURCE_WORKER_RECEIPTS],
        receipts=receipts,
        repos=[],
    )


def test_conflicting_receipt_head_is_parked_as_an_explicit_error(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    first = receipt_file(tmp_path / "a.json", head=H1, task=5)
    second = receipt_file(tmp_path / "b.json", head=H2, task=5)
    opts = _receipt_options(tmp_path, [first])
    _result, report, _remaining = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert report.actions[0]["action"] == "worker_reported"
    result_two, report_two, rem_two = event_runner.run_once(
        root, _receipt_options(tmp_path, [second]), max_events=10, max_attempts=3
    )
    assert report_two.processed == 0
    assert "head_conflict" in report_two.errors[0]["error"]
    assert H1 in report_two.errors[0]["error"] and H2 in report_two.errors[0]["error"]
    payload = event_runner.run_payload(
        result_two,
        _receipt_options(tmp_path, [second]),
        report_two,
        rem_two,
        max_events=10,
        max_attempts=3,
    )
    assert payload["complete"] is False
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        assert ledger.counts() == {"total": 2, "pending": 0, "processed": 1, "error": 1}
    finally:
        ledger.close()


def test_same_head_contradictory_receipt_result_is_a_conflict(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    passing = receipt_file(tmp_path / "a.json", head=H1, task=5, result="pass")
    failing = receipt_file(tmp_path / "b.json", head=H1, task=5, result="fail")
    _res, report, _rem = event_runner.run_once(
        root, _receipt_options(tmp_path, [passing]), max_events=10, max_attempts=3
    )
    assert report.actions[0]["action"] == "worker_reported"
    _res2, report_two, _rem2 = event_runner.run_once(
        root, _receipt_options(tmp_path, [failing]), max_events=10, max_attempts=3
    )
    assert report_two.processed == 0
    assert "result_conflict" in report_two.errors[0]["error"]
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        assert ledger.counts()["error"] == 1
    finally:
        ledger.close()


def test_same_receipt_replayed_dedupes_not_conflicts(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    receipt = receipt_file(tmp_path / "a.json", head=H1, task=5)
    opts = _receipt_options(tmp_path, [receipt])
    event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    _result, report, _rem = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert report.attempted == 0 and report.errors == []


def test_handler_failures_get_bounded_retries_then_park(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(ledger_base=tmp_path / "ledger", fetch_factory=lambda: _routes())
    calls = {"n": 0}

    from devxkit.events import handler as handler_module

    def flaky(_ledger, row, *, now: str) -> tuple[str, dict[str, Any]]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        return derive_action(row.source, row.state), {"ok": True, "processed_at": now}

    monkeypatch.setattr(handler_module, "handle", flaky)
    one = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert one[1].attempted == 2 and one[1].retried == 1 and one[1].processed == 1
    two = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert two[1].attempted == 1 and two[1].processed == 1 and two[1].retried == 0
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        rows = ledger.conn.execute(
            "SELECT attempts, status FROM events ORDER BY attempts"
        ).fetchall()
        assert [(int(r[0]), r[1]) for r in rows] == [(1, "processed"), (2, "processed")]
    finally:
        ledger.close()

    def always_failing(_ledger, _row, *, now: str) -> tuple[str, dict[str, Any]]:
        raise RuntimeError(f"permanent after {now}")

    monkeypatch.setattr(handler_module, "handle", always_failing)
    with sqlite3.connect(str(ledger_path(tmp_path / "ledger", root))) as direct:
        direct.execute("UPDATE events SET status = 'pending', attempts = 0")
        direct.commit()
    for _ in range(3):
        failed = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert failed[1].processed == 0 and len(failed[1].errors) == 2
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        assert ledger.counts()["error"] == 2
        rows = ledger.conn.execute("SELECT attempts FROM events").fetchall()
        assert all(int(r[0]) == 3 for r in rows)
    finally:
        ledger.close()


def test_retry_accounting_touches_only_pending_events(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(ledger_base=tmp_path / "ledger", fetch_factory=lambda: _routes())
    result = event_runner.poll(root, opts)
    assert result.ledger is not None
    ledger = result.ledger
    selection = ledger.pending(10)
    # A processed row is never re-counted or re-parked by a late retry.
    with sqlite3.connect(str(ledger.path)) as direct:
        direct.execute("UPDATE events SET status = 'processed', attempts = 1")
        direct.commit()
    assert ledger.bump_attempts(selection[0].event_id, reason="late", max_attempts=3) is False
    row = ledger.event_row(selection[0].event_id)
    assert row is not None and row.attempts == 1 and row.status == "processed"
    # An errored row is equally settled.
    with sqlite3.connect(str(ledger.path)) as direct:
        direct.execute("UPDATE events SET status = 'error', attempts = 1")
        direct.commit()
    assert ledger.bump_attempts(selection[1].event_id, reason="late", max_attempts=3) is False
    ledger.close()


# ------------------------------------------------------------------- privacy


def test_ledger_files_are_owner_only_including_journals(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    base = tmp_path / "ledger"
    ledger = Ledger.open(base, root, now=NOW)
    try:
        assert stat.S_IMODE(base.stat().st_mode) == 0o700
        db_path = ledger_path(base, root)
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
        ledger.conn.execute("BEGIN IMMEDIATE")
        ledger.conn.execute(
            "INSERT INTO events (event_id, source, repo, identity, state, evidence, "
            "first_seen_at, last_seen_at) VALUES ('x','s','r','i','st','{}','t','t')"
        )
        journal = db_path.with_name(db_path.name + "-journal")
        assert journal.exists()
        assert stat.S_IMODE(journal.stat().st_mode) == 0o600
        ledger.conn.execute("ROLLBACK")
    finally:
        ledger.close()


def test_read_only_connection_cannot_write(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    ledger = Ledger.open(tmp_path / "ledger", root, now=NOW)
    ledger.close()
    ro = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro.conn.execute("DELETE FROM events")
    finally:
        ro.close()


def test_ledger_refuses_worktree_inside_paths_and_group_access(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    with pytest.raises(LedgerError):
        Ledger.open(root / ".ledger", root, now=NOW)
    base = tmp_path / "shared"
    base.mkdir()
    base.chmod(0o755)
    with pytest.raises(LedgerError):
        Ledger.open(base, root, now=NOW)
    # A symlinked base resolves to its real target; that target must still be
    # owner-only, exactly like the CI evidence directory contract.
    target = tmp_path / "target"
    target.mkdir()
    target.chmod(0o755)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(LedgerError):
        Ledger.open(link, root, now=NOW)


def test_ledger_refuses_a_symlinked_database_file(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    base = tmp_path / "ledger"
    real = Ledger.open(base, root, now=NOW)
    real.close()
    db = ledger_path(base, root)
    moved = db.with_name("moved.db")
    db.rename(moved)
    db.symlink_to(moved)
    with pytest.raises(LedgerError):
        Ledger.open_existing(db)


# --------------------------------------------------------------- origin repo


def test_origin_parser_is_anchored_and_strict(monkeypatch, tmp_path: Path) -> None:
    cases = {
        "https://github.com/o/r": "o/r",
        "https://github.com/o/r.git": "o/r",
        "git@github.com:o/r.git": "o/r",
        "ssh://git@github.com/o/r": "o/r",
        "https://evilgithub.com/o/r": None,
        "https://github.com/o/r/extra": None,
        "https://gitlab.com/o/r": None,
    }
    for url, expected in cases.items():
        done = subprocess.CompletedProcess(["git"], 0, stdout=url + "\n", stderr="")

        def fake_run(
            *_args: Any, result: subprocess.CompletedProcess = done, **_kwargs: Any
        ) -> subprocess.CompletedProcess:
            return result

        monkeypatch.setattr(event_runner.subprocess, "run", fake_run)
        assert event_runner.origin_repo(tmp_path) == expected, url


# ----------------------------------------------------------------------- CLI


def test_cli_poll_records_and_run_once_processes_offline(tmp_path: Path, monkeypatch) -> None:
    root, head, _report, evidence = run_gate(tmp_path, ["true"])
    receipt = receipt_file(tmp_path / "receipt.json", head=head, repo=R)
    ledger = tmp_path / "ledger"
    monkeypatch.chdir(root)
    args = [
        "event",
        "poll",
        "--source",
        "local-ci",
        "--source",
        "worker-receipts",
        "--receipt",
        str(receipt),
        "--ledger-dir",
        str(ledger),
        "--evidence-dir",
        str(evidence),
        "--json",
    ]
    result = cli.invoke(app, args)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["kind"] == "event_poll" and data["schema_version"] == 1
    assert data["events"]["new"] == 2
    run = cli.invoke(
        app,
        [
            "event",
            "run-once",
            "--source",
            "local-ci",
            "--source",
            "worker-receipts",
            "--receipt",
            str(receipt),
            "--ledger-dir",
            str(ledger),
            "--evidence-dir",
            str(evidence),
            "--json",
        ],
    )
    assert run.exit_code == 0, run.output
    run_data = json.loads(run.stdout)
    actions = {a["action"] for a in run_data["processing"]["actions"]}
    assert actions == {"local_gate_pass", "worker_reported"}
    status = cli.invoke(app, ["event", "status", "--ledger-dir", str(ledger), "--json"])
    assert status.exit_code == 0
    status_data = json.loads(status.stdout)
    assert status_data["counts"] == {"total": 2, "pending": 0, "processed": 2, "error": 0}
    checkpoint = status_data["checkpoints"][0]
    assert checkpoint["source"] == "local-ci" and checkpoint["outcome"] == "ok"


def test_cli_dry_run_leaves_no_ledger(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    ledger = tmp_path / "ledger"
    monkeypatch.chdir(root)
    result = cli.invoke(
        app,
        [
            "event",
            "poll",
            "--source",
            "local-ci",
            "--dry-run",
            "--ledger-dir",
            str(ledger),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert not ledger.exists()
    data = json.loads(result.stdout)
    assert data["read_only"] is True and data["dry_run"] is True


def test_cli_dry_run_refuses_an_unsafe_ledger(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    ledger = tmp_path / "ledger"
    monkeypatch.chdir(root)
    warm = cli.invoke(
        app,
        ["event", "poll", "--source", "local-ci", "--ledger-dir", str(ledger), "--json"],
    )
    assert warm.exit_code == 0, warm.output
    repo_dir = ledger.joinpath(*ledger_path(ledger, root).parts[-2:]).parent
    repo_dir.chmod(0o755)
    dry = cli.invoke(
        app,
        [
            "event",
            "poll",
            "--source",
            "local-ci",
            "--ledger-dir",
            str(ledger),
            "--dry-run",
            "--json",
        ],
    )
    assert dry.exit_code == 2
    assert "ledger_dir_unsafe" in dry.output


def test_cli_status_without_ledger_fails_explicitly(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    result = cli.invoke(app, ["event", "status", "--ledger-dir", str(tmp_path / "none"), "--json"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["found"] is False and data["problem"]


def test_cli_malformed_receipt_makes_the_poll_incomplete(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    bad.chmod(0o600)
    monkeypatch.chdir(root)
    result = cli.invoke(
        app,
        [
            "event",
            "poll",
            "--source",
            "worker-receipts",
            "--receipt",
            str(bad),
            "--ledger-dir",
            str(tmp_path / "ledger"),
            "--json",
        ],
    )
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["complete"] is False
    assert data["problems"][0]["code"] == "malformed_receipt"


def test_cli_usage_errors_are_refused(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    bogus = cli.invoke(app, ["event", "poll", "--source", "bogus", "--json"])
    assert bogus.exit_code == 2
    receipts = [str(tmp_path / f"r{i}.json") for i in range(6)]
    receipt_args = [arg for path in receipts for arg in ("--receipt", path)]
    too_many = cli.invoke(
        app,
        ["event", "poll", "--source", "worker-receipts", *receipt_args, "--json"],
    )
    assert too_many.exit_code == 2
    bad_repo = cli.invoke(app, ["event", "poll", "--repo", "oops", "--json"])
    assert bad_repo.exit_code == 2


def test_cli_refuses_to_run_outside_a_worktree(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = cli.invoke(app, ["event", "poll", "--source", "local-ci", "--json"])
    assert result.exit_code == 2
    assert "not_inside_worktree" in result.output


def test_cli_network_source_error_exits_one(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)

    def broken_fetcher(_timeout: float) -> Any:
        from devxkit.tasks.github_source import TaskSourceError

        def fetch(_path: str, _params: dict[str, str]) -> Any:
            raise TaskSourceError("HTTP 403")

        return fetch

    monkeypatch.setattr("devxkit.tasks.github_source.gh_fetcher", broken_fetcher)
    monkeypatch.setattr("devxkit.events.sources.bounded_gh_fetcher", broken_fetcher, raising=False)
    result = cli.invoke(
        app,
        [
            "event",
            "poll",
            "--source",
            "github-actions",
            "--repo",
            R,
            "--ledger-dir",
            str(tmp_path / "ledger"),
            "--json",
        ],
    )
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["complete"] is False
    assert data["sources"][0]["outcome"] == "error"


def test_cli_network_poll_with_fake_gh_end_to_end(tmp_path: Path, monkeypatch) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    fake = _routes()

    def factory() -> Any:
        return fake

    monkeypatch.setattr("devxkit.tasks.github_source.gh_fetcher", lambda _t: factory())
    monkeypatch.setattr("devxkit.events.sources.bounded_gh_fetcher", lambda _t: factory())
    ledger = tmp_path / "ledger"
    result = cli.invoke(
        app,
        [
            "event",
            "run-once",
            "--repo",
            R,
            "--source",
            "github-actions",
            "--source",
            "task-inventory",
            "--ledger-dir",
            str(ledger),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["events"]["new"] == 3
    actions = {a["action"] for a in data["processing"]["actions"]}
    assert actions == {"ci_green", "task_ready"}
    # Text rendering stays honest and bounded.
    text = cli.invoke(app, ["event", "status", "--ledger-dir", str(ledger)])
    assert "3 events" in text.output and "ledger:" in text.output


def test_cli_text_rendering_is_concise(tmp_path: Path, monkeypatch) -> None:
    root, head, _report, evidence = run_gate(tmp_path, ["true"])
    receipt = receipt_file(tmp_path / "r.json", head=head)
    monkeypatch.chdir(root)
    out = cli.invoke(
        app,
        [
            "event",
            "run-once",
            "--source",
            "local-ci",
            "--source",
            "worker-receipts",
            "--receipt",
            str(receipt),
            "--evidence-dir",
            str(evidence),
            "--ledger-dir",
            str(tmp_path / "ledger"),
        ],
    )
    assert out.exit_code == 0, out.output
    assert "devxkit event poll:" in out.output
    assert "processed 2/2" in out.output
    assert "local_gate_pass" in out.output and "worker_reported" in out.output


# -------------------------------------------------------------------- catalog


def test_catalog_declares_event_command_effects() -> None:
    catalog = build_catalog(Path.cwd())
    effects = {entry.path: entry.effects for entry in catalog.commands}
    assert effects["devxkit event poll"] == ("WRITES", "NETWORK")
    assert effects["devxkit event run-once"] == ("WRITES", "NETWORK")
    assert effects["devxkit event status"] == ("READ_ONLY",)
    assert effects["devxkit event wake-private"] == ("WRITES", "NETWORK")
    assert effects["devxkit event write-receipt"] == ("WRITES",)


def test_pass_must_cover_every_committed_step(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["true", "true"])
    steps = _latest_evidence(report)["steps"]
    _rewrite_evidence(report, steps=steps[:1])
    outcome = event_sources.local_ci_outcome(root, base)
    assert not outcome.events and outcome.problems[0]["code"] == "malformed_evidence"


def test_pass_must_match_step_command_and_index(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["true"])
    steps = _latest_evidence(report)["steps"]
    steps[0]["command"] = "false"
    _rewrite_evidence(report, steps=steps)
    outcome = event_sources.local_ci_outcome(root, base)
    assert not outcome.events and outcome.problems[0]["code"] == "malformed_evidence"


def test_evidence_from_another_checkout_is_not_a_current_pass(tmp_path: Path) -> None:
    root, _head, report, base = run_gate(tmp_path, ["true"])
    _rewrite_evidence(report, worktree=str(tmp_path / "other"))
    outcome = event_sources.local_ci_outcome(root, base)
    assert not outcome.events
    assert "evidence_worktree_mismatch" in {p["code"] for p in outcome.problems}


def test_unsafe_adjacent_file_refused_before_writable_open(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    base = tmp_path / "ledger"
    ledger = Ledger.open(base, root, now=NOW)
    ledger.close()
    unsafe = ledger_path(base, root).with_name("ledger.db-journal")
    unsafe.write_text("not a journal", encoding="utf-8")
    unsafe.chmod(0o644)
    with pytest.raises(LedgerError):
        Ledger.open(base, root, now=NOW)
    assert unsafe.read_text(encoding="utf-8") == "not a journal"


def test_wait_receipt_attempt_identity_and_replay(tmp_path: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    ledger = tmp_path / "ledger"
    common = ["--ledger-dir", str(ledger), "--json"]
    wait = [
        "event",
        "wait-receipt",
        "--repo",
        R,
        "--task",
        "21",
        "--worker",
        "opencode",
        "--base",
        H1,
        "--head",
        head,
        "--timeout",
        "0",
        *common,
    ]

    def observe(run_id: str, *extra: str):
        return cli.invoke(app, [*wait, "--run-id", run_id, *extra])

    def publish(path: Path):
        return cli.invoke(
            app,
            ["event", "run-once", "--source", "worker-receipts", "--receipt", str(path), *common],
        )

    assert observe("first").exit_code == 124
    assert not ledger.exists()
    legacy = receipt_file(tmp_path / "legacy.json", head=head, run_id="first")
    assert publish(legacy).exit_code == 0
    assert observe("first").exit_code == 124
    first = receipt_file(
        tmp_path / "first.json",
        head=head,
        base=H1,
        run_id="first",
        result="ready",
        summary="fixture tests passed",
        next_decision="Review CI",
    )
    second = receipt_file(
        tmp_path / "second.json",
        head=head,
        base=H1,
        run_id="second",
        result="ready",
        summary="other attempt",
        next_decision="Review CI",
    )
    blocked = receipt_file(
        tmp_path / "blocked.json",
        head=head,
        base=H1,
        run_id="third",
        result="blocked",
        summary="missing dependency",
        next_decision="Provide dependency",
    )
    for path in (first, second, blocked):
        result = publish(path)
        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["events"]["new"] == 1
    replay = publish(first)
    assert replay.exit_code == 0 and json.loads(replay.output)["events"]["already_recorded"] == 1
    notices = []
    for run_id, state in (("first", "ready"), ("second", "ready"), ("third", "blocked")):
        response = observe(run_id)
        assert response.exit_code == 0, response.output
        data = json.loads(response.output)
        assert data["result"] == state and data["verification"] == "self_report"
        assert data["actionable"] is False and data["delivery"] == "local"
        assert data["receipt"]["run_id"] == run_id
        notices.append(data["event_id"])
    assert len(set(notices)) == 3
    assert observe("first", "--base", H2).exit_code == 1
    assert observe("first", "--head", H2).exit_code == 1
    assert observe("missing").exit_code == 124
    conflict = receipt_file(
        tmp_path / "conflict.json",
        head=head,
        base=H1,
        run_id="second",
        result="blocked",
        summary="contradiction",
        next_decision="Reconcile",
    )
    assert publish(conflict).exit_code == 1
    response = observe("second")
    assert response.exit_code == 1 and json.loads(response.output)["result"] == "conflict"
    assert observe("first").exit_code == 0
    assert stat.S_IMODE(ledger_path(ledger, root).stat().st_mode) == 0o600
    assert _git(root, "status", "--porcelain") == ""
