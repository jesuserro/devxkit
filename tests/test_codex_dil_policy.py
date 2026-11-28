"""Focused tests for the DIL Codex profile contract (issue #194)."""

from __future__ import annotations

from pathlib import Path

import pytest

from devxkit.agent.codex_dil_policy import (
    DANGEROUS_BYPASS_FLAG,
    DIL_APPROVAL_POLICY,
    DIL_SANDBOX_MODE,
    assert_no_dangerous_bypass,
    build_herdr_codex_start_argv,
    herdr_codex_agent_args,
    inspect_dil_profile_text,
    inspect_expected_dil_policy,
    inspect_home_dil_profile,
)


def test_builtin_dil_policy_has_exact_values() -> None:
    report = inspect_expected_dil_policy()
    assert report.status == "OK"
    assert report.approval_policy == DIL_APPROVAL_POLICY
    assert report.sandbox_mode == DIL_SANDBOX_MODE


def test_builtin_policy_does_not_require_dotfiles_template(tmp_path) -> None:
    assert not (tmp_path / "dotfiles").exists()
    assert inspect_expected_dil_policy().status == "OK"


def test_herdr_codex_start_argv_selects_profile_after_separator() -> None:
    argv = build_herdr_codex_start_argv("herdr", "dil-194", "w1:p2")
    assert argv == [
        "herdr",
        "agent",
        "start",
        "dil-194",
        "--kind",
        "codex",
        "--pane",
        "w1:p2",
        "--",
        "--profile",
        "dil",
    ]
    sep = argv.index("--")
    assert argv[sep + 1 :] == list(herdr_codex_agent_args())
    assert_no_dangerous_bypass(argv)


def test_assert_no_dangerous_bypass_rejects_flag() -> None:
    with pytest.raises(ValueError, match="dangerously-bypass"):
        assert_no_dangerous_bypass(["codex", DANGEROUS_BYPASS_FLAG])


def test_inspect_dil_profile_text_warns_on_wrong_values() -> None:
    report = inspect_dil_profile_text(
        'approval_policy = "on-request"\nsandbox_mode = "read-only"\n',
        source="probe",
    )
    assert report.status == "WARN"
    assert report.approval_policy == "on-request"
    assert report.sandbox_mode == "read-only"


def test_inspect_home_dil_profile_absent_returns_none(tmp_path: Path) -> None:
    assert inspect_home_dil_profile(tmp_path) is None
