"""Read-only GitHub REST source via ``gh api`` (native pagination, bounded).

Only GET requests are issued. Issue/PR bodies are never kept: payloads are parsed
through an allowlist. Credentials are never read; ``gh`` resolves its own auth.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .models import (
    REPO_RE,
    DependencyEdge,
    DepState,
    Inventory,
    Milestone,
    PullRequest,
    RepoSource,
    Task,
    make_ref,
)

DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 120.0
DEFAULT_MAX_ISSUES = 500
MAX_ISSUES_CAP = 2000
DEFAULT_MAX_DEP_CALLS = 100
DEFAULT_MAX_PR_CHECKS = 20
MAX_REPOS = 5
_REPO_URL_RE = re.compile(r"^https://api\.github\.com/repos/([^/]+/[^/]+)$")

# ``(path, params) -> parsed JSON``; pages are already merged by the runner.
Fetcher = Callable[[str, dict[str, str]], Any]


class TaskSourceError(RuntimeError):
    """The authoritative GitHub read failed; no partial inventory is claimed."""


def gh_fetcher(timeout: float) -> Fetcher:
    """Return a fetcher using ``gh api --paginate --slurp`` (GET only)."""
    if shutil.which("gh") is None:
        raise TaskSourceError("gh CLI not found on PATH")
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1"}

    def fetch(path: str, params: dict[str, str]) -> Any:
        argv = ["gh", "api", "--method", "GET", "--paginate", "--slurp"]
        argv += ["-H", "Accept: application/vnd.github+json"]
        argv += ["-H", "X-GitHub-Api-Version: 2022-11-28"]
        argv.append(path)
        for key, value in sorted(params.items()):
            argv += ["-f", f"{key}={value}"]
        try:
            done = subprocess.run(
                argv,
                check=False,
                shell=False,
                text=True,
                capture_output=True,
                timeout=timeout,
                env=env,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            raise TaskSourceError(f"timeout after {timeout:g}s: GET {path}") from None
        except OSError as error:
            raise TaskSourceError(f"cannot run gh: {error.strerror or error}") from None
        if done.returncode != 0:
            raise TaskSourceError(f"GET {path} failed (gh exit {done.returncode})")
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError:
            raise TaskSourceError(f"GET {path} returned invalid JSON") from None

    return fetch


def _flatten(pages: Any, key: str | None = None) -> list[Any]:
    """Merge ``--slurp`` pages (list of pages) into one item list."""
    if isinstance(pages, dict):
        pages = [pages]
    if not isinstance(pages, list):
        raise TaskSourceError("unexpected paginated response shape")
    items: list[Any] = []
    for page in pages:
        if key is not None:
            if not isinstance(page, dict) or not isinstance(page.get(key), list):
                raise TaskSourceError("unexpected paginated response shape")
            items.extend(page[key])
        elif isinstance(page, list):
            items.extend(page)
        else:
            raise TaskSourceError("unexpected paginated response shape")
    return items


def _repo_from_url(url: object) -> str | None:
    match = _REPO_URL_RE.match(url) if isinstance(url, str) else None
    if match and REPO_RE.match(match.group(1)):
        return match.group(1)
    return None


def _parse_milestone(raw: object) -> Milestone | None:
    if not isinstance(raw, dict):
        return None
    number, title = raw.get("number"), raw.get("title")
    if isinstance(number, int) and isinstance(title, str):
        return Milestone(number, title, str(raw.get("state", "unknown")))
    return None


def _parse_issue(raw: object, repo: str) -> Task | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("number"), int):
        return None
    labels = tuple(
        sorted(
            str(label["name"])
            for label in raw.get("labels") or []
            if isinstance(label, dict) and isinstance(label.get("name"), str)
        )
    )
    state = raw.get("state")
    return Task(
        repo=repo,
        number=raw["number"],
        title=str(raw.get("title", "")),
        url=str(raw.get("html_url", "")),
        state=state if state in ("open", "closed") else "unknown",
        milestone=_parse_milestone(raw.get("milestone")),
        labels=labels,
        updated_at=str(raw.get("updated_at", "")),
        dependencies=(),
        # Summary is the cheap, bounded signal for which issues need an edge query.
        dependency_error=None,
    )


def _dependency_count(raw: dict[str, Any]) -> int | None:
    summary = raw.get("issue_dependencies_summary")
    if isinstance(summary, dict):
        count = summary.get("total_blocked_by")
        if type(count) is int and count >= 0:
            return count
    return None


def _parse_edges(items: list[Any], known: dict[str, str]) -> tuple[DependencyEdge, ...]:
    edges: list[DependencyEdge] = []
    for raw in items:
        repo = _repo_from_url(raw.get("repository_url")) if isinstance(raw, dict) else None
        number = raw.get("number") if isinstance(raw, dict) else None
        if repo is None or not isinstance(number, int):
            # Never guess a target: keep an explicit unresolved marker.
            edges.append(DependencyEdge("unresolved#0", "unknown"))
            continue
        ref = make_ref(repo, number)
        state: DepState = "unknown"
        # Conflicting reads are not evidence of a satisfied dependency.
        raw_state = raw.get("state")
        if raw_state in ("open", "closed") and known.get(ref, raw_state) == raw_state:
            state = raw_state
        edges.append(DependencyEdge(ref, state))
    return tuple(sorted(edges, key=lambda e: e.ref))


def collect(
    repos: list[tuple[str, str]],
    *,
    fetch: Fetcher,
    state: str = "open",
    max_issues: int = DEFAULT_MAX_ISSUES,
    max_dependency_calls: int = DEFAULT_MAX_DEP_CALLS,
    include_prs: bool = False,
    max_pr_checks: int = 0,
    now: Callable[[], datetime] | None = None,
) -> Inventory:
    """Read tasks (and optionally open PR head evidence) for explicit repositories."""
    stamp = (now or (lambda: datetime.now(UTC)))().strftime("%Y-%m-%dT%H:%M:%SZ")
    inventory = Inventory(fetched_at=stamp, sources=[], tasks=[], pull_requests=None)
    if include_prs:
        inventory.pull_requests = []
    known_states: dict[str, str] = {}
    raw_by_task: dict[str, dict[str, Any]] = {}
    pr_budget = max_pr_checks
    for repo, origin in repos:
        source = RepoSource(repo=repo, repo_source=origin, state_filter=state)
        inventory.sources.append(source)
        source.api_calls += 1
        items = _flatten(
            fetch(
                f"/repos/{repo}/issues",
                {"state": state, "per_page": "100", "sort": "created", "direction": "asc"},
            )
        )
        for raw in items:
            if isinstance(raw, dict) and raw.get("pull_request") is not None:
                source.pull_requests_skipped += 1
                continue
            if source.issues_fetched >= max_issues:
                source.truncated = True
                continue
            task = _parse_issue(raw, repo)
            if task is None or task.number <= 0 or task.ref in raw_by_task:
                inventory.problems.append({"code": "invalid_issue", "detail": repo})
                continue
            source.issues_fetched += 1
            inventory.tasks.append(task)
            known_states[task.ref] = task.state
            raw_by_task[task.ref] = raw
        if source.truncated:
            inventory.problems.append({"code": "truncated", "detail": f"{repo}: >{max_issues}"})
        if include_prs:
            pr_budget = _collect_prs(repo, source, inventory, fetch, pr_budget)
    calls_left = max_dependency_calls
    by_repo = {s.repo: s for s in inventory.sources}
    for task in inventory.tasks:
        if task.state != "open":
            continue
        count = _dependency_count(raw_by_task[task.ref])
        if count == 0:
            continue
        source = by_repo[task.repo]
        if calls_left <= 0:
            task.dependencies, task.dependency_error = None, "dependency call budget exhausted"
            source.dependency_calls_skipped += 1
            continue
        calls_left -= 1
        source.dependency_calls += 1
        source.api_calls += 1
        try:
            edges = _flatten(
                fetch(
                    f"/repos/{task.repo}/issues/{task.number}/dependencies/blocked_by",
                    {"per_page": "100"},
                )
            )
        except TaskSourceError as error:
            task.dependencies, task.dependency_error = None, str(error)
            continue
        parsed = _parse_edges(edges, known_states)
        if (count is not None and len(parsed) != count) or len({e.ref for e in parsed}) != len(
            parsed
        ):
            task.dependencies, task.dependency_error = None, "inconsistent dependency snapshot"
            continue
        task.dependencies = parsed
    return inventory


def _collect_prs(
    repo: str, source: RepoSource, inventory: Inventory, fetch: Fetcher, budget: int
) -> int:
    source.api_calls += 1
    pulls = _flatten(fetch(f"/repos/{repo}/pulls", {"state": "open", "per_page": "100"}))
    for raw in pulls:
        head = raw.get("head") if isinstance(raw, dict) else None
        sha = head.get("sha") if isinstance(head, dict) else None
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("number"), int)
            or not isinstance(sha, str)
        ):
            continue
        checks: dict[str, object] | None = None
        if budget > 0:
            budget -= 1
            source.api_calls += 1
            checks = _checks_for(repo, sha, fetch)
        base = raw.get("base")
        inventory.pull_requests = inventory.pull_requests or []
        inventory.pull_requests.append(
            PullRequest(
                ref=make_ref(repo, raw["number"]),
                number=raw["number"],
                title=str(raw.get("title", "")),
                url=str(raw.get("html_url", "")),
                draft=bool(raw.get("draft")),
                head_sha=sha,
                head_ref=str(head.get("ref", "")) if isinstance(head, dict) else "",
                base_ref=str(base.get("ref", "")) if isinstance(base, dict) else "",
                checks=checks,
            )
        )
    return budget


def _checks_for(repo: str, sha: str, fetch: Fetcher) -> dict[str, object]:
    """Exact-head check-run evidence; success only when every run completed green."""
    base: dict[str, object] = {"head_sha": sha, "source": "check-runs"}
    try:
        runs = _flatten(
            fetch(f"/repos/{repo}/commits/{sha}/check-runs", {"per_page": "100"}), "check_runs"
        )
    except TaskSourceError as error:
        return {**base, "status": "unknown", "error": str(error)}
    counts: dict[str, int] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        key = run.get("conclusion") if run.get("status") == "completed" else run.get("status")
        counts[str(key)] = counts.get(str(key), 0) + 1
    total = sum(counts.values())
    if total == 0:
        status = "none"
    elif set(counts) <= {"success", "neutral", "skipped"}:
        status = "success"
    elif set(counts) & {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}:
        status = "failure"
    elif set(counts) & {"queued", "in_progress", "pending", "waiting", "requested"}:
        status = "pending"
    else:
        status = "unknown"
    return {**base, "status": status, "total": total, "counts": dict(sorted(counts.items()))}


# Public name for callers that read exact-head check evidence for one commit.
exact_head_checks = _checks_for
