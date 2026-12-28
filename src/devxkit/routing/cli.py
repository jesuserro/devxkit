"""``devxkit route``: evidence-driven route plan, status and explicit claim/handoff."""

from __future__ import annotations

import json
import re
import shutil
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer

from devxkit.agent import usage_quota, usage_quota_axi
from devxkit.agent.observability import ProcFS
from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from . import procs, reservation
from .policy import COMPLEXITIES, CURSOR_ACP, PROVIDERS, PolicyError, RoutingPolicy, load_policy
from .selection import (
    ACP_MODEL,
    ACP_MODEL_LABEL,
    ACP_TOOLS,
    CLI_COMMAND,
    PLAN_SCHEMA_VERSION,
    select_route,
)

app = typer.Typer(
    help="Evidence-driven route plan and explicit worktree ownership; launches nothing.",
    no_args_is_help=True,
)

MAX_QUOTA_FILE_BYTES = 1024 * 1024
EXIT_REFUSED = 1
EXIT_HOLD = 3
PLAN_CLAIM = (
    "A route plan is a pure selection from declared policy and observed evidence. It "
    "launches nothing, creates no reservation and is not a claim of task success."
)
LAUNCH_NEXT = "start the chosen worker explicitly, then `devxkit route claim --pid PID --confirm`"
ACP_LAUNCH_NEXT = (
    "DXK launches nothing. Operator uses native acpx in the exact worktree, then claims "
    "only if ProcFS proves the live claimant; otherwise HOLD"
)
SELECTION_VS_OWNERSHIP = (
    "selection ranks a declared candidate; it grants no ownership: the worktree is owned "
    "only by an explicit `devxkit route claim` reservation for a verified live worker"
)
ACP_AGENT_COMMAND = "wsk-cursor-agent acp --trust"


def _acp_operator_next(worktree: Path, selected: dict[str, Any]) -> dict[str, Any]:
    """Bounded operator metadata. Constants only; never a shell command to run."""
    return {
        "transport": CURSOR_ACP,
        "launched": False,
        "worktree": str(worktree),
        "preflight": "devxkit agent preflight --local-only --json",
        "launcher_check": "wsk-cursor-agent --check must PASS before launch",
        "path_lookup_is_identity": False,
        "agent_command": ACP_AGENT_COMMAND,
        "model": ACP_MODEL_LABEL,
        "acp_model": ACP_MODEL,
        "session_new": "native acpx sessions new in the exact worktree",
        "session_status": "read native acpx status and the actual agentCommand",
        "prompt": "native acpx prompt",
        "status": "native acpx status",
        "close": "native acpx sessions close",
        "wait_receipt": "devxkit event wait-receipt",
        "receipt_ledger": "same worker-receipts ledger",
        "herdr_native_status": "not claimed",
        "billing": selected["billing"],
        "cost_authorized": True,
        "fallback": None,
        "ownership": (
            "HOLD unless ProcFS proves the live claimant; ACP session JSON is not process identity"
        ),
    }


WorktreeOption = Annotated[
    Path | None, typer.Option("--worktree", help="Exact worktree root (default: cwd).")
]
PolicyOption = Annotated[
    Path | None,
    typer.Option("--policy", help="TOML with [devxkit.routing] (default: ./.project.toml)."),
]
StateOption = Annotated[
    Path | None,
    typer.Option("--state-dir", help="Private reservation base (default: XDG state dir)."),
]
ConfirmOption = Annotated[
    bool, typer.Option("--confirm", help="Write the reservation. Default is a dry run.")
]
ExpectedHeadOption = Annotated[
    str | None, typer.Option("--expected-head", help="Full 40-hex HEAD the checkout must be on.")
]


def _procfs() -> ProcFS:
    return ProcFS()


def _worktree(path: Path | None) -> Path:
    return (path or Path.cwd()).expanduser()


def _policy(policy: Path | None, worktree: Path) -> RoutingPolicy:
    try:
        return load_policy(policy.expanduser() if policy else worktree / ".project.toml")
    except PolicyError as error:
        typer.echo(json.dumps({"outcome": "refused", "reasons": [f"policy: {error}"]}), err=True)
        raise typer.Exit(code=EXIT_REFUSED) from None


def _emit(payload: dict[str, Any], json_output: bool) -> None:
    if json_output:
        echo_json(payload)
        return
    typer.echo(f"{payload.get('action', 'route')}: {payload.get('outcome')}")
    for key in ("reasons", "dry_run", "wrote"):
        if key in payload:
            typer.echo(f"  {key}: {payload[key]}")
    typer.echo(json.dumps(payload.get("detail") or {}, indent=2, sort_keys=True))


def _refused(action: str, refusal: reservation.Refusal, json_output: bool) -> None:
    payload = {
        "schema_version": reservation.RESERVATION_SCHEMA_VERSION,
        "action": action,
        "outcome": "hold" if refusal.hold else "refused",
        "wrote": False,
        "reasons": refusal.reasons,
        "detail": refusal.detail,
    }
    _emit(payload, json_output)
    raise typer.Exit(code=EXIT_HOLD if refusal.hold else EXIT_REFUSED)


def _observed_rejections(
    policy: RoutingPolicy, task: int | None, observations: list[str]
) -> list[dict[str, Any]]:
    """Validate operator evidence before probing quota or ranking any candidate."""
    if not observations:
        return []
    if task is None:
        raise typer.BadParameter("--resource-exhausted requires --task")
    pairs = {(c.provider, c.model) for c in policy.candidates}
    now = datetime.now(UTC)
    evidence = []
    for raw in observations:
        fields = raw.split(",")
        if len(fields) != 5:
            raise typer.BadParameter("expected provider,model,attempt,observed_at,until")
        provider, model, attempt, observed_at, until = fields
        if (provider, model) not in pairs:
            raise typer.BadParameter("rejection must match a declared provider/model")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", attempt):
            raise typer.BadParameter("invalid rejection attempt identifier")
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        try:
            observed = datetime.strptime(observed_at, fmt).replace(tzinfo=UTC)
            deadline = datetime.strptime(until, fmt).replace(tzinfo=UTC)
        except ValueError:
            raise typer.BadParameter("expected UTC timestamps YYYY-MM-DDTHH:MM:SSZ") from None
        if (
            observed.strftime(fmt) != observed_at
            or deadline.strftime(fmt) != until
            or observed > now
            or deadline <= observed
        ):
            raise typer.BadParameter(
                "expected canonical UTC times with observed_at <= now and until > observed_at"
            )
        evidence.append(
            {
                "task": task,
                "provider": provider,
                "model": model,
                "attempt": attempt,
                "reason": "resource_exhausted",
                "observed_at": observed_at,
                "until": until,
                "active": now < deadline,
            }
        )
    return evidence


def _reevaluate_reset_epochs(quota: dict[str, Any], now: float) -> dict[str, Any]:
    """Re-check a saved window's freshness at read time; old windows never stay fresh.

    A snapshot marked ``fresh`` was fresh when it was taken. At read time the
    same window is fresh only while its reset epoch is a valid time still in
    the future; a passed epoch means the window has reset since, and a
    malformed epoch cannot prove anything.
    """
    for window in quota.get("windows") or []:
        if not isinstance(window, dict) or window.get("freshness") != "fresh":
            continue
        resets = window.get("resets_at_epoch")
        valid = (
            isinstance(resets, int)
            and not isinstance(resets, bool)
            and 0 < resets <= usage_quota._MAX_EPOCH
        )
        if not valid:
            window["freshness"] = "unknown"
        elif resets <= now:
            window["freshness"] = "stale"
    return quota


def _check_quota_axi_observed(quota: dict[str, Any], now: float, stale_after: int) -> dict:
    """An opt-in quota-axi entry is judged by its own ``observed_at``.

    A reused quota-axi reading can be older than the inventory's
    ``generated_at``; a missing, malformed, future or stale ``observed_at``
    makes that entry unknown. Other sources are unchanged.
    """
    if quota.get("source") != usage_quota_axi.SOURCE:
        return quota
    observed = quota.get("observed_at")
    stamp = None
    if isinstance(observed, str):
        try:
            stamp = datetime.strptime(observed, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            stamp = None
    reason = None
    if stamp is None:
        reason = "quota-axi observed_at missing or malformed"
    elif stamp.timestamp() > now + usage_quota_axi.FUTURE_TOLERANCE_SECONDS:
        reason = "quota-axi observed_at is in the future"
    elif now - stamp.timestamp() > stale_after:
        reason = "quota-axi observed_at is older than --stale-after"
    if reason is None:
        return quota
    return {"status": "unknown", "source": quota["source"], "reason": reason, "windows": []}


def _read_quota_file(path: Path, stale_after: int) -> dict[str, dict[str, Any] | None]:
    """Load a saved quota inventory, or reject the file with an explicit usage error.

    Malformed data and future ``generated_at`` timestamps are rejected rather
    than trusted; a missing or invalid timestamp keeps every provider unknown.
    """
    try:
        info = path.lstat()
    except OSError as error:
        raise typer.BadParameter(
            f"cannot read quota file: {error.strerror or type(error).__name__}"
        ) from None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_QUOTA_FILE_BYTES:
        raise typer.BadParameter("quota file must be a regular file under 1 MiB")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise typer.BadParameter("quota file is not readable JSON") from None
    if not isinstance(payload, dict):
        raise typer.BadParameter("quota file must contain a JSON object")
    providers = payload.get("providers")
    if not isinstance(providers, list):
        raise typer.BadParameter("quota file has no providers list")
    generated_at = payload.get("generated_at")
    age: float | None = None
    if isinstance(generated_at, str):
        try:
            stamp = datetime.strptime(generated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            stamp = None
        if stamp is not None:
            age = time.time() - stamp.timestamp()
            if age < 0:
                raise typer.BadParameter(
                    "quota snapshot generated_at is in the future; refusing the file"
                )
    if age is None:
        age = float("inf")
    now = time.time()
    out: dict[str, dict[str, Any] | None] = {}
    for index, entry in enumerate(providers):
        if not isinstance(entry, dict):
            raise typer.BadParameter(f"providers[{index}] must be an object")
        provider = entry.get("provider")
        if not isinstance(provider, str) or not provider:
            raise typer.BadParameter(f"providers[{index}].provider must be a non-empty string")
        quota = entry.get("quota")
        if not isinstance(quota, dict):
            raise typer.BadParameter(f"providers[{index}].quota must be an object")
        if quota.get("windows") is not None and not isinstance(quota.get("windows"), list):
            raise typer.BadParameter(f"providers[{index}].quota.windows must be a list")
        if age > stale_after:
            quota = {
                "status": "unknown",
                "reason": "quota file is older than --stale-after or has no generated_at",
                "windows": [],
            }
        else:
            quota = _check_quota_axi_observed(quota, now, stale_after)
            quota = _reevaluate_reset_epochs(quota, now)
        out[provider] = quota
    return out


@app.command("plan")
def plan_command(
    task: Annotated[int | None, typer.Option("--task", min=1, help="Task for this plan.")] = None,
    resource_exhausted: Annotated[
        list[str] | None,
        typer.Option(
            "--resource-exhausted",
            help="For --task: provider,model,attempt,observed_at,until (UTC, repeatable).",
        ),
    ] = None,
    complexity: Annotated[
        str, typer.Option("--complexity", help="Task complexity: low, medium or high.")
    ] = "medium",
    capability: Annotated[
        list[str] | None, typer.Option("--capability", help="Required capability (repeatable).")
    ] = None,
    worktree: WorktreeOption = None,
    policy: PolicyOption = None,
    state_dir: StateOption = None,
    claude_log: Annotated[
        Path | None, typer.Option("--claude-log", help="Explicit Claude stream-json log.")
    ] = None,
    quota_file: Annotated[
        Path | None,
        typer.Option(
            "--quota-file", help="Saved `agent usage quota --json` (bounded, age-checked)."
        ),
    ] = None,
    timeout: Annotated[
        float, typer.Option("--timeout", min=1, max=usage_quota.MAX_TIMEOUT_SECONDS)
    ] = usage_quota.DEFAULT_TIMEOUT_SECONDS,
    stale_after: Annotated[
        int, typer.Option("--stale-after", min=1)
    ] = usage_quota.DEFAULT_STALE_AFTER_SECONDS,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Rank declared providers/models from installed-CLI and quota evidence (read-only)."""
    if complexity not in COMPLEXITIES:
        raise typer.BadParameter(f"complexity must be one of: {', '.join(COMPLEXITIES)}")
    root = _worktree(worktree)
    declared = _policy(policy, root)
    rejections = _observed_rejections(declared, task, resource_exhausted or [])
    providers = tuple(p for p in PROVIDERS if any(c.provider == p for c in declared.candidates))
    cli_evidence = {}
    for provider in providers:
        found = shutil.which(CLI_COMMAND[provider])
        cli_evidence[provider] = {"installed": found is not None, "path": found}
    acp_declared = any(candidate.transport == CURSOR_ACP for candidate in declared.candidates)
    transport_tools: dict[str, str | None] = {}
    tools_view: dict[str, bool] | None = None
    if acp_declared:
        tools_view = {}
        for name in ACP_TOOLS:
            found = shutil.which(name)
            transport_tools[name] = found
            tools_view[name] = found is not None
    quota: dict[str, dict[str, Any] | None]
    if quota_file is not None:
        quota = _read_quota_file(quota_file, stale_after)
        quota_source = "saved inventory file"
    else:
        inventory = usage_quota.build_inventory(
            providers=providers,
            claude_log=claude_log,
            timeout=timeout,
            stale_after=stale_after,
            root=None,
        )
        quota = {entry["provider"]: entry["quota"] for entry in inventory["providers"]}
        quota_source = "usage_quota native probes (no model turn, no credential read)"
    capabilities = frozenset(capability or [])
    cli_view = {p: {"installed": v["installed"]} for p, v in cli_evidence.items()}
    plan = select_route(
        declared,
        complexity=complexity,
        capabilities=capabilities,
        cli=cli_view,
        quota=quota,
        tools=tools_view,
        rejected={(r["provider"], r["model"]) for r in rejections if r["active"]},
    )
    # Selection and ownership stay separate, and the plan never recommends
    # launching against evidence it cannot verify: a live reservation, an
    # unreadable process table, another agent already in the worktree, or no
    # qualifying candidate each mean "do not launch".
    procfs = _procfs()
    blockers: list[str] = []
    if not procfs.available():
        blockers.append("process_evidence_unknown")
    ownership: dict[str, Any]
    worktree_path = root
    try:
        wt = reservation.worktree_identity(root)
        worktree_path = Path(wt["path"])
        base = state_dir or reservation.default_state_base()
        existing = reservation.read_reservation(base, wt["key"])
        ownership = {
            "worktree_reserved": existing is not None,
            "reservation": reservation._summary(existing) if existing else None,
        }
        if existing is not None:
            blockers.append("worktree_already_reserved")
        elif procfs.available() and procs.agent_processes_in(procfs, wt["path"]):
            blockers.append("agent_process_present")
    except reservation.Refusal as refusal:
        ownership = {"unavailable": refusal.reasons}
        blockers.append("ownership_unknown")
    if plan["selected"] is None:
        blockers.append("no_route")
    launch_plan = {
        "launched": False,
        "reservation_created": False,
        "recommendation": "do_not_launch" if blockers else "launch",
        "reasons": blockers,
        "selection_vs_ownership": SELECTION_VS_OWNERSHIP,
        "next": f"do not launch: {', '.join(blockers)}" if blockers else LAUNCH_NEXT,
    }
    selected = plan["selected"]
    if not blockers and isinstance(selected, dict) and selected.get("transport") == CURSOR_ACP:
        launch_plan["next"] = ACP_LAUNCH_NEXT
    payload = {
        "schema_version": PLAN_SCHEMA_VERSION,
        "generator": "devxkit route plan",
        "read_only": True,
        "claim": PLAN_CLAIM,
        "quota_source": quota_source,
        "cli": {p: v["path"] for p, v in cli_evidence.items()},
        "launch_plan": launch_plan,
        "ownership": ownership,
        **plan,
    }
    if task is not None:
        payload["task"] = task
    if rejections:
        payload["observed_rejections"] = rejections
    if acp_declared:
        payload["transport_tools"] = transport_tools
    if not blockers and isinstance(selected, dict) and selected.get("transport") == CURSOR_ACP:
        payload["operator_next"] = _acp_operator_next(worktree_path, selected)
    if json_output:
        echo_json(payload)
    else:
        typer.echo(f"Route plan (read-only): complexity={complexity}")
        for r in rejections:
            status = "active" if r["active"] else "expired"
            typer.echo(
                f"  task {task} {r['provider']}/{r['model']} attempt {r['attempt']}: "
                f"resource_exhausted at {r['observed_at']} until {r['until']} ({status})"
            )
        selected = plan["selected"]
        typer.echo(
            (
                f"  selected: {selected['provider']}/{selected['model']} [{selected['tier']}]"
                + (f" transport={selected['transport']}" if selected.get("transport") else "")
            )
            if selected
            else "  selected: none (no fallback)"
        )
        for entry in plan["ranked"]:
            typer.echo(
                f"  rank {entry['rank']}: {entry['provider']}/{entry['model']} {entry['tier']}"
            )
        for entry in plan["excluded"]:
            typer.echo(
                f"  excluded {entry['provider']}/{entry['model']}: {', '.join(entry['reasons'])}"
            )
        typer.echo(
            f"  launch: {launch_plan['recommendation']}"
            f"{' (' + ', '.join(blockers) + ')' if blockers else ''}"
        )
    if plan["selected"] is None:
        raise typer.Exit(code=EXIT_REFUSED)


@app.command("status")
def status_command(
    worktree: WorktreeOption = None,
    state_dir: StateOption = None,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Show the durable reservation/handoff record and current process evidence (read-only)."""
    try:
        payload = reservation.status(
            _worktree(worktree), state_dir or reservation.default_state_base(), _procfs()
        )
    except reservation.Refusal as refusal:
        _refused("status", refusal, json_output)
        return
    if json_output:
        echo_json(payload)
        return
    held = payload["reservation"]
    typer.echo(f"Worktree {payload['worktree']['path']} @ {payload['worktree']['head'][:12]}")
    if held is None:
        typer.echo("  no reservation recorded")
    else:
        typer.echo(
            f"  owner {held['worker']} ({held['provider']}/{held['model']}) task #{held['task']} "
            f"process {payload['owner_process']['verdict']}:{payload['owner_process']['kind']}"
        )


@app.command("claim")
def claim_command(
    task: Annotated[int, typer.Option("--task", min=1, help="Task (issue) number.")],
    worker: Annotated[str, typer.Option("--worker", help="Worker identity.")],
    provider: Annotated[str, typer.Option("--provider", help="codex|claude|opencode|cursor.")],
    model: Annotated[str, typer.Option("--model", help="Model declared in the policy.")],
    pid: Annotated[int, typer.Option("--pid", min=2, help="Already-running worker process.")],
    expected_head: ExpectedHeadOption = None,
    worktree: WorktreeOption = None,
    policy: PolicyOption = None,
    state_dir: StateOption = None,
    confirm: ConfirmOption = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Reserve the worktree for one verified live worker process (dry run by default)."""
    root = _worktree(worktree)
    try:
        payload = reservation.claim(
            root,
            state_dir or reservation.default_state_base(),
            _policy(policy, root),
            _procfs(),
            task=task,
            worker=worker,
            provider=provider,
            model=model,
            pid=pid,
            expected_head=expected_head,
            confirm=confirm,
        )
    except reservation.Refusal as refusal:
        _refused("claim", refusal, json_output)
        return
    _emit(payload, json_output)


@app.command("handoff")
def handoff_command(
    to_worker: Annotated[str, typer.Option("--to-worker")],
    to_provider: Annotated[str, typer.Option("--to-provider")],
    to_model: Annotated[str, typer.Option("--to-model")],
    to_pid: Annotated[int, typer.Option("--to-pid", min=2)],
    expected_head: ExpectedHeadOption = None,
    allow_dirty: Annotated[
        bool,
        typer.Option("--allow-dirty", help="Hand over a dirty worktree, preserving its evidence."),
    ] = False,
    previous_receipt: Annotated[
        Path | None,
        typer.Option("--previous-receipt", help="Self-report receipt; recorded, never authority."),
    ] = None,
    worktree: WorktreeOption = None,
    policy: PolicyOption = None,
    state_dir: StateOption = None,
    confirm: ConfirmOption = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Transfer the reservation after the previous writer is proven gone (dry run by default)."""
    root = _worktree(worktree)
    try:
        payload = reservation.handoff(
            root,
            state_dir or reservation.default_state_base(),
            _policy(policy, root),
            _procfs(),
            to_worker=to_worker,
            to_provider=to_provider,
            to_model=to_model,
            to_pid=to_pid,
            expected_head=expected_head,
            allow_dirty=allow_dirty,
            previous_receipt=previous_receipt,
            confirm=confirm,
        )
    except reservation.Refusal as refusal:
        _refused("handoff", refusal, json_output)
        return
    _emit(payload, json_output)
