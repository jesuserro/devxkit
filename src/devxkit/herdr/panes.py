"""Read-only pane/identity view over a running Herdr server.

Thin adapter: it only calls ``herdr pane list`` (and optionally ``herdr pane read``),
never starts or stops a server, never sends input, and never infers task success.
Herdr's own ``agent_status`` is passed through verbatim; anything unrecognised is
``unknown``. Pane text is passed through DevXKit's tail redaction before output.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..agent.observability import repo_info, sanitize
from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps

KNOWN_STATES = frozenset({"idle", "working", "blocked", "done", "unknown"})
MAX_READ_LINES = 200
SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
# Same id shapes the DevXKit tail commands accept.
_TAIL_ID_RE = {
    "codex": re.compile(r"^[0-9a-fA-F][0-9a-fA-F-]{7,63}$"),
    "claude": re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$"),
    "opencode": re.compile(r"^ses_[A-Za-z0-9]{10,64}$"),
}


@dataclass(frozen=True, slots=True)
class PaneView:
    pane_id: str
    workspace: str | None
    tab: str | None
    cwd: str | None
    repo_root: str | None
    worktree: bool | None
    agent: str | None
    state: str
    session_ref: dict[str, str] | None
    tail_hint: str | None
    output: tuple[str, ...] | None


def collect_panes(
    *,
    session: str | None = None,
    read_lines: int = 0,
    deps: HerdrDeps | None = None,
) -> dict[str, Any]:
    """Return a JSON-able snapshot. ``server`` is ``running`` or ``not_running``."""
    if session is not None and not SESSION_NAME_RE.match(session):
        raise HerdrDistributionError("invalid Herdr session name")
    if not 0 <= read_lines <= MAX_READ_LINES:
        raise HerdrDistributionError(f"--read must be between 0 and {MAX_READ_LINES}")
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    prefix = [herdr_bin] + (["--session", session] if session else [])

    completed = _run(effective.run, [*prefix, "pane", "list"], timeout=10)
    payload = _json_or_none(completed.stdout) or _json_or_none(completed.stderr)
    error = payload.get("error") if isinstance(payload, Mapping) else None
    if completed.returncode != 0:
        code = error.get("code") if isinstance(error, Mapping) else None
        if code == "server_not_running":
            return {"server": "not_running", "panes": [], "note": "no Herdr server to inspect"}
        raise HerdrDistributionError("Unable to list Herdr panes")
    result = payload.get("result") if isinstance(payload, Mapping) else None
    raw_panes = result.get("panes") if isinstance(result, Mapping) else None
    if not isinstance(raw_panes, list):
        raise HerdrDistributionError("Herdr returned an unexpected pane list response")

    panes = [
        _view(item, prefix, read_lines, effective) for item in raw_panes if isinstance(item, dict)
    ]
    return {"server": "running", "panes": [_as_dict(p) for p in panes]}


def _view(item: dict[str, Any], prefix: list[str], read_lines: int, deps: HerdrDeps) -> PaneView:
    pane_id = str(item.get("pane_id", ""))
    cwd = item.get("cwd") if isinstance(item.get("cwd"), str) else None
    info = repo_info(cwd)
    agent = item.get("agent") if isinstance(item.get("agent"), str) else None
    status = item.get("agent_status")
    state = status if isinstance(status, str) and status in KNOWN_STATES else "unknown"
    session_ref, tail_hint = _session(item.get("agent_session"), agent, cwd)
    output = _read(prefix, pane_id, read_lines, deps) if read_lines and pane_id else None
    return PaneView(
        pane_id=pane_id,
        workspace=_str(item.get("workspace_id")) or pane_id.partition(":")[0] or None,
        tab=_str(item.get("tab_id")),
        cwd=cwd,
        repo_root=info.root if info else None,
        worktree=info.worktree if info else None,
        agent=agent,
        state=state,
        session_ref=session_ref,
        tail_hint=tail_hint,
        output=output,
    )


def _session(raw: object, agent: str | None, cwd: str | None):
    """Expose only an id-kind session reference; never a transcript path."""
    if not isinstance(raw, Mapping):
        return None, None
    kind, value = raw.get("kind"), raw.get("value")
    if not isinstance(kind, str) or not isinstance(value, str):
        return None, None
    if kind != "id":
        return {"kind": kind}, None
    ref = {"kind": "id", "value": sanitize(value)[:128]}
    pattern = _TAIL_ID_RE.get(agent or "")
    if pattern is None or cwd is None or not pattern.match(value) or "'" in cwd:
        return ref, None
    return ref, f"devxkit agent tail {agent} --session {value} --cwd '{cwd}'"


def _read(prefix: list[str], pane_id: str, lines: int, deps: HerdrDeps) -> tuple[str, ...]:
    argv = [*prefix, "pane", "read", pane_id, "--source", "recent-unwrapped", "--lines", str(lines)]
    completed = _run(deps.run, argv, timeout=10)
    if completed.returncode != 0:
        return ("[pane output unavailable]",)
    text = completed.stdout.splitlines()[-lines:]
    return tuple(sanitize(line) for line in text)


def _json_or_none(text: str | None) -> dict[str, Any] | None:
    try:
        value = json.loads(text or "")
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _as_dict(view: PaneView) -> dict[str, Any]:
    data = {
        "pane_id": view.pane_id,
        "workspace": view.workspace,
        "tab": view.tab,
        "cwd": view.cwd,
        "repo_root": view.repo_root,
        "worktree": view.worktree,
        "agent": view.agent,
        "state": view.state,
        "session_ref": view.session_ref,
        "tail_hint": view.tail_hint,
    }
    if view.output is not None:
        data["output"] = list(view.output)
    return data
