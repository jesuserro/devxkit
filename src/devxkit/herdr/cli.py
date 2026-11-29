"""CLI for the DevXKit-owned Herdr integration."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION
from .distribution import (
    HerdrDistributionError,
    canonical_cockpit_source,
    inspect_cockpit,
    reconcile_cockpit,
    status_payload,
)
from .layout import ISSUE_RE
from .observe import (
    MAX_OBSERVE_TIMEOUT,
    ExplicitEvidenceError,
    discover_observations,
    sync_observers,
    verify_explicit_session,
)
from .panes import collect_panes

app = typer.Typer(help="Manage DevXKit-owned Herdr integrations.", no_args_is_help=True)
cockpit_app = typer.Typer(
    help="Inspect or link the jesuserro-cockpit plugin.", no_args_is_help=True
)
app.add_typer(cockpit_app, name="cockpit")


@cockpit_app.command("status")
def status_command(json_output: JSON_OUTPUT_OPTION = False) -> None:
    """Inspect the cockpit registration without changing Herdr state."""
    try:
        source = canonical_cockpit_source()
        status = inspect_cockpit(source=source)
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload = status_payload(status)
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    _render_status(payload)
    if payload.get("next_action"):
        typer.echo(f"Next: {payload['next_action']} (--dry-run first; status never mutates)")


@cockpit_app.command("panes")
def panes_command(
    session: Annotated[
        str | None,
        typer.Option("--session", help="Named Herdr session (default: the default socket)."),
    ] = None,
    read: Annotated[
        int,
        typer.Option("--read", help="Also show the last N redacted output lines per pane."),
    ] = 0,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """List live panes with exact cwd/worktree identity (read-only; never starts Herdr)."""
    try:
        snapshot = collect_panes(session=session, read_lines=read)
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True))
    elif snapshot["server"] != "running":
        typer.echo("Herdr server: not running")
    else:
        for pane in snapshot["panes"]:
            kind = "worktree" if pane["worktree"] else ("repo" if pane["repo_root"] else "no-repo")
            typer.echo(
                f"{pane['pane_id']}  state={pane['state']}  agent={pane['agent'] or '-'}  "
                f"{kind}  {pane['repo_root'] or pane['cwd'] or '?'}"
            )
            if pane["tail_hint"]:
                typer.echo(f"    tail: {pane['tail_hint']}")
            for line in pane.get("output", []):
                typer.echo(f"    | {line}")
    if snapshot["server"] != "running":
        raise typer.Exit(code=3)


@cockpit_app.command("observe")
def observe_command(
    session: Annotated[
        str | None,
        typer.Option("--session", help="Named Herdr server session (default: the default socket)."),
    ] = None,
    cwd: Annotated[
        str | None,
        typer.Option(
            "--cwd",
            help="Project/worktree (default: current directory; required with --agent).",
        ),
    ] = None,
    all_projects: Annotated[
        bool,
        typer.Option("--all", help="Discover verifiable agents across all local projects."),
    ] = False,
    agent: Annotated[
        str | None,
        typer.Option(
            "--agent",
            help="Explicit launch evidence: codex, claude or opencode (cursor is unsupported). "
            "Requires --agent-session and --cwd; observes the log only.",
        ),
    ] = None,
    agent_session: Annotated[
        str | None,
        typer.Option(
            "--agent-session",
            help="FULL provider session id from the launch (not the Herdr --session name).",
        ),
    ] = None,
    codex_home: Annotated[
        str | None, typer.Option("--codex-home", help="Codex home for --agent codex.")
    ] = None,
    claude_home: Annotated[
        str | None, typer.Option("--claude-home", help="Claude home for --agent claude.")
    ] = None,
    opencode_db: Annotated[
        str | None, typer.Option("--opencode-db", help="OpenCode DB for --agent opencode.")
    ] = None,
    lines: Annotated[
        int, typer.Option("--lines", help="Sanitized history lines per observer.")
    ] = 80,
    timeout: Annotated[
        int,
        typer.Option("--timeout", help="Bounded observer lifetime in seconds (default/max 3600)."),
    ] = MAX_OBSERVE_TIMEOUT,
    issue: Annotated[
        str | None,
        typer.Option(
            "--issue",
            help="Optional issue number for readable tab labels; never used as identity.",
        ),
    ] = None,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Discover (or, with --agent/--agent-session, explicitly bind) and sync observer panes.

    Automatic mode proves a live Codex process by pid+start ticks and open rollout.
    Explicit mode verifies the director's exact provider session id and cwd against
    native evidence, then tails the log only: no PID or liveness is claimed.
    Observers use Herdr's native hierarchy: one workspace per canonical repository
    family, one tab per task/provider session, exact worktree in the pane; exact
    v1.1 single-session workspaces are reused unchanged when present.
    Observer panes never own, signal or control the external agent.
    """
    try:
        explicit = []
        observations = []
        unresolved = []
        if (agent is None) != (agent_session is None):
            raise HerdrDistributionError("--agent and --agent-session must be given together")
        if issue is not None and not ISSUE_RE.match(issue):
            raise HerdrDistributionError("--issue must be a plain issue number")
        if agent is not None and agent_session is not None:
            if all_projects:
                raise HerdrDistributionError("--all conflicts with --agent/--agent-session")
            if cwd is None:
                raise HerdrDistributionError("--agent requires an explicit --cwd")
            explicit = [
                verify_explicit_session(
                    agent,
                    agent_session,
                    cwd,
                    codex_home=codex_home,
                    claude_home=claude_home,
                    opencode_db=opencode_db,
                )
            ]
        else:
            if codex_home or claude_home or opencode_db:
                raise HerdrDistributionError(
                    "--codex-home/--claude-home/--opencode-db need --agent"
                )
            observations, unresolved = discover_observations(cwd=cwd, all_projects=all_projects)
        snapshot = sync_observers(
            observations,
            unresolved,
            explicit=explicit,
            explicit_homes={"codex": codex_home, "claude": claude_home, "opencode": opencode_db},
            session=session,
            lines=lines,
            timeout=timeout,
            issue=issue,
        )
    except ExplicitEvidenceError as exc:
        typer.echo(f"UNRESOLVED: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        typer.echo(f"Herdr server: {snapshot['server']}")
        if snapshot.get("next_step"):
            typer.echo(f"Next: {snapshot['next_step']}")
        for observer in snapshot["observers"]:
            who = (
                f"external={observer['external_identity']}"
                if observer["external_identity"]
                else "log-only (no process identity)"
            )
            where = f" pane={observer['pane_id'] or '-'}"
            if observer.get("tab_id"):
                where += f" tab={observer['tab_id']}"
            family = observer.get("family")
            if family:
                where += f" family={family['name']}/{family['identity']}"
            elif observer.get("layout") == "legacy-workspace":
                where += " family=legacy"
            typer.echo(f"{observer['action']}: {who}{where}")
            if observer["action"] in ("reused", "unresolved"):
                typer.echo(f"    {observer['note']}")
        for item in snapshot["unresolved"]:
            typer.echo(
                f"unknown: {item['agent']} {item['identity']} cwd={item['cwd'] or '?'} — "
                f"{item['reason']}"
            )
        typer.echo(snapshot["completion_semantics"])
    if snapshot["server"] != "running" or (not snapshot["observers"] and unresolved):
        raise typer.Exit(code=3)


@cockpit_app.command("link")
def link_command(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Report reconciliation without changing Herdr state."),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Idempotently link and enable the DevXKit-owned cockpit source."""
    try:
        source = canonical_cockpit_source()
        result = reconcile_cockpit(source=source, dry_run=dry_run)
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload = {
        "action": result.action,
        "dry_run": result.dry_run,
        "previous_state": result.previous_state,
        "bridge_readiness": result.bridge_readiness,
        "readiness_message": result.readiness_message,
        **status_payload(result.status),
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    typer.echo(f"Action: {result.action}")
    _render_status(payload)
    typer.echo(f"Bridge readiness: {result.bridge_readiness}")
    typer.echo(f"Next: {result.readiness_message}")


def _render_status(payload: dict[str, object]) -> None:
    typer.echo(f"State: {payload['state']}")
    typer.echo(f"Source: {payload['source']}")
    registered = payload.get("registered_source") or "not linked"
    typer.echo(f"Registered source: {registered}")
    typer.echo(f"Details: {payload['message']}")
