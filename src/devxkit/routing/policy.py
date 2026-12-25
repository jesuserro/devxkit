"""Declared per-project routing policy (``[devxkit.routing]``), strictly validated.

The policy is an explicit allowlist: only declared provider/model pairs can be
routed, only with the capabilities and complexity ceiling declared for them.
Nothing here reads credentials; ``subscription_only`` must be an explicit
boolean, and costly or metered backends need an explicit per-candidate cost
authorization that no default grants.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

POLICY_SCHEMA_VERSION = 1
MAX_POLICY_BYTES = 64 * 1024
MAX_CANDIDATES = 16
MAX_CAPABILITIES = 16
PROVIDERS = ("codex", "claude", "opencode", "cursor")
COMPLEXITIES = ("low", "medium", "high")
BILLING = ("subscription", "metered")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
_CAPABILITY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
CURSOR_ACP = "cursor-acp"
_CANDIDATE_KEYS = {
    "provider",
    "model",
    "billing",
    "capabilities",
    "max_complexity",
    "priority",
    "allow_unverified_quota",
    "cost_authorized",
    "transport",
}


class PolicyError(ValueError):
    """The routing policy is missing, malformed or unsafe; nothing was routed."""


@dataclass(frozen=True, slots=True)
class Candidate:
    provider: str
    model: str
    billing: str
    capabilities: frozenset[str]
    max_complexity: str
    priority: int
    allow_unverified_quota: bool
    cost_authorized: bool
    transport: str | None = None


@dataclass(frozen=True, slots=True)
class RoutingPolicy:
    subscription_only: bool
    candidates: tuple[Candidate, ...]


def complexity_rank(value: str) -> int:
    return COMPLEXITIES.index(value)


def _bool(table: dict[str, Any], key: str, default: bool, where: str) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise PolicyError(f"{where}.{key} must be a boolean")
    return value


def _candidate(raw: Any, index: int) -> Candidate:
    where = f"candidates[{index}]"
    if not isinstance(raw, dict):
        raise PolicyError(f"{where} must be a table")
    unknown = sorted(set(raw) - _CANDIDATE_KEYS)
    if unknown:
        raise PolicyError(f"{where} has unknown keys: {', '.join(unknown)}")
    provider = raw.get("provider")
    if provider not in PROVIDERS:
        raise PolicyError(f"{where}.provider must be one of {', '.join(PROVIDERS)}")
    model = raw.get("model")
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
        raise PolicyError(f"{where}.model must be a bounded model identifier")
    billing = raw.get("billing")
    if billing not in BILLING:
        raise PolicyError(f"{where}.billing must be explicit: one of {', '.join(BILLING)}")
    capabilities = raw.get("capabilities")
    if (
        not isinstance(capabilities, list)
        or not capabilities
        or len(capabilities) > MAX_CAPABILITIES
        or not all(isinstance(c, str) and _CAPABILITY_RE.fullmatch(c) for c in capabilities)
    ):
        raise PolicyError(f"{where}.capabilities must be 1-{MAX_CAPABILITIES} lower-case tokens")
    max_complexity = raw.get("max_complexity")
    if max_complexity not in COMPLEXITIES:
        raise PolicyError(f"{where}.max_complexity must be one of {', '.join(COMPLEXITIES)}")
    priority = raw.get("priority", 100)
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 10000:
        raise PolicyError(f"{where}.priority must be an integer 0..10000")
    transport = raw.get("transport")
    if "transport" in raw:
        if transport != CURSOR_ACP:
            raise PolicyError(f"{where}.transport must be {CURSOR_ACP!r} when declared")
        if provider != "cursor" or model != "auto" or billing != "subscription":
            raise PolicyError(
                f"{where}.transport {CURSOR_ACP} requires provider cursor, "
                "model auto and billing subscription"
            )
    return Candidate(
        provider=provider,
        model=model,
        billing=billing,
        capabilities=frozenset(capabilities),
        max_complexity=max_complexity,
        priority=priority,
        allow_unverified_quota=_bool(raw, "allow_unverified_quota", False, where),
        cost_authorized=_bool(raw, "cost_authorized", False, where),
        transport=transport if transport == CURSOR_ACP else None,
    )


def parse_policy(payload: dict[str, Any]) -> RoutingPolicy:
    """Validate the ``devxkit.routing`` table (or a top-level equivalent)."""
    table = payload.get("devxkit", {}).get("routing") if isinstance(payload, dict) else None
    if table is None and isinstance(payload, dict) and "candidates" in payload:
        table = payload
    if not isinstance(table, dict):
        raise PolicyError("routing policy missing: declare [devxkit.routing] explicitly")
    if table.get("schema_version") != POLICY_SCHEMA_VERSION:
        raise PolicyError(f"routing schema_version must be {POLICY_SCHEMA_VERSION}")
    unknown = sorted(set(table) - {"schema_version", "subscription_only", "candidates"})
    if unknown:
        raise PolicyError(f"unknown routing keys: {', '.join(unknown)}")
    subscription_only = table.get("subscription_only")
    if not isinstance(subscription_only, bool):
        raise PolicyError("subscription_only must be an explicit boolean")
    raw_candidates = table.get("candidates")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise PolicyError("candidates must declare at least one provider/model")
    if len(raw_candidates) > MAX_CANDIDATES:
        raise PolicyError(f"at most {MAX_CANDIDATES} candidates")
    candidates = tuple(_candidate(raw, index) for index, raw in enumerate(raw_candidates))
    pairs = [(c.provider, c.model) for c in candidates]
    if len(set(pairs)) != len(pairs):
        raise PolicyError("duplicate provider/model candidate")
    return RoutingPolicy(subscription_only=subscription_only, candidates=candidates)


def load_policy(path: Path) -> RoutingPolicy:
    """Read a bounded regular TOML file; refuse anything else."""
    try:
        info = path.lstat()
    except OSError as error:
        raise PolicyError(f"cannot read policy: {error.strerror or type(error).__name__}") from None
    if not path.is_file() or path.is_symlink():
        raise PolicyError("policy must be a regular file, not a symlink")
    if info.st_size > MAX_POLICY_BYTES:
        raise PolicyError(f"policy exceeds {MAX_POLICY_BYTES} bytes")
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise PolicyError(f"invalid policy TOML: {type(error).__name__}") from None
    return parse_policy(payload)
