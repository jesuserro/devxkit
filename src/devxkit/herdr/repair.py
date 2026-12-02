"""Conservative explicit repair of lost DevXKit family workspace metadata.

Herdr's native display tokens (``devxkit_family``) do not survive a server
restart or session restoration. Observation keeps working through the
exact-pane-cwd fallback, but ownership-verified operations — cleanup,
reconcile — refuse a workspace without its token, which is exactly why an
owned-observer cleanup dry-run can refuse after a session restoration.

Repair re-attaches the family token to one workspace, but only with
**independent evidence**, never the label alone:

* **Git-family proof** — every readable pane cwd is resolved through the
  canonical Git common dir; all resolvable panes must agree on one family and
  at least one must resolve. Unresolvable (deleted historic) panes are
  tolerated only when they carry a native observer token.
* **DevXKit ownership proof** — at least one pane carries a native
  ``devxkit_observer`` token, so a purely human workspace can never acquire a
  family token (a token would let future syncs claim it as the family space).
* **Label consistency** — the workspace label still matches one of that
  family's known label shapes (generic or configured alias); the label is
  supporting evidence, never identity.
* **Optional operator cross-check** — ``--expect-cwd`` must resolve to the
  same family when given.

A workspace that already carries a different family token is refused, and
anything unknown or ambiguous is refused (HOLD), never guessed. Dry-run is the
default; ``--apply`` re-verifies every condition immediately before the single
``workspace report-metadata`` call and verifies the token afterwards. No tab,
pane, process or server state is moved, closed or started, and native logs are
untouched.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps
from .layout import (
    PANE_TOKEN,
    RepoFamily,
    family_from_workspace_token,
    family_label,
    resolve_repo_family,
)
from .observe import _pane_list, _string, _workspace_list
from .panes import SESSION_NAME_RE
from .session import SessionSelection

REPAIR_NOTE = (
    "reattaches one display-only family token after independent Git and observer "
    "proof; no tab, pane, process or server state moves, and native logs stay untouched"
)


def plan_workspace_repair(
    *,
    workspace_id: str | None = None,
    expect_cwd: str | None = None,
    apply: bool = False,
    session: str | None = None,
    aliases: Mapping[str, str] | None = None,
    deps: HerdrDeps | None = None,
    selection: SessionSelection | None = None,
) -> dict[str, Any]:
    """Plan (dry-run default) or apply re-attaching one lost family token."""
    if workspace_id is None or not workspace_id.strip():
        raise HerdrDistributionError("repair needs one exact --workspace id")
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

    verified = _verify(prefix, workspace_id, expect_cwd, aliases or {}, effective)
    report: dict[str, Any] = {
        "server": "running",
        "session": selection.as_payload(),
        "workspace_id": workspace_id,
        **verified,
        "apply": apply,
        "note": REPAIR_NOTE,
    }
    if report["action"] != "verified":
        return report
    if not apply:
        report["action"] = "would_repair"
        return report

    # Recheck immediately before the one metadata mutation.
    recheck = _verify(prefix, workspace_id, expect_cwd, aliases or {}, effective)
    if recheck["action"] != "verified" or recheck["family"] != report["family"]:
        report["action"] = "refused_on_recheck"
        report["reason"] = "workspace state changed since the plan; nothing was touched — " + (
            recheck.get("reason") or "identity changed"
        )
        report["checks"] = report["checks"] + recheck["checks"]
        return report
    completed = _run(
        effective.run,
        [
            *prefix,
            "workspace",
            "report-metadata",
            workspace_id,
            "--source",
            "devxkit",
            "--token",
            f"devxkit_family={report['family']['identity']}",
        ],
        timeout=10,
    )
    if completed.returncode != 0:
        report["action"] = "failed"
        report["reason"] = "herdr workspace report-metadata failed; nothing else was touched"
        return report
    after = _workspace_list(prefix, effective)
    token_ok = any(
        _string(item.get("workspace_id")) == workspace_id
        and family_from_workspace_token(item.get("tokens")) == report["family"]["identity"]
        for item in after or []
    )
    if not token_ok:
        report["action"] = "failed"
        report["reason"] = (
            "report-metadata returned success but the token is not attached; re-inspect"
        )
        return report
    report["action"] = "repaired"
    return report


def _verify(
    prefix: list[str],
    workspace_id: str,
    expect_cwd: str | None,
    aliases: Mapping[str, str],
    deps: HerdrDeps,
) -> dict[str, Any]:
    """Read-only verification of one workspace's pane-proven family identity."""
    workspaces = _workspace_list(prefix, deps)
    if workspaces is None:
        return _refusal("unknown", "server state became unavailable")
    workspace = next(
        (item for item in workspaces if _string(item.get("workspace_id")) == workspace_id), None
    )
    if workspace is None:
        return _refusal("refused", "the workspace no longer exists")
    label = _string(workspace.get("label"))
    token = family_from_workspace_token(workspace.get("tokens"))
    checks: list[dict[str, Any]] = []

    panes = _safe_panes(prefix, workspace_id, deps)
    if not panes:
        return {
            **_refusal("refused", "no readable panes to prove the repository family"),
            "checks": checks,
            "workspace_label": label,
        }
    derived: RepoFamily | None = None
    resolvable = 0
    observer_panes = 0
    for pane in panes:
        cwd = _string(pane.get("cwd"))
        family = resolve_repo_family(cwd) if cwd is not None else None
        tokens = pane.get("tokens")
        has_observer = isinstance(tokens, dict) and _string(tokens.get(PANE_TOKEN)) is not None
        if family is not None:
            if derived is not None and family.identity != derived.identity:
                return {
                    **_refusal(
                        "refused",
                        "panes resolve to different repository families; ambiguous, "
                        "nothing repaired",
                    ),
                    "checks": checks,
                    "workspace_label": label,
                }
            derived = family
            resolvable += 1
        elif not has_observer:
            return {
                **_refusal(
                    "refused",
                    "a pane cwd is unresolvable and carries no observer token; ownership "
                    "unproven, nothing repaired",
                ),
                "checks": checks,
                "workspace_label": label,
            }
        if has_observer:
            observer_panes += 1
    if derived is None or resolvable == 0:
        return {
            **_refusal(
                "refused",
                "no pane resolves through Git to a repository family; nothing repaired",
            ),
            "checks": checks,
            "workspace_label": label,
        }
    checks.append(
        {
            "name": "independent_git_family",
            "result": "pass",
            "detail": (
                f"{resolvable} pane cwd(s) resolve to family {derived.name}/"
                f"{derived.identity} via the Git common dir"
            ),
        }
    )
    if observer_panes == 0:
        return {
            **_refusal(
                "refused",
                "no pane carries a native DevXKit observer token; a purely human "
                "workspace never acquires a family token",
            ),
            "checks": checks,
            "workspace_label": label,
        }
    checks.append(
        {
            "name": "devxkit_observer_ownership",
            "result": "pass",
            "detail": f"{observer_panes} pane(s) carry the native observer token",
        }
    )

    label_shapes = {family_label(derived), family_label(derived, aliases=aliases)}
    if label not in label_shapes:
        return {
            **_refusal(
                "refused",
                "the workspace label does not match this family's known label shapes "
                "(generic or configured alias); consistency unproven, nothing repaired",
            ),
            "checks": checks,
            "workspace_label": label,
        }
    checks.append(
        {
            "name": "label_consistency",
            "result": "pass",
            "detail": f"label {label!r} matches a known shape of family {derived.identity}",
        }
    )

    if expect_cwd is not None:
        expected = resolve_repo_family(expect_cwd)
        if expected is None:
            return {
                **_refusal("refused", "--expect-cwd is not an existing directory"),
                "checks": checks,
                "workspace_label": label,
            }
        if expected.identity != derived.identity:
            return {
                **_refusal(
                    "refused",
                    f"--expect-cwd resolves to family {expected.name}/{expected.identity}, "
                    f"not the pane-proven {derived.identity}; mismatch, nothing repaired",
                ),
                "checks": checks,
                "workspace_label": label,
            }
        checks.append(
            {
                "name": "expect_cwd_confirmed",
                "result": "pass",
                "detail": f"--expect-cwd resolves to the same family {derived.identity}",
            }
        )

    if token is not None:
        if token == derived.identity:
            return {
                **_current(label, derived),
                "checks": checks,
                "evidence": _evidence(resolvable, observer_panes, expect_cwd),
            }
        return {
            **_refusal(
                "refused",
                f"the workspace already carries family token {token}; refusing to overwrite",
            ),
            "checks": checks,
            "workspace_label": label,
        }

    return {
        "action": "verified",
        "reason": None,
        "workspace_label": label,
        "checks": checks,
        "family": {
            "name": derived.name,
            "identity": derived.identity,
            "source": derived.source,
        },
        "evidence": _evidence(resolvable, observer_panes, expect_cwd),
    }


def _safe_panes(prefix: list[str], workspace_id: str, deps: HerdrDeps) -> list[dict[str, Any]]:
    try:
        return _pane_list(prefix, workspace_id, deps)
    except HerdrDistributionError:
        return []


def _evidence(resolvable: int, observer_panes: int, expect_cwd: str | None) -> dict[str, Any]:
    return {
        "resolvable_panes": resolvable,
        "observer_token_panes": observer_panes,
        "expect_cwd": expect_cwd,
        "method": (
            "git rev-parse --git-common-dir per pane cwd plus native observer tokens; "
            "labels are supporting evidence, never identity"
        ),
    }


def _current(label: str | None, family: RepoFamily) -> dict[str, Any]:
    return {
        "action": "current",
        "reason": "the family token is already attached; nothing to repair",
        "workspace_label": label,
        "family": {"name": family.name, "identity": family.identity, "source": family.source},
    }


def _refusal(action: str, reason: str) -> dict[str, Any]:
    return {"action": action, "reason": reason}
