"""CLI surface for execution-adapter dispatch requests."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Annotated

import typer

from .bridge import (
    BridgeError,
    ensure_intended_bridges,
    inspect_resident_bridge,
    intended_workspace_ids,
    register_bridge_identity,
    report_bridge_heartbeat,
)
from .closure import render_closure_result, run_pending_closures_once
from .dispatch import (
    DispatchError,
    build_continuation_plan,
    build_dispatch_plan,
    build_reconciliation_plan,
    consume_dispatch,
    create_continuation_request,
    create_dispatch_request,
    list_dispatch_chain,
    list_dispatch_records,
    read_dispatch_record,
    reconcile_dispatch,
    render_continuation_plan,
    render_dispatch_plan,
    render_dispatch_record,
    render_dispatch_status,
    render_reconciliation_plan,
    run_bridge_once,
)
from .execution_contract import ContinuationPlan, ReconciliationPlan

app = typer.Typer(
    help="Create dispatch requests consumed by the resident execution-adapter bridge.",
    no_args_is_help=True,
)


@app.command(name="bridge-health")
def bridge_health_command(
    workspace: Annotated[
        str | None,
        typer.Option("--workspace", help="Inspect one Herdr workspace id."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Report read-only pane, process, workspace, and heartbeat evidence."""
    try:
        workspace_ids = (workspace,) if workspace else intended_workspace_ids(Path.cwd())
        health = [inspect_resident_bridge(Path.cwd(), workspace_id=item) for item in workspace_ids]
        if as_json:
            typer.echo(json.dumps({"bridges": [item.as_json() for item in health]}, indent=2))
        else:
            for item in health:
                typer.echo(
                    f"DIL bridge {item.workspace_id}: {item.state} — {item.detail}\n"
                    f"Workspace: {item.workspace}\n"
                    f"Observed: {item.observed_at}"
                )
                for instance in item.instances:
                    heartbeat = instance.last_heartbeat or "(none; live process probe used)"
                    typer.echo(
                        f"Pane: {instance.pane_id} pid={instance.process_pid or '(dead)'} "
                        f"heartbeat={heartbeat}"
                    )
    except (BridgeError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="bridge-ensure")
def bridge_ensure_command(
    workspace: Annotated[
        str | None,
        typer.Option("--workspace", help="Ensure one Herdr workspace id."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Idempotently ensure the resident bridge from a real Herdr context."""
    try:
        results = ensure_intended_bridges(Path.cwd(), workspace_id=workspace)
        if as_json:
            typer.echo(json.dumps({"bridges": [item.as_json() for item in results]}, indent=2))
        else:
            for item in results:
                typer.echo(
                    f"DIL bridge {item.before.workspace_id}: {item.action} "
                    f"(was {item.before.state})"
                )
        if any(item.action == "diagnosed_duplicate" for item in results):
            raise typer.Exit(code=2)
    except (BridgeError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="create")
def create_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    adapter: Annotated[str, typer.Option("--adapter", help="Execution adapter name.")] = "herdr",
    backend: Annotated[str, typer.Option("--backend", help="Agent backend name.")] = "codex",
    target_agent: Annotated[
        str | None,
        typer.Option(
            "--target-agent",
            help="Explicit Herdr agent name. Never uses the focused pane implicitly.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and print the request without writing it."),
    ] = False,
) -> None:
    """Validate and create a Director-side dispatch request."""
    try:
        plan = build_dispatch_plan(
            Path.cwd(),
            issue_number,
            adapter_name=adapter,
            backend_name=backend,
            target_agent=target_agent,
        )
        if dry_run:
            typer.echo(render_dispatch_plan(plan, dry_run=True), nl=False)
            if not plan.preflight_ok:
                raise typer.Exit(code=1)
            return
        record = create_dispatch_request(
            Path.cwd(),
            issue_number,
            adapter_name=adapter,
            backend_name=backend,
            target_agent=target_agent,
        )
        typer.echo(render_dispatch_record(record), nl=False)
        typer.echo("")
        typer.echo("Legacy DIL resident bridge (manual diagnostics only):")
        typer.echo("  devxkit agent dispatch bridge-health")
        typer.echo(
            "The legacy cockpit startup hook is disabled; Herdr owns native integration hooks."
        )
        typer.echo("Manual diagnostic fallback only:")
        typer.echo(f"  devxkit agent dispatch consume {issue_number} --adapter {adapter}")
    except (DispatchError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="consume")
def consume_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    adapter: Annotated[str, typer.Option("--adapter", help="Execution adapter name.")] = "herdr",
    timeout_seconds: Annotated[
        int,
        typer.Option("--timeout-seconds", min=1, help="Settled-state wait timeout."),
    ] = 900,
) -> None:
    """Consume a pending request from the current Herdr-managed pane (manual fallback)."""
    try:
        record = consume_dispatch(
            Path.cwd(),
            issue_number,
            adapter_name=adapter,
            timeout_seconds=timeout_seconds,
        )
        typer.echo(render_dispatch_record(record), nl=False)
    except (DispatchError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="status")
def status_command(
    issue_number: Annotated[
        int | None,
        typer.Argument(min=1, help="Optional issue number; omit to list all."),
    ] = None,
    adapter: Annotated[str, typer.Option("--adapter", help="Execution adapter name.")] = "herdr",
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Read-only audit of dispatch / bridge request lifecycle."""
    try:
        if issue_number is None:
            records = list_dispatch_records(Path.cwd(), adapter_name=adapter)
            chain: tuple = ()
        else:
            records = (read_dispatch_record(Path.cwd(), issue_number, adapter_name=adapter),)
            chain = list_dispatch_chain(Path.cwd(), issue_number, adapter_name=adapter)
        if as_json:
            payload: dict | list
            if issue_number is None:
                payload = [_record_status_payload(record) for record in records]
            else:
                payload = {
                    "issue_number": issue_number,
                    "active": _record_status_payload(records[0]) if records else None,
                    "chain": [_record_status_payload(record) for record in chain],
                }
            typer.echo(json.dumps(payload, indent=2, sort_keys=True))
            return
        if issue_number is not None and chain:
            typer.echo(render_dispatch_status(chain), nl=False)
            return
        typer.echo(render_dispatch_status(records), nl=False)
    except (DispatchError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="continue")
def continue_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    backend: Annotated[
        str,
        typer.Option("--backend", help="Explicit target backend (Director-selected)."),
    ],
    reason: Annotated[
        str,
        typer.Option("--reason", help="Explicit continuation reason (not auto-detected)."),
    ],
    adapter: Annotated[str, typer.Option("--adapter", help="Execution adapter name.")] = "herdr",
    target_agent: Annotated[
        str | None,
        typer.Option(
            "--target-agent",
            help="Explicit Herdr agent name. Never uses the focused pane implicitly.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Plan continuation without writing or archiving."),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Create an explicit backend continuation linked to an interrupted parent request.

    Continuation is not retry: archives parent evidence, writes a distinct request, and
    points the prompt at a continuation handoff (never blind replay of the original HO).
    """
    try:
        if dry_run:
            plan = build_continuation_plan(
                Path.cwd(),
                issue_number,
                adapter_name=adapter,
                backend_name=backend,
                reason=reason,
                target_agent=target_agent,
            )
            if as_json:
                typer.echo(json.dumps(_continuation_plan_payload(plan), indent=2, sort_keys=True))
            else:
                typer.echo(render_continuation_plan(plan, dry_run=True), nl=False)
            if not plan.eligible:
                raise typer.Exit(code=1)
            return
        plan, record = create_continuation_request(
            Path.cwd(),
            issue_number,
            adapter_name=adapter,
            backend_name=backend,
            reason=reason,
            target_agent=target_agent,
        )
        if as_json:
            payload = _continuation_plan_payload(plan)
            payload["record"] = _record_status_payload(record)
            typer.echo(json.dumps(payload, indent=2, sort_keys=True))
            return
        typer.echo(render_continuation_plan(plan, dry_run=False), nl=False)
        typer.echo(render_dispatch_record(record), nl=False)
        typer.echo("")
        typer.echo("The resident bridge will consume this continuation on its next poll.")
        typer.echo("Readiness check: devxkit agent dispatch bridge-health")
    except (DispatchError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


@app.command(name="reconcile")
def reconcile_command(
    issue_number: Annotated[int, typer.Argument(min=1)],
    adapter: Annotated[str, typer.Option("--adapter", help="Execution adapter name.")] = "herdr",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Inspect durable evidence without mutating local request state.",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Reconcile an uncertain dispatch from durable PR + Delivery Pack evidence.

    Read-mostly governance: never submits prompts, retries, merges, or writes GitHub.
    """
    try:
        if dry_run:
            plan = build_reconciliation_plan(
                Path.cwd(),
                issue_number,
                adapter_name=adapter,
            )
            if as_json:
                typer.echo(json.dumps(_reconciliation_plan_payload(plan), indent=2, sort_keys=True))
            else:
                typer.echo(render_reconciliation_plan(plan, dry_run=True), nl=False)
            if not plan.eligible:
                raise typer.Exit(code=1)
            return
        plan, record = reconcile_dispatch(
            Path.cwd(),
            issue_number,
            adapter_name=adapter,
            dry_run=False,
        )
        if as_json:
            payload = _reconciliation_plan_payload(plan)
            if record is not None:
                payload["record"] = {
                    "state": record.state,
                    "result": record.result,
                    "events": list(record.events),
                    "request_path": str(record.request_path),
                }
            typer.echo(json.dumps(payload, indent=2, sort_keys=True))
            return
        typer.echo(render_reconciliation_plan(plan, dry_run=False), nl=False)
        if record is not None:
            typer.echo(render_dispatch_record(record), nl=False)
    except (DispatchError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None


def _reconciliation_plan_payload(plan: ReconciliationPlan) -> dict:
    return {
        "issue_number": plan.issue_number,
        "adapter": plan.adapter_name,
        "request_state": plan.request_state,
        "request_path": str(plan.request_path),
        "pre_dispatch_branch": plan.pre_dispatch_branch,
        "pre_dispatch_head": plan.pre_dispatch_head,
        "eligible": plan.eligible,
        "already_reconciled": plan.already_reconciled,
        "would_mutate": plan.would_mutate,
        "blockers": list(plan.blockers),
        "pr_number": plan.pr_number,
        "pr_url": plan.pr_url,
        "pr_state": plan.pr_state,
        "pr_is_draft": plan.pr_is_draft,
        "delivered_branch": plan.delivered_branch,
        "delivered_head": plan.delivered_head,
        "delivery_pack_comment_id": plan.delivery_pack_comment_id,
        "delivery_pack_status": plan.delivery_pack_status,
        "delivery_state": plan.delivery_state,
        "evidence": plan.evidence,
    }


def _continuation_plan_payload(plan: ContinuationPlan) -> dict:
    return {
        "issue_number": plan.issue_number,
        "adapter": plan.adapter_name,
        "parent_request_id": plan.parent_request_id,
        "parent_backend": plan.parent_backend,
        "parent_state": plan.parent_state,
        "target_backend": plan.target_backend,
        "reason": plan.reason,
        "workspace": str(plan.workspace),
        "expected_branch": plan.expected_branch,
        "current_head": plan.current_head,
        "pre_dispatch_head": plan.pre_dispatch_head,
        "working_tree_dirty": plan.working_tree_dirty,
        "original_prompt_path": str(plan.original_prompt_path),
        "original_prompt_sha256": plan.original_prompt_sha256,
        "continuation_prompt_path": str(plan.continuation_prompt_path),
        "archive_path": str(plan.archive_path),
        "request_path": str(plan.request_path),
        "eligible": plan.eligible,
        "already_continued": plan.already_continued,
        "replay_request_id": plan.replay_request_id,
        "would_mutate": plan.would_mutate,
        "blockers": list(plan.blockers),
        "pr_number": plan.pr_number,
        "pr_url": plan.pr_url,
        "delivery_pack_comment_id": plan.delivery_pack_comment_id,
        "checkpoint": plan.checkpoint,
        "target_agent": plan.target_agent,
        "authority": {
            "merge": False,
            "main_write": False,
            "release": False,
            "deploy": False,
        },
    }


def _record_status_payload(record: object) -> dict:
    from .execution_contract import DispatchRecord as _DispatchRecord

    if not isinstance(record, _DispatchRecord):
        raise TypeError("expected DispatchRecord")
    return {
        "issue_number": record.issue_number,
        "request_id": record.request_id,
        "parent_request_id": record.parent_request_id,
        "state": record.state,
        "transport_state": record.lifecycle["transport"]["state"],
        "worker_state": record.lifecycle["worker"]["state"],
        "delivery_state": record.lifecycle["delivery"]["state"],
        "lifecycle": record.lifecycle,
        "adapter": record.adapter_name,
        "backend": record.backend_name,
        "target_agent": record.target_agent,
        "expected_branch": record.expected_branch,
        "expected_head": record.expected_head,
        "workspace": str(record.workspace),
        "prompt_path": str(record.prompt_path),
        "updated_at": record.updated_at,
        "result": record.result,
        "caller": record.caller,
        "continuation": record.continuation,
        "interruption": record.interruption,
        "fallback": {
            "eligible": record.interruption.get("fallback_eligible") is True,
            "created_automatically": record.continuation.get("automatic_fallback") is True,
            "target_backend": record.continuation.get("target_backend"),
            "parent_request_id": record.parent_request_id,
        },
        "request_path": str(record.request_path),
    }


@app.command(name="bridge")
def bridge_command(
    adapter: Annotated[str, typer.Option("--adapter", help="Execution adapter name.")] = "herdr",
    issue: Annotated[
        int | None,
        typer.Option("--issue", min=1, help="Only consume this issue when pending."),
    ] = None,
    once: Annotated[
        bool,
        typer.Option(
            "--once",
            help="Manual diagnostic fallback: scan pending requests once, then exit.",
        ),
    ] = False,
    poll_seconds: Annotated[
        float,
        typer.Option("--poll-seconds", min=0.5, help="Poll interval for resident mode."),
    ] = 5.0,
    timeout_seconds: Annotated[
        int,
        typer.Option("--timeout-seconds", min=1, help="Settled-state wait timeout."),
    ] = 900,
) -> None:
    """Resident Herdr consumer for pending DIL dispatch requests.

    Must run inside a real Herdr-managed process (HERDR_ENV=1). Never spoofs env.
    """
    try:
        # Context and identity failures are fatal before resident polling starts.
        register_bridge_identity(Path.cwd())
        while True:
            report_bridge_heartbeat(Path.cwd())
            try:
                consumed = run_bridge_once(
                    Path.cwd(),
                    adapter_name=adapter,
                    issue_number=issue,
                    timeout_seconds=timeout_seconds,
                )
                closures = run_pending_closures_once(
                    Path.cwd(),
                    issue_number=issue,
                )
            except DispatchError as error:
                # Identity / HERDR_ENV failures are fatal. Per-request consume
                # failures are swallowed inside run_bridge_once to keep the
                # resident bridge alive; this path covers pre-scan failures.
                if once:
                    typer.echo(f"ERROR: {error}", err=True)
                    raise typer.Exit(code=1) from None
                typer.echo(
                    f"WARNING: bridge scan failed; continuing resident loop: {error}",
                    err=True,
                )
                time.sleep(poll_seconds)
                continue
            if consumed:
                for record in consumed:
                    typer.echo(render_dispatch_record(record), nl=False)
            if closures:
                for result in closures:
                    typer.echo(render_closure_result(result), nl=False)
            elif once and not consumed:
                typer.echo("Bridge once: no pending requests.\n", nl=False)
            if once:
                return
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        typer.echo("\nBridge stopped.\n", nl=False)
    except (BridgeError, OSError) as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=1) from None
