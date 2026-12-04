"""Explicit fixed worker execution and bounded safe evidence retrieval.

``run`` never sends an arbitrary remote shell line. The only executable
worker command is the existing exact-revision CI contract —
``devxkit ci run --expected-head SHA --json`` — built from the validated
profile path and a full SHA, shown verbatim by the dry run and executed only
with ``--confirm``. The result contract keeps a transport answer strictly
separate from a CI verdict: a successful transport exit proves nothing about
validation, unparseable output is ``unknown`` (never PASS, never FAIL), and
only a strictly validated CI receipt is ever reported as PASS: schema and
kind, a full-gate ``mode`` (legacy receipts without ``mode`` are full-gate
runs by construction; a ``selective`` receipt is always ``unknown``, never
PASS), ``head == expected_head == final_head``, equal initial/final tree that
also equals the independently probed tree, a valid config hash, a complete
bounded ordered step list with every step PASS and exit 0, a transport exit
of 0, untruncated output and a verified clean post-run checkout. A missing or
malformed field is ``unknown``, never PASS.

``evidence`` reuses ``devxkit ci status`` and validates its receipt with the
same strict rules; only a whitelist of sanitized fields (log digests, never raw
logs or arbitrary paths) is ever reported. Neither command claims, transfers or
takes over a worktree reservation: before executing, a fixed read-only
``devxkit route status --json`` on the target must show no active or unknown
reservation owner and no agent process in the checkout. This guard is
cooperative: it cannot stop a writer that starts after the check, and an
interrupted SSH session cannot promise a remote kill, so a timeout or
disconnect after launch is reported as an *unknown* execution outcome.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from . import probe as probe_mod
from . import transport
from .policy import WorkerProfile, declared_path_is_safe

RUN_SCHEMA_VERSION = 1
RUN_GENERATOR = "devxkit workers"
RUN_EFFECTS = (
    "executes only the fixed exact-revision CI command after a verified read-only "
    "probe and a read-only `devxkit route status` ownership check, or reuses "
    "devxkit ci status; writes only the remote CI evidence directory; never claims, "
    "transfers or takes over a worktree reservation, never signals a process and "
    "makes no model call"
)
PASS_BASIS = "validated_ci_receipt"
TRANSPORT_NOTE = (
    "a transport exit (even 0) is never treated as validation PASS; only a fully "
    "validated CI receipt at the expected HEAD can be PASS"
)
UNKNOWN_EXECUTION_NOTE = (
    "execution outcome unknown: the command may have started, may still be running "
    "or may have finished; ssh cannot promise a remote kill after a disconnect. "
    "Check `devxkit workers evidence` before any retry"
)
MAX_CI_STEPS = 64
MAX_REASONS = 10
MAX_REASON_CHARS = 160

_SHA_ANY = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STEP_STATUSES = ("pass", "fail", "timeout", "drift", "not_run", "skipped")
_RESULTS = ("pass", "fail", "timeout", "drift")
_MODES = ("full", "selective")
_LOG_FILE = re.compile(r"^step-\d{2,3}\.log$")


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


def route_status_remote_command(profile: WorkerProfile) -> str:
    path = transport.validate_template_path(profile.path)
    return f"cd {path} && devxkit route status --json"


def route_status_local_argv() -> list[str]:
    return [_resolve_devxkit(), "route", "status", "--json"]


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
        return {"outcome": "start_error", "detail": result.start_error, "launched": False}
    if result.timed_out:
        return {"outcome": "timeout", "detail": "exceeded the declared timeout", "launched": True}
    if profile.is_ssh and result.exit_code == transport.SSH_TRANSPORT_EXIT:
        return {
            "outcome": "transport_error",
            "detail": "ssh connection failed (BatchMode, strict host keys)",
            "launched": True,
        }
    return None


def _parse_json_output(
    result: transport.TransportResult,
) -> tuple[dict[str, Any] | None, str | None]:
    if result.truncated:
        return None, "output exceeded the bounded cap before valid JSON completed"
    try:
        payload = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "command output is not parseable JSON"
    if not isinstance(payload, dict):
        return None, "command output is not a JSON object"
    return payload, None


def _probe_budget(timeout: float) -> float:
    """Pre/post checks are bounded by their own probe budget, never by a long run timeout."""
    return min(timeout, transport.DEFAULT_PROBE_TIMEOUT_SECONDS)


# ------------------------------------------------------------ sanitizers


def _is_int(value: Any) -> bool:
    return type(value) is int  # bool is an int subclass and must not pass


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = "".join(c if c.isprintable() else "?" for c in value)[:MAX_REASON_CHARS]
    return cleaned or None


def _clean_reasons(value: Any) -> list[str]:
    items = value if isinstance(value, list) else []
    out = [t for t in (_clean_text(i) for i in items[:MAX_REASONS]) if t]
    return out or ["ci_refused"]


def _sha(value: Any, pattern: re.Pattern[str] = _SHA_ANY) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _safe_log(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    digest, size, name = value.get("sha256"), value.get("bytes"), value.get("file")
    if _sha(digest, _SHA256) is None or not _is_int(size) or size < 0:
        return None
    safe = {"bytes": size, "sha256": digest}
    if isinstance(name, str) and _LOG_FILE.fullmatch(name):
        safe["file"] = name
    return safe


def _steps_problem(steps: Any) -> str | None:
    if not isinstance(steps, list) or not steps:
        return "ci_steps_missing: a complete nonempty step list is required"
    if len(steps) > MAX_CI_STEPS:
        return "ci_steps_exceed_bound: cannot verify an oversized step list"
    for position, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or step.get("index") != position or not _is_int(position):
            return "ci_steps_malformed: indexes must be ordered 1..n"
        if not _is_int(step.get("index")) or step.get("status") not in _STEP_STATUSES:
            return "ci_steps_malformed: unknown step status"
        code = step.get("exit_code")
        if code is not None and not _is_int(code):
            return "ci_steps_malformed: exit_code must be an integer"
    return None


def _summary(parsed: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted, type-checked view of a receipt; nothing else is ever reported."""
    steps = parsed.get("steps")
    duration = parsed.get("duration_seconds")
    evidence_dir = parsed.get("evidence_dir")
    return {
        "result": parsed.get("result") if parsed.get("result") in _RESULTS else None,
        "state": parsed.get("state") if parsed.get("state") in ("running", "complete") else None,
        # Legacy receipts predate "mode" and are full-gate runs by construction.
        "mode": parsed.get("mode") if parsed.get("mode") in _MODES else None,
        "run_id": parsed["run_id"]
        if isinstance(parsed.get("run_id"), str) and transport.valid_run_id(parsed["run_id"])
        else None,
        "expected_head": _sha(parsed.get("expected_head")),
        "head": _sha(parsed.get("head")),
        "final_head": _sha(parsed.get("final_head")),
        "tree": _sha(parsed.get("tree")),
        "final_tree": _sha(parsed.get("final_tree")),
        "config_sha256": _sha(parsed.get("config_sha256"), _SHA256),
        "duration_seconds": duration
        if isinstance(duration, int | float) and not isinstance(duration, bool)
        else None,
        "evidence_dir": evidence_dir
        if isinstance(evidence_dir, str) and declared_path_is_safe(evidence_dir)
        else None,
        "steps": [
            {
                "index": step["index"],
                "status": step["status"],
                "exit_code": step["exit_code"] if _is_int(step.get("exit_code")) else None,
                "log": _safe_log(step.get("log")),
            }
            for step in (steps if isinstance(steps, list) else [])[:MAX_CI_STEPS]
            if isinstance(step, dict)
            and _is_int(step.get("index"))
            and step.get("status") in _STEP_STATUSES
        ],
    }


def evaluate_receipt(
    parsed: dict[str, Any], profile: WorkerProfile, expected_head: str, tree: str
) -> tuple[str, list[str], dict[str, Any]]:
    """Strictly judge one CI result document: ``(verdict, reasons, summary)``.

    ``verdict`` is ``pass`` only if every contract field is present, typed and
    consistent with the independently probed identity; ``failed`` for a
    well-formed non-pass or a positively contradicting HEAD/tree; ``unknown``
    for anything missing or malformed. Never reads the transport exit code.
    """
    summary = _summary(parsed)
    unknown: list[str] = []
    failed: list[str] = []
    if not _is_int(parsed.get("schema_version")) or parsed.get("schema_version") != 1:
        unknown.append("ci_schema_version_unsupported")
    if parsed.get("kind") != "local_ci_run":
        unknown.append("ci_kind_unexpected")
    mode = parsed.get("mode", "full")
    if mode == "composite":
        unknown.append("ci_composite_receipt_is_not_single_execution")
    elif mode not in _MODES:
        unknown.append("ci_mode_unrecognized")
    elif mode == "selective":
        # The fixed worker command runs the full contract; a selective receipt
        # is well-formed evidence of a *subset* run and proves nothing about
        # the full gate. It is unknown, never PASS and never a failure claim.
        unknown.append("ci_selective_receipt_is_not_full_gate")
    observation = parsed.get("observation")
    if isinstance(observation, dict) and (
        observation.get("execution") == "parallel" or observation.get("version") == 2
    ):
        # The worker transport is fixed to sequential execution.
        unknown.append("ci_parallel_receipt_is_not_fixed_worker_execution")
    if summary["run_id"] is None:
        unknown.append("ci_run_id_missing_or_malformed")
    if summary["state"] != "complete":
        unknown.append(f"ci_state_incomplete: {summary['state']}")
    if parsed.get("result") not in _RESULTS:
        unknown.append("ci_result_unrecognized")
    if summary["expected_head"] != expected_head or summary["head"] != expected_head:
        unknown.append("ci_expected_head_or_head_differs_from_requested_head")
    if parsed.get("worktree") != profile.path:
        unknown.append("ci_worktree_differs_from_declared_path")
    if summary["tree"] is None:
        unknown.append("ci_tree_missing_or_malformed")
    elif summary["tree"] != tree:
        failed.append("ci_tree_differs_from_probed_tree")
    problem = _steps_problem(parsed.get("steps"))
    if problem:
        unknown.append(problem)
    if unknown:
        return "unknown", unknown, summary
    result = parsed["result"]
    if result != "pass":
        return "failed", [f"ci_result: {result}"], summary
    # A claimed pass must carry the complete final identity and step evidence.
    if summary["final_head"] is None:
        unknown.append("ci_final_head_missing_or_malformed")
    elif summary["final_head"] != expected_head:
        failed.append("ci_final_head_differs_from_expected_head")
    if summary["final_tree"] is None:
        unknown.append("ci_final_tree_missing_or_malformed")
    elif summary["final_tree"] != summary["tree"]:
        failed.append("ci_final_tree_differs_from_initial_tree")
    if summary["config_sha256"] is None:
        unknown.append("ci_config_hash_missing_or_malformed")
    for step in parsed["steps"]:
        if (
            step["status"] != "pass"
            or step.get("exit_code") != 0
            or not _is_int(step.get("exit_code"))
        ):
            failed.append(f"ci_step_{step['index']}_not_pass_with_exit_zero")
        elif _safe_log(step.get("log")) is None:
            unknown.append(f"ci_step_{step['index']}_log_digest_missing_or_malformed")
    if unknown:
        return "unknown", unknown, summary
    if failed:
        return "failed", failed, summary
    return "pass", [], summary


# ------------------------------------------------------------- ownership


def ownership_guard(profile: WorkerProfile, timeout: float) -> dict[str, Any]:
    """Fixed read-only ``devxkit route status --json`` on the target checkout.

    ``clear`` only when the durable reservation record is absent or its owner
    process is proven gone *and* no agent process works in the checkout.
    Anything active or unreadable is ``refused`` / ``unknown``. This never
    claims, releases, hands off or takes over a reservation and never signals
    a process; it is a cooperative check, not a lock.
    """
    result = _execute(
        profile,
        route_status_remote_command(profile),
        route_status_local_argv(),
        timeout=timeout,
    )
    failure = _transport_outcome(result, profile)
    if failure is not None:
        return {
            "state": "unknown",
            "reasons": [f"ownership_unknown: route status {failure['outcome']}"],
        }
    parsed, problem = _parse_json_output(result)
    if parsed is None:
        return {"state": "unknown", "reasons": [f"ownership_unknown: route status {problem}"]}
    worktree = parsed.get("worktree")
    if not isinstance(worktree, dict) or worktree.get("path") != profile.path:
        return {"state": "unknown", "reasons": ["ownership_unknown: route status worktree differs"]}
    if parsed.get("problem") is not None:
        return {"state": "unknown", "reasons": ["ownership_unknown: reservation state unreadable"]}
    processes = parsed.get("agent_processes_in_worktree")
    if not isinstance(processes, list):
        return {"state": "unknown", "reasons": ["ownership_unknown: process evidence missing"]}
    if processes:
        return {
            "state": "refused",
            "reasons": [f"agent_process_in_worktree: {len(processes)} agent process(es) active"],
        }
    reservation = parsed.get("reservation")
    if reservation is None:
        return {"state": "clear", "reasons": [], "reservation": "none"}
    owner = parsed.get("owner_process")
    verdict = owner.get("verdict") if isinstance(owner, dict) else None
    if verdict == "gone":
        return {"state": "clear", "reasons": [], "reservation": "stale_owner_gone"}
    if verdict == "present":
        return {
            "state": "refused",
            "reasons": ["worktree_reserved: the recorded owner process is active"],
        }
    return {
        "state": "unknown",
        "reasons": ["ownership_unknown: recorded owner process state is not proven gone"],
    }


def verify_for_run(profile: WorkerProfile, expected_head: str, timeout: float) -> dict[str, Any]:
    """Read-only pre-execution verification: identity, exact HEAD, clean tree, ownership."""
    if not transport.full_sha(expected_head):
        raise WorkersRefusal(["expected_head_must_be_full_sha"])
    payload = probe_mod.probe(profile, _probe_budget(timeout))
    if not probe_mod.reachable(payload) or not probe_mod.verified(payload):
        return payload
    checkout = payload["checkout"]
    reasons: list[str] = []
    if checkout["head"] != expected_head:
        reasons.append("head_mismatch: checkout HEAD differs from --expected-head")
    if checkout["dirty"]:
        reasons.append("dirty_worktree: the CI contract refuses a dirty checkout")
    if reasons:
        checkout["verdict"] = "mismatch"
        checkout["reasons"] = reasons
        return payload
    payload["ownership"] = ownership_guard(profile, _probe_budget(timeout))
    return payload


def _hold(payload: dict[str, Any], outcome: str, reasons: list[str], **extra: Any) -> dict:
    return payload | {
        "action": "run",
        "outcome": outcome,
        "reasons": reasons,
        "note": TRANSPORT_NOTE,
        **extra,
    }


def run(
    profile: WorkerProfile,
    expected_head: str,
    *,
    confirm: bool,
    timeout: float,
) -> dict[str, Any]:
    """Dry run by default; execute the fixed CI contract only with --confirm."""
    payload = verify_for_run(profile, expected_head, timeout)
    if not probe_mod.reachable(payload):
        # A transport that cannot answer proves nothing: HOLD (unknown), never
        # a refusal that looks like a verified failure, never PASS.
        return _hold(
            payload, payload["probe"]["verdict"], list(payload["probe"]["reasons"]), executed=False
        )
    if not probe_mod.verified(payload):
        reasons = list((payload.get("checkout") or {}).get("reasons") or [])
        return payload | {"action": "run", "executed": False, "refused": reasons}
    ownership = payload["ownership"]
    if ownership["state"] == "refused":
        return payload | {"action": "run", "executed": False, "refused": ownership["reasons"]}
    if ownership["state"] != "clear":
        return _hold(payload, "unknown", list(ownership["reasons"]), executed=False)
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
    pre_tree = payload["checkout"]["tree"]
    result = _execute(
        profile,
        ci_run_remote_command(profile, expected_head),
        ci_run_local_argv(expected_head),
        timeout=timeout,
    )
    failure = _transport_outcome(result, profile)
    if failure is not None:
        if not failure["launched"]:
            return _hold(
                payload,
                failure["outcome"],
                [f"{failure['outcome']}: {failure['detail']}"],
                executed=False,
            )
        # The command may have started: never claim "not executed".
        return _hold(
            payload,
            failure["outcome"],
            [f"{failure['outcome']}: {failure['detail']}", UNKNOWN_EXECUTION_NOTE],
            executed=None,
            execution_outcome="unknown",
        )
    base = {
        "transport_result": {
            "exit_code": result.exit_code,
            "duration_seconds": result.duration_seconds,
            "output_truncated": result.truncated,
        }
    }
    parsed, problem = _parse_json_output(result)
    if parsed is None:
        return _hold(payload, "unknown", [problem or "unparseable"], executed=True, **base)
    if parsed.get("result") == "refused":
        # A refusal receipt means the CI contract itself ran nothing.
        reasons = _clean_reasons(parsed.get("reasons"))
        return payload | {
            "action": "run",
            "executed": True,
            "dry_run": False,
            "outcome": "refused",
            "reasons": reasons,
            "note": TRANSPORT_NOTE,
            **base,
        }
    verdict, reasons, summary = evaluate_receipt(parsed, profile, expected_head, pre_tree)
    head_after: str | None = None
    if verdict == "pass" and (result.exit_code != 0 or result.truncated):
        verdict = "unknown"
        reasons = ["transport_exit_not_zero_for_a_claimed_pass"]
    if verdict == "pass":
        after = probe_mod.probe(profile, _probe_budget(timeout))
        after_checkout = after.get("checkout") or {}
        head_after = after_checkout.get("head")
        if not probe_mod.reachable(after) or not after_checkout:
            verdict = "unknown"
            reasons = ["post_run_state_unverified: transport lost after the run"]
        elif not probe_mod.verified(after):
            verdict = "post_run_drift"
            reasons = [
                "post_run_checkout_not_verified_clean: "
                + "; ".join(after_checkout.get("reasons") or ["unreadable"])
            ]
        elif head_after != expected_head or after_checkout.get("tree") != pre_tree:
            verdict = "post_run_drift"
            reasons = ["head or tree moved after the run"]
        elif after_checkout.get("dirty"):
            verdict = "post_run_drift"
            reasons = ["checkout is dirty after the run"]
    outcome = "failed" if verdict == "failed" else verdict
    return payload | {
        "action": "run",
        "executed": True,
        "dry_run": False,
        "outcome": outcome,
        "basis": PASS_BASIS,
        "ci": summary,
        "reasons": reasons,
        "head_after_run": head_after,
        "note": TRANSPORT_NOTE,
        **base,
    }


def evidence(
    profile: WorkerProfile,
    run_id: str | None,
    *,
    timeout: float,
) -> dict[str, Any]:
    """Bounded safe evidence retrieval: whitelisted fields and log digests only."""
    if run_id is not None and not transport.valid_run_id(run_id):
        raise WorkersRefusal(["invalid_run_id: bounded identifier characters only"])
    pre = probe_mod.probe(profile, _probe_budget(timeout))
    if not probe_mod.reachable(pre):
        return pre | {"action": "evidence", "outcome": pre["probe"]["verdict"], "found": False}
    if not probe_mod.verified(pre):
        return pre | {
            "action": "evidence",
            "outcome": "refused",
            "found": False,
            "reasons": list((pre.get("checkout") or {}).get("reasons") or []),
        }
    result = _execute(
        profile,
        ci_status_remote_command(profile, run_id),
        ci_status_local_argv(run_id),
        timeout=_probe_budget(timeout),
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
    base = {
        "action": "evidence",
        "transport_result": {
            "exit_code": result.exit_code,
            "duration_seconds": result.duration_seconds,
            "output_truncated": result.truncated,
        },
        "note": "evidence carries sanitized log digests only; raw logs stay on the target host",
    }
    if (
        not _is_int(parsed.get("schema_version"))
        or parsed.get("schema_version") != 1
        or parsed.get("kind") != "local_ci_status"
        or not isinstance(parsed.get("found"), bool)
    ):
        return (
            pre
            | base
            | {
                "outcome": "unknown",
                "found": False,
                "reasons": ["ci_status_schema_unrecognized"],
            }
        )
    if not parsed["found"]:
        return (
            pre
            | base
            | {
                "outcome": "retrieved",
                "found": False,
                "verified_pass_at_current_head": False,
                "status_problem": _clean_text(parsed.get("problem")),
                "evidence": None,
                "reasons": [],
            }
        )
    raw_evidence = parsed.get("evidence")
    if not isinstance(raw_evidence, dict):
        return (
            pre
            | base
            | {
                "outcome": "unknown",
                "found": True,
                "reasons": ["ci_status_evidence_missing"],
            }
        )
    checkout = pre["checkout"]
    verdict, reasons, summary = evaluate_receipt(
        raw_evidence, profile, checkout["head"], checkout["tree"]
    )
    if verdict == "pass" and (
        parsed.get("matches_current_head") is not True
        or parsed.get("current_head") != checkout["head"]
        or parsed.get("current_dirty") is not False
        or (run_id is not None and summary["run_id"] != run_id)
    ):
        verdict, reasons = "failed", ["evidence_does_not_match_the_current_checkout"]
    if verdict == "unknown":
        return (
            pre
            | base
            | {
                "outcome": "unknown",
                "found": True,
                "evidence": summary,
                "reasons": reasons,
            }
        )
    return (
        pre
        | base
        | {
            "outcome": "retrieved",
            "found": True,
            "verified_pass_at_current_head": verdict == "pass",
            "status_problem": None,
            "evidence": summary,
            "reasons": reasons,
        }
    )
