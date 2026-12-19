"""The single built-in event handler: record an actionable outcome.

This is deliberately not a generic event framework. There is one handler, it
derives one action label per (source, state), attaches the exact evidence the
source recorded, and writes that outcome into the private ledger. It never
merges, pushes, launches a process, edits GitHub or starts anything else; a
recorded action is an input for the Director's explicit decision.

Worker receipts are self-reports: a receipt never proves that a worker
stopped, that its work passed, or that a task is complete. ``worker_reported``
and ``worker_failed`` are non-actionable records; verifying the claim
(exact-head CI review, worktree inspection) is a separate Director step.
"""

from __future__ import annotations

from typing import Any

from . import ledger as ledger_module
from .models import (
    SOURCE_GITHUB_ACTIONS,
    SOURCE_LOCAL_CI,
    SOURCE_TASK_INVENTORY,
    SOURCE_WORKER_RECEIPTS,
    EventRow,
)

# (source, state) -> action label. Unmapped states record as "observed".
_ACTIONS: dict[tuple[str, str], str] = {
    (SOURCE_GITHUB_ACTIONS, "completed:success"): "ci_green",
    (SOURCE_GITHUB_ACTIONS, "completed:failure"): "ci_failed",
    (SOURCE_GITHUB_ACTIONS, "completed:timed_out"): "ci_failed",
    (SOURCE_GITHUB_ACTIONS, "completed:cancelled"): "ci_failed",
    (SOURCE_GITHUB_ACTIONS, "completed:startup_failure"): "ci_failed",
    (SOURCE_GITHUB_ACTIONS, "completed:action_required"): "ci_failed",
    (SOURCE_GITHUB_ACTIONS, "completed:neutral"): "ci_recorded",
    (SOURCE_GITHUB_ACTIONS, "completed:skipped"): "ci_recorded",
    (SOURCE_GITHUB_ACTIONS, "completed:unknown"): "ci_unknown",
    (SOURCE_TASK_INVENTORY, "ready"): "task_ready",
    (SOURCE_TASK_INVENTORY, "blocked"): "task_blocked",
    (SOURCE_TASK_INVENTORY, "unknown"): "task_unknown",
    (SOURCE_LOCAL_CI, "pass"): "local_gate_pass",
    (SOURCE_LOCAL_CI, "fail"): "local_gate_fail",
    (SOURCE_LOCAL_CI, "timeout"): "local_gate_fail",
    (SOURCE_LOCAL_CI, "drift"): "local_gate_fail",
    (SOURCE_LOCAL_CI, "cancelled"): "local_gate_cancelled",
    (SOURCE_WORKER_RECEIPTS, "pass"): "worker_reported",
    (SOURCE_WORKER_RECEIPTS, "fail"): "worker_failed",
    (SOURCE_WORKER_RECEIPTS, "ready"): "worker_ready_reported",
    (SOURCE_WORKER_RECEIPTS, "blocked"): "worker_blocked_reported",
}

# Actions that signal a positive next step for the Director's review. Worker
# receipts are deliberately absent: they are self-reports, not verification.
_ACTIONABLE = {"ci_green", "task_ready", "local_gate_pass"}

_CONFLICT_SCAN_LIMIT = 1000


class HandlerConflict(RuntimeError):
    """Exact identity verifies but contradicts a processed event; needs review."""


def derive_action(source: str, state: str) -> str:
    """Map one observed state to its recorded action label."""
    return _ACTIONS.get((source, state), "observed")


def handle(ledger: ledger_module.Ledger, row: EventRow, *, now: str) -> tuple[str, dict[str, Any]]:
    """Return (action, action_evidence) for one pending event row.

    Raises :class:`HandlerConflict` when a verified worker receipt contradicts
    a processed one: a different head for the same task, or the same head with
    a different reported result.
    """
    if row.source == SOURCE_WORKER_RECEIPTS:
        _check_receipt_conflict(ledger, row)
    action = derive_action(row.source, row.state)
    action_evidence: dict[str, Any] = {
        **row.evidence,
        "action": action,
        "actionable": action in _ACTIONABLE,
        "processed_at": now,
    }
    return action, action_evidence


def _check_receipt_conflict(ledger: ledger_module.Ledger, row: EventRow) -> None:
    """A receipt contradicting a processed receipt is an explicit conflict.

    The identity format is ``worker#task@head`` with a restricted worker
    charset, so parsing is deterministic. The scan is bounded to the most
    recent processed receipts for the same repository.
    """
    if row.state in ("ready", "blocked"):
        evidence = row.evidence
        if (
            len(
                ledger.task_receipts(
                    row.repo, evidence["worker"], evidence["task"], evidence["run_id"]
                )
            )
            > 1
        ):
            raise HandlerConflict("attempt_conflict: contradictory receipts for this run_id")
        return
    try:
        worker, rest = row.identity.split("#", 1)
        task, head = rest.split("@", 1)
    except ValueError:
        raise HandlerConflict(f"identity_conflict: unparsable identity {row.identity!r}") from None
    for identity, prior_state in ledger.processed_receipts(
        row.source, row.repo, limit=_CONFLICT_SCAN_LIMIT
    ):
        try:
            prior_worker, prior_rest = identity.split("#", 1)
            prior_task, prior_head = prior_rest.split("@", 1)
        except ValueError:
            continue
        if prior_worker != worker or prior_task != task:
            continue
        if prior_head != head:
            raise HandlerConflict(
                "head_conflict: "
                f"{worker}#{task} already processed at head {prior_head}, "
                f"this receipt claims {head}"
            )
        if prior_state != row.state:
            raise HandlerConflict(
                "result_conflict: "
                f"{worker}#{task}@{head} already processed as {prior_state!r}, "
                f"this receipt reports {row.state!r}"
            )
