"""Structural coverage vs impact-risk classification (GitNexus semantics).

This module encodes the harness contract:

    NO EVIDENCE ≠ LOW RISK

Risk heuristics apply only when structural evidence is available.
GitNexus MCP / wrappers do not need to call this at runtime for every
query; skills and tests treat it as the canonical decision table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CoverageKind = Literal["available", "insufficient", "tool_failure"]
RiskInference = Literal["allowed", "unavailable"]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


@dataclass(frozen=True, slots=True)
class StructuralCoverageVerdict:
    """Separation of coverage confidence from impact classification."""

    coverage: CoverageKind
    risk_inference: RiskInference
    risk: RiskLevel | None
    reason: str
    fallback_required: bool


def classify_structural_impact(
    *,
    target_resolved: bool,
    affected_symbol_count: int | None,
    tool_failed: bool = False,
    critical_path: bool = False,
    process_count: int | None = None,
) -> StructuralCoverageVerdict:
    """Classify coverage and optional risk from structured impact fields.

    Parameters are intentional inputs from a successful or failed GitNexus
    impact query — not scraped from free-form CLI text.
    """
    _ = process_count  # reserved for future process-aware LOW/MEDIUM nuance

    if tool_failed:
        return StructuralCoverageVerdict(
            coverage="tool_failure",
            risk_inference="unavailable",
            risk=None,
            reason="GitNexus tool failure; do not infer LOW risk",
            fallback_required=True,
        )

    if not target_resolved:
        return StructuralCoverageVerdict(
            coverage="insufficient",
            risk_inference="unavailable",
            risk=None,
            reason="target not resolved (e.g. Target not found); structural evidence unavailable",
            fallback_required=True,
        )

    if affected_symbol_count is None:
        return StructuralCoverageVerdict(
            coverage="insufficient",
            risk_inference="unavailable",
            risk=None,
            reason="affected symbol count unavailable; risk inference unavailable",
            fallback_required=True,
        )

    if affected_symbol_count < 0:
        return StructuralCoverageVerdict(
            coverage="insufficient",
            risk_inference="unavailable",
            risk=None,
            reason="invalid affected symbol count",
            fallback_required=True,
        )

    if affected_symbol_count == 0:
        return StructuralCoverageVerdict(
            coverage="insufficient",
            risk_inference="unavailable",
            risk=None,
            reason="zero usable structural symbols; NO EVIDENCE ≠ LOW RISK",
            fallback_required=True,
        )

    # Evidence available — impact heuristics may run.
    if critical_path:
        risk: RiskLevel = "CRITICAL"
    elif affected_symbol_count > 15:
        risk = "HIGH"
    elif affected_symbol_count >= 5:
        risk = "MEDIUM"
    else:
        # 1..4 symbols with usable evidence
        risk = "LOW"

    return StructuralCoverageVerdict(
        coverage="available",
        risk_inference="allowed",
        risk=risk,
        reason=f"structural evidence available ({affected_symbol_count} affected symbols)",
        fallback_required=False,
    )


def fallback_guidance() -> str:
    """Canonical fallback text when structural coverage is insufficient."""
    return "\n".join(
        [
            "Structural coverage insufficient.",
            "Do not infer LOW risk from this result.",
            "",
            "Fallback:",
            "- rg / textual inspection of callers and imports",
            "- inspect neighboring modules manually",
            "- run relevant focused tests (e.g. Bats / project validate)",
        ]
    )
