"""Bounded read-only event sources over existing native interfaces.

Every source reads through an interface that already exists in DevXKit:
``gh api --method GET`` (via the task engine's fetcher), the exact-revision
local CI evidence, or an explicitly supplied worker completion receipt file.
Completion is only ever taken from an explicit terminal state; logs, process
exit or silence are never interpreted as completion.
"""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from devxkit.ci import runner as ci_runner
from devxkit.tasks import github_source as gs
from devxkit.tasks.graph import classify
from devxkit.tasks.models import REPO_RE

from .models import (
    SOURCE_GITHUB_ACTIONS,
    SOURCE_LOCAL_CI,
    SOURCE_TASK_INVENTORY,
    SOURCE_WORKER_RECEIPTS,
    Event,
    SourceOutcome,
)

DEFAULT_MAX_RUNS = 20
MAX_RUNS_CAP = 100
DEFAULT_MAX_ISSUES = gs.DEFAULT_MAX_ISSUES
DEFAULT_MAX_DEP_CALLS = gs.DEFAULT_MAX_DEP_CALLS
MAX_RECEIPTS = 5
RECEIPT_MAX_BYTES = 65536
TITLE_CAP = 80
STRING_CAP = 300

_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RECEIPT_RESULTS = ("pass", "fail")
_CI_RESULTS = ("pass", "fail", "timeout", "drift")
_GITHUB_CONCLUSIONS = (
    "success",
    "failure",
    "cancelled",
    "timed_out",
    "action_required",
    "neutral",
    "skipped",
    "startup_failure",
)

Fetcher = Callable[[str, dict[str, str]], Any]


class EventSourceError(RuntimeError):
    """A source read failed; no events are inferred for that source."""


def _cap(value: object, limit: int = STRING_CAP) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _flatten_pages(pages: Any, key: str | None = None) -> list[Any]:
    """Merge ``gh api --paginate --slurp`` pages into one item list."""
    if isinstance(pages, dict):
        pages = [pages]
    if not isinstance(pages, list):
        raise EventSourceError("unexpected paginated response shape")
    items: list[Any] = []
    for page in pages:
        if key is not None:
            if not isinstance(page, dict) or not isinstance(page.get(key), list):
                raise EventSourceError("unexpected paginated response shape")
            items.extend(page[key])
        elif isinstance(page, list):
            items.extend(page)
        else:
            raise EventSourceError("unexpected paginated response shape")
    return items


# ------------------------------------------------------------- GitHub runs


def github_actions_outcome(
    repo: str,
    fetch: Fetcher,
    *,
    max_runs: int = DEFAULT_MAX_RUNS,
    branch: str | None = None,
) -> SourceOutcome:
    """Read recent hosted workflow runs for one explicit repository (GET only).

    Only ``status == "completed"`` runs become events, with the state
    ``completed:<conclusion>``. Non-completed runs are counted ``non_terminal``
    and never produce completion events.
    """
    result = SourceOutcome(source=SOURCE_GITHUB_ACTIONS, repo=repo.lower(), outcome="ok")
    params = {"per_page": str(min(max_runs, MAX_RUNS_CAP))}
    if branch:
        params["branch"] = branch
    try:
        pages = fetch(f"/repos/{repo}/actions/runs", params)
        runs = _flatten_pages(pages, "workflow_runs")[:max_runs]
    except gs.TaskSourceError as error:
        raise EventSourceError(str(error)) from None
    except EventSourceError:
        raise
    result.observed = len(runs)
    for raw in runs:
        if not isinstance(raw, dict):
            result.malformed += 1
            continue
        run_id, attempt = raw.get("id"), raw.get("run_attempt")
        head, status = raw.get("head_sha"), raw.get("status")
        if (
            not isinstance(run_id, int)
            or not isinstance(attempt, int)
            or not isinstance(head, str)
            or not _FULL_SHA.fullmatch(head)
            or not isinstance(status, str)
        ):
            result.malformed += 1
            continue
        if status != "completed":
            # A queued/running run is not completion evidence of any kind.
            result.non_terminal += 1
            continue
        conclusion = raw.get("conclusion")
        if isinstance(conclusion, str) and conclusion in _GITHUB_CONCLUSIONS:
            state = f"completed:{conclusion}"
        else:
            state = "completed:unknown"
        workflow = _cap(raw.get("name", ""), TITLE_CAP)
        result.events.append(
            Event(
                source=SOURCE_GITHUB_ACTIONS,
                repo=repo.lower(),
                identity=f"run:{run_id}:{attempt}",
                state=state,
                title=_cap(f"{workflow or 'workflow'} run {run_id}", TITLE_CAP),
                evidence={
                    "repo": repo.lower(),
                    "run_id": run_id,
                    "attempt": attempt,
                    "head_sha": head,
                    "status": "completed",
                    "conclusion": conclusion if isinstance(conclusion, str) else None,
                    "event": _cap(raw.get("event", "")),
                    "updated_at": _cap(raw.get("updated_at", "")),
                    "url": _cap(raw.get("html_url", "")),
                    "workflow": workflow,
                },
            )
        )
    if result.malformed:
        result.problems.append(
            {
                "source": SOURCE_GITHUB_ACTIONS,
                "code": "malformed_run_entries",
                "detail": f"{repo}: {result.malformed} run entries lacked exact identity",
            }
        )
    return result


# ----------------------------------------------------------- task inventory


def task_inventory_outcome(
    repo: str,
    fetch: Fetcher,
    *,
    max_issues: int = DEFAULT_MAX_ISSUES,
    max_dependency_calls: int = DEFAULT_MAX_DEP_CALLS,
) -> SourceOutcome:
    """Read the normalized task inventory readiness for one explicit repository."""
    result = SourceOutcome(source=SOURCE_TASK_INVENTORY, repo=repo.lower(), outcome="ok")
    try:
        inventory = gs.collect(
            [(repo, "explicit")],
            fetch=fetch,
            state="open",
            max_issues=max_issues,
            max_dependency_calls=max_dependency_calls,
        )
    except gs.TaskSourceError as error:
        raise EventSourceError(str(error)) from None
    classify(inventory)
    result.observed = len(inventory.tasks)
    for task in inventory.tasks:
        result.events.append(
            Event(
                source=SOURCE_TASK_INVENTORY,
                repo=repo.lower(),
                identity=f"issue:{task.number}",
                state=task.readiness,
                title=_cap(task.title, TITLE_CAP),
                evidence={
                    "repo": repo.lower(),
                    "ref": task.ref,
                    "number": task.number,
                    "issue_state": task.state,
                    "readiness": task.readiness,
                    "updated_at": _cap(task.updated_at),
                },
            )
        )
    return result


# -------------------------------------------------------- local CI evidence


def local_ci_outcome(root: Path, evidence_base: Path | None) -> SourceOutcome:
    """Read the latest exact local CI evidence for this worktree (read-only).

    Only a complete result at an exactly matching head becomes an event;
    a moved head is an explicit ``head_conflict`` problem, never a pass.
    """
    repo_label = f"local:{ci_runner.repo_key(root)}"
    result = SourceOutcome(source=SOURCE_LOCAL_CI, repo=repo_label, outcome="ok")
    base = (evidence_base or ci_runner.default_evidence_base()).expanduser().absolute()
    repo_dir = base / ci_runner.repo_key(root)
    if not repo_dir.is_dir():
        result.detail = "no local CI evidence for this worktree yet"
        return result
    payload, problem = ci_runner.load_latest(root, evidence_base, None)
    if payload is None:
        result.outcome = "error"
        result.detail = problem or "evidence is unreadable"
        return result
    result.observed = 1
    run_id = payload.get("run_id")
    state = payload.get("state")
    ci_result = payload.get("result")
    head = payload.get("head")
    expected = payload.get("expected_head")
    final = payload.get("final_head")
    if payload.get("schema_version") != ci_runner.CI_SCHEMA_VERSION:
        result.problems.append(
            {
                "source": SOURCE_LOCAL_CI,
                "code": "malformed_evidence",
                "detail": f"unexpected schema_version: {payload.get('schema_version')!r}",
            }
        )
        result.malformed += 1
        return result
    if not isinstance(run_id, str) or not run_id:
        result.problems.append(
            {
                "source": SOURCE_LOCAL_CI,
                "code": "malformed_evidence",
                "detail": "missing run_id",
            }
        )
        result.malformed += 1
        return result
    if state != "complete":
        # An interrupted run is not a failure and never a pass: non-terminal.
        result.non_terminal += 1
        result.detail = f"latest evidence {run_id} is {state!r}, not complete"
        return result
    if not isinstance(head, str) or not _FULL_SHA.fullmatch(head):
        result.problems.append(
            {
                "source": SOURCE_LOCAL_CI,
                "code": "malformed_evidence",
                "detail": f"head is not a full SHA: {head!r}",
            }
        )
        result.malformed += 1
        return result
    if expected != head or final != head:
        # The evidence itself claims a different head than it ran at: refuse it.
        result.problems.append(
            {
                "source": SOURCE_LOCAL_CI,
                "code": "head_conflict",
                "detail": _cap(f"run {run_id}: expected {expected} head {head} final {final}"),
            }
        )
        return result
    if not isinstance(ci_result, str) or ci_result not in _CI_RESULTS:
        result.problems.append(
            {
                "source": SOURCE_LOCAL_CI,
                "code": "malformed_evidence",
                "detail": f"unknown result: {ci_result!r}",
            }
        )
        result.malformed += 1
        return result
    result.events.append(
        Event(
            source=SOURCE_LOCAL_CI,
            repo=repo_label,
            identity=f"run:{run_id}",
            state=ci_result,
            title=_cap(f"local CI {ci_result} @ {head[:12]}", TITLE_CAP),
            evidence={
                "repo": repo_label,
                "run_id": run_id,
                "result": ci_result,
                "head": head,
                "tree": _cap(payload.get("tree", "")),
                "expected_head": _cap(expected, 64),
                "final_head": _cap(final, 64),
                "evidence_dir": _cap(payload.get("evidence_dir", "")),
                "started_at": _cap(payload.get("started_at", "")),
                "finished_at": _cap(payload.get("finished_at", "")),
            },
        )
    )
    return result


# ---------------------------------------------------------- worker receipts


def worker_receipts_outcome(paths: list[Path]) -> SourceOutcome:
    """Parse explicit structured worker completion receipts (files only).

    A receipt becomes an event only when its exact identity verifies:
    schema, worker, repo, task, full head SHA and explicit result. A malformed
    or unverifiable receipt is an explicit problem, never an inferred event.
    """
    result = SourceOutcome(source=SOURCE_WORKER_RECEIPTS, repo=None, outcome="ok")
    if not paths:
        result.detail = "no --receipt paths given"
        return result
    result.observed = len(paths)
    for path in paths:
        event = _parse_receipt(path)
        if isinstance(event, Event):
            result.events.append(event)
        else:
            result.malformed += 1
            result.problems.append(
                {
                    "source": SOURCE_WORKER_RECEIPTS,
                    "code": "malformed_receipt",
                    "detail": f"{path.name}: {event}",
                }
            )
    return result


def _parse_receipt(path: Path) -> Event | str:
    """Return an :class:`Event` or an explicit human-readable refusal reason."""
    try:
        info = path.lstat()
    except OSError as error:
        return f"cannot read receipt: {error.strerror or type(error).__name__}"
    if stat.S_ISLNK(info.st_mode):
        return "receipt must be a regular file, not a symlink"
    if not stat.S_ISREG(info.st_mode):
        return "receipt must be a regular file"
    if info.st_size > RECEIPT_MAX_BYTES:
        return f"receipt exceeds {RECEIPT_MAX_BYTES} bytes"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return f"invalid receipt JSON: {type(error).__name__}"
    if not isinstance(raw, dict) or len(raw) > 32:
        return "receipt must be a JSON object with at most 32 fields"
    if raw.get("schema_version") != 1:
        return f"unsupported receipt schema_version: {raw.get('schema_version')!r}"
    worker = raw.get("worker")
    if not isinstance(worker, str) or not _WORKER_RE.fullmatch(worker):
        return f"invalid worker identity: {worker!r}"
    repo = raw.get("repo")
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        return f"invalid repo: {repo!r}"
    task = raw.get("task")
    if not isinstance(task, int) or isinstance(task, bool) or task < 1:
        return f"invalid task number: {task!r}"
    head = raw.get("head")
    if not isinstance(head, str) or not _FULL_SHA.fullmatch(head):
        return f"head must be a full 40-hex SHA: {head!r}"
    receipt_result = raw.get("result")
    if receipt_result not in _RECEIPT_RESULTS:
        return f"result must be one of {_RECEIPT_RESULTS}: {receipt_result!r}"
    completed_at = raw.get("completed_at")
    if not isinstance(completed_at, str) or not completed_at or len(completed_at) > 40:
        return f"invalid completed_at: {completed_at!r}"
    run_id = raw.get("run_id")
    if not isinstance(run_id, str) or not run_id or len(run_id) > 100:
        return f"invalid run_id: {run_id!r}"
    return Event(
        source=SOURCE_WORKER_RECEIPTS,
        repo=repo.lower(),
        identity=f"{worker}#{task}@{head}",
        state=receipt_result,
        title=_cap(f"{worker} task #{task} {receipt_result}", TITLE_CAP),
        evidence={
            "repo": repo.lower(),
            "worker": worker,
            "task": task,
            "head": head,
            "result": receipt_result,
            "completed_at": completed_at,
            "run_id": _cap(run_id, 100),
            "receipt_path": _cap(str(path)),
        },
    )
