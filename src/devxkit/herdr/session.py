"""Canonical Herdr server-session selection for DevXKit cockpit operations.

One user-selected Herdr server receives every DevXKit observe/panes/cleanup
operation. Precedence, fail-closed by construction:

1. explicit ``--session`` on the command line;
2. ``$DEVXKIT_HERDR_SESSION``;
3. ``[herdr] session`` in the bounded local preference file;
4. the default socket — but only when that choice is unambiguous.

``default`` is a valid explicit selection of the unnamed default server (it is
not an alias of any named session). With a resolved named session, DevXKit
targets exactly that server and reports it; a stopped named server is a
fail-closed finding, never a silent fallback to the default socket, and DevXKit
never starts any server. Without any preference, DevXKit asks Herdr (read-only
``session list --json``) which servers run: if named ones do, or the answer is
unknown or unrecognized, the invocation is refused so the operator selects one
explicitly (``--session default`` selects the default socket). Only a
positive "no named server runs" answer keeps the historical default.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .config import HerdrConfig, session_from_env
from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps
from .panes import SESSION_NAME_RE, _json_or_none

SESSION_SOURCES = ("explicit", "env", "config", "default")
# The unnamed default server; anything else in the running list is named.
DEFAULT_SESSION_NAME = "default"
_DEFAULT_SESSION_NAMES = frozenset({"", DEFAULT_SESSION_NAME})


class AmbiguousSessionError(HerdrDistributionError):
    """No session was selected while named Herdr servers are running."""


@dataclass(frozen=True, slots=True)
class SessionSelection:
    """The one Herdr server every cockpit operation must target."""

    name: str | None  # ``None`` targets the default socket
    source: str

    def as_payload(self) -> dict[str, Any]:
        return {"name": self.name or DEFAULT_SESSION_NAME, "source": self.source}


@dataclass(frozen=True, slots=True)
class SessionProbe:
    """Read-only answer to "are named Herdr servers running?"."""

    status: str  # "none" | "named" | "unknown"
    names: tuple[str, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        return {"status": self.status, "named": list(self.names)}


def resolve_session(
    *,
    explicit: str | None = None,
    env: Mapping[str, str] | None = None,
    config: HerdrConfig | None = None,
) -> SessionSelection:
    """Resolve the canonical session; the default socket is the last resort."""
    if explicit is not None:
        if not SESSION_NAME_RE.match(explicit):
            raise HerdrDistributionError("invalid Herdr session name")
        return _selection(explicit, "explicit")
    from_env = session_from_env(env)
    if from_env is not None:
        if not SESSION_NAME_RE.match(from_env):
            raise HerdrDistributionError(
                f"$DEVXKIT_HERDR_SESSION is not a valid Herdr session name: {from_env!r}"
            )
        return _selection(from_env, "env")
    configured = config.session if config is not None else None
    if configured is not None:
        return _selection(configured, "config")
    return SessionSelection(None, "default")


def _selection(name: str, source: str) -> SessionSelection:
    return SessionSelection(None if name == DEFAULT_SESSION_NAME else name, source)


def probe_named_sessions(deps: HerdrDeps | None = None, *, timeout: int = 10) -> SessionProbe:
    """Ask the default server context which named sessions are running.

    Read-only and deliberately conservative: any unexpected response, missing
    binary, unreadable socket or unrecognized payload shape is ``unknown`` and
    never a claim that no named session runs.
    """
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        return SessionProbe("unknown")
    try:
        completed = _run(effective.run, [herdr_bin, "session", "list", "--json"], timeout=timeout)
    except HerdrDistributionError:
        return SessionProbe("unknown")
    if completed.returncode != 0:
        return SessionProbe("unknown")
    payload = _json_or_none(completed.stdout) or _json_or_none(completed.stderr)
    # Native Herdr emits ``{"sessions": [...]}`` at the top level; a socket-style
    # ``{"result": {"sessions": [...]}}`` envelope is accepted too. Anything
    # else is unknown, never "no named session".
    raw_sessions = None
    if isinstance(payload, dict):
        if "sessions" in payload:
            raw_sessions = payload["sessions"]
        elif isinstance(payload.get("result"), dict):
            raw_sessions = payload["result"].get("sessions")
    if not isinstance(raw_sessions, list):
        return SessionProbe("unknown")
    named: list[str] = []
    for item in raw_sessions:
        if not isinstance(item, dict):
            return SessionProbe("unknown")
        name = item.get("name")
        if not isinstance(name, str):
            return SessionProbe("unknown")
        running = item.get("running")
        if not isinstance(running, bool):
            state = item.get("state", item.get("status"))
            if not isinstance(state, str):
                return SessionProbe("unknown")  # liveness unrecognized: fail closed
            running = state.strip().lower() == "running"
        if not running or name in _DEFAULT_SESSION_NAMES:
            continue
        if not SESSION_NAME_RE.match(name):
            return SessionProbe("unknown")
        named.append(name)
    if len(named) != len(set(named)):
        return SessionProbe("unknown")
    return SessionProbe("named" if named else "none", tuple(sorted(named)))


def require_unambiguous(
    selection: SessionSelection, deps: HerdrDeps | None = None
) -> tuple[SessionSelection, None]:
    """Refuse implicit default-socket targeting unless it is provably unambiguous."""
    if selection.source != "default":
        return selection, None
    probe = probe_named_sessions(deps)
    if probe.status == "named":
        raise AmbiguousSessionError(
            "named Herdr server sessions are running ("
            + ", ".join(probe.names)
            + ") but no session was selected; pass --session NAME, or set "
            "DEVXKIT_HERDR_SESSION / [herdr] session in the local DevXKit Herdr "
            "preferences. DevXKit never picks a server implicitly and never "
            "starts one."
        )
    if probe.status == "unknown":
        raise AmbiguousSessionError(
            "cannot tell which Herdr servers are running (`herdr session list --json` "
            "was unavailable or unrecognized) and no session was selected; pass "
            "--session NAME, or --session default to target the default server "
            "explicitly. DevXKit never guesses."
        )
    return selection, None
