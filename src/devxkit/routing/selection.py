"""Pure, deterministic route selection from declared policy and observed evidence.

``select_route`` performs no I/O: identical inputs always yield identical
output. Quota is judged per provider from a ``usage_quota`` snapshot:

* ``verified``: native snapshot, every numeric window fresh with capacity left
  and ordinary usage not disallowed. A window only counts as numeric when
  ``percent_remaining`` is a finite number in ``0..100``.
* ``exhausted``: a fresh window with no capacity, a rejected status that has
  not provably reset, or ``ordinary_usage_allowed`` false. Always excluded.
* ``unverified``: stale, unknown or malformed evidence — including a
  non-finite or out-of-range percentage. Never claimed available; eligible
  only when the candidate explicitly allows it, and ranked below every
  verified candidate.
"""

from __future__ import annotations

import math
from typing import Any

from devxkit.agent.backends import DEFAULT_BACKEND_DEFINITIONS

from .policy import CURSOR_ACP, Candidate, RoutingPolicy, complexity_rank

PLAN_SCHEMA_VERSION = 1
CLI_COMMAND = {
    "codex": "codex",
    "claude": "claude",
    "opencode": "opencode",
    "cursor": "cursor-agent",
}
ACP_TOOLS = ("acpx", "wsk-cursor-agent")
ACP_MODEL = "default[]"
ACP_MODEL_LABEL = "Auto"
_REJECTED = {"rejected", "blocked", "exhausted", "denied"}


def costly_backend(provider: str) -> bool:
    """Backend metadata marks a provider costly/manual (Cursor by default)."""
    backend = DEFAULT_BACKEND_DEFINITIONS.get(provider)
    return backend is not None and (backend.manual_only or backend.cost_profile == "high")


def _percent(window: dict[str, Any]) -> tuple[bool, float | None]:
    """Classify ``percent_remaining`` as ``(malformed, value)``.

    The value is a real, finite number within ``0..100`` or ``None``;
    booleans are absent (never numeric), and a non-finite or out-of-range
    number is malformed evidence that must not produce a false ``verified``.
    """
    remaining = window.get("percent_remaining")
    if isinstance(remaining, bool) or not isinstance(remaining, int | float):
        return False, None
    if not math.isfinite(remaining) or not 0 <= remaining <= 100:
        return True, None
    return False, float(remaining)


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
    malformed = False
    for window in windows:
        freshness = window.get("freshness")
        bad_percent, remaining = _percent(window)
        if remaining is not None and freshness == "fresh" and remaining <= 0:
            return {"state": "exhausted", "reason": "fresh window exhausted", "headroom": 0.0}
        raw_status = window.get("status")
        if isinstance(raw_status, str) and raw_status.lower() in _REJECTED and freshness != "stale":
            return {"state": "exhausted", "reason": "window status rejected", "headroom": None}
        if bad_percent:
            malformed = True
        if remaining is None or freshness != "fresh":
            all_fresh_numeric = False
        elif headroom is None or remaining < headroom:
            headroom = remaining
    if status == "available" and all_fresh_numeric:
        return {"state": "verified", "reason": "fresh native quota windows", "headroom": headroom}
    if malformed:
        return {
            "state": "unverified",
            "reason": "window percent_remaining is malformed (must be finite 0..100)",
            "headroom": None,
        }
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
    tools: dict[str, bool] | None = None,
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
    if candidate.transport == CURSOR_ACP:
        present = tools or {}
        if not present.get("acpx"):
            reasons.append("acpx_not_installed")
        if not present.get("wsk-cursor-agent"):
            reasons.append("wsk_cursor_agent_not_installed")
    state = quota_judgement["state"]
    if state == "exhausted":
        reasons.append("quota_exhausted")
    elif state == "unverified" and (
        candidate.transport == CURSOR_ACP or not candidate.allow_unverified_quota
    ):
        reasons.append("quota_unverified")
    return list(dict.fromkeys(reasons))


def _transport_fields(candidate: Candidate) -> dict[str, str]:
    if candidate.transport != CURSOR_ACP:
        return {}
    return {
        "transport": CURSOR_ACP,
        "acp_model": ACP_MODEL,
        "acp_model_label": ACP_MODEL_LABEL,
    }


def select_route(
    policy: RoutingPolicy,
    *,
    complexity: str,
    capabilities: frozenset[str],
    cli: dict[str, dict[str, Any]],
    quota: dict[str, dict[str, Any] | None],
    tools: dict[str, bool] | None = None,
    rejected: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Return the deterministic plan; ``selected`` is ``None`` when nothing qualifies."""
    ranked: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    excluded: list[dict[str, Any]] = []
    for candidate in policy.candidates:
        provider_cli = cli.get(candidate.provider, {"installed": False})
        judgement = judge_quota(quota.get(candidate.provider))
        reasons = _exclusion(
            candidate, policy, complexity, capabilities, provider_cli, judgement, tools
        )
        if rejected and (candidate.provider, candidate.model) in rejected:
            reasons.append("observed_resource_exhausted")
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
            **_transport_fields(candidate),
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
