"""Fixture tests for the bounded durable event runner (no network)."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.catalog.discovery import build_catalog
from devxkit.ci import runner as ci_runner
from devxkit.events import ledger as ledger_module
from devxkit.events import runner as event_runner
from devxkit.events import sources as event_sources
from devxkit.events.handler import derive_action
from devxkit.events.ledger import Ledger, LedgerError, ledger_path
from devxkit.events.models import SOURCE_WORKER_RECEIPTS, event_id_for
from devxkit.main import app
from tests.test_ci_runner import make_repo

cli = CliRunner()
R = "o/r"
H1 = "a" * 40
H2 = "b" * 40
NOW = "2026-11-29T00:00:00Z"


def _fix_now() -> str:
    return NOW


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


def actions_page(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"total_count": len(runs), "workflow_runs": runs}]


def issue(n: int, deps: int = 0) -> dict[str, Any]:
    return {
        "number": n,
        "state": "open",
        "title": f"T{n}",
        "html_url": f"https://github.com/{R}/issues/{n}",
        "updated_at": "2026-01-01T00:00:00Z",
        "labels": [],
        "issue_dependencies_summary": {"total_blocked_by": deps},
    }


class Fake:
    """A ``gh api --paginate --slurp``-shaped fetcher over canned routes."""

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
    return path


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


def test_github_unknown_conclusion_is_explicit_not_success() -> None:
    outcome = event_sources.github_actions_outcome(
        R,
        Fake({f"/repos/{R}/actions/runs": actions_page([gh_run(4, conclusion=None)])}),
    )
    assert outcome.events[0].state == "completed:unknown"


def test_github_malformed_entries_are_counted_never_inferred() -> None:
    runs = actions_page(
        [
            {"id": 9, "status": "completed", "conclusion": "success"},  # no head_sha
            gh_run(5),
        ]
    )
    outcome = event_sources.github_actions_outcome(R, Fake({f"/repos/{R}/actions/runs": runs}))
    assert outcome.malformed == 1
    assert [e.identity for e in outcome.events] == ["run:5:1"]
    assert outcome.problems[0]["code"] == "malformed_run_entries"


def test_github_source_error_is_explicit() -> None:
    from devxkit.tasks.github_source import TaskSourceError

    with pytest.raises(event_sources.EventSourceError):
        event_sources.github_actions_outcome(
            R, Fake({f"/repos/{R}/actions/runs": TaskSourceError("403")})
        )


# ------------------------------------------------------------ task inventory


def test_task_inventory_readiness_states_become_events() -> None:
    closed_edge = {
        "number": 9,
        "state": "closed",
        "repository_url": f"https://api.github.com/repos/{R}",
    }
    open_edge = {
        "number": 1,
        "state": "open",
        "repository_url": f"https://api.github.com/repos/{R}",
    }
    fake = Fake(
        {
            f"/repos/{R}/issues": [[issue(1), issue(2, deps=1), issue(3, deps=1)]],
            f"/repos/{R}/issues/2/dependencies/blocked_by": [[open_edge]],
            f"/repos/{R}/issues/3/dependencies/blocked_by": [[closed_edge]],
        }
    )
    outcome = event_sources.task_inventory_outcome(R, fake)
    states = {e.identity: e.state for e in outcome.events}
    assert states == {"issue:1": "ready", "issue:2": "blocked", "issue:3": "ready"}
    assert all(e.repo == R for e in outcome.events)


# ---------------------------------------------------------- local CI evidence


def _write_ci_evidence(
    tmp_path: Path, root: Path, payload: dict[str, Any], run_id: str = "run-1"
) -> Path:
    base = tmp_path / "ci-evidence"
    run_dir = ci_runner.prepare_evidence_dir(base, root, run_id)
    ci_runner.atomic_write_json(run_dir / "result.json", payload)
    return base


def _ci_payload(head: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "generator": "devxkit ci",
        "kind": "local_ci_run",
        "run_id": "run-1",
        "state": "complete",
        "result": "pass",
        "head": head,
        "tree": "t" * 40,
        "expected_head": head,
        "final_head": head,
        "evidence_dir": "/private/evidence/run-1",
        "started_at": "2026-11-29T00:00:00Z",
        "finished_at": "2026-11-29T00:01:00Z",
    }
    payload.update(overrides)
    return payload


def test_local_ci_pass_at_exact_head_becomes_event(tmp_path: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    base = _write_ci_evidence(tmp_path, root, _ci_payload(head))
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.outcome == "ok"
    assert outcome.events[0].state == "pass"
    assert outcome.events[0].identity == "run:run-1"
    assert outcome.events[0].evidence["head"] == head


def test_local_ci_running_evidence_is_non_terminal_never_a_result(tmp_path: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    base = _write_ci_evidence(
        tmp_path, root, _ci_payload(head, state="running", result="incomplete")
    )
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    assert outcome.non_terminal == 1


def test_local_ci_conflicting_head_is_an_explicit_problem(tmp_path: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    payload = _ci_payload(head, final_head=H2)
    base = _write_ci_evidence(tmp_path, root, payload)
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == []
    assert outcome.problems[0]["code"] == "head_conflict"


def test_local_ci_malformed_evidence_is_an_explicit_problem(tmp_path: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    base = _write_ci_evidence(tmp_path, root, _ci_payload(head, schema_version=99))
    outcome = event_sources.local_ci_outcome(root, base)
    assert outcome.events == [] and outcome.malformed == 1
    assert outcome.problems[0]["code"] == "malformed_evidence"


def test_local_ci_without_evidence_is_an_empty_ok_source(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    outcome = event_sources.local_ci_outcome(root, tmp_path / "missing")
    assert outcome.outcome == "ok" and outcome.events == []
    assert "no local CI evidence" in (outcome.detail or "")


# ------------------------------------------------------------- worker receipts


def test_valid_receipt_becomes_an_event_with_exact_identity(tmp_path: Path) -> None:
    path = receipt_file(tmp_path / "receipt.json")
    outcome = event_sources.worker_receipts_outcome([path])
    assert outcome.events[0].identity == f"opencode#21@{H1}"
    assert outcome.events[0].state == "pass"
    assert outcome.events[0].evidence["worker"] == "opencode"


@pytest.mark.parametrize(
    "overrides",
    [
        {"schema_version": 2},
        {"worker": "bad worker!"},
        {"repo": "not a repo"},
        {"task": 0},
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


def test_receipt_must_be_a_small_regular_file(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_text("x" * (event_sources.RECEIPT_MAX_BYTES + 1), encoding="utf-8")
    outcome = event_sources.worker_receipts_outcome([big])
    assert outcome.events == [] and outcome.problems[0]["code"] == "malformed_receipt"
    linked = tmp_path / "linked.json"
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    linked.symlink_to(real)
    outcome = event_sources.worker_receipts_outcome([linked])
    assert outcome.problems[0]["code"] == "malformed_receipt"


def test_no_receipts_is_an_explicit_empty_source() -> None:
    outcome = event_sources.worker_receipts_outcome([])
    assert outcome.outcome == "ok" and outcome.events == []
    assert outcome.detail == "no --receipt paths given"


# ------------------------------------------------------- ledger: dedupe/restart


def _routes() -> Fake:
    return Fake(
        {
            f"/repos/{R}/actions/runs": actions_page([gh_run(1), gh_run(2)]),
            f"/repos/{R}/issues": [[issue(1)]],
        }
    )


def test_poll_is_idempotent_and_dedupes_on_replay(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(
        ledger_base=tmp_path / "ledger",
        sources=["github-actions", "task-inventory"],
        fetch_factory=lambda: _routes(),
    )
    first = event_runner.poll(root, opts)
    assert first.per_source["github-actions"]["new"] == 2
    second = event_runner.poll(root, opts)
    assert second.per_source["github-actions"]["new"] == 0
    assert second.per_source["github-actions"]["already_recorded"] == 2
    assert first.ledger is not None
    assert first.ledger.counts()["total"] == 3
    first.ledger.close()
    second.ledger.close()


def test_processed_events_survive_replay_and_restart(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    opts = options(ledger_base=tmp_path / "ledger", fetch_factory=lambda: _routes())
    _result, report, _remaining = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert report.processed == 2 and _remaining == 0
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
    assert dry.per_source["github-actions"]["new"] == 2
    assert not ledger_path(base, root).exists()
    real = event_runner.poll(root, dataclasses.replace(opts, dry_run=False))
    dry_again = event_runner.poll(root, opts)
    assert dry_again.per_source["github-actions"]["already_recorded"] == 2
    assert dry_again.per_source["github-actions"]["new"] == 0
    assert real.ledger is not None
    real.ledger.close()


# ------------------------------------------------------- handler and retries


def test_conflicting_receipt_head_is_parked_as_an_explicit_error(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    first = receipt_file(tmp_path / "a.json", head=H1, task=5)
    second = receipt_file(tmp_path / "b.json", head=H2, task=5)
    opts = options(
        ledger_base=tmp_path / "ledger",
        sources=[SOURCE_WORKER_RECEIPTS],
        receipts=[first],
        repos=[],
    )
    _result, report, _remaining = event_runner.run_once(root, opts, max_events=10, max_attempts=3)
    assert report.actions[0]["action"] == "worker_completed"
    second_opts = options(
        ledger_base=tmp_path / "ledger",
        sources=[SOURCE_WORKER_RECEIPTS],
        receipts=[second],
        repos=[],
    )
    result_two, report_two, rem_two = event_runner.run_once(
        root, second_opts, max_events=10, max_attempts=3
    )
    assert report_two.processed == 0
    assert report_two.errors[0]["event_id"]
    assert "head_conflict" in report_two.errors[0]["error"]
    assert H1 in report_two.errors[0]["error"] and H2 in report_two.errors[0]["error"]
    payload = event_runner.run_payload(
        result_two, second_opts, report_two, rem_two, max_events=10, max_attempts=3
    )
    assert payload["complete"] is False
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    try:
        assert ledger.counts() == {"total": 2, "pending": 0, "processed": 1, "error": 1}
    finally:
        ledger.close()


def test_same_receipt_replayed_dedupes_not_conflicts(tmp_path: Path) -> None:
    root, _head = make_repo(tmp_path, ["true"])
    receipt = receipt_file(tmp_path / "a.json", head=H1, task=5)
    opts = options(
        ledger_base=tmp_path / "ledger",
        sources=[SOURCE_WORKER_RECEIPTS],
        receipts=[receipt],
        repos=[],
    )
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
    ledger = Ledger.open_existing(ledger_path(tmp_path / "ledger", root))
    ledger.conn.execute("UPDATE events SET status = 'pending', attempts = 0")
    ledger.close()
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


# ----------------------------------------------------------------------- CLI


def test_cli_poll_records_and_run_once_processes_offline(tmp_path: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    receipt = receipt_file(tmp_path / "receipt.json", head=head, repo=R)
    ledger = tmp_path / "ledger"
    evidence = _write_ci_evidence(tmp_path, root, _ci_payload(head))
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
    assert actions == {"local_gate_pass", "worker_completed"}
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
    root, head = make_repo(tmp_path, ["true"])
    receipt = receipt_file(tmp_path / "r.json", head=head)
    evidence = _write_ci_evidence(tmp_path, root, _ci_payload(head))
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
    assert "local_gate_pass" in out.output and "worker_completed" in out.output


# -------------------------------------------------------------------- catalog


def test_catalog_declares_event_command_effects() -> None:
    catalog = build_catalog(Path.cwd())
    effects = {entry.path: entry.effects for entry in catalog.commands}
    assert effects["devxkit event poll"] == ("WRITES", "NETWORK")
    assert effects["devxkit event run-once"] == ("WRITES", "NETWORK")
    assert effects["devxkit event status"] == ("READ_ONLY",)
