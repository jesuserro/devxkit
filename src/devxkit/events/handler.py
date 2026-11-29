"""The single built-in event handler: record an actionable outcome.

This is deliberately not a generic event framework. There is one handler, it
derives one action label per (source, state), attaches the exact evidence the
source recorded, and writes that outcome into the private ledger. It never
merges, pushes, launches a process, edits GitHub or starts anything else; a
recorded action is an input for the Director's explicit decision.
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
    (SOURCE_WORKER_RECEIPTS, "pass"): "worker_completed",
    (SOURCE_WORKER_RECEIPTS, "fail"): "worker_failed",
}

# Actions that signal a positive next step for the Director's review.
_ACTIONABLE = {"ci_green", "task_ready", "local_gate_pass", "worker_completed"}

_CONFLICT_SCAN_LIMIT = 1000


class HandlerConflict(RuntimeError):
    """Exact identity verifies but contradicts a processed event; needs review."""


def derive_action(source: str, state: str) -> str:
    """Map one observed state to its recorded action label."""
    return _ACTIONS.get((source, state), "observed")


def handle(ledger: ledger_module.Ledger, row: EventRow, *, now: str) -> tuple[str, dict[str, Any]]:
    """Return (action, action_evidence) for one pending event row.

    Raises :class:`HandlerConflict` when a verified worker completion
    contradicts a different head already processed for the same task.
    """
    if row.source == SOURCE_WORKER_RECEIPTS:
        _check_receipt_head_conflict(ledger, row)
    action = derive_action(row.source, row.state)
    action_evidence: dict[str, Any] = {
        **row.evidence,
        "action": action,
        "actionable": action in _ACTIONABLE,
        "processed_at": now,
    }
    return action, action_evidence


def _check_receipt_head_conflict(ledger: ledger_module.Ledger, row: EventRow) -> None:
    """A second completion for the same worker+task at a different head is a conflict.

    The identity format is ``worker#task@head`` with a restricted worker
    charset, so parsing is deterministic. The scan is bounded to the most
    recent processed receipts for the same repository.
    """
    try:
        worker, rest = row.identity.split("#", 1)
        task, head = rest.split("@", 1)
    except ValueError:
        raise HandlerConflict(f"identity_conflict: unparsable identity {row.identity!r}") from None
    for identity in ledger.processed_identities(row.source, row.repo, limit=_CONFLICT_SCAN_LIMIT):
        try:
            prior_worker, prior_rest = identity.split("#", 1)
            prior_task, prior_head = prior_rest.split("@", 1)
        except ValueError:
            continue
        if prior_worker == worker and prior_task == task and prior_head != head:
            raise HandlerConflict(
                "head_conflict: "
                f"{worker}#{task} already processed at head {prior_head}, "
                f"this receipt claims {head}"
            )
