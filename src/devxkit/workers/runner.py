"""Explicit fixed worker execution and bounded safe evidence retrieval.

``run`` never sends an arbitrary remote shell line. The only executable
worker command is the existing exact-revision CI contract —
``devxkit ci run --expected-head SHA --json`` — built from the validated
profile path and a full SHA, shown verbatim by the dry run and executed only
with ``--confirm``. The result contract keeps a transport answer strictly
separate from a CI verdict: a successful transport exit proves nothing about
validation, unparseable output is ``unknown`` (never PASS, never FAIL), and
only a parsed, complete CI PASS whose ``final_head`` equals the expected
HEAD is ever reported as PASS.

``evidence`` reuses ``devxkit ci status``, whose output carries log digests,
never raw logs. Neither command claims, transfers or takes over a worktree
reservation: ownership stays with ``devxkit route`` on the host that owns the
checkout, and no takeover happens without a proven stop there.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from . import probe as probe_mod
from . import transport
from .policy import WorkerProfile

RUN_SCHEMA_VERSION = 1
RUN_GENERATOR = "devxkit workers"
RUN_EFFECTS = (
    "executes only the fixed exact-revision CI command after a verified read-only "
    "probe, or reuses devxkit ci status; writes only the remote CI evidence "
    "directory; never claims, transfers or takes over a worktree reservation, "
    "never signals a process and makes no model call"
)
PASS_BASIS = "parsed_ci_result_json"
TRANSPORT_NOTE = (
    "a transport exit (even 0) is never treated as validation PASS; only the "
    "parsed CI result at the expected HEAD can be PASS"
)
MAX_CI_STEPS = 64


class WorkersRefusal(RuntimeError):
    """Operation refused with explicit reason codes; nothing was executed."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def _resolve_devxkit() -> str:
    found = shutil.which("devxkit")
    if found is None:
        raise WorkersRefusal(["devxkit_not_resolved: devxkit must be on PATH on the target host"])
    return found


def ci_run_remote_command(profile: WorkerProfile, expected_head: str) -> str:
    """The one fixed remote execution template (ssh transport only)."""
    path = transport.validate_template_path(profile.path)
    return f"cd {path} && devxkit ci run --expected-head {expected_head} --json"


def ci_run_local_argv(expected_head: str) -> list[str]:
    """Same fixed command over the local transport, as argv with no shell."""
    return [_resolve_devxkit(), "ci", "run", "--expected-head", expected_head, "--json"]


def ci_status_remote_command(profile: WorkerProfile, run_id: str | None) -> str:
    path = transport.validate_template_path(profile.path)
    suffix = f" --run-id {run_id}" if run_id else ""
    return f"cd {path} && devxkit ci status{suffix} --json"


def ci_status_local_argv(run_id: str | None) -> list[str]:
    argv = [_resolve_devxkit(), "ci", "status"]
    if run_id:
        argv += ["--run-id", run_id]
    return [*argv, "--json"]


def _execute(
    profile: WorkerProfile, remote_command: str, local_argv: list[str], *, timeout: float
) -> transport.TransportResult:
    if profile.is_ssh:
        if profile.host is None:  # unreachable via validated policy; fail closed
            raise transport.TransportStartError("ssh profile without a declared alias")
        return transport.run_ssh(profile.host, remote_command, timeout=timeout)
    return transport.run_local(local_argv, cwd=Path(profile.path), timeout=timeout)


def _transport_outcome(result: transport.TransportResult, profile: WorkerProfile) -> dict | None:
    """Classify a transport-level failure; None means the command actually ran."""
    if result.start_error is not None:
        return {"outcome": "start_error", "detail": result.start_error}
    if result.timed_out:
        return {"outcome": "timeout", "detail": "exceeded the bounded timeout"}
    if profile.is_ssh and result.exit_code == transport.SSH_TRANSPORT_EXIT:
        return {
            "outcome": "transport_error",
            "detail": "ssh connection failed (BatchMode, strict host keys)",
        }
    return None


def _parse_json_output(
    result: transport.TransportResult,
) -> tuple[dict[str, Any] | None, str | None]:
    if result.truncated:
        return None, "output exceeded the bounded cap before valid JSON completed"
    try:
        payload = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "command output is not parseable JSON"
    if not isinstance(payload, dict):
        return None, "command output is not a JSON object"
    return payload, None


def verify_for_run(
    profile: WorkerProfile, expected_head: str, timeout: float, caller_root: Path | None
) -> dict[str, Any]:
    """Read-only pre-execution verification: probe, exact HEAD, clean tree."""
    if not transport.full_sha(expected_head):
        raise WorkersRefusal(["expected_head_must_be_full_sha"])
    payload = probe_mod.probe(profile, timeout, caller_root=caller_root)
    if not probe_mod.reachable(payload):
        return payload
    checkout = payload["checkout"]
    if not probe_mod.verified(payload):
        return payload
    reasons: list[str] = []
    if checkout["head"] != expected_head:
        reasons.append("head_mismatch: checkout HEAD differs from --expected-head")
    if checkout["dirty"]:
        reasons.append("dirty_worktree: the CI contract refuses a dirty checkout")
    if reasons:
        checkout["verdict"] = "mismatch"
        checkout["reasons"] = reasons
    return payload


def run(
    profile: WorkerProfile,
    expected_head: str,
    *,
    confirm: bool,
    timeout: float,
    caller_root: Path | None,
) -> dict[str, Any]:
    """Dry run by default; execute the fixed CI contract only with --confirm."""
    payload = verify_for_run(profile, expected_head, timeout, caller_root)
    if not probe_mod.reachable(payload):
        # A transport that cannot answer proves nothing: HOLD (unknown), never
        # a refusal that looks like a verified failure, never PASS.
        return payload | {
            "action": "run",
            "executed": False,
            "outcome": payload["probe"]["verdict"],
            "reasons": list(payload["probe"]["reasons"]),
            "note": TRANSPORT_NOTE,
        }
    if not probe_mod.verified(payload):
        reasons = list((payload.get("checkout") or {}).get("reasons") or [])
        return payload | {"action": "run", "executed": False, "refused": reasons}
    would_execute = (
        ci_run_remote_command(profile, expected_head)
        if profile.is_ssh
        else ci_run_local_argv(expected_head)
    )
    if not confirm:
        return payload | {
            "action": "run",
            "executed": False,
            "dry_run": True,
            "would_execute": would_execute,
            "confirmation": "re-run with --confirm to execute this exact fixed command",
        }
    result = _execute(
        profile,
        ci_run_remote_command(profile, expected_head),
        ci_run_local_argv(expected_head),
        timeout=timeout,
    )
    failure = _transport_outcome(result, profile)
    if failure is not None:
        return payload | {
            "action": "run",
            "executed": False,
            "outcome": failure["outcome"],
            "reasons": [f"{failure['outcome']}: {failure['detail']}"],
            "note": TRANSPORT_NOTE,
        }
    parsed, problem = _parse_json_output(result)
    if parsed is None:
        return payload | {
            "action": "run",
            "executed": True,
            "outcome": "unknown",
            "reasons": [problem],
            "note": TRANSPORT_NOTE,
        }
    ci_result = parsed.get("result")
    reasons: list[str] = []
    if ci_result == "refused":
        reasons = [str(r) for r in (parsed.get("reasons") or ["ci_refused"])]
    else:
        if parsed.get("state") != "complete":
            reasons.append(f"ci_state_incomplete: {parsed.get('state')}")
        if ci_result != "pass":
            reasons.append(f"ci_result: {ci_result}")
        if parsed.get("final_head") != expected_head:
            reasons.append("ci_final_head_differs_from_expected_head")
    outcome = "refused" if ci_result == "refused" else ("pass" if not reasons else "failed")
    # The one allowed PASS: parsed, complete, at the expected HEAD. Never the
    # transport exit code, never an unparseable answer, never silence.
    after = probe_mod.probe(profile, timeout, caller_root=caller_root)
    head_after = (after.get("checkout") or {}).get("head")
    if outcome == "pass" and head_after != expected_head:
        outcome = "post_run_head_drift"
        reasons.append("head moved after the run")
    return payload | {
        "action": "run",
        "executed": True,
        "dry_run": False,
        "outcome": outcome,
        "basis": PASS_BASIS,
        "ci": {
            "result": ci_result,
            "state": parsed.get("state"),
            "run_id": parsed.get("run_id"),
            "expected_head": parsed.get("expected_head"),
            "final_head": parsed.get("final_head"),
            "config_sha256": parsed.get("config_sha256"),
            "duration_seconds": parsed.get("duration_seconds"),
            "evidence_dir": parsed.get("evidence_dir"),
            "steps": [
                {
                    "index": s.get("index"),
                    "status": s.get("status"),
                    "exit_code": s.get("exit_code"),
                }
                for s in (parsed.get("steps") or [])[:MAX_CI_STEPS]
                if isinstance(s, dict)
            ],
        },
        "reasons": reasons,
        "head_after_run": head_after,
        "transport_result": {
            "exit_code": result.exit_code,
            "duration_seconds": result.duration_seconds,
            "output_truncated": result.truncated,
        },
        "note": TRANSPORT_NOTE,
    }


def evidence(
    profile: WorkerProfile,
    run_id: str | None,
    *,
    timeout: float,
    caller_root: Path | None,
) -> dict[str, Any]:
    """Bounded safe evidence retrieval: log digests only, never raw logs."""
    if run_id is not None and not transport.valid_run_id(run_id):
        raise WorkersRefusal(["invalid_run_id: bounded identifier characters only"])
    pre = probe_mod.probe(profile, timeout, caller_root=caller_root)
    if not probe_mod.reachable(pre):
        return pre | {
            "action": "evidence",
            "outcome": pre["probe"]["verdict"],
            "found": False,
        }
    result = _execute(
        profile,
        ci_status_remote_command(profile, run_id),
        ci_status_local_argv(run_id),
        timeout=timeout,
    )
    failure = _transport_outcome(result, profile)
    if failure is not None:
        return pre | {
            "action": "evidence",
            "outcome": failure["outcome"],
            "found": False,
            "reasons": [f"{failure['outcome']}: {failure['detail']}"],
            "note": TRANSPORT_NOTE,
        }
    parsed, problem = _parse_json_output(result)
    if parsed is None:
        return pre | {
            "action": "evidence",
            "outcome": "unknown",
            "found": False,
            "reasons": [problem],
            "note": TRANSPORT_NOTE,
        }
    evidence_payload = parsed.get("evidence") if isinstance(parsed.get("evidence"), dict) else None
    found = bool(parsed.get("found"))
    verified_pass = bool(
        found
        and evidence_payload
        and evidence_payload.get("state") == "complete"
        and evidence_payload.get("result") == "pass"
        and parsed.get("matches_current_head") is True
    )
    return pre | {
        "action": "evidence",
        "outcome": "retrieved",
        "found": found,
        "verified_pass_at_current_head": verified_pass,
        "status_problem": parsed.get("problem"),
        "evidence": evidence_payload,
        "transport_result": {
            "exit_code": result.exit_code,
            "duration_seconds": result.duration_seconds,
            "output_truncated": result.truncated,
        },
        "note": "evidence carries log digests only; raw logs stay on the target host",
    }
