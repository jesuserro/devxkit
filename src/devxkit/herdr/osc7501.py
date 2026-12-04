"""Official Herdr Core OSC 7501 agent-status codec (portable, no side effects).

Core documents status as coming from the program's OSC 7501 reports
(``idle``, ``working``, ``done``, ``blocked``, ``error``). This module only
encodes and decodes that public sequence. It never writes to a TTY, never
calls ``hc``, and never invents a ``working`` state for a caller.

Installed Core 0.1.23 has no ``hc report``. Hook processes often lack a
controlling TTY (herdr-core#42). Host-specific wiring belongs in WorkstationKit;
see ``docs/runbooks/native-agent-visibility-host-handoff.md``.
"""

from __future__ import annotations

import re
from typing import Any

OSC_STATES = ("idle", "working", "done", "blocked", "error", "clear")
_APP = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
_SEQUENCE = re.compile(
    r"\x1b\]7501;"
    r"(?P<body>[^\x07\x1b]{1,256}?)"
    r"(?:\x07|\x1b\\)"
)


class Osc7501Error(ValueError):
    """The OSC 7501 text is missing, malformed or uses an unsupported value."""


def encode_osc7501(*, app: str, state: str) -> str:
    """Return the OSC 7501 sequence for an explicit app/state pair."""
    if state not in OSC_STATES:
        raise Osc7501Error(f"unsupported OSC 7501 state: {state!r}")
    if not _APP.fullmatch(app):
        raise Osc7501Error(f"unsupported OSC 7501 app label: {app!r}")
    # ST terminator (ESC \\) matches Core/App documentation and the public
    # Cursor workaround on herdr-app#98; BEL is accepted on decode only.
    return f"\x1b]7501;state={state}:app={app}\x1b\\"


def decode_osc7501(raw: str) -> dict[str, str]:
    """Parse one OSC 7501 sequence into ``{"app", "state"}``."""
    match = _SEQUENCE.fullmatch(raw)
    if match is None:
        raise Osc7501Error("not a single OSC 7501 sequence")
    fields: dict[str, str] = {}
    for part in match.group("body").split(":"):
        if "=" not in part:
            raise Osc7501Error("malformed OSC 7501 field")
        key, value = part.split("=", 1)
        if key in fields or key not in {"state", "app"} or not value:
            raise Osc7501Error("malformed OSC 7501 field")
        fields[key] = value
    if "state" not in fields or "app" not in fields:
        raise Osc7501Error("OSC 7501 requires state and app")
    if fields["state"] not in OSC_STATES:
        raise Osc7501Error(f"unsupported OSC 7501 state: {fields['state']!r}")
    if not _APP.fullmatch(fields["app"]):
        raise Osc7501Error(f"unsupported OSC 7501 app label: {fields['app']!r}")
    return {"app": fields["app"], "state": fields["state"]}


def osc7501_contract() -> dict[str, Any]:
    """Publish the portable codec boundary for docs and synthetic fixtures."""
    return {
        "schema_version": 1,
        "protocol": "OSC 7501",
        "source": "herdr-core skill: status comes from the program's OSC 7501 reports",
        "states": list(OSC_STATES),
        "encoding": "ESC ] 7501 ; state=<state>:app=<app> ESC \\",
        "side_effects": "none",
        "does_not": [
            "write to a TTY or pane",
            "call hc report (absent in Core 0.1.23)",
            "talk to the legacy herdr TUI pane.report_agent* socket API",
            "invent working/idle/done without an explicit caller-supplied state",
            "install provider hooks or change live App layout",
        ],
        "core_report": {
            "installed_hc": "0.1.23",
            "hc_report": "absent",
            "upstream": "https://github.com/herdrdev/herdr-core/issues/42",
        },
    }
