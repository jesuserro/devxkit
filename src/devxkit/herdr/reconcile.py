"""Explicit reconciliation of DevXKit family workspace labels (issue #38).

Renames a family workspace to its configured display alias — and does nothing
else. Alias bindings come from the local Herdr preferences: each configured
path must be the canonical checkout of its Git family. A workspace is a rename
candidate only when exactly one workspace carries that family's identity token
or one of its known labels, and its panes prove the family:

* at least one pane cwd resolves to the configured canonical family;
* no pane resolves to another family (a resolvable conflict refuses);
* panes whose cwd no longer exists are tolerated only when they carry a native
  observer token (deleted historic observer worktrees).

Without any such proof (for example a human workspace that merely shares a
label) nothing is renamed. Collisions with another workspace's label refuse.
Dry-run is the default; ``--apply`` re-lists and re-verifies each candidate
immediately before its single ``herdr workspace rename`` (a display label only:
no tab, pane, process or server state is moved, closed or started).
"""

from __future__ import annotations

from typing import Any

from .config import HerdrConfig
from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps
from .layout import (
    PANE_TOKEN,
    RepoFamily,
    family_from_workspace_token,
    family_label,
    resolve_repo_family,
)
from .observe import (
    OBSERVER_LABEL_PREFIX,
    _safe_pane_list,
    _string,
    _workspace_list,
)
from .panes import SESSION_NAME_RE
from .session import SessionSelection


def plan_reconcile(
    *,
    session: str | None = None,
    config: HerdrConfig | None = None,
    apply: bool = False,
    deps: HerdrDeps | None = None,
    selection: SessionSelection | None = None,
) -> dict[str, Any]:
    """Plan (or apply) display-label reconciliation on one Herdr server."""
    if session is not None and not SESSION_NAME_RE.match(session):
        raise HerdrDistributionError("invalid Herdr session name")
    if selection is None:
        selection = SessionSelection(session, "explicit" if session else "default")
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")
    aliases = dict(config.aliases) if config is not None else {}
    prefix = [herdr_bin] + (["--session", selection.name] if selection.name else [])

    workspaces = _workspace_list(prefix, effective)
    if workspaces is None:
        return {
            "server": "not_running",
            "session": selection.as_payload(),
            "apply": apply,
            "note": "no Herdr server to reconcile",
        }

    bound: list[tuple[RepoFamily, str]] = []
    unbound: list[dict[str, Any]] = []
    for path, alias in sorted(aliases.items()):
        family = resolve_repo_family(path)
        if family is None:
            unbound.append({"alias": alias, "reason": "configured path is not a directory"})
        elif family.canonical_checkout != path:
            unbound.append(
                {"alias": alias, "reason": "configured path is not its family's canonical checkout"}
            )
        else:
            bound.append((family, alias))
    bound_identities = {family.identity for family, _alias in bound}

    legacy = [
        {
            "workspace_id": _string(item.get("workspace_id")),
            "label": _string(item.get("label")),
            "note": (
                "legacy v1.1 single-session observer workspace; kept working as-is, "
                "never migrated, renamed or closed by reconciliation"
            ),
        }
        for item in workspaces
        if (_string(item.get("label")) or "").startswith(OBSERVER_LABEL_PREFIX)
    ]
    other_families = [
        _string(item.get("workspace_id"))
        for item in workspaces
        if (token := family_from_workspace_token(item.get("tokens"))) is not None
        and token not in bound_identities
    ]

    candidates: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    current: list[str | None] = []
    absent: list[str] = []
    renamed: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for family, alias in bound:
        outcome = _evaluate(prefix, workspaces, family, alias, effective)
        status = outcome["status"]
        if status == "absent":
            absent.append(alias)
        elif status == "current":
            current.append(outcome["workspace_id"])
        elif status == "refused":
            refused.append(outcome)
        elif not apply:
            candidates.append({**outcome, "action": "would_rename"})
        else:
            renamed_or_failed = _apply_rename(prefix, family, alias, outcome, effective)
            if renamed_or_failed["action"] == "renamed":
                renamed.append(renamed_or_failed)
            else:
                failed.append(renamed_or_failed)

    payload: dict[str, Any] = {
        "server": "running",
        "session": selection.as_payload(),
        "apply": apply,
        "config": {
            "source": str(config.source) if config is not None else None,
            "aliases": len(aliases),
        },
        "candidates": renamed if apply else candidates,
        "refused": refused,
        "unsupported_legacy": legacy,
        "untouched": {
            "unbound_aliases": unbound,
            "no_workspace_yet": absent,
            "already_current": current,
            "other_family_workspaces": other_families,
        },
        "note": (
            "renaming changes a display label only; observers keep working through "
            "identity tokens, and nothing is migrated, closed or started"
        ),
    }
    if apply:
        payload["failed"] = failed
    return payload


def _apply_rename(
    prefix: list[str],
    family: RepoFamily,
    alias: str,
    planned: dict[str, Any],
    deps: HerdrDeps,
) -> dict[str, Any]:
    """Re-list and re-verify immediately before the one rename mutation."""
    fresh = _workspace_list(prefix, deps)
    recheck = (
        _evaluate(prefix, fresh, family, alias, deps)
        if fresh is not None
        else {"status": "refused", "reason": "server state unavailable at recheck"}
    )
    if (
        recheck["status"] != "would_rename"
        or recheck["workspace_id"] != planned["workspace_id"]
        or recheck["current_label"] != planned["current_label"]
    ):
        return {
            **planned,
            "action": "refused_on_recheck",
            "reason": recheck.get("reason", "workspace state changed since the plan"),
        }
    completed = _run(
        deps.run,
        [*prefix, "workspace", "rename", planned["workspace_id"], planned["desired_label"]],
        timeout=10,
    )
    if completed.returncode != 0:
        return {**planned, "action": "failed", "reason": "herdr workspace rename failed"}
    after = _workspace_list(prefix, deps)
    if after is not None and any(
        _string(item.get("workspace_id")) == planned["workspace_id"]
        and _string(item.get("label")) == planned["desired_label"]
        for item in after
    ):
        return {**planned, "action": "renamed"}
    return {
        **planned,
        "action": "failed",
        "reason": "rename reported success but the label did not change",
    }


def _evaluate(
    prefix: list[str],
    workspaces: list[dict[str, Any]],
    family: RepoFamily,
    alias: str,
    deps: HerdrDeps,
) -> dict[str, Any]:
    """Decide what reconciling one configured family would do (read-only)."""
    desired = family_label(family, aliases={family.canonical_checkout: alias})
    shapes = {desired, family_label(family)}
    matches = [
        item
        for item in workspaces
        if family_from_workspace_token(item.get("tokens")) == family.identity
        or _string(item.get("label")) in shapes
    ]
    if not matches:
        return {"status": "absent", "alias": alias}
    base = {"alias": alias, "desired_label": desired}
    if len(matches) > 1:
        return {
            **base,
            "status": "refused",
            "workspace_id": None,
            "reason": (
                f"{len(matches)} workspaces carry this family's identity or label "
                f"({', '.join(str(_string(m.get('workspace_id'))) for m in matches)}); "
                "ambiguous, nothing renamed"
            ),
        }
    workspace = matches[0]
    workspace_id = _string(workspace.get("workspace_id"))
    label = _string(workspace.get("label"))
    base |= {"workspace_id": workspace_id, "current_label": label}
    token = family_from_workspace_token(workspace.get("tokens"))
    if workspace_id is None:
        return {**base, "status": "refused", "reason": "workspace id unavailable"}
    if token is not None and token != family.identity:
        return {
            **base,
            "status": "refused",
            "reason": f"workspace token names another family ({token}); identity mismatch",
        }
    reason = _prove_family(prefix, workspace_id, family, deps)
    if reason is not None:
        return {**base, "status": "refused", "reason": reason}
    if label == desired:
        return {**base, "status": "current"}
    collision = next(
        (
            other
            for other in workspaces
            if other is not workspace and _string(other.get("label")) == desired
        ),
        None,
    )
    if collision is not None:
        return {
            **base,
            "status": "refused",
            "reason": (
                f"target label already in use by workspace "
                f"{_string(collision.get('workspace_id'))}; collision refused"
            ),
        }
    return {
        **base,
        "status": "would_rename",
        "family": {"name": family.name, "identity": family.identity, "source": family.source},
        "note": "identity verified; display label only, no state moved or closed",
    }


def _prove_family(
    prefix: list[str], workspace_id: str, family: RepoFamily, deps: HerdrDeps
) -> str | None:
    """``None`` when the panes prove the family; otherwise the refusal reason."""
    panes = _safe_pane_list(prefix, workspace_id, deps)
    if not panes:
        return "no readable panes to verify the repository family"
    valid = 0
    for pane in panes:
        cwd = _string(pane.get("cwd"))
        resolved = resolve_repo_family(cwd) if cwd is not None else None
        if resolved is not None:
            if resolved.family_key != family.family_key:
                return "a pane resolves to a different repository family; conflict, untouched"
            valid += 1
            continue
        tokens = pane.get("tokens")
        if not (isinstance(tokens, dict) and _string(tokens.get(PANE_TOKEN))):
            return (
                "a pane cwd is unresolvable and the pane has no observer token; "
                "ownership unproven, untouched"
            )
    if valid == 0:
        return "no pane proves the configured repository family; untouched"
    return None
