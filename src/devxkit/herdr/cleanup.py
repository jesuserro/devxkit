"""Narrow, explicit cleanup of completed DevXKit observer tabs (issue #38).

Cleanup closes exactly one observer tab this DevXKit created — never a real
agent, a human terminal, a whole workspace or a server. Before any mutation it
verifies, fail-closed, that the selected pane is the exact owned observer: a
native observer token with the deterministic session key, a workspace whose
native family token matches the pane's canonical Git family, a tab holding
exactly that one pane, and an idle shell (the bounded tail has ended). The
director must additionally authorize with ``--verified-complete`` after holding
verified completion evidence; observer idleness or a timeout never proves the
task. Dry-run is the default; ``--apply`` rechecks every condition immediately
before the one ``herdr tab close`` and verifies the pane is gone afterwards.
Legacy v1.1 observer workspaces and anything unverified, busy or unknown are
reported and refused, never closed. Logs, checkpoints and CI evidence are not
touched, and no agent, bridge or server is started or stopped.
"""

from __future__ import annotations

import re
from typing import Any

from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps
from .layout import (
    PANE_TOKEN,
    family_from_workspace_token,
    resolve_repo_family,
)
from .observe import (
    OBSERVER_LABEL_PREFIX,
    _pane_available,
    _pane_list,
    _string,
    _workspace_list,
)
from .panes import SESSION_NAME_RE, _json_or_none
from .session import SessionSelection

OBSERVER_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
TASK_COMPLETE_FLAG = "--verified-complete"
AUTHORIZATION_NOTE = (
    "director asserts verified task completion (exit evidence, native gate, "
    "exact-head CI when applicable); observer idleness never proves completion"
)


def plan_observer_cleanup(
    *,
    pane_id: str | None = None,
    observer_key: str | None = None,
    apply: bool = False,
    task_complete: bool = False,
    session: str | None = None,
    deps: HerdrDeps | None = None,
    selection: SessionSelection | None = None,
) -> dict[str, Any]:
    """Plan (dry-run default) or apply closing one completed observer tab."""
    if (pane_id is None) == (observer_key is None):
        raise HerdrDistributionError("select exactly one observer: --pane or --key")
    if pane_id is not None and not pane_id.strip():
        raise HerdrDistributionError("--pane must be a non-empty pane id")
    if observer_key is not None and not OBSERVER_KEY_RE.match(observer_key):
        raise HerdrDistributionError("--key must be the full 16-character observer key")
    if session is not None and not SESSION_NAME_RE.match(session):
        raise HerdrDistributionError("invalid Herdr session name")
    if selection is None:
        selection = SessionSelection(session, "explicit" if session else "default")
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    prefix = [herdr_bin] + (["--session", selection.name] if selection.name else [])

    inspection = _inspect(prefix, pane_id, observer_key, effective)
    if inspection["server"] == "not_running":
        return inspection
    report = inspection
    checks: list[dict[str, Any]] = inspection["checks"]
    if report["action"] != "verified":
        return report

    if not task_complete:
        checks.append(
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
    checks.append(
        {
            "name": "director_completion_authorization",
            "result": "pass",
            "detail": AUTHORIZATION_NOTE,
        }
    )
    report["task_complete"] = True

    if not apply:
        report["action"] = "would_close"
        return report

    # Recheck: every verified condition must still hold immediately before the
    # single close mutation; any drift refuses without touching anything.
    recheck = _inspect(prefix, pane_id, observer_key, effective)
    if recheck["action"] != "verified" or recheck.get("target") != report.get("target"):
        report["action"] = "refused"
        report["reason"] = (
            f"state changed before mutation; {recheck.get('reason') or 'observer identity changed'}"
        )
        report["checks"] = checks + recheck["checks"]
        return report
    target = report["target"]
    completed = _run(effective.run, [*prefix, "tab", "close", target["tab_id"]], timeout=10)
    if completed.returncode != 0:
        report["action"] = "refused"
        report["reason"] = "herdr tab close failed; nothing else was touched"
        return report
    try:
        panes_after = _pane_list(prefix, target["workspace_id"], effective)
    except HerdrDistributionError:
        report["action"] = "unknown"
        report["reason"] = "close requested; post-close pane state unavailable, re-inspect"
        return report
    still_present = any(
        isinstance(pane, dict) and pane.get("pane_id") == target["pane_id"] for pane in panes_after
    )
    if still_present:
        report["action"] = "refused"
        report["reason"] = "tab close returned but the observer pane still exists; re-inspect"
        return report
    report["action"] = "closed"
    report["note"] = (
        "closed one owned, idle observer tab; the external worker, native logs, "
        "checkpoints and CI evidence are outside Herdr and untouched"
    )
    return report


def _inspect(
    prefix: list[str], pane_id: str | None, observer_key: str | None, deps: HerdrDeps
) -> dict[str, Any]:
    """Read-only verification of the selected observer target."""
    workspaces = _workspace_list(prefix, deps)
    if workspaces is None:
        return {
            "server": "not_running",
            "action": "refused",
            "reason": "no Herdr server to inspect",
            "checks": [],
        }
    checks: list[dict[str, Any]] = []
    panes = _global_pane_list(prefix, deps)
    if panes is None:
        return _refusal(checks, "unknown", "unable to list Herdr panes")
    target_panes = [
        pane
        for pane in panes
        if (pane_id is not None and pane.get("pane_id") == pane_id)
        or (
            observer_key is not None
            and isinstance(pane.get("tokens"), dict)
            and pane["tokens"].get(PANE_TOKEN) == observer_key
        )
    ]
    if len(target_panes) > 1:
        return _refusal(
            checks,
            "refused",
            "several panes carry this observer identity; ambiguous, nothing closed",
        )
    if not target_panes:
        return _refusal(
            checks,
            "refused",
            "no pane matches the selected observer on this server",
        )
    pane = target_panes[0]
    checks.append(
        {"name": "selected_pane_exists", "result": "pass", "detail": str(pane.get("pane_id"))}
    )
    workspace_id = _string(pane.get("workspace_id"))
    tab_id = _string(pane.get("tab_id"))
    pane_id = _string(pane.get("pane_id")) or pane_id
    if workspace_id is None or tab_id is None or pane_id is None:
        return _refusal(checks, "refused", "the observer pane has no stable workspace/tab identity")
    workspace = next(
        (item for item in workspaces if _string(item.get("workspace_id")) == workspace_id), None
    )
    if workspace is None:
        return _refusal(checks, "refused", "the observer workspace no longer exists")
    label = _string(workspace.get("label"))
    if label is not None and label.startswith(OBSERVER_LABEL_PREFIX):
        report = _refusal(
            checks,
            "unsupported",
            "legacy v1.1 single-session observer workspace; cleanup closes only family "
            "tabs — retire the whole legacy workspace with `devxkit herdr cockpit "
            "retire` after verified completion, or close it manually after verifying it "
            "is an expired DevXKit observer",
        )
        report["target"] = {
            "workspace_id": workspace_id,
            "workspace_label": label,
            "tab_id": tab_id,
            "pane_id": pane_id,
        }
        return report

    # Exact owned-observer identity from the workspace-scoped pane record.
    scoped = [
        item
        for item in _safe_panes_of(prefix, workspace_id, deps)
        if item.get("pane_id") == pane_id
    ]
    if len(scoped) != 1:
        return _refusal(checks, "refused", "the observer pane is not visible in its workspace")
    tokens = scoped[0].get("tokens")
    tokens = tokens if isinstance(tokens, dict) else {}
    key = _string(tokens.get(PANE_TOKEN))
    if key is None or not OBSERVER_KEY_RE.fullmatch(key):
        return _refusal(
            checks,
            "refused",
            "the pane has no verified observer token (lost after a restart, or not "
            "a DevXKit observer); unverified, never closed",
        )
    if observer_key is not None and key != observer_key:
        return _refusal(checks, "refused", "the pane's observer token does not match --key")
    cwd = _string(scoped[0].get("cwd"))
    if cwd is None:
        return _refusal(
            checks, "refused", "the observer pane cwd is unavailable; identity unverifiable"
        )
    family = resolve_repo_family(cwd)
    workspace_token = family_from_workspace_token(workspace.get("tokens"))
    if workspace_token is None or (family is not None and workspace_token != family.identity):
        return _refusal(
            checks,
            "refused",
            "the workspace is not token-verified as the observer pane's canonical "
            "repository family (family display tokens do not survive a Herdr server "
            "restart or session restoration); unverified, never closed — after "
            "independent Git proof, `devxkit herdr cockpit repair` can re-attach the "
            "missing token, then re-run this cleanup",
        )
    # A deleted historic worktree cannot resolve a family; the exact observer
    # token plus the workspace family token remain the verified identity.
    detail = (
        f"observer key {key}; family {family.name}/{family.identity}"
        if family is not None
        else f"observer key {key}; worktree deleted, family {workspace_token} by workspace token"
    )
    checks.append({"name": "owned_observer_identity", "result": "pass", "detail": detail})

    workspace_panes = _safe_panes_of(prefix, workspace_id, deps)
    if len({item.get("tab_id") for item in workspace_panes}) < 2:
        return _refusal(
            checks,
            "refused",
            "this is the workspace's only tab; closing it would close the workspace "
            "(and possibly the server), so cleanup refuses it",
        )
    tab_panes = [item for item in workspace_panes if item.get("tab_id") == tab_id]
    if len(tab_panes) != 1 or tab_panes[0].get("pane_id") != pane_id:
        return _refusal(
            checks,
            "refused",
            "the observer tab must hold exactly this one pane; it does not, nothing closed",
        )
    checks.append(
        {
            "name": "single_pane_tab",
            "result": "pass",
            "detail": f"tab {tab_id} holds only pane {pane_id}",
        }
    )

    if not _pane_available(prefix, pane_id, deps):
        return _refusal(
            checks,
            "refused",
            "the observer pane is busy or its process state is unknown (the bounded "
            "tail may still be running); never touched",
        )
    checks.append(
        {
            "name": "idle_shell",
            "result": "pass",
            "detail": "only the shell is in the foreground; the bounded tail has ended",
        }
    )
    return {
        "server": "running",
        "action": "verified",
        "reason": None,
        "checks": checks,
        "target": {
            "workspace_id": workspace_id,
            "workspace_label": label,
            "tab_id": tab_id,
            "pane_id": pane_id,
            "observer_key": key,
            "cwd": cwd,
            "family": {
                "name": family.name if family is not None else None,
                "identity": workspace_token,
                "source": family.source if family is not None else "workspace-token",
            },
        },
    }


def _global_pane_list(prefix: list[str], deps: HerdrDeps) -> list[dict[str, Any]] | None:
    completed = _run(deps.run, [*prefix, "pane", "list"], timeout=10)
    if completed.returncode != 0:
        return None
    payload = _json_or_none(completed.stdout) or _json_or_none(completed.stderr)
    result = payload.get("result") if isinstance(payload, dict) else None
    raw = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(raw, list):
        return None
    return [item for item in raw if isinstance(item, dict)]


def _safe_panes_of(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> list[dict[str, Any]]:
    try:
        return _pane_list(prefix, workspace_id, deps)
    except HerdrDistributionError:
        return []


def _refusal(checks: list[dict[str, Any]], action: str, reason: str) -> dict[str, Any]:
    return {
        "server": "running",
        "action": action,
        "reason": reason,
        "checks": checks,
    }
