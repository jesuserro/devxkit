"""Poll / run-once / status orchestration for the durable event ledger.

One poll is one bounded pass: every enabled source is read once (or fails
explicitly), all observations are upserted in a single transaction, and each
checkpoint records the outcome. ``run-once`` adds one bounded processing pass
of pending events, one transaction per event. There is no loop, no daemon and
no scheduler; every invocation is explicit and terminates.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devxkit.tasks import github_source as gs
from devxkit.tasks.models import REPO_RE

from . import handler, sources
from .handler import HandlerConflict
from .ledger import (
    Ledger,
    LedgerError,
    PendingSelection,
    checkpoint_key,
    default_ledger_base,
    ledger_path,
    read_error,
    transaction,
)
from .models import (
    ALL_SOURCES,
    CLAIM,
    EVENTS_GENERATOR,
    EVENTS_SCHEMA_VERSION,
    SOURCE_GITHUB_ACTIONS,
    SOURCE_LOCAL_CI,
    SOURCE_TASK_INVENTORY,
    SOURCE_WORKER_RECEIPTS,
    SourceOutcome,
)
from .sources import DEFAULT_MAX_DEP_CALLS, DEFAULT_MAX_ISSUES, DEFAULT_MAX_RUNS

_ORIGIN_RE = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([^/\s]+/[^/\s]+?)(?:\.git)?/?$"
)
FetchFactory = Callable[[], sources.Fetcher]

DEFAULT_MAX_EVENTS = 50
MAX_EVENTS_CAP = 500
DEFAULT_MAX_ATTEMPTS = 3
MAX_ATTEMPTS_CAP = 10


@dataclass(slots=True)
class PollOptions:
    """Bounded inputs for one poll; nothing here loops or retries network reads."""

    repos: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=lambda: list(ALL_SOURCES))
    receipts: list[Path] = field(default_factory=list)
    branch: str | None = None
    max_runs: int = DEFAULT_MAX_RUNS
    max_issues: int = DEFAULT_MAX_ISSUES
    max_dependency_calls: int = DEFAULT_MAX_DEP_CALLS
    timeout: float = gs.DEFAULT_TIMEOUT
    evidence_base: Path | None = None
    ledger_base: Path | None = None
    dry_run: bool = False
    fetch_factory: FetchFactory | None = None
    now: Callable[[], str] = lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(slots=True)
class PollResult:
    """The ledger state after a poll, for internal chaining into run-once."""

    root: Path
    outcomes: list[SourceOutcome]
    ledger: Ledger | None
    per_outcome: dict[tuple[str, str], dict[str, int]]
    problems: list[dict[str, str]]
    complete: bool
    created: bool
    ledger_file: Path


@dataclass(slots=True)
class ProcessingReport:
    """What one bounded processing pass did (all counts explicit)."""

    attempted: int = 0
    processed: int = 0
    skipped: int = 0
    retried: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)
    actions: list[dict[str, str]] = field(default_factory=list)


# ------------------------------------------------------------------ identity


def git_root(cwd: Path) -> Path | None:
    """Read-only worktree root lookup (no stash, no checkout, no lock)."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return Path(done.stdout.strip()).resolve()


def origin_repo(cwd: Path) -> str | None:
    """Read-only GitHub origin resolution, mirroring the task engine."""
    try:
        done = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    match = _ORIGIN_RE.search(done.stdout.strip())
    return match.group(1) if match else None


# --------------------------------------------------------------------- poll


def poll(cwd: Path, options: PollOptions) -> PollResult:
    """One bounded pass over the enabled sources into the private ledger."""
    root = git_root(cwd)
    if root is None:
        raise LedgerError(["not_inside_worktree: the event ledger is worktree-scoped"])
    outcomes: list[SourceOutcome] = []
    needs_repo = _enabled(options, SOURCE_GITHUB_ACTIONS) or _enabled(
        options, SOURCE_TASK_INVENTORY
    )
    repos: list[str] = []
    repo_problem: str | None = None
    if needs_repo:
        repos, repo_problem = _network_repos(options, cwd)
    actions_fetch: sources.Fetcher | None = None
    actions_fetch_error: str | None = None
    inventory_fetch: sources.Fetcher | None = None
    inventory_fetch_error: str | None = None
    if needs_repo and not repo_problem:
        # Workflow runs use the bounded single-page fetcher; the inventory keeps
        # the task engine's own paginating fetcher and its truncation contract.
        if _enabled(options, SOURCE_GITHUB_ACTIONS):
            try:
                actions_fetch = (
                    options.fetch_factory()
                    if options.fetch_factory is not None
                    else sources.bounded_gh_fetcher(options.timeout)
                )
            except (sources.EventSourceError, gs.TaskSourceError) as error:
                actions_fetch_error = str(error)
        if _enabled(options, SOURCE_TASK_INVENTORY):
            try:
                inventory_fetch = (
                    options.fetch_factory()
                    if options.fetch_factory is not None
                    else gs.gh_fetcher(options.timeout)
                )
            except (sources.EventSourceError, gs.TaskSourceError) as error:
                inventory_fetch_error = str(error)

    if _enabled(options, SOURCE_GITHUB_ACTIONS):
        if repo_problem:
            outcomes.append(_source_error(SOURCE_GITHUB_ACTIONS, repo_problem))
        elif actions_fetch_error:
            outcomes.append(_source_error(SOURCE_GITHUB_ACTIONS, actions_fetch_error))
        elif actions_fetch is not None:
            for repo in repos:
                try:
                    outcomes.append(
                        sources.github_actions_outcome(
                            repo, actions_fetch, max_runs=options.max_runs, branch=options.branch
                        )
                    )
                except sources.EventSourceError as error:
                    outcomes.append(_source_error(SOURCE_GITHUB_ACTIONS, str(error)))
    if _enabled(options, SOURCE_TASK_INVENTORY):
        if repo_problem:
            outcomes.append(_source_error(SOURCE_TASK_INVENTORY, repo_problem))
        elif inventory_fetch_error:
            outcomes.append(_source_error(SOURCE_TASK_INVENTORY, inventory_fetch_error))
        elif inventory_fetch is not None:
            for repo in repos:
                try:
                    outcomes.append(
                        sources.task_inventory_outcome(
                            repo,
                            inventory_fetch,
                            max_issues=options.max_issues,
                            max_dependency_calls=options.max_dependency_calls,
                        )
                    )
                except sources.EventSourceError as error:
                    outcomes.append(_source_error(SOURCE_TASK_INVENTORY, str(error)))
    if _enabled(options, SOURCE_LOCAL_CI):
        try:
            outcomes.append(sources.local_ci_outcome(root, options.evidence_base))
        except sources.EventSourceError as error:
            outcomes.append(_source_error(SOURCE_LOCAL_CI, str(error)))
    if _enabled(options, SOURCE_WORKER_RECEIPTS):
        outcomes.append(sources.worker_receipts_outcome(options.receipts))

    problems: list[dict[str, str]] = []
    for outcome in outcomes:
        problems.extend(outcome.problems)
    complete = all(o.outcome == "ok" for o in outcomes) and not problems

    base = options.ledger_base or default_ledger_base()
    ledger_file = ledger_path(base, root)
    if options.dry_run:
        # Dry run: no directory is created and no row is written; dedupe is
        # answered read-only against an existing ledger when there is one.
        # An unsafe or incompatible ledger is refused here too, never reported
        # as "all new".
        existing: Ledger | None = None
        if ledger_file.is_file():
            existing = Ledger.open_existing(ledger_file)
        per_outcome = _dry_run_counts(outcomes, existing)
        if existing is not None:
            existing.close()
        return PollResult(
            root=root,
            outcomes=outcomes,
            ledger=None,
            per_outcome=per_outcome,
            problems=problems,
            complete=complete,
            created=False,
            ledger_file=ledger_file,
        )

    ledger = Ledger.open(base, root, now=options.now())
    try:
        per_outcome = ledger.record_poll(outcomes, now=options.now())
    except BaseException:
        ledger.close()
        raise
    return PollResult(
        root=root,
        outcomes=outcomes,
        ledger=ledger,
        per_outcome=per_outcome,
        problems=problems,
        complete=complete,
        created=ledger.created,
        ledger_file=ledger_file,
    )


def _enabled(options: PollOptions, source: str) -> bool:
    return source in options.sources


def _network_repos(options: PollOptions, cwd: Path) -> tuple[list[str], str | None]:
    """Resolve the explicit repos or the origin for network sources."""
    if options.repos:
        return options.repos, None
    found = origin_repo(cwd)
    if found is None or not REPO_RE.match(found):
        return [], "no_repo: no --repo given and no GitHub origin remote found"
    return [found], None


def _source_error(source: str, detail: str) -> SourceOutcome:
    return SourceOutcome(source=source, repo=None, outcome="error", detail=_cap_detail(detail))


def _cap_detail(detail: str, limit: int = 200) -> str:
    return detail if len(detail) <= limit else detail[: limit - 1] + "…"


def _dry_run_counts(
    outcomes: list[SourceOutcome], existing: Ledger | None
) -> dict[tuple[str, str], dict[str, int]]:
    per_outcome: dict[tuple[str, str], dict[str, int]] = {}
    for outcome in outcomes:
        new = already = 0
        if existing is not None:
            for event in outcome.events:
                if existing.has_event(event.event_id):
                    already += 1
                else:
                    new += 1
        else:
            new = len(outcome.events)
        per_outcome[checkpoint_key(outcome)] = {
            "new": new,
            "already_recorded": already,
        }
    return per_outcome


# ------------------------------------------------------------------ run-once


def run_once(
    cwd: Path, options: PollOptions, *, max_events: int, max_attempts: int
) -> tuple[PollResult, ProcessingReport, int]:
    """One bounded pass: poll, then process pending events one transaction each.

    Returns (poll result, processing report, pending events remaining).
    """
    result = poll(cwd, options)
    report = ProcessingReport()
    if options.dry_run or result.ledger is None:
        return result, report, 0
    ledger = result.ledger
    try:
        for item in ledger.pending(max_events):
            report.attempted += 1
            action = _process_one(
                ledger, item, now=options.now(), max_attempts=max_attempts, report=report
            )
            if action is None:
                continue
            report.processed += 1
            report.actions.append(
                {
                    "event_id": item.event_id,
                    "source": item.source,
                    "repo": item.repo,
                    "identity": item.identity,
                    "state": item.state,
                    "action": action,
                }
            )
        remaining = ledger.pending_total()
    finally:
        ledger.close()
    return result, report, remaining


def _process_one(
    ledger: Ledger,
    item: PendingSelection,
    *,
    now: str,
    max_attempts: int,
    report: ProcessingReport,
) -> str | None:
    """Process one pending event inside its own transaction; return its action.

    Unexpected handler failures get bounded retries; a verified contradiction
    (``HandlerConflict``) parks the event as an explicit error immediately.
    """
    try:
        with transaction(ledger.conn):
            row = ledger.event_row(item.event_id)
            if row is None or row.status != "pending":
                # Re-read inside the transaction: not ours to process now.
                report.skipped += 1
                return None
            action, action_evidence = handler.handle(ledger, row, now=now)
            ledger.mark_processed(
                item.event_id, action=action, action_evidence=action_evidence, now=now
            )
            return action
    except HandlerConflict as conflict:
        with transaction(ledger.conn):
            ledger.mark_error(item.event_id, reason=str(conflict), attempted=True)
        report.errors.append(
            {"event_id": item.event_id, "source": item.source, "error": str(conflict)}
        )
        return None
    except Exception as error:
        # Bounded retry: the attempt counter decides between retry and parking.
        reason = f"handler_error: {type(error).__name__}: {error}"
        parked = ledger.bump_attempts(item.event_id, reason=reason, max_attempts=max_attempts)
        report.retried += 1
        if parked:
            report.errors.append(
                {"event_id": item.event_id, "source": item.source, "error": reason}
            )
        return None


# -------------------------------------------------------------------- status


def status(cwd: Path, ledger_base: Path | None, *, max_events: int) -> dict[str, Any]:
    """Read-only ledger snapshot for this worktree."""
    root = git_root(cwd)
    if root is None:
        raise LedgerError(["not_inside_worktree: the event ledger is worktree-scoped"])
    ledger_file = ledger_path(ledger_base or default_ledger_base(), root)
    if not ledger_file.is_file():
        return {
            "schema_version": EVENTS_SCHEMA_VERSION,
            "generator": f"{EVENTS_GENERATOR} status",
            "kind": "event_status",
            "read_only": True,
            "found": False,
            "worktree": str(root),
            "ledger": {"path": str(ledger_file), "exists": False},
            "problem": "no event ledger for this worktree yet",
            "claim": CLAIM,
        }
    ledger = Ledger.open_existing(ledger_file)
    try:
        return {
            "schema_version": EVENTS_SCHEMA_VERSION,
            "generator": f"{EVENTS_GENERATOR} status",
            "kind": "event_status",
            "read_only": True,
            "found": True,
            "worktree": str(root),
            "ledger": {"path": str(ledger_file), "exists": True},
            "counts": ledger.counts(),
            "by_source": ledger.counts_by_source(),
            "checkpoints": ledger.checkpoints(),
            "events": ledger.recent_events(max_events),
            "errors": ledger.error_events(max_events),
            "problems": [],
            "claim": CLAIM,
        }
    finally:
        ledger.close()


def wait_receipt(
    cwd: Path,
    ledger_base: Path | None,
    *,
    repo: str,
    task: int,
    worker: str,
    base: str,
    run_id: str,
    head: str | None,
    timeout: int,
) -> dict[str, Any]:
    """Observe an explicit processed notice; no source polling or handler execution."""
    root = git_root(cwd)
    if root is None:
        raise LedgerError(["not_inside_worktree: the event ledger is worktree-scoped"])
    path = ledger_path(ledger_base or default_ledger_base(), root)
    payload = {
        "schema_version": EVENTS_SCHEMA_VERSION,
        "kind": "worker_notice",
        "repo": repo,
        "task": task,
        "worker": worker,
        "base": base,
        "run_id": run_id,
        "expected_head": head,
        "delivery": "local",
        "verification": "self_report",
        "actionable": False,
    }
    deadline = time.monotonic() + timeout
    while True:
        read_problem = None
        if path.exists() or path.is_symlink():
            try:
                ledger = Ledger.open_existing(path, timeout=0)
                try:
                    rows = ledger.task_receipts(repo, worker, task, run_id)
                except sqlite3.Error as error:
                    raise read_error(error) from None
                finally:
                    ledger.close()
            except LedgerError as error:
                if not error.retryable:
                    raise
                read_problem = error
                rows = []
            if len(rows) > 1:
                return {**payload, "result": "conflict"}
            if rows:
                row = rows[0]
                evidence = row.evidence
                if (
                    evidence.get("base") != base
                    or evidence.get("run_id") != run_id
                    or (head is not None and evidence.get("head") != head)
                    or row.state not in ("ready", "blocked")
                ):
                    return {**payload, "result": "mismatch"}
                if row.status == "error":
                    return {**payload, "result": "error", "problem": row.error}
                if row.status == "processed":
                    return {
                        **payload,
                        "result": row.state,
                        "event_id": row.event_id,
                        "receipt": evidence,
                    }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if read_problem is not None:
                raise read_problem
            return {**payload, "result": "timeout"}
        time.sleep(min(1.0, remaining))


# ------------------------------------------------------------------ payloads


def poll_payload(result: PollResult, options: PollOptions) -> dict[str, Any]:
    """JSON payload for poll (or the poll half of run-once)."""
    sources_out: list[dict[str, Any]] = []
    totals = {"new": 0, "already_recorded": 0}
    for outcome in result.outcomes:
        counts = result.per_outcome.get(checkpoint_key(outcome), {"new": 0, "already_recorded": 0})
        totals["new"] += counts["new"]
        totals["already_recorded"] += counts["already_recorded"]
        sources_out.append(
            {
                "source": outcome.source,
                "repo": outcome.repo,
                "outcome": outcome.outcome,
                "observed": outcome.observed,
                "events": len(outcome.events),
                "non_terminal": outcome.non_terminal,
                "malformed": outcome.malformed,
                "new": counts["new"],
                "already_recorded": counts["already_recorded"],
                "detail": outcome.detail,
            }
        )
    return {
        "schema_version": EVENTS_SCHEMA_VERSION,
        "generator": f"{EVENTS_GENERATOR} poll",
        "kind": "event_poll",
        "read_only": options.dry_run,
        "dry_run": options.dry_run,
        "complete": result.complete,
        "worktree": str(result.root),
        "sources": sources_out,
        "events": totals,
        "problems": result.problems,
        "ledger": {
            "path": str(result.ledger_file),
            "created": result.created,
            "exists": result.ledger_file.is_file(),
        },
        "claim": CLAIM,
    }


def run_payload(
    result: PollResult,
    options: PollOptions,
    report: ProcessingReport,
    remaining: int,
    *,
    max_events: int,
    max_attempts: int,
) -> dict[str, Any]:
    """JSON payload for run-once."""
    payload = poll_payload(result, options)
    payload["generator"] = f"{EVENTS_GENERATOR} run-once"
    payload["kind"] = "event_run"
    payload["processing"] = {
        "status": "skipped_dry_run" if options.dry_run else "complete",
        "attempted": report.attempted,
        "processed": report.processed,
        "skipped": report.skipped,
        "retried": report.retried,
        "errors": report.errors,
        "pending_remaining": remaining,
        "max_events": max_events,
        "max_attempts": max_attempts,
        "actions": report.actions,
    }
    if options.dry_run:
        payload["processing"]["detail"] = "dry run: no event was processed or written"
    # A run-once is complete only when nothing errored during processing too.
    payload["complete"] = result.complete and not report.errors
    return payload
