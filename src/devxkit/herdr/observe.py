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
import re
import shlex
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..agent.observability import (
    CLAUDE_UUID_RE,
    MAX_LINES,
    OPENCODE_ID_RE,
    Proc,
    ProcFS,
    _claude_verified,
    attach_live,
    claude_projects_dir,
    codex_sessions_root,
    discover,
    opencode_db_path,
    opencode_query,
    repo_info,
    safe_open,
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


EXPLICIT_AGENTS = ("codex", "claude", "opencode")
_CODEX_FULL_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
START_SERVER_HINT = (
    "No Herdr server is running. Start the native server explicitly (run `herdr`, or "
    "`herdr --session NAME` and pass --session NAME here), then repeat this command. "
    "DevXKit never starts it."
)


class ExplicitEvidenceError(HerdrDistributionError):
    """Explicit session evidence is missing or does not match; fail closed."""


@dataclass(frozen=True, slots=True)
class ExplicitObservation:
    """Director-supplied session id verified against native evidence (log-only).

    No PID, process identity or liveness is claimed: only that the exact native
    session exists for the exact cwd.
    """

    agent: str
    session_ref: str
    project: str
    cwd: str
    repo_root: str | None
    worktree: bool | None
    mode: str
    evidence: str
    observer_key: str


@dataclass(frozen=True, slots=True)
class _Target:
    label: str
    key: str
    cwd: str
    tail_args: tuple[str, ...]
    identity: str | None
    mode: str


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


def verify_explicit_session(
    agent: str,
    agent_session: str,
    cwd: str,
    *,
    codex_home: str | None = None,
    claude_home: str | None = None,
    opencode_db: str | None = None,
) -> ExplicitObservation:
    """Validate an exact provider session id and exact cwd against native evidence.

    Never guesses a latest session, never accepts a prefix, never returns a
    transcript path. Raises :class:`ExplicitEvidenceError` unless the native
    store proves the id belongs to exactly ``cwd``.
    """
    if agent == "cursor":
        raise ExplicitEvidenceError(
            "Cursor is unsupported: no verified native transcript/session format exists"
        )
    if agent not in EXPLICIT_AGENTS:
        raise ExplicitEvidenceError(f"unsupported agent {agent!r}; use codex, claude or opencode")
    real_cwd = os.path.realpath(cwd)
    if not Path(real_cwd).is_dir():
        raise ExplicitEvidenceError("--cwd must be an existing directory")
    if agent == "codex":
        evidence = _verify_codex(agent_session, real_cwd, codex_home)
    elif agent == "claude":
        evidence = _verify_claude(agent_session, real_cwd, claude_home)
    else:
        evidence = _verify_opencode(agent_session, real_cwd, opencode_db)
    info = repo_info(real_cwd)
    key = hashlib.sha256(
        json.dumps(
            {"agent": agent, "cwd": real_cwd, "session": agent_session, "mode": "log-only"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()[:16]
    return ExplicitObservation(
        agent=agent,
        session_ref=agent_session,
        project=Path(info.root if info else real_cwd).name or "?",
        cwd=real_cwd,
        repo_root=info.root if info else None,
        worktree=info.worktree if info else None,
        mode="log-only",
        evidence=evidence,
        observer_key=key,
    )


def _verify_codex(session_id: str, cwd: str, codex_home: str | None) -> str:
    if not _CODEX_FULL_ID_RE.match(session_id):
        raise ExplicitEvidenceError("--agent-session must be the full Codex session UUID")
    root = codex_sessions_root(codex_home)
    matches = [item for item in scan_sessions(root) if item.session_id == session_id]
    if not matches:
        raise ExplicitEvidenceError(
            "no native Codex rollout with this exact id yet (it may not be written yet; retry)"
        )
    if len(matches) > 1:
        raise ExplicitEvidenceError("several native rollouts carry this Codex id; refusing")
    native = matches[0]
    if native.cwd is None or os.path.realpath(native.cwd) != cwd:
        raise ExplicitEvidenceError("native Codex session cwd does not match --cwd exactly")
    fd = safe_open(os.path.realpath(root), native.path)
    if fd is None:
        raise ExplicitEvidenceError("native Codex rollout is not a safe regular file")
    os.close(fd)
    return "exact native rollout id and cwd; log-only, no process identity"


def _verify_claude(session_id: str, cwd: str, claude_home: str | None) -> str:
    if not CLAUDE_UUID_RE.match(session_id):
        raise ExplicitEvidenceError("--agent-session must be the full lowercase Claude UUID")
    pdir = claude_projects_dir(claude_home, cwd)
    root_real = os.path.realpath(pdir)
    if pdir.is_symlink() or not Path(root_real).is_dir():
        raise ExplicitEvidenceError("no Claude project directory for this exact cwd")
    fd = safe_open(root_real, str(Path(root_real) / f"{session_id}.jsonl"))
    if fd is None:
        raise ExplicitEvidenceError("no native Claude session file with this exact id yet")
    try:
        if os.fstat(fd).st_uid != os.getuid() or not _claude_verified(fd, session_id, cwd):
            raise ExplicitEvidenceError("native Claude session id/cwd do not match exactly")
    finally:
        os.close(fd)
    return "exact native session file id and cwd; log-only, no process identity"


def _verify_opencode(session_id: str, cwd: str, opencode_db: str | None) -> str:
    import sqlite3

    if not OPENCODE_ID_RE.match(session_id):
        raise ExplicitEvidenceError("--agent-session must be the full OpenCode id (ses_...)")
    try:
        result = opencode_query(opencode_db_path(opencode_db), cwd, session_id, 1)
    except (OSError, sqlite3.Error) as exc:
        raise ExplicitEvidenceError("OpenCode database is unreadable") from exc
    if result.status not in {"ok", "empty_text"} or result.session_id != session_id:
        raise ExplicitEvidenceError(
            f"no verified OpenCode session for this exact id and cwd ({result.status})"
        )
    return "exact native database session id and directory; bounded polling, no process identity"


def explicit_tail_args(
    obs: ExplicitObservation,
    *,
    lines: int,
    timeout: int,
    codex_home: str | None = None,
    claude_home: str | None = None,
    opencode_db: str | None = None,
) -> tuple[str, ...]:
    common = ["--session", obs.session_ref, "--cwd", obs.cwd, "--lines", str(lines)]
    if obs.agent == "codex":
        extra = ["--exact-cwd", "--follow-log", "--timeout", str(timeout)]
        if codex_home:
            extra += ["--codex-home", codex_home]
    elif obs.agent == "claude":
        extra = ["--follow-log", "--timeout", str(timeout)]
        if claude_home:
            extra += ["--claude-home", claude_home]
    else:
        extra = ["--watch", "--timeout", str(timeout)]
        if opencode_db:
            extra += ["--opencode-db", opencode_db]
    return ("agent", "tail", obs.agent, *common, *extra)


def sync_observers(
    observations: list[Observation],
    unresolved: list[UnresolvedAgent],
    *,
    explicit: list[ExplicitObservation] | None = None,
    explicit_homes: dict[str, str | None] | None = None,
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
    homes = explicit_homes or {}
    explicit = explicit or []
    targets = [_auto_target(item, lines, timeout) for item in observations] + [
        _explicit_target(item, lines, timeout, homes) for item in explicit
    ]
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    prefix = [herdr_bin] + (["--session", session] if session else [])
    workspaces = _workspace_list(prefix, effective)
    if workspaces is None:
        return _snapshot("not_running", observations, unresolved, [], explicit)

    results: list[dict[str, Any]] = []
    for target in targets:
        matches = [item for item in workspaces if item.get("label") == target.label]
        if len(matches) > 1:
            results.append(_observer_result(target, "unresolved", None, "duplicate labels"))
            continue
        if matches:
            workspace_id = _string(matches[0].get("workspace_id"))
            created = False
        else:
            workspace_id = _create_workspace(prefix, target, effective)
            created = True
            workspaces.append({"workspace_id": workspace_id, "label": target.label})
        if workspace_id is None:
            results.append(_observer_result(target, "unresolved", None, "workspace id unavailable"))
            continue
        pane_id = _single_pane(prefix, workspace_id, target.cwd, effective)
        if pane_id is None:
            results.append(
                _observer_result(
                    target, "unresolved", workspace_id, "observer workspace is not single-pane"
                )
            )
            continue
        if not _pane_available(prefix, pane_id, effective):
            results.append(
                _observer_result(
                    target,
                    "reused",
                    workspace_id,
                    "labelled workspace exists and its pane is busy; left untouched "
                    "(not verified to be this observer)",
                    pane_id,
                )
            )
            continue
        tail_prefix = command_prefix or (sys.executable, "-m", "devxkit.main")
        completed = _run(
            effective.run,
            [*prefix, "pane", "run", pane_id, shlex.join([*tail_prefix, *target.tail_args])],
            timeout=10,
        )
        if completed.returncode != 0:
            results.append(
                _observer_result(
                    target, "unresolved", workspace_id, "unable to run observer", pane_id
                )
            )
            continue
        results.append(
            _observer_result(
                target,
                "created" if created else "synced",
                workspace_id,
                "bounded sanitized tail; external exit status remains unknown"
                if target.mode == "process"
                else "bounded sanitized log-only tail; no process or liveness claimed",
                pane_id,
            )
        )
    return _snapshot("running", observations, unresolved, results, explicit)


def _auto_target(observation: Observation, lines: int, timeout: int) -> _Target:
    return _Target(
        label=f"{OBSERVER_LABEL_PREFIX} {observation.agent} {observation.observer_key}",
        key=observation.observer_key,
        cwd=observation.cwd,
        tail_args=(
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
        ),
        identity=observation.identity,
        mode="process",
    )


def _explicit_target(
    item: ExplicitObservation, lines: int, timeout: int, homes: dict[str, str | None]
) -> _Target:
    return _Target(
        label=(
            f"{OBSERVER_LABEL_PREFIX} log {item.project} {item.agent} "
            f"{item.session_ref[:8]} {item.observer_key}"
        ),
        key=item.observer_key,
        cwd=item.cwd,
        tail_args=explicit_tail_args(
            item,
            lines=lines,
            timeout=timeout,
            codex_home=homes.get("codex"),
            claude_home=homes.get("claude"),
            opencode_db=homes.get("opencode"),
        ),
        identity=None,
        mode="log-only",
    )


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


def _create_workspace(prefix: list[str], target: _Target, deps: HerdrDeps) -> str | None:
    completed = _run(
        deps.run,
        [
            *prefix,
            "workspace",
            "create",
            "--cwd",
            target.cwd,
            "--label",
            target.label,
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
    explicit: list[ExplicitObservation] | None = None,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "server": server,
        "ownership": "observer panes own only the bounded tail, never the external agent",
        "completion_semantics": "exit, silence, or pane state never proves task success",
        "observations": [asdict(item) for item in observations],
        "explicit": [asdict(item) for item in explicit or []],
        "unresolved": [asdict(item) for item in unresolved],
        "observers": observers,
    }
    if server == "not_running":
        snapshot["next_step"] = START_SERVER_HINT
    return snapshot


def _observer_result(
    target: _Target,
    action: str,
    workspace_id: str | None,
    note: str,
    pane_id: str | None = None,
) -> dict[str, Any]:
    return {
        "observer_key": target.key,
        "external_identity": target.identity,
        "mode": target.mode,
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
