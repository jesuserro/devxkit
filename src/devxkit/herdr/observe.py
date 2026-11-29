"""Bounded, non-owning Herdr views of externally launched agents.

Only Codex currently exposes enough native evidence to bind a live process to a
session without guessing: the exact ``pid:starttime`` process identity and an
open rollout file with matching device/inode.  The observer is an ordinary
Herdr shell pane running DevXKit's redacted tail; it never adopts or controls the
external process.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..agent.observability import (
    MAX_LINES,
    Proc,
    ProcFS,
    attach_live,
    codex_sessions_root,
    discover,
    repo_info,
    same_project,
    scan_sessions,
)
from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps
from .panes import SESSION_NAME_RE, _json_or_none

MAX_OBSERVE_TIMEOUT = 3600
OBSERVER_LABEL_PREFIX = "DXK observe"


@dataclass(frozen=True, slots=True)
class Observation:
    agent: str
    pid: int
    starttime_ticks: int
    identity: str
    state: str
    cwd: str
    repo_root: str
    worktree: bool
    session_ref: str
    evidence: str
    observer_key: str


@dataclass(frozen=True, slots=True)
class UnresolvedAgent:
    agent: str
    identity: str
    state: str
    cwd: str | None
    reason: str


def discover_observations(
    *,
    cwd: str | None = None,
    all_projects: bool = False,
    procfs: ProcFS | None = None,
    codex_home: str | None = None,
) -> tuple[list[Observation], list[UnresolvedAgent]]:
    """Discover only process/session bindings supported by native evidence."""
    if all_projects and cwd is not None:
        raise HerdrDistributionError("--all conflicts with --cwd")
    scope = None if all_projects else os.path.realpath(cwd or Path.cwd())
    scope_repo = repo_info(scope) if scope is not None else None
    if scope is not None and not Path(scope).is_dir():
        raise HerdrDistributionError("observation cwd must be an existing directory")

    effective_procfs = procfs or ProcFS()
    processes = discover(effective_procfs)
    sessions = scan_sessions(codex_sessions_root(codex_home))
    attach_live(sessions, effective_procfs, os.path.realpath(codex_sessions_root(codex_home)))

    observations: list[Observation] = []
    unresolved: list[UnresolvedAgent] = []
    for process in sorted(processes, key=lambda item: (item.agent, item.pid, item.starttime)):
        if scope is not None and not same_project(process.cwd, scope, scope_repo):
            continue
        info = repo_info(process.cwd)
        if process.cwd is None or info is None:
            unresolved.append(_unresolved(process, "exact repository/worktree cwd is unavailable"))
            continue
        if process.agent != "codex":
            unresolved.append(_unresolved(process, _unsupported_reason(process.agent)))
            continue
        if process.state != "RUNNING":
            unresolved.append(
                _unresolved(process, "process presence is known but live state is unknown")
            )
            continue

        bound = [session for session in sessions if process in session.live]
        if len(bound) != 1:
            reason = (
                "no exact open-rollout binding; session mapping is unknown"
                if not bound
                else "several open rollout files match this process; session mapping is ambiguous"
            )
            unresolved.append(_unresolved(process, reason))
            continue
        native = bound[0]
        if native.cwd is None or os.path.realpath(native.cwd) != os.path.realpath(process.cwd):
            unresolved.append(
                _unresolved(process, "process cwd and native session cwd do not match exactly")
            )
            continue

        key_material = json.dumps(
            {
                "agent": process.agent,
                "identity": process.identity,
                "cwd": os.path.realpath(process.cwd),
                "session": native.session_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        observations.append(
            Observation(
                agent="codex",
                pid=process.pid,
                starttime_ticks=process.starttime,
                identity=process.identity,
                state=process.state,
                cwd=os.path.realpath(process.cwd),
                repo_root=info.root,
                worktree=info.worktree,
                session_ref=native.session_id,
                evidence="pid+starttime and exact open rollout inode/device",
                observer_key=hashlib.sha256(key_material).hexdigest()[:16],
            )
        )
    return observations, unresolved


def sync_observers(
    observations: list[Observation],
    unresolved: list[UnresolvedAgent],
    *,
    session: str | None = None,
    lines: int = 80,
    timeout: int = 600,
    deps: HerdrDeps | None = None,
    command_prefix: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Create or reuse bounded observer panes; never start a Herdr server."""
    if session is not None and not SESSION_NAME_RE.match(session):
        raise HerdrDistributionError("invalid Herdr session name")
    if not 1 <= lines <= MAX_LINES:
        raise HerdrDistributionError(f"--lines must be between 1 and {MAX_LINES}")
    if not 1 <= timeout <= MAX_OBSERVE_TIMEOUT:
        raise HerdrDistributionError(
            f"--timeout must be between 1 and {MAX_OBSERVE_TIMEOUT} seconds"
        )
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    prefix = [herdr_bin] + (["--session", session] if session else [])
    workspaces = _workspace_list(prefix, effective)
    if workspaces is None:
        return _snapshot("not_running", observations, unresolved, [])

    results: list[dict[str, Any]] = []
    for observation in observations:
        label = f"{OBSERVER_LABEL_PREFIX} {observation.agent} {observation.observer_key}"
        matches = [item for item in workspaces if item.get("label") == label]
        if len(matches) > 1:
            results.append(_observer_result(observation, "unresolved", None, "duplicate labels"))
            continue
        if matches:
            workspace_id = _string(matches[0].get("workspace_id"))
            created = False
        else:
            workspace_id = _create_workspace(prefix, observation, label, effective)
            created = True
            workspaces.append({"workspace_id": workspace_id, "label": label})
        if workspace_id is None:
            results.append(
                _observer_result(observation, "unresolved", None, "workspace id unavailable")
            )
            continue
        pane_id = _single_pane(prefix, workspace_id, observation.cwd, effective)
        if pane_id is None:
            results.append(
                _observer_result(
                    observation, "unresolved", workspace_id, "observer workspace is not single-pane"
                )
            )
            continue
        if not _pane_available(prefix, pane_id, effective):
            results.append(
                _observer_result(
                    observation, "reused", workspace_id, "observer already active", pane_id
                )
            )
            continue
        tail_prefix = command_prefix or (sys.executable, "-m", "devxkit.main")
        tail_argv = [
            *tail_prefix,
            "agent",
            "tail",
            "codex",
            "--pid",
            str(observation.pid),
            "--start-ticks",
            str(observation.starttime_ticks),
            "--cwd",
            observation.cwd,
            "--lines",
            str(lines),
            "--timeout",
            str(timeout),
        ]
        completed = _run(
            effective.run,
            [*prefix, "pane", "run", pane_id, shlex.join(tail_argv)],
            timeout=10,
        )
        if completed.returncode != 0:
            results.append(
                _observer_result(
                    observation, "unresolved", workspace_id, "unable to run observer", pane_id
                )
            )
            continue
        results.append(
            _observer_result(
                observation,
                "created" if created else "synced",
                workspace_id,
                "bounded sanitized tail; external exit status remains unknown",
                pane_id,
            )
        )
    return _snapshot("running", observations, unresolved, results)


def _workspace_list(prefix: list[str], deps: HerdrDeps) -> list[dict[str, Any]] | None:
    completed = _run(deps.run, [*prefix, "workspace", "list"], timeout=10)
    payload = _json_or_none(completed.stdout) or _json_or_none(completed.stderr)
    if completed.returncode != 0:
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("code") == "server_not_running":
            return None
        raise HerdrDistributionError("Unable to list Herdr workspaces")
    result = payload.get("result") if isinstance(payload, dict) else None
    raw = result.get("workspaces") if isinstance(result, dict) else None
    if not isinstance(raw, list):
        raise HerdrDistributionError("Herdr returned an unexpected workspace list response")
    return [item for item in raw if isinstance(item, dict)]


def _create_workspace(
    prefix: list[str], observation: Observation, label: str, deps: HerdrDeps
) -> str | None:
    completed = _run(
        deps.run,
        [
            *prefix,
            "workspace",
            "create",
            "--cwd",
            observation.cwd,
            "--label",
            label,
            "--no-focus",
        ],
        timeout=10,
    )
    if completed.returncode != 0:
        return None
    payload = _json_or_none(completed.stdout)
    result = payload.get("result") if isinstance(payload, dict) else None
    workspace = result.get("workspace") if isinstance(result, dict) else None
    return _string(workspace.get("workspace_id")) if isinstance(workspace, dict) else None


def _single_pane(
    prefix: list[str], workspace_id: str, expected_cwd: str, deps: HerdrDeps
) -> str | None:
    completed = _run(deps.run, [*prefix, "pane", "list", "--workspace", workspace_id], timeout=10)
    if completed.returncode != 0:
        return None
    payload = _json_or_none(completed.stdout)
    result = payload.get("result") if isinstance(payload, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list) or len(panes) != 1 or not isinstance(panes[0], dict):
        return None
    pane_cwd = _string(panes[0].get("cwd"))
    if pane_cwd is None or os.path.realpath(pane_cwd) != os.path.realpath(expected_cwd):
        return None
    return _string(panes[0].get("pane_id"))


def _pane_available(prefix: list[str], pane_id: str, deps: HerdrDeps) -> bool:
    completed = _run(deps.run, [*prefix, "pane", "process-info", "--pane", pane_id], timeout=10)
    if completed.returncode != 0:
        return False
    payload = _json_or_none(completed.stdout)
    result = payload.get("result") if isinstance(payload, dict) else None
    info = result.get("process_info") if isinstance(result, dict) else None
    if not isinstance(info, dict) or not isinstance(info.get("shell_pid"), int):
        return False
    shell_pid = info["shell_pid"]
    processes = info.get("foreground_processes")
    if not isinstance(processes, list) or not processes:
        return False
    # Deliberately inspect only numeric process identity, never raw argv/cmdline.
    return all(isinstance(item, dict) and item.get("pid") == shell_pid for item in processes)


def _snapshot(
    server: str,
    observations: list[Observation],
    unresolved: list[UnresolvedAgent],
    observers: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "server": server,
        "ownership": "observer panes own only the bounded tail, never the external agent",
        "completion_semantics": "exit, silence, or pane state never proves task success",
        "observations": [asdict(item) for item in observations],
        "unresolved": [asdict(item) for item in unresolved],
        "observers": observers,
    }


def _observer_result(
    observation: Observation,
    action: str,
    workspace_id: str | None,
    note: str,
    pane_id: str | None = None,
) -> dict[str, Any]:
    return {
        "observer_key": observation.observer_key,
        "external_identity": observation.identity,
        "workspace_id": workspace_id,
        "pane_id": pane_id,
        "action": action,
        "note": note,
    }


def _unsupported_reason(agent: str) -> str:
    reasons = {
        "claude": (
            "Claude has verified historical sessions but no exact live process/session binding"
        ),
        "opencode": (
            "OpenCode has verified database sessions but no exact live process/session binding"
        ),
        "cursor": "Cursor has no verified project/session transcript mapping",
    }
    return reasons.get(agent, "agent kind has no verified live process/session binding")


def _unresolved(process: Proc, reason: str) -> UnresolvedAgent:
    return UnresolvedAgent(process.agent, process.identity, process.state, process.cwd, reason)


def _string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
