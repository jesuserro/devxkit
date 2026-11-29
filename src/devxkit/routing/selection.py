"""Pure, deterministic route selection from declared policy and observed evidence.

``select_route`` performs no I/O: identical inputs always yield identical
output. Quota is judged per provider from a ``usage_quota`` snapshot:

* ``verified``: native snapshot, every numeric window fresh with capacity left
  and ordinary usage not disallowed.
* ``exhausted``: a fresh window with no capacity, a rejected status that has
  not provably reset, or ``ordinary_usage_allowed`` false. Always excluded.
* ``unverified``: stale, unknown or error evidence. Never claimed available;
  eligible only when the candidate explicitly allows it, and ranked below
  every verified candidate.
"""

from __future__ import annotations

from typing import Any

from devxkit.agent.backends import DEFAULT_BACKEND_DEFINITIONS

from .policy import Candidate, RoutingPolicy, complexity_rank

PLAN_SCHEMA_VERSION = 1
CLI_COMMAND = {
    "codex": "codex",
    "claude": "claude",
    "opencode": "opencode",
    "cursor": "cursor-agent",
}
_REJECTED = {"rejected", "blocked", "exhausted", "denied"}


def costly_backend(provider: str) -> bool:
    """Backend metadata marks a provider costly/manual (Cursor by default)."""
    backend = DEFAULT_BACKEND_DEFINITIONS.get(provider)
    return backend is not None and (backend.manual_only or backend.cost_profile == "high")


def judge_quota(quota: dict[str, Any] | None) -> dict[str, Any]:
    """Classify one provider quota snapshot as verified / exhausted / unverified."""
    if not isinstance(quota, dict):
        return {"state": "unverified", "reason": "no quota snapshot", "headroom": None}
    if quota.get("ordinary_usage_allowed") is False:
        return {"state": "exhausted", "reason": "ordinary_usage_allowed=false", "headroom": None}
    status = quota.get("status")
    windows = [w for w in quota.get("windows") or [] if isinstance(w, dict)]
    headroom: float | None = None
    all_fresh_numeric = bool(windows)
    for window in windows:
        freshness = window.get("freshness")
        remaining = window.get("percent_remaining")
        numeric = isinstance(remaining, int | float) and not isinstance(remaining, bool)
        if numeric and freshness == "fresh" and remaining <= 0:
            return {"state": "exhausted", "reason": "fresh window exhausted", "headroom": 0.0}
        raw_status = window.get("status")
        if isinstance(raw_status, str) and raw_status.lower() in _REJECTED and freshness != "stale":
            return {"state": "exhausted", "reason": "window status rejected", "headroom": None}
        if not (numeric and freshness == "fresh"):
            all_fresh_numeric = False
        elif headroom is None or remaining < headroom:
            headroom = float(remaining)
    if status == "available" and all_fresh_numeric:
        return {"state": "verified", "reason": "fresh native quota windows", "headroom": headroom}
    reason = quota.get("reason") if isinstance(quota.get("reason"), str) else None
    if reason is None:
        reason = f"quota status {status!r} is not a fresh numeric snapshot"
    return {"state": "unverified", "reason": reason, "headroom": None}


def _exclusion(
    candidate: Candidate,
    policy: RoutingPolicy,
    complexity: str,
    capabilities: frozenset[str],
    cli: dict[str, Any],
    quota_judgement: dict[str, Any],
) -> list[str]:
    """Return every exclusion reason (empty list means eligible), in fixed order."""
    reasons: list[str] = []
    if candidate.billing != "subscription":
        if policy.subscription_only:
            reasons.append("paid_billing_not_allowed")
        elif not candidate.cost_authorized:
            reasons.append("cost_policy_required")
    if costly_backend(candidate.provider) and not candidate.cost_authorized:
        reasons.append("cost_policy_required")
    if complexity_rank(complexity) > complexity_rank(candidate.max_complexity):
        reasons.append("complexity_above_ceiling")
    missing = sorted(capabilities - candidate.capabilities)
    if missing:
        reasons.append("capability_missing:" + ",".join(missing))
    if not cli.get("installed"):
        reasons.append("cli_not_installed")
    state = quota_judgement["state"]
    if state == "exhausted":
        reasons.append("quota_exhausted")
    elif state == "unverified" and not candidate.allow_unverified_quota:
        reasons.append("quota_unverified")
    return list(dict.fromkeys(reasons))


def select_route(
    policy: RoutingPolicy,
    *,
    complexity: str,
    capabilities: frozenset[str],
    cli: dict[str, dict[str, Any]],
    quota: dict[str, dict[str, Any] | None],
) -> dict[str, Any]:
    """Return the deterministic plan; ``selected`` is ``None`` when nothing qualifies."""
    ranked: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    excluded: list[dict[str, Any]] = []
    for candidate in policy.candidates:
        provider_cli = cli.get(candidate.provider, {"installed": False})
        judgement = judge_quota(quota.get(candidate.provider))
        reasons = _exclusion(candidate, policy, complexity, capabilities, provider_cli, judgement)
        entry: dict[str, Any] = {
            "provider": candidate.provider,
            "model": candidate.model,
            "billing": candidate.billing,
            "priority": candidate.priority,
            "cli": {"installed": bool(provider_cli.get("installed"))},
            "quota": {
                "state": judgement["state"],
                "reason": judgement["reason"],
                "headroom_percent": judgement["headroom"],
            },
        }
        if reasons:
            entry["reasons"] = reasons
            excluded.append(entry)
            continue
        tier = 0 if judgement["state"] == "verified" else 1
        entry["tier"] = "verified" if tier == 0 else "unverified"
        entry["reasons"] = [
            "policy_allows",
            "cli_installed",
            "quota_verified" if tier == 0 else "quota_unverified_allowed_by_policy",
        ]
        headroom = judgement["headroom"] if judgement["headroom"] is not None else -1.0
        ranked.append(
            ((tier, candidate.priority, -headroom, candidate.provider, candidate.model), entry)
        )
    ranked.sort(key=lambda item: item[0])
    excluded.sort(key=lambda e: (e["provider"], e["model"]))
    ordered = [entry for _, entry in ranked]
    for position, entry in enumerate(ordered, start=1):
        entry["rank"] = position
    selected = ordered[0] if ordered else None
    return {
        "complexity": complexity,
        "capabilities": sorted(capabilities),
        "subscription_only": policy.subscription_only,
        "selected": selected,
        "ranked": ordered,
        "excluded": excluded,
        "fallback": None,
        "no_route_reason": None if selected else "no declared candidate qualifies; see excluded",
    }
