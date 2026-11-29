"""``devxkit task``: read-only GitHub task inventory and dependency planning."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Annotated, Any

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from . import github_source as gs
from .graph import classify
from .models import REPO_RE, Inventory, Task
from .render import list_payload, plan_payload, render_text

app = typer.Typer(
    help="Read-only GitHub-backed task inventory and dependency planning (no writes).",
    no_args_is_help=True,
)

_ORIGIN_RE = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+/[^/\s]+?)(?:\.git)?/?$"
)

RepoOption = Annotated[
    list[str] | None,
    typer.Option("--repo", help="OWNER/REPO (repeatable, max 5). Default: this checkout's origin."),
]
StateOption = Annotated[str, typer.Option("--state", help="Issue state read: open, closed, all.")]
MilestoneOption = Annotated[
    str | None,
    typer.Option("--milestone", help="Show only this milestone (number or exact title)."),
]
TimeoutOption = Annotated[
    float,
    typer.Option("--timeout", min=1, max=gs.MAX_TIMEOUT, help="Per-request timeout in seconds."),
]
MaxIssuesOption = Annotated[
    int,
    typer.Option("--max-issues", min=1, max=gs.MAX_ISSUES_CAP, help="Issue cap per repository."),
]
MaxDepsOption = Annotated[
    int,
    typer.Option("--max-dependency-calls", min=0, max=500, help="Bound on blocked_by requests."),
]
PrsOption = Annotated[
    bool, typer.Option("--prs", help="Also list open PRs with exact head SHA evidence.")
]
ChecksOption = Annotated[
    int,
    typer.Option(
        "--pr-checks", min=0, max=50, help="Read check-runs for up to N PR heads (exact SHA)."
    ),
]


def _origin_repo() -> str | None:
    try:
        done = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=Path.cwd(),
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = _ORIGIN_RE.search(done.stdout.strip()) if done.returncode == 0 else None
    return match.group(1) if match else None


def _resolve_repos(repos: list[str] | None) -> list[tuple[str, str]]:
    if not repos:
        origin = _origin_repo()
        if origin is None or not REPO_RE.match(origin):
            raise typer.BadParameter("no --repo given and no GitHub origin remote found")
        return [(origin, "git-origin")]
    if len(repos) > gs.MAX_REPOS:
        raise typer.BadParameter(f"at most {gs.MAX_REPOS} repositories")
    resolved: dict[str, str] = {}
    for repo in repos:
        if not REPO_RE.match(repo):
            raise typer.BadParameter(f"repository must be OWNER/REPO: {repo!r}")
        resolved.setdefault(repo.lower(), "explicit")
    return list(resolved.items())


def _load(
    repo: list[str] | None,
    state: str,
    timeout: float,
    max_issues: int,
    max_dependency_calls: int,
    prs: bool,
    pr_checks: int,
) -> Inventory:
    if state not in ("open", "closed", "all"):
        raise typer.BadParameter("state must be open, closed or all")
    repos = _resolve_repos(repo)
    try:
        inventory = gs.collect(
            repos,
            fetch=gs.gh_fetcher(timeout),
            state=state,
            max_issues=max_issues,
            max_dependency_calls=max_dependency_calls,
            include_prs=prs or pr_checks > 0,
            max_pr_checks=pr_checks,
        )
    except gs.TaskSourceError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
    classify(inventory)
    return inventory


def _visible(inventory: Inventory, milestone: str | None) -> list[Task]:
    if milestone is None:
        return list(inventory.tasks)
    return [
        t
        for t in inventory.tasks
        if t.milestone is not None and milestone in (str(t.milestone.number), t.milestone.title)
    ]


def _emit(payload: dict[str, Any], json_output: bool) -> None:
    if json_output:
        echo_json(payload)
    else:
        typer.echo(render_text(payload), nl=False)
    if not payload["complete"]:
        raise typer.Exit(code=3)


@app.command(name="list")
def list_command(
    repo: RepoOption = None,
    state: StateOption = "open",
    milestone: MilestoneOption = None,
    timeout: TimeoutOption = gs.DEFAULT_TIMEOUT,
    max_issues: MaxIssuesOption = gs.DEFAULT_MAX_ISSUES,
    max_dependency_calls: MaxDepsOption = gs.DEFAULT_MAX_DEP_CALLS,
    prs: PrsOption = False,
    pr_checks: ChecksOption = 0,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """List GitHub issues as tasks with ready/blocked/unknown state (read-only).

    Exit: 0 complete, 1 GitHub read failed, 2 usage, 3 incomplete (cycle, unknown
    or unreadable dependency, truncation).
    """
    inventory = _load(repo, state, timeout, max_issues, max_dependency_calls, prs, pr_checks)
    _emit(list_payload(inventory, _visible(inventory, milestone)), json_output)


@app.command(name="plan")
def plan_command(
    repo: RepoOption = None,
    state: StateOption = "open",
    milestone: MilestoneOption = None,
    timeout: TimeoutOption = gs.DEFAULT_TIMEOUT,
    max_issues: MaxIssuesOption = gs.DEFAULT_MAX_ISSUES,
    max_dependency_calls: MaxDepsOption = gs.DEFAULT_MAX_DEP_CALLS,
    prs: PrsOption = False,
    pr_checks: ChecksOption = 0,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Plan dependency waves over open tasks; wave 0 is ready now (read-only).

    Exit codes match ``task list``. Cycles and unknown dependencies are never
    scheduled.
    """
    inventory = _load(repo, state, timeout, max_issues, max_dependency_calls, prs, pr_checks)
    _emit(plan_payload(inventory, _visible(inventory, milestone)), json_output)
