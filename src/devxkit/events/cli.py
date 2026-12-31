"""``devxkit event``: bounded durable event ledger (poll, run-once, status)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json
from devxkit.tasks import github_source as gs
from devxkit.tasks.models import REPO_RE

from . import private_wake, runner, sources
from .ledger import LedgerError
from .models import ALL_SOURCES, EVENTS_SCHEMA_VERSION
from .receipt import ReceiptRefusal, write_receipt

app = typer.Typer(
    help="Bounded durable event ledger; no daemon, no automatic actions.",
    no_args_is_help=True,
)

RepoOption = Annotated[
    list[str] | None,
    typer.Option("--repo", help="OWNER/REPO (repeatable, max 5). Default: this checkout's origin."),
]
SourceOption = Annotated[
    list[str] | None,
    typer.Option(
        "--source",
        help="Enabled source (repeatable): github-actions, task-inventory, local-ci, "
        "worker-receipts. Default: all.",
    ),
]
ReceiptOption = Annotated[
    list[Path] | None,
    typer.Option(
        "--receipt",
        help="Self-reported worker receipt file (owner-only, max 5; not proof of a PASS).",
    ),
]
BranchOption = Annotated[
    str | None, typer.Option("--branch", help="GitHub runs branch filter (github-actions only).")
]
MaxRunsOption = Annotated[
    int,
    typer.Option("--max-runs", min=1, max=sources.MAX_RUNS_CAP, help="Workflow runs per repo."),
]
MaxIssuesOption = Annotated[
    int,
    typer.Option("--max-issues", min=1, max=gs.MAX_ISSUES_CAP, help="Issue cap per repository."),
]
MaxDepsOption = Annotated[
    int,
    typer.Option("--max-dependency-calls", min=0, max=500, help="Bound on blocked_by requests."),
]
TimeoutOption = Annotated[
    float,
    typer.Option("--timeout", min=1, max=gs.MAX_TIMEOUT, help="Per-request timeout in seconds."),
]
EvidenceOption = Annotated[
    Path | None,
    typer.Option(
        "--evidence-dir",
        help="Local CI evidence base (default: XDG state dir, as `devxkit ci`).",
    ),
]
LedgerOption = Annotated[
    Path | None,
    typer.Option(
        "--ledger-dir",
        help="Private ledger base directory (default: XDG state dir, outside the worktree).",
    ),
]
DryRunOption = Annotated[
    bool, typer.Option("--dry-run", help="No writes at all: nothing recorded or processed.")
]
MaxEventsOption = Annotated[
    int,
    typer.Option("--max-events", min=1, max=runner.MAX_EVENTS_CAP, help="Processing batch bound."),
]
MaxAttemptsOption = Annotated[
    int,
    typer.Option(
        "--max-attempts", min=1, max=runner.MAX_ATTEMPTS_CAP, help="Bounded handler retries."
    ),
]


def _resolve_sources(given: list[str] | None) -> list[str]:
    if not given:
        return list(ALL_SOURCES)
    unknown = [name for name in given if name not in ALL_SOURCES]
    if unknown:
        raise typer.BadParameter(f"unknown source(s) {unknown}; valid: {', '.join(ALL_SOURCES)}")
    # Preserve canonical order, keep one entry per source.
    return [name for name in ALL_SOURCES if name in given]


def _resolve_repos(repos: list[str] | None) -> list[str]:
    if not repos:
        return []
    if len(repos) > gs.MAX_REPOS:
        raise typer.BadParameter(f"at most {gs.MAX_REPOS} repositories")
    resolved: list[str] = []
    for repo in repos:
        if not REPO_RE.match(repo):
            raise typer.BadParameter(f"repository must be OWNER/REPO: {repo!r}")
        if repo.lower() not in resolved:
            resolved.append(repo.lower())
    return resolved


def _resolve_receipts(receipts: list[Path] | None) -> list[Path]:
    if not receipts:
        return []
    if len(receipts) > sources.MAX_RECEIPTS:
        raise typer.BadParameter(f"at most {sources.MAX_RECEIPTS} receipts per invocation")
    return receipts


def _options(
    repos: list[str] | None,
    enabled: list[str] | None,
    receipts: list[Path] | None,
    branch: str | None,
    max_runs: int,
    max_issues: int,
    max_dependency_calls: int,
    timeout: float,
    evidence_base: Path | None,
    ledger_base: Path | None,
    dry_run: bool,
) -> runner.PollOptions:
    return runner.PollOptions(
        repos=_resolve_repos(repos),
        sources=_resolve_sources(enabled),
        receipts=_resolve_receipts(receipts),
        branch=branch or None,
        max_runs=max_runs,
        max_issues=max_issues,
        max_dependency_calls=max_dependency_calls,
        timeout=timeout,
        evidence_base=evidence_base,
        ledger_base=ledger_base,
        dry_run=dry_run,
    )


def _refuse(reasons: list[str], as_json: bool) -> None:
    if as_json:
        echo_json(
            {
                "schema_version": EVENTS_SCHEMA_VERSION,
                "generator": "devxkit event",
                "kind": "event_refusal",
                "result": "refused",
                "executed": False,
                "reasons": reasons,
            },
            sort_keys=True,
        )
    else:
        typer.echo("devxkit event: REFUSED (nothing was recorded)")
        for reason in reasons:
            typer.echo(f"  - {reason}")
    raise typer.Exit(code=2)


def _finish(payload: dict[str, Any], as_json: bool, text: str) -> None:
    if as_json:
        echo_json(payload, sort_keys=True)
    else:
        typer.echo(text, nl=False)
    if not payload.get("complete", False):
        raise typer.Exit(code=1)


@app.command(name="poll")
def poll_command(
    repo: RepoOption = None,
    source: SourceOption = None,
    receipt: ReceiptOption = None,
    branch: BranchOption = None,
    max_runs: MaxRunsOption = sources.DEFAULT_MAX_RUNS,
    max_issues: MaxIssuesOption = sources.DEFAULT_MAX_ISSUES,
    max_dependency_calls: MaxDepsOption = sources.DEFAULT_MAX_DEP_CALLS,
    timeout: TimeoutOption = gs.DEFAULT_TIMEOUT,
    evidence_dir: EvidenceOption = None,
    ledger_dir: LedgerOption = None,
    dry_run: DryRunOption = False,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Read every enabled source once and record new events (bounded, no loop).

    Sources: hosted GitHub workflow runs (single-page GET, completed
    conclusions only), normalized task inventory readiness, exact local CI
    evidence verified against the current worktree, and explicit self-reported
    worker receipts. Exit: 0 complete, 1 source error or explicit problem,
    2 refused (nothing was recorded).
    """
    options = _options(
        repo,
        source,
        receipt,
        branch,
        max_runs,
        max_issues,
        max_dependency_calls,
        timeout,
        evidence_dir,
        ledger_dir,
        dry_run,
    )
    try:
        result = runner.poll(Path.cwd(), options)
    except LedgerError as error:
        _refuse(error.reasons, as_json)
        return
    payload = runner.poll_payload(result, options)
    if result.ledger is not None:
        result.ledger.close()
    _finish(payload, as_json, render_poll(payload))


@app.command(name="run-once")
def run_once_command(
    repo: RepoOption = None,
    source: SourceOption = None,
    receipt: ReceiptOption = None,
    branch: BranchOption = None,
    max_runs: MaxRunsOption = sources.DEFAULT_MAX_RUNS,
    max_issues: MaxIssuesOption = sources.DEFAULT_MAX_ISSUES,
    max_dependency_calls: MaxDepsOption = sources.DEFAULT_MAX_DEP_CALLS,
    timeout: TimeoutOption = gs.DEFAULT_TIMEOUT,
    evidence_dir: EvidenceOption = None,
    ledger_dir: LedgerOption = None,
    dry_run: DryRunOption = False,
    max_events: MaxEventsOption = runner.DEFAULT_MAX_EVENTS,
    max_attempts: MaxAttemptsOption = runner.DEFAULT_MAX_ATTEMPTS,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """One explicit pass: poll, then process pending events (transactional).

    Each event is processed inside its own transaction by the single built-in
    handler, which records an outcome with exact evidence (worker receipts stay
    non-actionable self-reports). It never
    merges, pushes or launches anything. Idempotent: already-processed events
    are never reprocessed. Exit: 0 complete, 1 source error or processing
    error, 2 refused (nothing was recorded).
    """
    options = _options(
        repo,
        source,
        receipt,
        branch,
        max_runs,
        max_issues,
        max_dependency_calls,
        timeout,
        evidence_dir,
        ledger_dir,
        dry_run,
    )
    try:
        result, report, remaining = runner.run_once(
            Path.cwd(),
            options,
            max_events=max_events,
            max_attempts=max_attempts,
        )
    except LedgerError as error:
        _refuse(error.reasons, as_json)
        return
    payload = runner.run_payload(
        result,
        options,
        report,
        remaining,
        max_events=max_events,
        max_attempts=max_attempts,
    )
    _finish(payload, as_json, render_run(payload))


@app.command(name="status")
def status_command(
    ledger_dir: LedgerOption = None,
    max_events: MaxEventsOption = 20,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Show the private ledger for this worktree (read-only).

    Counts by status and source, the last poll checkpoint per source, recent
    events and explicit errors. Exit: 0 found and readable, 1 no ledger or
    unsafe ledger, 2 refused.
    """
    try:
        payload = runner.status(Path.cwd(), ledger_dir, max_events=max_events)
    except LedgerError as error:
        _refuse(error.reasons, as_json)
        return
    if as_json:
        echo_json(payload, sort_keys=True)
    else:
        typer.echo(render_status(payload), nl=False)
    if not payload["found"]:
        raise typer.Exit(code=1)


@app.command(name="write-receipt")
def write_receipt_command(
    receipt: Annotated[
        Path, typer.Option("--receipt", help="Final receipt path in a 0700 attempt directory.")
    ],
    repo: Annotated[str, typer.Option("--repo", help="Explicit OWNER/REPO.")],
    task: Annotated[str, typer.Option("--task", help="Positive integer task number.")],
    worker: Annotated[str, typer.Option("--worker")],
    run_id: Annotated[str, typer.Option("--run-id")],
    base: Annotated[str, typer.Option("--base", help="Assigned full base SHA.")],
    head: Annotated[str, typer.Option("--head", help="Exact current full HEAD SHA.")],
    result: Annotated[str, typer.Option("--result", help="ready or blocked.")],
    summary: Annotated[str, typer.Option("--summary", help="Nonempty text, max 300 characters.")],
    next_decision: Annotated[
        str, typer.Option("--next-decision", help="Nonempty text, max 300 characters.")
    ],
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Write one owner-only ready/blocked receipt. No ledger, network or inference.

    Required fields are taken only from the caller. The existing receipt parser
    must accept the temporary file before atomic no-clobber publication. Exit:
    0 written, 2 refused (no final receipt).
    """
    try:
        payload = write_receipt(
            Path.cwd(),
            receipt=receipt,
            repo=repo,
            task=task,
            worker=worker,
            run_id=run_id,
            base=base,
            head=head,
            result=result,
            summary=summary,
            next_decision=next_decision,
        )
    except ReceiptRefusal as error:
        _refuse(error.reasons, as_json)
        return
    if as_json:
        echo_json(payload, sort_keys=True)
    else:
        typer.echo(f"devxkit event write-receipt: wrote {payload['receipt']}")


@app.command(name="wait-receipt")
def wait_receipt_command(
    repo: Annotated[str, typer.Option("--repo")],
    task: Annotated[int, typer.Option("--task", min=1)],
    worker: Annotated[str, typer.Option("--worker")],
    base: Annotated[str, typer.Option("--base", help="Assigned full base SHA.")],
    run_id: Annotated[str, typer.Option("--run-id")],
    head: Annotated[
        str | None, typer.Option("--head", help="Expected final full SHA, if known.")
    ] = None,
    timeout: Annotated[int, typer.Option("--timeout", min=0, max=3600)] = 60,
    ledger_dir: LedgerOption = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Wait locally for a processed ready/blocked receipt, checking at most once per second.

    Exit 0: explicit self-report (either result). Exit 1: mismatch/conflict/error.
    Exit 124: no matching processed notice before the deadline. No network or writes.
    """
    if not 1 <= len(run_id) <= 100:
        raise typer.BadParameter("run-id must contain 1 to 100 characters")
    if not REPO_RE.fullmatch(repo) or not sources._WORKER_RE.fullmatch(worker):
        raise typer.BadParameter("invalid repository or worker identity")
    if not sources._FULL_SHA.fullmatch(base) or (
        head is not None and not sources._FULL_SHA.fullmatch(head)
    ):
        raise typer.BadParameter("base and optional head must be full 40-hex SHAs")
    try:
        payload = runner.wait_receipt(
            Path.cwd(),
            ledger_dir,
            repo=repo.lower(),
            task=task,
            worker=worker,
            base=base,
            run_id=run_id,
            head=head,
            timeout=timeout,
        )
    except LedgerError as error:
        _refuse(error.reasons, as_json)
        return
    # The notice is structured even in text mode; the caller owns its output.
    echo_json(payload, sort_keys=True)
    result = payload["result"]
    if result not in ("ready", "blocked"):
        raise typer.Exit(124 if result == "timeout" else 1)


@app.command(name="wake-private")
def wake_private_command(
    repo: Annotated[str, typer.Option("--repo")],
    task: Annotated[int, typer.Option("--task", min=1)],
    worker: Annotated[str, typer.Option("--worker")],
    base: Annotated[str, typer.Option("--base")],
    head: Annotated[str, typer.Option("--head")],
    run_id: Annotated[str, typer.Option("--run-id")],
    signal_id: Annotated[
        str, typer.Option("--signal-id", help="Preassigned 32 lowercase hex digits.")
    ],
    target_repo: Annotated[str, typer.Option("--target-repo")],
    target_pr: Annotated[int, typer.Option("--target-pr", min=1)],
    actor_id: Annotated[int, typer.Option("--actor-id", min=1)],
    ledger_dir: LedgerOption = None,
    apply: Annotated[
        bool, typer.Option("--apply", help="Send one opaque comment after preflight.")
    ] = False,
    _as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Check a processed notice and a private merged PR. Read-only unless --apply. Always JSON."""
    result = private_wake.wake(
        Path.cwd(),
        ledger_dir,
        repo=repo.lower(),
        task=task,
        worker=worker,
        base=base,
        head=head,
        run_id=run_id,
        signal_id=signal_id,
        target_repo=target_repo.lower(),
        target_pr=target_pr,
        actor_id=actor_id,
        apply=apply,
    )
    echo_json({"schema_version": 1, "kind": "private_wake", "result": result, "apply": apply})
    if result in ("hold", "unknown"):
        raise typer.Exit(1)


# ----------------------------------------------------------------- rendering


def render_poll(payload: dict[str, Any]) -> str:
    events = payload["events"]
    lines = [
        f"devxkit event poll: {events['new']} new, "
        f"{events['already_recorded']} already recorded "
        f"({'complete' if payload['complete'] else 'INCOMPLETE'})"
    ]
    for entry in payload["sources"]:
        label = entry["repo"] or "-"
        extras = []
        if entry["non_terminal"]:
            extras.append(f"{entry['non_terminal']} non-terminal")
        if entry["malformed"]:
            extras.append(f"{entry['malformed']} malformed")
        suffix = f" ({', '.join(extras)})" if extras else ""
        lines.append(
            f"  {entry['source']} {label}: {entry['events']} events{suffix} [{entry['outcome']}]"
        )
    for problem in payload["problems"]:
        lines.append(f"  problem {problem['source']}/{problem['code']}: {problem['detail']}")
    lines.append(f"ledger: {payload['ledger']['path']}")
    if payload["dry_run"]:
        lines.append("dry run: nothing was written")
    lines.append(str(payload["claim"]))
    return "\n".join(lines) + "\n"


def render_run(payload: dict[str, Any]) -> str:
    processing = payload["processing"]
    lines = [render_poll(payload).rstrip()]
    if processing["status"] == "skipped_dry_run":
        lines.append("processing skipped (dry run)")
    else:
        lines.append(
            f"processed {processing['processed']}/{processing['attempted']} "
            f"(skipped {processing['skipped']}, retried {processing['retried']}, "
            f"errors {len(processing['errors'])}, "
            f"pending remaining {processing['pending_remaining']})"
        )
        for action_entry in processing["actions"]:
            lines.append(
                f"  {action_entry['action']:18} {action_entry['source']} "
                f"{action_entry['identity']} [{action_entry['state']}]"
            )
        for error in processing["errors"]:
            lines.append(f"  error {error['event_id']}: {error['error']}")
    return "\n".join(lines) + "\n"


def render_status(payload: dict[str, Any]) -> str:
    if not payload["found"]:
        return f"devxkit event status: {payload['problem']}\nledger: {payload['ledger']['path']}\n"
    counts = payload["counts"]
    lines = [
        "devxkit event status: "
        f"{counts['total']} events ({counts['pending']} pending, "
        f"{counts['processed']} processed, {counts['error']} error)"
    ]
    for checkpoint in payload["checkpoints"]:
        detail = f" - {checkpoint['detail']}" if checkpoint["detail"] else ""
        lines.append(
            f"  {checkpoint['source']} {checkpoint['repo']}: {checkpoint['outcome']} at "
            f"{checkpoint['last_poll_at']}{detail}"
        )
    for event in payload["events"]:
        action = f" -> {event['action']}" if event["action"] else ""
        error = f" ! {event['error']}" if event["error"] else ""
        lines.append(
            f"  {event['status']:9} {event['source']} {event['identity']} "
            f"[{event['state']}]{action}{error}"
        )
    for error in payload["errors"]:
        lines.append(f"  ERROR {error['source']} {error['identity']}: {error['error']}")
    lines.append(f"ledger: {payload['ledger']['path']}")
    lines.append(str(payload["claim"]))
    return "\n".join(lines) + "\n"
