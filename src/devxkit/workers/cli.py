"""``devxkit workers``: explicit allowlisted local/SSH worker profiles.

Read-only plan/status/evidence and one fixed, confirmed execution command.
No discovery, no scanning, no daemon, no listener, no automatic launch and
no secret distribution. Exit codes: ``0`` verified ok (for ``run``: a
validated CI receipt PASS at the expected HEAD), ``1`` explicit refusal or verified non-PASS,
``3`` unknown (transport error, timeout, unparseable answer; nothing
claimed), ``2`` usage error.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from devxkit.output import JSON_OUTPUT_OPTION, echo_json

from . import probe as probe_mod
from . import runner, transport
from .policy import WorkersPolicyError, load_policy
from .transport import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    DEFAULT_RUN_TIMEOUT_SECONDS,
    MAX_PROBE_TIMEOUT_SECONDS,
    MAX_RUN_TIMEOUT_SECONDS,
)

app = typer.Typer(
    help="Explicit local/SSH worker profiles; probes read-only, execution fixed and confirmed.",
    no_args_is_help=True,
)

EXIT_REFUSED = 1
EXIT_HOLD = 3

ProfilesOption = Annotated[
    Path | None,
    typer.Option("--profiles", help="TOML with [devxkit.workers] (default: ./.project.toml)."),
]
ProfileOption = Annotated[
    str, typer.Option("--profile", help="Exact declared profile name; there is no default.")
]
ExpectedHeadOption = Annotated[
    str, typer.Option("--expected-head", help="Full 40-hex SHA the checkout must be on.")
]
ConfirmOption = Annotated[
    bool, typer.Option("--confirm", help="Execute the fixed command. Default is a dry run.")
]


def _profiles(path: Path | None) -> Any:
    try:
        return load_policy((path or Path.cwd() / ".project.toml").expanduser())
    except WorkersPolicyError as error:
        typer.echo(json.dumps({"outcome": "refused", "reasons": [f"profiles: {error}"]}), err=True)
        raise typer.Exit(code=EXIT_REFUSED) from None


def _named(policy: Any, name: str) -> Any:
    profile = policy.by_name(name)
    if profile is None:
        typer.echo(
            json.dumps(
                {
                    "outcome": "refused",
                    "reasons": [f"unknown_profile: {name}"],
                    "declared": [p.name for p in policy.profiles],
                }
            ),
            err=True,
        )
        raise typer.Exit(code=EXIT_REFUSED) from None
    return profile


def _emit_refusal(reasons: list[str], as_json: bool) -> None:
    if as_json:
        echo_json(
            {
                "schema_version": runner.RUN_SCHEMA_VERSION,
                "generator": runner.RUN_GENERATOR,
                "outcome": "refused",
                "executed": False,
                "reasons": reasons,
            }
        )
    else:
        typer.echo("devxkit workers: REFUSED (nothing was executed)")
        for reason in reasons:
            typer.echo(f"  - {reason}")
    raise typer.Exit(code=EXIT_REFUSED)


def _exit_for(outcome: str) -> int:
    """PASS only from a parsed CI result; transport/unknown are HOLD, never PASS."""
    return {
        "pass": 0,
        "retrieved": 0,
        "refused": EXIT_REFUSED,
        "failed": EXIT_REFUSED,
        "post_run_drift": EXIT_REFUSED,
    }.get(outcome, EXIT_HOLD)


def _emit(payload: dict, as_json: bool) -> None:
    """Render one result payload; exit-code decisions stay in the commands."""
    if as_json:
        echo_json(payload)
        return
    action = payload.get("action", "status")
    probe = payload.get("probe") or {}
    checkout = payload.get("checkout") or {}
    typer.echo(
        f"devxkit workers {action}: {payload.get('profile')} "
        f"[{payload.get('transport')}] probe={probe.get('verdict')}"
    )
    if payload.get("outcome"):
        typer.echo(f"  outcome: {payload['outcome']}")
    if payload.get("executed") is False and payload.get("dry_run"):
        typer.echo(f"  would execute: {payload.get('would_execute')}")
        typer.echo(f"  confirmation: {payload.get('confirmation')}")
    if checkout.get("head"):
        typer.echo(
            f"  checkout: {checkout.get('verdict')} head={checkout['head'][:12]} "
            f"dirty={checkout.get('dirty')}"
        )
    if payload.get("outcome") == "pass":
        ci = payload.get("ci") or {}
        typer.echo(f"  CI PASS: run {ci.get('run_id')} at expected HEAD ({ci.get('final_head')})")
        typer.echo(f"  basis: {payload.get('basis')}")
    for reason in payload.get("refused") or []:
        typer.echo(f"  refused: {reason}")
    for reason in payload.get("reasons") or []:
        typer.echo(f"  - {reason}")
    effects = runner.RUN_EFFECTS if action in ("run", "evidence") else probe_mod.PROBE_EFFECTS
    typer.echo(f"  effects: {effects}")


@app.command("plan")
def plan_command(
    profiles: ProfilesOption = None,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """List declared profiles and the exact fixed commands each may use (read-only)."""
    policy = _profiles(profiles)
    payload = {
        "schema_version": runner.RUN_SCHEMA_VERSION,
        "generator": "devxkit workers plan",
        "read_only": True,
        "launched": False,
        "profiles": [
            {
                "name": p.name,
                "transport": p.transport,
                "host": p.host,
                "path": p.path,
                "repo": p.repo,
                "fixed_probe": (
                    "git --no-optional-locks -C <path> rev-parse|log|symbolic-ref|status|remote"
                ),
                "fixed_ownership_check": (
                    f"cd {p.path} && devxkit route status --json"
                    if p.is_ssh
                    else "devxkit route status --json (argv, cwd=<path>)"
                ),
                "fixed_run": (
                    f"cd {p.path} && devxkit ci run --expected-head SHA --json"
                    if p.is_ssh
                    else "devxkit ci run --expected-head SHA --json (argv, cwd=<path>)"
                ),
                "fixed_evidence": (
                    f"cd {p.path} && devxkit ci status --json"
                    if p.is_ssh
                    else "devxkit ci status --json (argv, cwd=<path>)"
                ),
            }
            for p in policy.profiles
        ],
        "note": "a plan is a listing of declared allowlisted profiles; it launches nothing",
    }
    if json_output:
        echo_json(payload)
        return
    typer.echo(f"devxkit workers plan: {len(policy.profiles)} declared profile(s)")
    for p in policy.profiles:
        where = f"{p.host}:{p.path}" if p.is_ssh else p.path
        typer.echo(f"  {p.name}: {p.transport} {where}")
    typer.echo(payload["note"])


@app.command("status")
def status_command(
    profile: ProfileOption,
    expected_head: Annotated[
        str | None,
        typer.Option("--expected-head", help="Full SHA to compare with the probed HEAD."),
    ] = None,
    profiles: ProfilesOption = None,
    timeout: Annotated[
        float,
        typer.Option(
            "--timeout", min=1, max=MAX_PROBE_TIMEOUT_SECONDS, help="Bounded probe timeout."
        ),
    ] = DEFAULT_PROBE_TIMEOUT_SECONDS,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Probe one declared profile: transport health plus exact checkout identity (read-only)."""
    if expected_head is not None and not transport.full_sha(expected_head):
        _emit_refusal(["expected_head_must_be_full_sha"], json_output)
    named = _named(_profiles(profiles), profile)
    payload = probe_mod.probe(named, timeout)
    if expected_head is not None:
        checkout = payload.get("checkout") or {}
        head = checkout.get("head")
        payload["expected_head"] = expected_head
        payload["head_matches"] = head == expected_head if head else None
        if checkout.get("verdict") == "verified" and head != expected_head:
            checkout["verdict"] = "mismatch"
            checkout["reasons"] = ["head_mismatch: checkout HEAD differs from --expected-head"]
    _emit(payload, json_output)
    verdict = payload["probe"]["verdict"]
    if verdict != "reachable":
        raise typer.Exit(code=EXIT_HOLD)
    if (payload.get("checkout") or {}).get("verdict") != "verified":
        raise typer.Exit(code=EXIT_REFUSED)


@app.command("run")
def run_command(
    profile: ProfileOption,
    expected_head: ExpectedHeadOption,
    profiles: ProfilesOption = None,
    timeout: Annotated[
        float,
        typer.Option("--timeout", min=1, max=MAX_RUN_TIMEOUT_SECONDS, help="Bounded run timeout."),
    ] = DEFAULT_RUN_TIMEOUT_SECONDS,
    confirm: ConfirmOption = False,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Run the fixed exact-revision CI contract on one profile (dry run by default).

    Refuses (exit 1, nothing executed) unless the probe first verifies the
    exact checkout at --expected-head with a clean tree. Exit 0 only for a
    fully validated CI PASS at the expected HEAD; transport failures and
    unverifiable receipts exit 3 (unknown).
    """
    named = _named(_profiles(profiles), profile)
    try:
        payload = runner.run(
            named,
            expected_head,
            confirm=confirm,
            timeout=timeout,
        )
    except runner.WorkersRefusal as error:
        _emit_refusal(error.reasons, json_output)
        return
    payload |= {"schema_version": runner.RUN_SCHEMA_VERSION, "generator": "devxkit workers run"}
    _emit(payload, json_output)
    if payload.get("outcome") is None:
        # Dry run ok, or a refusal recorded before any execution.
        if payload.get("refused"):
            raise typer.Exit(code=EXIT_REFUSED)
        return
    raise typer.Exit(code=_exit_for(payload["outcome"]))


@app.command("evidence")
def evidence_command(
    profile: ProfileOption,
    run_id: Annotated[
        str | None, typer.Option("--run-id", help="Specific run (default latest).")
    ] = None,
    profiles: ProfilesOption = None,
    timeout: Annotated[
        float,
        typer.Option(
            "--timeout", min=1, max=MAX_PROBE_TIMEOUT_SECONDS, help="Bounded retrieval timeout."
        ),
    ] = DEFAULT_PROBE_TIMEOUT_SECONDS,
    json_output: JSON_OUTPUT_OPTION = False,
) -> None:
    """Retrieve the latest CI evidence for one profile (read-only; log digests only)."""
    named = _named(_profiles(profiles), profile)
    try:
        payload = runner.evidence(named, run_id, timeout=timeout)
    except runner.WorkersRefusal as error:
        _emit_refusal(error.reasons, json_output)
        return
    payload |= {
        "schema_version": runner.RUN_SCHEMA_VERSION,
        "generator": "devxkit workers evidence",
    }
    _emit(payload, json_output)
    outcome = payload.get("outcome")
    if outcome == "retrieved":
        if payload.get("verified_pass_at_current_head"):
            return
        raise typer.Exit(code=EXIT_REFUSED)
    raise typer.Exit(code=_exit_for(outcome or "unknown"))
