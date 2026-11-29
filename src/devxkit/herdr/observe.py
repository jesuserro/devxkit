"""Bounded, non-owning Herdr views of externally launched agents.

Only Codex currently exposes enough native evidence to bind a live process to a
session without guessing: the exact ``pid:starttime`` process identity and an
open rollout file with matching device/inode.  The observer is an ordinary
Herdr shell pane running DevXKit's redacted tail; it never adopts or controls the
external process.

Since the native layout change, observers live in Herdr's own hierarchy: one
workspace per canonical repository family, one tab per task/provider session,
pane cwd = exact worktree. Exact v1.1 single-session workspaces keep working
and are matched first; nothing is migrated, renamed, moved or closed. The
canonical server session is resolved once per invocation (see
:mod:`devxkit.herdr.session`) and every workspace claim is verified by
identity, never by label alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sys
from collections.abc import Mapping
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
from .layout import (
    FAMILY_TOKEN,
    ISSUE_RE,
    PANE_TOKEN,
    TAB_KEY_CHARS,
    RepoFamily,
    family_from_workspace_token,
    family_label,
    resolve_repo_family,
    tab_identity_from_label,
    tab_label,
)
from .panes import SESSION_NAME_RE, _json_or_none
from .session import SessionSelection

MAX_OBSERVE_TIMEOUT = 3600
OBSERVER_LABEL_PREFIX = "DXK observe"
LEGACY_LAYOUT = "legacy-workspace"
FAMILY_LAYOUT = "family-tab"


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


def start_server_hint(selection: SessionSelection | None = None) -> str:
    """The fail-closed next step when no target server is running."""
    if selection is not None and selection.name:
        return (
            f"No Herdr server is running for session {selection.name!r} "
            f"(selected via {selection.source}). Start or attach it explicitly "
            f"(run `herdr --session {selection.name}`), then repeat this command. "
            "DevXKit never starts it, and a configured session is never silently "
            "replaced by the default socket. To target another server, pass "
            "--session explicitly or update the local DevXKit Herdr preference."
        )
    return (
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
    agent: str
    session_ref: str


@dataclass
class _FamilyState:
    """Per-sync resolution of one repository family's workspace."""

    family: RepoFamily
    workspace_id: str | None = None
    refused_reason: str | None = None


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
    timeout: int = MAX_OBSERVE_TIMEOUT,
    deps: HerdrDeps | None = None,
    command_prefix: tuple[str, ...] | None = None,
    issue: str | None = None,
    aliases: Mapping[str, str] | None = None,
    selection: SessionSelection | None = None,
) -> dict[str, Any]:
    """Create or reuse bounded observer panes; never start a Herdr server.

    Layout: one Herdr workspace per canonical repository family (label
    ``DXK repo <name> <identity>``, or the configured compact alias), one tab
    per task/provider session, with the
    exact worktree as the tab pane's cwd. A family workspace is claimed by
    native identity token or by either label shape, so renaming it to a
    configured display alias never duplicates or interrupts the observer.
    Exact v1.1 single-session workspaces are matched by their legacy label
    first and reused unchanged; only targets without one join the family
    layout. Nothing is migrated, renamed, moved or closed, and ambiguous
    candidates are refused, never merged.
    """
    if session is not None and not SESSION_NAME_RE.match(session):
        raise HerdrDistributionError("invalid Herdr session name")
    if selection is None:
        selection = SessionSelection(session, "explicit" if session else "default")
    elif session is not None and selection.name != session:
        raise HerdrDistributionError("--session and the resolved selection disagree")
    if not 1 <= lines <= MAX_LINES:
        raise HerdrDistributionError(f"--lines must be between 1 and {MAX_LINES}")
    if not 1 <= timeout <= MAX_OBSERVE_TIMEOUT:
        raise HerdrDistributionError(
            f"--timeout must be between 1 and {MAX_OBSERVE_TIMEOUT} seconds"
        )
    if issue is not None and not ISSUE_RE.match(issue):
        raise HerdrDistributionError("--issue must be a plain issue number")
    homes = explicit_homes or {}
    explicit = explicit or []
    targets = [_auto_target(item, lines, timeout) for item in observations] + [
        _explicit_target(item, lines, timeout, homes) for item in explicit
    ]
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    prefix = [herdr_bin] + (["--session", selection.name] if selection.name else [])
    workspaces = _workspace_list(prefix, effective)
    if workspaces is None:
        return _snapshot("not_running", observations, unresolved, [], explicit, selection)

    ordered, conflicts = _dedupe_targets(targets)
    results = list(conflicts)
    tail_prefix = command_prefix or (sys.executable, "-m", "devxkit.main")
    family_states: dict[str, _FamilyState] = {}
    family_of_cwd: dict[str, str] = {}
    for target in ordered:
        legacy = _legacy_observer(prefix, target, workspaces, tail_prefix, effective)
        if legacy is not None:
            results.append(legacy)
            continue
        try:
            results.append(
                _family_observer(
                    prefix,
                    target,
                    issue,
                    workspaces,
                    tail_prefix,
                    family_states,
                    family_of_cwd,
                    effective,
                    aliases=aliases,
                )
            )
        except _AmbiguousFamilyError as exc:
            state = family_states[family_of_cwd[target.cwd]]
            state.refused_reason = str(exc) + "; refusing as ambiguous"
            results.append(
                _observer_result(
                    target, "unresolved", None, state.refused_reason, None, family=state.family
                )
            )
    return _snapshot("running", observations, unresolved, results, explicit, selection)


def _dedupe_targets(targets: list[_Target]) -> tuple[list[_Target], list[dict[str, Any]]]:
    """One target per deterministic session key; collisions are refused."""
    groups: dict[str, list[_Target]] = {}
    conflicts: list[dict[str, Any]] = []
    for target in targets:
        groups.setdefault(target.key, []).append(target)
    kept: list[_Target] = []
    for group in groups.values():
        first = group[0]
        if all(item == first for item in group):
            kept.append(first)
        else:
            conflicts.extend(
                _observer_result(
                    item, "unresolved", None, "conflicting targets share one session key", None
                )
                for item in group
            )
    return sorted(kept, key=lambda item: (item.cwd, item.key)), conflicts


def _legacy_observer(
    prefix: list[str],
    target: _Target,
    workspaces: list[dict[str, Any]],
    tail_prefix: tuple[str, ...],
    deps: HerdrDeps,
) -> dict[str, Any] | None:
    """Reuse an exact v1.1 single-session observer workspace, or None."""
    matches = [item for item in workspaces if item.get("label") == target.label]
    if not matches:
        return None
    if len(matches) > 1:
        return _observer_result(
            target, "unresolved", None, "duplicate labels", None, layout=LEGACY_LAYOUT
        )
    workspace_id = _string(matches[0].get("workspace_id"))
    if workspace_id is None:
        return _observer_result(
            target, "unresolved", None, "workspace id unavailable", None, layout=LEGACY_LAYOUT
        )
    pane_id = _single_pane(prefix, workspace_id, target.cwd, deps)
    if pane_id is None:
        return _observer_result(
            target,
            "unresolved",
            workspace_id,
            "observer workspace is not single-pane",
            None,
            layout=LEGACY_LAYOUT,
        )
    result = _activate(
        prefix,
        target,
        workspace_id,
        pane_id,
        tail_prefix,
        deps,
        created=False,
        layout=LEGACY_LAYOUT,
    )
    result["note"] = f"v1.1 observer workspace reused unchanged; {result['note']}"
    return result


def _family_observer(
    prefix: list[str],
    target: _Target,
    issue: str | None,
    workspaces: list[dict[str, Any]],
    tail_prefix: tuple[str, ...],
    family_states: dict[str, _FamilyState],
    family_of_cwd: dict[str, str],
    deps: HerdrDeps,
    *,
    aliases: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Place one observer as a tab of its repository family's workspace."""
    family_key = family_of_cwd.get(target.cwd)
    if family_key is None:
        resolved = resolve_repo_family(target.cwd)
        if resolved is None:
            return _observer_result(
                target, "unresolved", None, "observation cwd is unavailable", None
            )
        family_key = resolved.family_key
        family_of_cwd[target.cwd] = family_key
        family_states.setdefault(family_key, _FamilyState(resolved))
    state = family_states[family_key]
    family = state.family

    auto_tab: dict[str, Any] | None = None
    if state.refused_reason is not None:
        return _observer_result(
            target, "unresolved", None, state.refused_reason, None, family=family
        )
    if state.workspace_id is None:
        claimed = _claim_family_workspace(prefix, target, family, workspaces, deps, aliases=aliases)
        if claimed is None:
            state.refused_reason = (
                "a workspace already carries the family identity or label but is not "
                "verified as this repository family's DevXKit space; left untouched "
                "(no migration or closing)"
            )
            return _observer_result(
                target, "unresolved", None, state.refused_reason, None, family=family
            )
        workspace_id, auto_tab = claimed
        if not workspace_id:
            return _observer_result(
                target,
                "unresolved",
                None,
                "unable to create the family workspace",
                None,
                family=family,
            )
        state.workspace_id = workspace_id
    else:
        workspace_id = state.workspace_id

    tab_name = tab_label(target.agent, target.key, issue)
    created_tab, tab_id, pane_id, tab_note = _resolve_tab(
        prefix, target, workspace_id, tab_name, auto_tab, deps
    )
    if tab_id is None or pane_id is None:
        return _observer_result(
            target,
            "unresolved",
            workspace_id,
            tab_note or "observer tab pane is unavailable",
            None,
            family=family,
            tab=tab_name,
        )
    result = _activate(
        prefix, target, workspace_id, pane_id, tail_prefix, deps, created=created_tab
    )
    result["tab_id"] = tab_id
    result["tab_label"] = tab_name
    result["family"] = {
        "name": family.name,
        "identity": family.identity,
        "source": family.source,
    }
    if tab_note:
        result["note"] = f"{tab_note}; {result['note']}"
    return result


def _claim_family_workspace(
    prefix: list[str],
    target: _Target,
    family: RepoFamily,
    workspaces: list[dict[str, Any]],
    deps: HerdrDeps,
    *,
    aliases: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any] | None] | None:
    """Find or create the family workspace; ``None`` refuses a foreign claim.

    A workspace is a candidate when its native family token carries this
    family's identity (label-independent, so a renamed or reconciled space is
    still found and never duplicated) or when its label is the family's
    configured or generic label. Several candidates are refused as ambiguous.
    Returns ``(workspace_id, auto_tab)``; ``auto_tab`` is non-None only right
    after this call created the workspace, so its first tab can host the
    triggering target without an extra tab.
    """
    identity = family.identity
    label_shapes = {family_label(family, aliases=aliases), family_label(family)}
    candidates = [
        item
        for item in workspaces
        if family_from_workspace_token(item.get("tokens")) == identity
        or item.get("label") in label_shapes
    ]
    if len(candidates) > 1:
        raise _AmbiguousFamilyError(
            "several workspaces already carry this family's identity or label"
        )
    if candidates:
        workspace = candidates[0]
        workspace_id = _string(workspace.get("workspace_id"))
        if workspace_id is None:
            raise _AmbiguousFamilyError("family workspace id unavailable")
        token = family_from_workspace_token(workspace.get("tokens"))
        if token is not None:
            return (workspace_id, None) if token == identity else None
        if _workspace_panes_match_family(prefix, workspace_id, family, deps):
            return workspace_id, None
        return None
    created = _create_family_workspace(prefix, target, family, deps, aliases=aliases)
    if created is None:
        return "", None  # creation failed; retryable on a later sync
    workspace_id, tab, pane = created
    _report_workspace_token(prefix, workspace_id, family.identity, deps)
    return workspace_id, {"tab_id": tab, "pane_id": pane}


class _AmbiguousFamilyError(HerdrDistributionError):
    """The family label is ambiguous; every family target must be refused."""


def _workspace_panes_match_family(
    prefix: list[str],
    workspace_id: str,
    family: RepoFamily,
    deps: HerdrDeps,
) -> bool:
    """Degraded verification without tokens: every pane cwd must be in the family.

    Native display tokens do not survive a Herdr server restart, so reuse after
    a restart falls back to the evidence v1.1 already trusted (exact pane
    cwds), resolved through the canonical common dir.
    """
    panes = _safe_pane_list(prefix, workspace_id, deps)
    if not panes:
        return False
    for pane in panes:
        cwd = pane.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            return False
        pane_family = resolve_repo_family(cwd)
        if pane_family is None or pane_family.family_key != family.family_key:
            return False
    return True


def _resolve_tab(
    prefix: list[str],
    target: _Target,
    workspace_id: str,
    tab_name: str,
    auto_tab: dict[str, Any] | None,
    deps: HerdrDeps,
) -> tuple[bool, str | None, str | None, str | None]:
    """Claim or create the observer tab; returns (created, tab_id, pane_id, note)."""
    if auto_tab is not None:
        tab_id = _rename_auto_tab(prefix, auto_tab, tab_name, deps)
        if tab_id is None:
            return (
                False,
                None,
                None,
                (
                    "unable to label the auto-created tab; no observer claimed "
                    "(the family workspace remains reusable)"
                ),
            )
        pane_id = _string(auto_tab.get("pane_id"))
        if pane_id is None:
            return False, None, None, "auto-created tab pane id unavailable"
        _report_pane_token(prefix, pane_id, target.key, deps)
        return True, tab_id, pane_id, None

    tabs = _tab_list(prefix, workspace_id, deps)
    panes = _pane_list(prefix, workspace_id, deps)
    # Issue and label format are display metadata, not session identity. A
    # prior tab with another issue, or created under the older DXK-prefixed
    # label format, must not create another observer: matching goes through
    # the deterministic (agent, key) identity parsed from any label shape.
    identity = (target.agent, target.key[:TAB_KEY_CHARS])
    owned_tabs = {
        pane.get("tab_id")
        for pane in panes
        if isinstance(pane.get("tokens"), dict) and pane["tokens"].get(PANE_TOKEN) == target.key
    }
    matches = [
        item
        for item in tabs
        if item.get("tab_id") in owned_tabs
        or tab_identity_from_label(item.get("label")) == identity
    ]
    if len(matches) > 1:
        return False, None, None, "several tabs already carry the observer label or token; refusing"
    if matches:
        tab_id = _string(matches[0].get("tab_id"))
        if tab_id is None:
            return False, None, None, "observer tab id unavailable"
        pane_id = _single_tab_pane(prefix, workspace_id, tab_id, target.cwd, deps)
        if pane_id is None:
            return (
                False,
                None,
                None,
                "observer tab is not single-pane at the exact worktree; left untouched",
            )
        if tab_id not in owned_tabs:
            return (
                False,
                None,
                None,
                "matching tab has no verified observer token; left untouched (no duplication)",
            )
        return False, tab_id, pane_id, None

    created = _create_tab(prefix, workspace_id, target.cwd, tab_name, deps)
    if created is None:
        return False, None, None, "unable to create the observer tab"
    tab_id, pane_id = created
    _report_pane_token(prefix, pane_id, target.key, deps)
    return True, tab_id, pane_id, None


def _activate(
    prefix: list[str],
    target: _Target,
    workspace_id: str,
    pane_id: str,
    tail_prefix: tuple[str, ...],
    deps: HerdrDeps,
    *,
    created: bool,
    layout: str = FAMILY_LAYOUT,
) -> dict[str, Any]:
    """Run the bounded tail in an available pane; busy panes stay untouched."""
    if not _pane_available(prefix, pane_id, deps):
        return _observer_result(
            target,
            "reused",
            workspace_id,
            "labelled pane exists and is busy; left untouched (not verified to be this observer)",
            pane_id,
            layout=layout,
        )
    completed = _run(
        deps.run,
        [*prefix, "pane", "run", pane_id, shlex.join([*tail_prefix, *target.tail_args])],
        timeout=10,
    )
    if completed.returncode != 0:
        return _observer_result(
            target,
            "unresolved",
            workspace_id,
            "unable to run observer",
            pane_id,
            layout=layout,
        )
    return _observer_result(
        target,
        "created" if created else "synced",
        workspace_id,
        "bounded sanitized tail; external exit status remains unknown"
        if target.mode == "process"
        else "bounded sanitized log-only tail; no process or liveness claimed",
        pane_id,
        layout=layout,
    )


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
        agent="codex",
        session_ref=observation.session_ref,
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
        agent=item.agent,
        session_ref=item.session_ref,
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


def _create_family_workspace(
    prefix: list[str],
    target: _Target,
    family: RepoFamily,
    deps: HerdrDeps,
    *,
    aliases: Mapping[str, str] | None = None,
) -> tuple[str, str, str] | None:
    """Create the family workspace at the target's exact worktree; no focus."""
    completed = _run(
        deps.run,
        [
            *prefix,
            "workspace",
            "create",
            "--cwd",
            target.cwd,
            "--label",
            family_label(family, aliases=aliases),
            "--no-focus",
        ],
        timeout=10,
    )
    if completed.returncode != 0:
        return None
    result = _result_payload(completed, "workspace create")
    workspace = result.get("workspace") if isinstance(result, dict) else None
    tab = result.get("tab") if isinstance(result, dict) else None
    pane = result.get("root_pane") if isinstance(result, dict) else None
    workspace_id = _string(workspace.get("workspace_id")) if isinstance(workspace, dict) else None
    tab_id = _string(tab.get("tab_id")) if isinstance(tab, dict) else None
    pane_id = _string(pane.get("pane_id")) if isinstance(pane, dict) else None
    if workspace_id is None or tab_id is None or pane_id is None:
        return None
    return workspace_id, tab_id, pane_id


def _rename_auto_tab(
    prefix: list[str], auto_tab: dict[str, Any], tab_name: str, deps: HerdrDeps
) -> str | None:
    """Rename the tab this sync just created; never rename existing tabs."""
    tab_id = _string(auto_tab.get("tab_id"))
    if tab_id is None:
        return None
    completed = _run(deps.run, [*prefix, "tab", "rename", tab_id, tab_name], timeout=10)
    if completed.returncode != 0:
        return None
    result = _result_payload(completed, "tab rename")
    tab = result.get("tab") if isinstance(result, dict) else None
    renamed = _string(tab.get("label")) if isinstance(tab, dict) else None
    return tab_id if renamed == tab_name else None


def _create_tab(
    prefix: list[str], workspace_id: str, cwd: str, tab_name: str, deps: HerdrDeps
) -> tuple[str, str] | None:
    """Create one observer tab with the exact worktree cwd; no focus."""
    completed = _run(
        deps.run,
        [
            *prefix,
            "tab",
            "create",
            "--workspace",
            workspace_id,
            "--cwd",
            cwd,
            "--label",
            tab_name,
            "--no-focus",
        ],
        timeout=10,
    )
    if completed.returncode != 0:
        return None
    result = _result_payload(completed, "tab create")
    tab = result.get("tab") if isinstance(result, dict) else None
    pane = result.get("root_pane") if isinstance(result, dict) else None
    tab_id = _string(tab.get("tab_id")) if isinstance(tab, dict) else None
    pane_id = _string(pane.get("pane_id")) if isinstance(pane, dict) else None
    if tab_id is None or pane_id is None:
        return None
    return tab_id, pane_id


def _tab_list(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> list[dict[str, Any]]:
    completed = _run(deps.run, [*prefix, "tab", "list", "--workspace", workspace_id], timeout=10)
    if completed.returncode != 0:
        raise HerdrDistributionError("Unable to list Herdr tabs")
    result = _result_payload(completed, "tab list")
    raw = result.get("tabs") if isinstance(result, dict) else None
    if not isinstance(raw, list):
        raise HerdrDistributionError("Herdr returned an unexpected tab list response")
    return [item for item in raw if isinstance(item, dict)]


def _pane_list(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> list[dict[str, Any]]:
    completed = _run(deps.run, [*prefix, "pane", "list", "--workspace", workspace_id], timeout=10)
    if completed.returncode != 0:
        raise HerdrDistributionError("Unable to list Herdr panes")
    result = _result_payload(completed, "pane list")
    raw = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(raw, list):
        raise HerdrDistributionError("Herdr returned an unexpected pane list response")
    return [item for item in raw if isinstance(item, dict)]


def _safe_pane_list(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> list[dict[str, Any]]:
    """Per-target pane listing: unavailable means unverified, never a crash."""
    try:
        return _pane_list(prefix, workspace_id, deps)
    except HerdrDistributionError:
        return []


def _single_tab_pane(
    prefix: list[str], workspace_id: str, tab_id: str, expected_cwd: str, deps: HerdrDeps
) -> str | None:
    """The claimed tab must hold exactly one pane at the exact worktree."""
    panes = _safe_pane_list(prefix, workspace_id, deps)
    panes = [item for item in panes if item.get("tab_id") == tab_id]
    if len(panes) != 1:
        return None
    pane_cwd = _string(panes[0].get("cwd"))
    if pane_cwd is None or os.path.realpath(pane_cwd) != os.path.realpath(expected_cwd):
        return None
    return _string(panes[0].get("pane_id"))


def _report_workspace_token(
    prefix: list[str], workspace_id: str, identity: str, deps: HerdrDeps
) -> bool:
    """Attach native display-only ownership evidence; non-fatal on failure."""
    completed = _run(
        deps.run,
        [
            *prefix,
            "workspace",
            "report-metadata",
            workspace_id,
            "--source",
            "devxkit",
            "--token",
            f"{FAMILY_TOKEN}={identity}",
        ],
        timeout=10,
    )
    return completed.returncode == 0


def _report_pane_token(prefix: list[str], pane_id: str, key: str, deps: HerdrDeps) -> bool:
    """Attach native display-only observer evidence; non-fatal on failure."""
    completed = _run(
        deps.run,
        [
            *prefix,
            "pane",
            "report-metadata",
            pane_id,
            "--source",
            "devxkit",
            "--token",
            f"{PANE_TOKEN}={key}",
        ],
        timeout=10,
    )
    return completed.returncode == 0


def _result_payload(completed: Any, operation: str) -> dict[str, Any]:
    payload = _json_or_none(completed.stdout) or _json_or_none(completed.stderr)
    result = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(result, dict):
        raise HerdrDistributionError(f"Herdr returned an unexpected {operation} response")
    return result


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
    selection: SessionSelection | None = None,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "server": server,
        "session": (selection or SessionSelection(None, "default")).as_payload(),
        "ownership": "observer panes own only the bounded tail, never the external agent",
        "completion_semantics": "exit, silence, or pane state never proves task success",
        "layout": {
            "workspace": (
                "one DXK space per canonical repository family (Git common dir real "
                "path); a configured display alias is the whole "
                "label; directories without Git metadata group "
                "per directory"
            ),
            "tab": (
                "one <agent>[ #issue] <key6> tab per task/provider session, pane cwd "
                "= exact worktree; labels are display only and never identity"
            ),
            "reuse": (
                "exact v1.1 observer workspaces are matched first and reused "
                "unchanged; family spaces are claimed by identity token or label, "
                "never renamed, moved or closed"
            ),
        },
        "observations": [asdict(item) for item in observations],
        "explicit": [asdict(item) for item in explicit or []],
        "unresolved": [asdict(item) for item in unresolved],
        "observers": observers,
    }
    if server == "not_running":
        snapshot["next_step"] = start_server_hint(selection)
    return snapshot


def _observer_result(
    target: _Target,
    action: str,
    workspace_id: str | None,
    note: str,
    pane_id: str | None = None,
    *,
    layout: str | None = None,
    family: RepoFamily | None = None,
    tab: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "observer_key": target.key,
        "external_identity": target.identity,
        "mode": target.mode,
        "workspace_id": workspace_id,
        "pane_id": pane_id,
        "action": action,
        "note": note,
    }
    if layout is not None:
        result["layout"] = layout
    if family is not None:
        result["family"] = {
            "name": family.name,
            "identity": family.identity,
            "source": family.source,
        }
    if tab is not None:
        result["tab_label"] = tab
    return result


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
