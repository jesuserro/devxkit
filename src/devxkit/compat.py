"""Read-only v0.9.15 bridges; no old Python namespace or second implementation.

Canonical settings win by presence, including empty/invalid values. Bridges
must remain until consumers have explicitly completed the documented cutover.
"""

from collections.abc import Mapping
from typing import Any

_PRODUCT_SKILL_SUFFIXES = frozenset(
    {
        "agent-flow",
        "cursor-cost-policy",
        "gitnexus-recovery",
        "pr-reporting",
        "release",
        "safe-stash",
        "usage-observability",
    }
)


def canonical_skill_id(skill_id: str) -> str:
    """Resolve only known former product ids; leave custom skill names alone."""
    if skill_id.startswith("devx-") and skill_id[5:] in _PRODUCT_SKILL_SUFFIXES:
        return "devxkit-" + skill_id[5:]
    return skill_id


def product_config(payload: Mapping[str, Any]) -> Any:
    """Select one complete product table; never merge old and new authority."""
    return payload["devxkit"] if "devxkit" in payload else payload.get("devx")


def product_env(environ: Mapping[str, str], name: str) -> str:
    """Resolve a canonical DEVXKIT setting before its temporary DEVX alias."""
    legacy = name.replace("DEVXKIT_", "DEVX_", 1)
    return environ[name] if name in environ else environ.get(legacy, "")
