"""Read-only, allowlisted projection of private local CI receipts."""

from __future__ import annotations

import heapq
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from . import parallel, recovery, runner, telemetry

DEFAULT_HISTORY = 20
MAX_HISTORY = 100
SCAN_WINDOW = 200
_STATES = (
    "running",
    "pass",
    "fail",
    "timeout",
    "drift",
    "not_run",
    "skipped",
    "reused",
    "cancelled",
)
_RESULTS = ("incomplete", "pass", "fail", "timeout", "drift", "covered", "cancelled")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}")
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9/._-]{0,254}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UTC = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:\+00:00|Z)"
)


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _seconds(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1e12:
        return float(value)
    return None


def _timestamp(value: object) -> str | None:
    if isinstance(value, str) and _UTC.fullmatch(value):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return value.replace("+00:00", "Z")
    return None


def _match(pattern: re.Pattern[str], value: object) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _log_reference(path: Path, index: int, entry: dict) -> str | None:
    name = f"step-{index:02d}.log"
    if _mapping(entry.get("log")).get("file") != name:
        return None
    try:
        info = (path / name).lstat()
    except OSError:
        return None
    if (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and not info.st_mode & 0o077
    ):
        return f"{path.name}/{name}"
    return None


def _step(
    entry: dict,
    index: int,
    config: str,
    run_observation: dict,
    run_state: str,
    path: Path,
    node: parallel.Node | None,
) -> dict[str, Any]:
    observation = _mapping(entry.get("observation")) if run_observation else {}
    status = entry["status"]
    duration = _seconds(entry.get("duration_seconds"))
    exit_code = entry.get("exit_code")
    child = "unknown"
    if status == "running":
        child = telemetry.process_state(observation.get("child"))
        if run_state == "interrupted" and child != "live":
            status = "interrupted"
        elif run_state != "live" and child != "live":
            status = "unknown"
    phase = observation.get("phase")
    if status == "fail" and phase == "launching":
        duration = 0.0
    log_kind = run_observation.get("log_kind")
    source = _mapping(entry.get("provenance")) if status == "reused" else {}
    return {
        "id": f"{config}:{index}",
        "index": index,
        "step_id": node.id if node else None,
        "needs": list(node.needs) if node else None,
        "group": node.group if node else None,
        "resources": list(node.resources) if node else None,
        "wait_reason": (
            observation["wait_reason"]
            if node
            and status == "not_run"
            and observation.get("wait_reason") in ("dependency", "resource", "slot")
            else None
        ),
        "state": status,
        "process_state": child,
        "exit_code": exit_code if type(exit_code) is int and -255 <= exit_code <= 255 else None,
        "log_ref": _log_reference(path, index, entry),
        "phase": phase
        if status == "running" and phase in ("launching", "launched", "stopping")
        else None,
        "started_at": _timestamp(observation.get("started_at")),
        "finished_at": _timestamp(observation.get("finished_at")),
        "elapsed_seconds": (
            telemetry.elapsed(observation.get("started_ns"))
            if child == "live" or (status == "running" and run_state == "live")
            else None
        ),
        "executed_seconds": duration
        if status in ("pass", "fail", "timeout", "drift", "cancelled")
        else None,
        "reused_seconds": _seconds(observation.get("reused_seconds"))
        if status == "reused"
        else None,
        "source_run_id": _match(recovery.RUN_ID, source.get("run_id")),
        "log_kind": (
            log_kind
            if (isinstance(entry.get("log"), dict) or status == "running")
            and log_kind in ("child_output", "recovery_summary")
            else None
        ),
        **{
            key: _seconds(observation.get(key)) if node else None
            for key in ("dependency_wait_seconds", "resource_wait_seconds", "slot_wait_seconds")
        },
    }


def _project(path: Path, ws: runner.Workspace) -> tuple[dict, tuple | None]:
    runner._require_private(path)
    raw, _ = recovery.read_file(path / "result.json", private=True, limit=recovery.MAX_RECEIPT)
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid receipt")
    mode = data.get("mode", "full")
    state, result = data.get("state"), data.get("result")
    head = _match(runner._FULL_SHA, data.get("head"))
    config = _match(_SHA256, data.get("config_sha256"))
    started_at = _timestamp(data.get("started_at"))
    finished_at = _timestamp(data.get("finished_at"))
    entries = data.get("steps")
    if (
        type(data.get("schema_version")) is not int
        or data["schema_version"] != runner.CI_SCHEMA_VERSION
        or data.get("generator") != runner.CI_GENERATOR
        or data.get("scope") != "local"
        or data.get("run_id") != path.name
        or data.get("worktree") != str(ws.root)
        or mode not in ("full", "selective", "composite")
        or data.get("kind") != (runner.CI_COMPOSITE_KIND if mode == "composite" else "local_ci_run")
        or head is None
        or data.get("expected_head") != head
        or config is None
        or started_at is None
        or state not in ("running", "complete")
        or result not in _RESULTS
        or (state == "running" and (result in ("pass", "covered") or finished_at is not None))
        or (state == "complete" and (result == "incomplete" or finished_at is None))
        or not isinstance(entries, list)
        or not 1 <= len(entries) <= 1000
        or any(
            not isinstance(entry, dict)
            or type(entry.get("index")) is not int
            or entry["index"] != i
            or entry.get("status") not in _STATES
            or (state == "complete" and entry["status"] == "running")
            for i, entry in enumerate(entries, 1)
        )
    ):
        raise ValueError("invalid receipt")
    observation = _mapping(data.get("observation"))
    version = observation.get("version")
    graph = None
    if type(version) is int and version == 2:
        if observation.get("execution") != "parallel" or mode != "full":
            raise ValueError("invalid parallel receipt")
        graph = parallel.parse(observation.get("graph"), len(entries))
    elif type(version) is not int or version != 1:
        observation = {}
    process = (
        telemetry.process_state(observation.get("runner")) if state == "running" else "unknown"
    )
    run_state = (
        "complete"
        if state == "complete"
        else {"live": "live", "stale": "interrupted", "unknown": "unknown"}[process]
    )
    steps = [
        _step(entry, i, config, observation, run_state, path, graph.steps[i - 1] if graph else None)
        for i, entry in enumerate(entries, 1)
    ]
    executed = [
        s["executed_seconds"]
        for s in steps
        if s["state"] in ("pass", "fail", "timeout", "cancelled")
        or (s["state"] == "drift" and s["executed_seconds"] is not None)
    ]
    reused = [s["reused_seconds"] for s in steps if s["state"] == "reused"]
    wall = _seconds(data.get("duration_seconds")) if state == "complete" else None
    view = {
        "run_id": path.name,
        "project": _match(_PROJECT, data.get("project")),
        "branch": _match(_BRANCH, data.get("branch")),
        "agent": None,
        "receipt_ref": f"{path.name}/result.json",
        "head": head,
        "matches_current_head": head == ws.head and data.get("tree") == ws.tree,
        "mode": mode,
        "execution": "parallel" if graph else "sequential",
        "cleanup": (
            observation["cleanup"]
            if graph
            and state == "complete"
            and observation.get("cleanup") in ("verified", "unknown")
            else None
        ),
        "limits": (
            {
                "max_parallel": graph.max_parallel,
                "groups": graph.groups,
                "resources": graph.resources,
            }
            if graph
            else None
        ),
        "state": run_state,
        "result": result,
        "started_at": started_at,
        "finished_at": finished_at,
        "wall_seconds": wall,
        "elapsed_seconds": telemetry.elapsed(observation.get("started_ns"))
        if process == "live"
        else None,
        "executed_step_seconds": (
            _seconds(observation.get("executed_step_seconds"))
            if graph and state == "complete"
            else round(sum(executed), 3)
            if None not in executed
            else None
        ),
        "reused_step_seconds": round(sum(reused), 3) if None not in reused else None,
        "dag_critical_path_seconds": (
            _seconds(observation.get("dag_critical_path_seconds"))
            if graph and state == "complete" and result == "pass"
            else None
        ),
        "observed_critical_path_seconds": None,
        "steps": steps,
    }
    # Compare like-for-like successful full executions. Other modes preserve
    # their timing evidence but cannot supply a full-run baseline.
    runtime = _match(_SHA256, observation.get("runtime_scope"))
    timeout = _seconds(data.get("timeout_seconds_per_step"))
    key = None
    if (
        state == "complete"
        and result == "pass"
        and mode == "full"
        and (graph is None or view["cleanup"] == "verified")
        and runtime is not None
        and timeout is not None
        and wall is not None
        and data.get("final_head") == head
        and data.get("final_tree") == data.get("tree")
        and runner._FULL_SHA.fullmatch(str(data.get("tree", "")))
        and observation.get("log_kind") in ("child_output", "recovery_summary")
        and all(
            s["state"] == "pass"
            and s["executed_seconds"] is not None
            and type(entry.get("exit_code")) is int
            and entry["exit_code"] == 0
            for s, entry in zip(steps, entries, strict=True)
        )
    ):
        key = (config, runtime, timeout, len(steps), observation.get("log_kind"), view["execution"])
    return view, key


def _performance(
    history: list[tuple[dict, tuple | None]], wall_budget: float | None, step_budget: float | None
) -> dict:
    current, key = history[0] if history else (None, None)
    baseline = next(
        (view for view, candidate in history[1:] if key is not None and key == candidate), None
    )
    metrics = {}
    regressions = []
    for metric, budget in (("wall_seconds", wall_budget), ("executed_step_seconds", step_budget)):
        observed = current[metric] if current else None
        previous = baseline[metric] if baseline else None
        delta = (
            round(observed - previous, 3) if observed is not None and previous is not None else None
        )
        metrics[metric] = {
            "observed": observed,
            "baseline": previous,
            "delta": delta,
            "budget": budget,
        }
        if delta is not None and delta > 0:
            regressions.append(
                {"type": "baseline_increase", "metric": metric, "excess_seconds": delta}
            )
        if key is not None and budget is not None and observed is not None and observed > budget:
            regressions.append(
                {
                    "type": "budget_exceeded",
                    "metric": metric,
                    "excess_seconds": round(observed - budget, 3),
                }
            )
    return {
        "run_id": current["run_id"] if current else None,
        "baseline_run_id": baseline["run_id"] if baseline else None,
        "comparison": "comparable"
        if baseline
        else "no_comparable_baseline"
        if key
        else "ineligible",
        "metrics": metrics,
        "regressions": regressions,
    }


def observe(
    ws: runner.Workspace,
    evidence_base: Path | None,
    limit: int,
    wall_budget: float | None,
    step_budget: float | None,
) -> dict:
    base = (evidence_base or runner.default_evidence_base()).expanduser().absolute()
    directory = base / runner.repo_key(ws.root)
    problems: dict[str, int] = {}
    history: list[tuple[dict, tuple | None]] = []
    scanned = 0
    truncated = False
    try:
        resolved = base.resolve()
        if resolved != base or resolved.is_relative_to(ws.root):
            raise ValueError("unsafe evidence location")
        runner._require_private(base)
        runner._require_private(directory)
        candidates = heapq.nlargest(
            SCAN_WINDOW + 1,
            (child for child in directory.iterdir() if recovery.RUN_ID.fullmatch(child.name)),
            key=lambda child: child.name,
        )
        truncated = len(candidates) > SCAN_WINDOW
        for path in candidates[:SCAN_WINDOW]:
            scanned += 1
            try:
                history.append(_project(path, ws))
            except (OSError, ValueError, RecursionError, runner.CiRefusal):
                problems["unusable_receipt"] = problems.get("unusable_receipt", 0) + 1
    except FileNotFoundError:
        pass
    except (OSError, RuntimeError, ValueError):
        problems["unusable_evidence_directory"] = 1

    # A filename has second precision. The receipt refines ordering within
    # the scan window. A run ID supplies a deterministic tie break.
    history.sort(
        key=lambda row: (
            datetime.fromisoformat(row[0]["started_at"].replace("Z", "+00:00")),
            row[0]["run_id"],
        ),
        reverse=True,
    )
    view = [row for row, _ in history]
    return {
        "schema_version": 2,
        "kind": "local_ci_observation",
        "scope": "local",
        "current_head": ws.head,
        "worktree_id": runner.repo_key(ws.root),
        "current": view[0] if view else None,
        "active": [
            row
            for row in view
            if row["state"] == "live" or any(s["process_state"] == "live" for s in row["steps"])
        ],
        "history": view[:limit],
        "history_truncated": truncated or len(view) > limit,
        "receipts_scanned": scanned,
        "scan_truncated": truncated,
        "problems": problems,
        "performance": _performance(history, wall_budget, step_budget),
        "hosted": {"job_duration_seconds": None, "billed_minutes": None, "cost": None},
    }
