"""Exact-signature classification for known-harmless Taplo/Serena LSP startup noise.

Classification is informational only. It never suppresses log lines, never
downgrades genuine LSP startup failures, and does not mutate Serena processes.
"""

from __future__ import annotations

from typing import Literal

TaploNoiseClass = Literal["informational", "unknown"]

# Exact/bounded substrings observed when Taplo still completes initialization
# ("Taplo server initialization complete") under Serena solidlsp. SchemaStore
# catalog decode failures and missing workspace/configuration client handling
# are upstream Taplo ↔ Serena client gaps, not project-contract failures.
HARMLESS_TAPLO_SIGNATURES: tuple[str, ...] = (
    "data did not match any variant of untagged enum SchemaCatalog",
    "failed to fetch catalog",
    "failed to add schemas from catalog",
    "failed to fetch configuration error=invalid configuration response",
    "method 'workspace/configuration' not handled on client",
)

# Positive evidence that Taplo finished startup despite the noise above.
TAPLO_INIT_COMPLETE_SIGNATURE = "Taplo server initialization complete"


def classify_taplo_log_line(line: str) -> TaploNoiseClass:
    """Classify one Taplo/Serena log line as informational or unknown.

    Returns ``informational`` only when an exact known-harmless signature matches.
    All other lines remain ``unknown`` so genuine failures stay visible to operators.
    """
    if any(signature in line for signature in HARMLESS_TAPLO_SIGNATURES):
        return "informational"
    return "unknown"


def taplo_init_completed(log_text: str) -> bool:
    """Return whether log text contains the bounded Taplo init-complete signature."""
    return TAPLO_INIT_COMPLETE_SIGNATURE in log_text
