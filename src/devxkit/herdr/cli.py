"""CLI for the DevXKit-owned Herdr integration."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated

import typer

from ..output import JSON_OUTPUT_OPTION
from .cleanup import plan_observer_cleanup
from .config import HerdrConfig, load_herdr_config
from .distribution import (
    HerdrDistributionError,
    canonical_cockpit_source,
    default_herdr_deps,
    inspect_cockpit,
    reconcile_cockpit,
    status_payload,
)
from .layout import ISSUE_RE
from .native import NativeEvidenceError, observe_native
from .native_launch import NativeLaunchError, plan_or_launch_native
from .observe import (
    MAX_OBSERVE_TIMEOUT,
    ExplicitEvidenceError,
    discover_observations,
    start_server_hint,
    sync_observers,
    verify_explicit_session,
)
from .osc7501 import Osc7501Error, decode_osc7501, encode_osc7501, osc7501_contract
from .panes import collect_panes
from .reconcile import plan_reconcile
from .repair import plan_workspace_repair
from .retire import plan_legacy_retirement
from .session import (
    AmbiguousSessionError,
    SessionProbe,
    SessionSelection,
    require_unambiguous,
    resolve_session,
)

app = typer.Typer(help="Manage DevXKit-owned Herdr integrations.", no_args_is_help=True)
cockpit_app = typer.Typer(
    help="Inspect or link the jesuserro-cockpit plugin.", no_args_is_help=True
)
app.add_typer(cockpit_app, name="cockpit")

SESSION_HELP = (
    "Named Herdr server session. Precedence: this flag, $DEVXKIT_HERDR_SESSION, "
    "[herdr] session in the local DevXKit preferences, else the default socket "
    "(refused while named servers run or state is unknown; 'default' selects it explicitly)."
)


def _cockpit_selection(
    explicit: str | None,
) -> tuple[SessionSelection, SessionProbe | None, HerdrConfig]:
    """Resolve the one server session every cockpit operation must target."""
    config = load_herdr_config()
    selection = resolve_session(explicit=explicit, env=os.environ, config=config)
    selection, probe = require_unambiguous(selection, default_herdr_deps())
    return selection, probe, config


def _session_payload(selection: SessionSelection, probe: SessionProbe | None) -> dict[str, object]:
    payload: dict[str, object] = dict(selection.as_payload())
    if probe is not None:
        payload["probe"] = probe.as_payload()
    return payload


@app.command("native-observe")
def native_observe_command(
    app_exe: Annotated[Path, typer.Option(help="Absolute path to herdr-app.exe.")],
    machine: Annotated[str, typer.Option(help="Exact machine name in Herdr App.")],
    terminal: Annotated[str | None, typer.Option(help="Exact local address, e.g. t7.")] = None,
    core_socket: Annotated[
        Path | None, typer.Option(help="Explicit local Core profile socket for this machine.")
    ] = None,
) -> None:
    """Print a read-only JSON inventory of native App and optional local Core evidence."""
    try:
        payload = observe_native(app_exe, machine, core_socket, terminal)
    except NativeEvidenceError as exc:
        typer.echo(f"HOLD: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    typer.echo(json.dumps(payload, indent=2))


@app.command("native-launch")
def native_launch_command(
    app_exe: Annotated[Path, typer.Option(help="Absolute path to herdr-app.exe.")],
    machine: Annotated[str, typer.Option(help="Exact machine name in Herdr App.")],
    space: Annotated[str, typer.Option(help="Exact App space id (from App ls).")],
    folder: Annotated[Path, typer.Option(help="Absolute managed worktree folder for the tab.")],
    argv: Annotated[str, typer.Option(help="JSON argv array, e.g. '[\"claude\"]'.")],
    name: Annotated[str, typer.Option(help="Exact tab name for this task.")],
    focus: Annotated[
        bool,
        typer.Option(help="Whether App should focus the new tab (default: false)."),
    ] = False,
    expect_layout: Annotated[
        str,
        typer.Option(help="Required App layout name (Capacity only)."),
    ] = "capacity",
    core_socket: Annotated[
        Path | None,
        typer.Option(help="Explicit Core profile socket, required with --apply."),
    ] = None,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Execute App tab.new (default: dry-run plan only)."),
    ] = False,
    include_local: Annotated[
        bool,
        typer.Option(
            "--include-local",
            help="Include unredacted local paths and full argv (never share that JSON).",
        ),
    ] = False,
) -> None:
    """Plan or apply a provider-neutral native App tab.new launch with exact identity."""
    try:
        payload = plan_or_launch_native(
            executable=app_exe,
            machine=machine,
            space_id=space,
            folder=folder,
            argv_json=argv,
            tab_name=name,
            focus=focus,
            expect_layout=expect_layout,
            core_socket=core_socket,
            apply=apply,
            include_local=include_local,
        )
    except (NativeLaunchError, NativeEvidenceError) as exc:
        typer.echo(f"HOLD: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    typer.echo(json.dumps(payload, indent=2))
    if payload.get("hold") or payload.get("mode") == "hold":
        raise typer.Exit(code=3)


osc7501_app = typer.Typer(
    help="Encode/decode official OSC 7501 sequences (no TTY writes).",
    no_args_is_help=True,
)
app.add_typer(osc7501_app, name="osc7501")


@osc7501_app.command("contract")
def osc7501_contract_command() -> None:
    """Print the portable OSC 7501 codec boundary as JSON."""
    typer.echo(json.dumps(osc7501_contract(), indent=2))


@osc7501_app.command("encode")
def osc7501_encode_command(
    app_name: Annotated[str, typer.Option("--app", help="Agent app label, e.g. cursor-agent.")],
    state: Annotated[str, typer.Option(help="One of idle, working, done, blocked, error, clear.")],
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Encode one OSC 7501 sequence. Does not write to a terminal."""
    try:
        sequence = encode_osc7501(app=app_name, state=state)
    except Osc7501Error as exc:
        typer.echo(f"HOLD: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    if json_output:
        typer.echo(
            json.dumps(
                {"schema_version": 1, "app": app_name, "state": state, "sequence": sequence},
                indent=2,
            )
        )
        return
    typer.echo(sequence, nl=False)


@osc7501_app.command("decode")
def osc7501_decode_command(
    text: Annotated[str, typer.Option(help="Exact OSC 7501 sequence to decode.")],
) -> None:
    """Decode one OSC 7501 sequence into app/state JSON."""
    try:
        payload = decode_osc7501(text)
    except Osc7501Error as exc:
        typer.echo(f"HOLD: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    typer.echo(json.dumps({"schema_version": 1, **payload}, indent=2))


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
    session: Annotated[str | None, typer.Option("--session", help=SESSION_HELP)] = None,
    read: Annotated[
        int,
        typer.Option("--read", help="Also show the last N redacted output lines per pane."),
    ] = 0,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """List live panes with exact cwd/worktree identity (read-only; never starts Herdr)."""
    try:
        selection, probe, _config = _cockpit_selection(session)
        snapshot = collect_panes(session=selection.name, read_lines=read)
    except AmbiguousSessionError as exc:
        typer.echo(f"AMBIGUOUS: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    snapshot["session"] = _session_payload(selection, probe)
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True))
        if snapshot["server"] != "running":
            raise typer.Exit(code=3)
        return
    if snapshot["server"] != "running":
        typer.echo("Herdr server: not running")
        typer.echo(f"Next: {start_server_hint(selection)}")
    else:
        typer.echo(f"Herdr server: running (session {selection.name or 'default'})")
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
    session: Annotated[str | None, typer.Option("--session", help=SESSION_HELP)] = None,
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
    family (compact configured display alias when available), one tab per
    task/provider session, exact worktree in the pane; exact v1.1 single-session
    workspaces are reused unchanged when present, and a family workspace is found
    by identity token even after its label changes.
    Observer panes never own, signal or control the external agent.
    """
    snapshot = None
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
        selection, _probe, config = _cockpit_selection(session)
        snapshot = sync_observers(
            observations,
            unresolved,
            explicit=explicit,
            explicit_homes={"codex": codex_home, "claude": claude_home, "opencode": opencode_db},
            session=selection.name,
            lines=lines,
            timeout=timeout,
            issue=issue,
            aliases=config.aliases,
            selection=selection,
        )
    except ExplicitEvidenceError as exc:
        typer.echo(f"UNRESOLVED: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except AmbiguousSessionError as exc:
        typer.echo(f"AMBIGUOUS: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        typer.echo(f"Herdr server: {snapshot['server']}")
        if snapshot.get("session"):
            named = snapshot["session"].get("name")
            typer.echo(f"Session: {named or 'default'} (via {snapshot['session'].get('source')})")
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


@cockpit_app.command("reconcile")
def reconcile_command(
    session: Annotated[str | None, typer.Option("--session", help=SESSION_HELP)] = None,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply",
            help="Actually rename identity-verified family workspaces to their configured "
            "display aliases (default: dry-run plan only).",
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Plan (dry-run) or apply compact display labels for family workspaces.

    Only identity-verified DevXKit family workspaces are renamed, and only when
    the target label is collision-free. Legacy observers, human workspaces and
    anything unverified are reported untouched; no tab, pane, process or server
    state is moved, closed or started.
    """
    try:
        selection, _probe, config = _cockpit_selection(session)
        payload = plan_reconcile(
            session=selection.name, config=config, apply=apply, selection=selection
        )
    except AmbiguousSessionError as exc:
        typer.echo(f"AMBIGUOUS: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload["session"] = _session_payload(selection, _probe)
    if json_output:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
        if payload["server"] != "running" or payload["refused"] or payload.get("failed"):
            raise typer.Exit(code=3)
        return
    if payload["server"] != "running":
        typer.echo("Herdr server: not running")
        typer.echo(f"Next: {start_server_hint(selection)}")
        raise typer.Exit(code=3)
    typer.echo(f"Reconciliation (apply={payload['apply']})")
    for entry in payload["candidates"]:
        typer.echo(
            f"{entry['action']}: {entry['workspace_id']} "
            f"'{entry['current_label']}' -> '{entry['desired_label']}'"
        )
    for entry in payload["refused"] + payload.get("failed", []):
        typer.echo(f"refused: {entry.get('workspace_id')} — {entry['reason']}")
    for entry in payload["unsupported_legacy"]:
        typer.echo(f"unsupported (untouched): {entry['workspace_id']} — {entry['note']}")
    untouched = payload["untouched"]
    for entry in untouched["unbound_aliases"]:
        typer.echo(f"unbound alias (untouched): {entry['alias']} — {entry['reason']}")
    typer.echo(
        f"Untouched: current={len(untouched['already_current'])} "
        f"no-workspace={len(untouched['no_workspace_yet'])} "
        f"other-family={len(untouched['other_family_workspaces'])}"
    )
    typer.echo(payload["note"])
    if payload["refused"] or payload.get("failed"):
        raise typer.Exit(code=3)


@cockpit_app.command("cleanup")
def cleanup_command(
    session: Annotated[str | None, typer.Option("--session", help=SESSION_HELP)] = None,
    pane: Annotated[
        str | None,
        typer.Option("--pane", help="Exact pane id of one DevXKit observer tab."),
    ] = None,
    key: Annotated[
        str | None,
        typer.Option("--key", help="Full 16-character observer key of one DevXKit observer."),
    ] = None,
    task_complete: Annotated[
        bool,
        typer.Option(
            "--verified-complete",
            help="Director asserts the task is verified complete (exit evidence, native "
            "gate, exact-head CI when applicable). Required for --apply.",
        ),
    ] = False,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply",
            help="Close the one verified owned idle observer tab after rechecking "
            "(default: dry-run plan only).",
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Plan (dry-run) or close one completed, owned, idle observer tab.

    Never touches real agents, human terminals, other tabs, whole workspaces or
    the server. Requires the exact owned observer identity, a single idle shell,
    and explicit director completion authorization. Unknown, busy, unverified,
    legacy and foreign targets are refused and reported. Native logs,
    checkpoints and CI evidence stay untouched.
    """
    try:
        selection, probe, _config = _cockpit_selection(session)
        payload = plan_observer_cleanup(
            pane_id=pane,
            observer_key=key,
            apply=apply,
            task_complete=task_complete,
            session=selection.name,
            selection=selection,
        )
    except AmbiguousSessionError as exc:
        typer.echo(f"AMBIGUOUS: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload["session"] = _session_payload(selection, probe)
    if json_output:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        if payload["server"] != "running":
            typer.echo("Herdr server: not running")
            typer.echo(f"Next: {start_server_hint(selection)}")
            raise typer.Exit(code=3)
        target = payload.get("target")
        if target:
            typer.echo(
                f"Target: pane={target['pane_id']} tab={target['tab_id']} "
                f"workspace={target['workspace_id']} key={target.get('observer_key')}"
            )
        for check in payload.get("checks", []):
            typer.echo(f"check {check['result']}: {check['name']} — {check['detail']}")
        typer.echo(f"Action: {payload['action']}")
        if payload.get("reason"):
            typer.echo(f"Reason: {payload['reason']}")
        if payload.get("note"):
            typer.echo(payload["note"])
    if payload["action"] not in ("would_close", "closed"):
        raise typer.Exit(code=3)


@cockpit_app.command("repair")
def repair_command(
    session: Annotated[str | None, typer.Option("--session", help=SESSION_HELP)] = None,
    workspace: Annotated[
        str | None,
        typer.Option("--workspace", help="Exact workspace id whose family token is missing."),
    ] = None,
    expect_cwd: Annotated[
        str | None,
        typer.Option(
            "--expect-cwd",
            help="Optional canonical checkout to cross-check against the pane-proven family.",
        ),
    ] = None,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply",
            help="Re-attach the token after re-verifying (default: dry-run plan only).",
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Plan (dry-run) or re-attach one lost family workspace token.

    Repair is conservative: the family must be proven by independent Git
    evidence (every pane cwd resolved through the Git common dir, all in
    agreement, at least one resolvable), a token mismatch is refused, and
    unknown ownership stays HOLD. A repaired token unblocks cleanup's
    token-verified ownership checks. No tab, pane, process or server state
    moves; native logs are untouched.
    """
    try:
        selection, probe, config = _cockpit_selection(session)
        payload = plan_workspace_repair(
            workspace_id=workspace,
            expect_cwd=expect_cwd,
            apply=apply,
            session=selection.name,
            aliases=config.aliases,
            selection=selection,
        )
    except AmbiguousSessionError as exc:
        typer.echo(f"AMBIGUOUS: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload["session"] = _session_payload(selection, probe)
    if json_output:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        if payload["server"] != "running":
            typer.echo("Herdr server: not running")
            typer.echo(f"Next: {start_server_hint(selection)}")
            raise typer.Exit(code=3)
        typer.echo(f"Workspace: {payload.get('workspace_id')}")
        for check in payload.get("checks", []):
            typer.echo(f"check {check['result']}: {check['name']} — {check['detail']}")
        typer.echo(f"Action: {payload['action']}")
        if payload.get("reason"):
            typer.echo(f"Reason: {payload['reason']}")
        if payload.get("note"):
            typer.echo(payload["note"])
    if payload["action"] not in ("would_repair", "repaired", "current"):
        raise typer.Exit(code=3)


@cockpit_app.command("retire")
def retire_command(
    session: Annotated[str | None, typer.Option("--session", help=SESSION_HELP)] = None,
    legacy_workspace: Annotated[
        str | None,
        typer.Option(
            "--legacy-workspace",
            help="Exact id of one legacy 'DXK observe …' workspace to retire.",
        ),
    ] = None,
    task_complete: Annotated[
        bool,
        typer.Option(
            "--verified-complete",
            help="Director asserts the task is verified complete (exit evidence, native "
            "gate, exact-head CI when applicable). Required for --apply.",
        ),
    ] = False,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply",
            help="Close the one verified completed legacy observer after rechecking "
            "(default: dry-run plan only).",
        ),
    ] = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Plan (dry-run) or retire one provably completed legacy observer workspace.

    Only a legacy single-tab, single-pane ``DXK observe`` workspace whose pane
    carries the native observer token matching the label key, with an idle
    shell and explicit director completion authorization, is retired. Unknown
    ownership, busy panes, human or family workspaces are HOLD — reported and
    refused, never deleted. Native logs, checkpoints and CI evidence are
    outside Herdr and untouched.
    """
    try:
        selection, probe, _config = _cockpit_selection(session)
        payload = plan_legacy_retirement(
            workspace_id=legacy_workspace,
            apply=apply,
            task_complete=task_complete,
            session=selection.name,
            selection=selection,
        )
    except AmbiguousSessionError as exc:
        typer.echo(f"AMBIGUOUS: {exc}", err=True)
        raise typer.Exit(code=3) from exc
    except HerdrDistributionError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    payload["session"] = _session_payload(selection, probe)
    if json_output:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        if payload["server"] != "running":
            typer.echo("Herdr server: not running")
            typer.echo(f"Next: {start_server_hint(selection)}")
            raise typer.Exit(code=3)
        target = payload.get("target")
        if target:
            typer.echo(
                f"Target: workspace={target['workspace_id']} tab={target['tab_id']} "
                f"pane={target['pane_id']} key={target.get('observer_key')}"
            )
        for check in payload.get("checks", []):
            typer.echo(f"check {check['result']}: {check['name']} — {check['detail']}")
        typer.echo(f"Action: {payload['action']}")
        if payload.get("reason"):
            typer.echo(f"Reason: {payload['reason']}")
        if payload.get("note"):
            typer.echo(payload["note"])
    if payload["action"] not in ("would_retire", "retired"):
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
