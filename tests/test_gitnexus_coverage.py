"""Canonical structural coverage vs risk semantics."""

from __future__ import annotations

from devxkit.gitnexus.coverage import (
    classify_structural_impact,
    fallback_guidance,
)


def test_zero_symbols_never_low() -> None:
    verdict = classify_structural_impact(target_resolved=True, affected_symbol_count=0)
    assert verdict.coverage == "insufficient"
    assert verdict.risk_inference == "unavailable"
    assert verdict.risk is None
    assert verdict.fallback_required is True
    assert "LOW" not in verdict.reason or "≠ LOW" in verdict.reason


def test_small_non_zero_evidence_remains_low() -> None:
    for count in (1, 2, 4):
        verdict = classify_structural_impact(
            target_resolved=True,
            affected_symbol_count=count,
        )
        assert verdict.coverage == "available"
        assert verdict.risk_inference == "allowed"
        assert verdict.risk == "LOW"
        assert verdict.fallback_required is False


def test_medium_and_high_thresholds() -> None:
    medium = classify_structural_impact(target_resolved=True, affected_symbol_count=5)
    high = classify_structural_impact(target_resolved=True, affected_symbol_count=16)
    assert medium.risk == "MEDIUM"
    assert high.risk == "HIGH"


def test_target_missing_is_insufficient() -> None:
    verdict = classify_structural_impact(
        target_resolved=False,
        affected_symbol_count=None,
    )
    assert verdict.coverage == "insufficient"
    assert verdict.risk_inference == "unavailable"
    assert verdict.risk is None
    assert "not resolved" in verdict.reason


def test_tool_failure_never_low() -> None:
    verdict = classify_structural_impact(
        target_resolved=True,
        affected_symbol_count=3,
        tool_failed=True,
    )
    assert verdict.coverage == "tool_failure"
    assert verdict.risk_inference == "unavailable"
    assert verdict.risk is None
    assert verdict.fallback_required is True


def test_critical_path_overrides_small_count() -> None:
    verdict = classify_structural_impact(
        target_resolved=True,
        affected_symbol_count=2,
        critical_path=True,
    )
    assert verdict.risk == "CRITICAL"
    assert verdict.coverage == "available"


def test_fallback_guidance_forbids_low_inference() -> None:
    text = fallback_guidance()
    assert "Do not infer LOW risk" in text
    assert "rg" in text
    assert "tests" in text.lower() or "Bats" in text
