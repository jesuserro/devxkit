"""Dry-run-first retirement of provably completed legacy observer workspaces.

A legacy v1.1 observer workspace (label ``DXK observe <agent> <key16>``) is a
whole single-session workspace DevXKit created before the native family
layout. It keeps working forever, but after its task is verified complete the
operator may want the duplicate space gone. Retirement closes exactly one
such workspace — and only when ownership is proven by **independent native
provenance**: the label's embedded session key must match the pane's native
observer token exactly, the workspace must hold exactly one tab with exactly
that one idle pane, and the director must assert verified completion. A lost
token, a busy pane, a second tab, a foreign or human workspace, or anything
unreadable is **HOLD**: reported and refused, never a deletion target.

Dry-run is the default; ``--apply`` re-verifies every condition immediately
before the single ``herdr tab close`` (closing the only tab retires the
observer-only workspace) and verifies the pane is gone afterwards. Native
logs, checkpoints and CI evidence live outside Herdr and are never touched.
"""

from __future__ import annotations

import re
from typing import Any

from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps
from .layout import PANE_TOKEN
from .observe import (
    OBSERVER_LABEL_PREFIX,
    _pane_available,
    _pane_list,
    _string,
    _workspace_list,
)
from .panes import SESSION_NAME_RE
from .session import SessionSelection

LEGACY_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
_LEGACY_AGENT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
TASK_COMPLETE_FLAG = "--verified-complete"
AUTHORIZATION_NOTE = (
    "director asserts verified task completion (exit evidence, native gate, "
    "exact-head CI when applicable); observer idleness never proves completion"
)
RETIRE_NOTE = (
    "retires one provably completed legacy observer workspace; active, unknown, "
    "human and family workspaces and native logs are never touched"
)


def plan_legacy_retirement(
    *,
    workspace_id: str | None = None,
    apply: bool = False,
    task_complete: bool = False,
    session: str | None = None,
    deps: HerdrDeps | None = None,
    selection: SessionSelection | None = None,
) -> dict[str, Any]:
    """Plan (dry-run default) or retire one completed legacy observer workspace."""
    if workspace_id is None or not workspace_id.strip():
        raise HerdrDistributionError("retirement needs one exact --legacy-workspace id")
    if session is not None and not SESSION_NAME_RE.match(session):
        raise HerdrDistributionError("invalid Herdr session name")
    if selection is None:
        selection = SessionSelection(session, "explicit" if session else "default")
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    prefix = [herdr_bin] + (["--session", selection.name] if selection.name else [])

    workspaces = _workspace_list(prefix, effective)
    if workspaces is None:
        return {
            "server": "not_running",
            "session": selection.as_payload(),
            "action": "refused",
            "reason": "no Herdr server to inspect",
            "checks": [],
        }

    inspection = _inspect(prefix, workspace_id, effective)
    report: dict[str, Any] = {
        "server": "running",
        "session": selection.as_payload(),
        "workspace_id": workspace_id,
        "apply": apply,
        **inspection,
        "note": RETIRE_NOTE,
    }
    if report["action"] != "verified":
        return report

    if not task_complete:
        report["checks"].append(
            {
                "name": "director_completion_authorization",
                "result": "fail",
                "detail": f"missing {TASK_COMPLETE_FLAG}; {AUTHORIZATION_NOTE}",
            }
        )
        report["action"] = "refused"
        report["reason"] = (
            f"explicit director completion authorization missing ({TASK_COMPLETE_FLAG})"
        )
        return report
    report["checks"].append(
        {
            "name": "director_completion_authorization",
            "result": "pass",
            "detail": AUTHORIZATION_NOTE,
        }
    )
    report["task_complete"] = True

    if not apply:
        report["action"] = "would_retire"
        return report

    recheck = _inspect(prefix, workspace_id, effective)
    if recheck["action"] != "verified" or recheck.get("target") != report.get("target"):
        report["action"] = "refused_on_recheck"
        report["reason"] = "state changed before mutation; nothing was touched — " + (
            recheck.get("reason") or "observer identity changed"
        )
        report["checks"] = report["checks"] + recheck["checks"]
        return report
    target = report["target"]
    completed = _run(effective.run, [*prefix, "tab", "close", target["tab_id"]], timeout=10)
    if completed.returncode != 0:
        report["action"] = "refused"
        report["reason"] = "herdr tab close failed; nothing else was touched"
        return report
    # Closing the only tab retires the observer-only workspace: Herdr may
    # remove it outright, which is itself the verified post-state.
    after = _workspace_list(prefix, effective)
    if after is not None and not any(
        _string(item.get("workspace_id")) == workspace_id for item in after
    ):
        report["workspace_removed"] = True
        report["action"] = "retired"
        return report
    try:
        panes_after = _pane_list(prefix, workspace_id, effective)
    except HerdrDistributionError:
        report["action"] = "unknown"
        report["reason"] = "close requested; post-close pane state unavailable, re-inspect"
        return report
    still_present = any(pane.get("pane_id") == target["pane_id"] for pane in panes_after)
    if still_present:
        report["action"] = "refused"
        report["reason"] = "tab close returned but the observer pane still exists; re-inspect"
        return report
    report["workspace_removed"] = False
    report["action"] = "retired"
    return report


def _inspect(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> dict[str, Any]:
    """Read-only verification of one legacy observer workspace."""
    workspaces = _workspace_list(prefix, deps)
    if workspaces is None:
        return _refusal("unknown", "server state became unavailable", [])
    workspace = next(
        (item for item in workspaces if _string(item.get("workspace_id")) == workspace_id), None
    )
    if workspace is None:
        return _refusal("refused", "the workspace no longer exists", [])
    label = _string(workspace.get("label"))
    if label is None or not label.startswith(OBSERVER_LABEL_PREFIX):
        return _refusal(
            "refused",
            "not a legacy DevXKit observer workspace (label does not start with "
            f"{OBSERVER_LABEL_PREFIX!r}); untouched",
            [],
        )
    tokens = label.split()
    if tokens[:3] == ["DXK", "observe", "log"] and len(tokens) >= 7:
        agent, session_prefix, key = tokens[-3:]
        if len(session_prefix) != 8:
            return _refusal("refused", "invalid legacy log session prefix; untouched", [])
    elif tokens[:2] == ["DXK", "observe"] and len(tokens) == 4:
        agent, key = tokens[2:]
    else:
        return _refusal("refused", "the legacy observer label is not parseable; untouched", [])
    if not _LEGACY_AGENT_RE.fullmatch(agent):
        return _refusal("refused", "invalid legacy observer agent; untouched", [])
    if not LEGACY_KEY_RE.fullmatch(key):
        return _refusal(
            "refused", "the legacy label carries no full 16-character key; untouched", []
        )
    checks: list[dict[str, Any]] = [
        {
            "name": "legacy_label_parsed",
            "result": "pass",
            "detail": f"agent {agent}, observer key {key}",
        }
    ]

    panes = _safe_panes(prefix, workspace_id, deps)
    if len(panes) != 1:
        return _refusal(
            "refused",
            "a legacy retirement target must hold exactly one pane; "
            "human or multi-pane workspaces are never touched",
            checks,
        )
    pane = panes[0]
    pane_id = _string(pane.get("pane_id"))
    tab_id = _string(pane.get("tab_id"))
    if pane_id is None or tab_id is None:
        return _refusal("refused", "the observer pane has no stable tab identity", checks)
    pane_tokens = pane.get("tokens")
    pane_tokens = pane_tokens if isinstance(pane_tokens, dict) else {}
    token_key = _string(pane_tokens.get(PANE_TOKEN))
    if token_key is None or token_key != key:
        return _refusal(
            "refused",
            "the pane has no native observer token matching the legacy label key "
            "(lost after a restart, or not a DevXKit observer); unknown ownership is "
            "HOLD, never a deletion target",
            checks,
        )
    checks.append(
        {
            "name": "native_observer_token",
            "result": "pass",
            "detail": f"pane token equals the label key {key}",
        }
    )
    tabs = _tab_count(prefix, workspace_id, deps)
    if tabs is None or tabs < 1:
        return _refusal("refused", "unable to verify the workspace holds a single tab", checks)
    if tabs > 1:
        return _refusal(
            "refused",
            "the workspace holds more than one tab; only a single-tab observer-only "
            "workspace is a retirement target",
            checks,
        )
    checks.append(
        {"name": "single_tab", "result": "pass", "detail": f"tab {tab_id} is the only tab"}
    )
    if not _pane_available(prefix, pane_id, deps):
        return _refusal(
            "refused",
            "the observer pane is busy or its process state is unknown (the bounded tail "
            "may still be running); never touched",
            checks,
        )
    checks.append(
        {
            "name": "idle_shell",
            "result": "pass",
            "detail": "only the shell is in the foreground; the bounded tail has ended",
        }
    )
    return {
        "action": "verified",
        "reason": None,
        "checks": checks,
        "target": {
            "workspace_id": workspace_id,
            "workspace_label": label,
            "tab_id": tab_id,
            "pane_id": pane_id,
            "observer_key": key,
            "agent": tokens[2],
        },
    }


def _safe_panes(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> list[dict[str, Any]]:
    try:
        return _pane_list(prefix, workspace_id, deps)
    except HerdrDistributionError:
        return []


def _tab_count(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> int | None:
    from .observe import _tab_list

    try:
        return len(_tab_list(prefix, workspace_id, deps))
    except HerdrDistributionError:
        return None


def _refusal(action: str, reason: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"action": action, "reason": reason, "checks": checks}
