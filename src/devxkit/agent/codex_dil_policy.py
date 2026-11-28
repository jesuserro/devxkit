"""Codex DIL Implementer approval/sandbox policy contract (issue #194).

Trusted Herdr/Codex Implementer sessions use a dedicated profile overlay
(``~/.codex/dil.config.toml``) selected with ``codex --profile dil``. This keeps
interactive/non-DIL Codex sessions on the base config without silently
weakening them. Sandboxing stays enabled (``workspace-write``); the
dangerous approvals+sandbox bypass flag is never used.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

DIL_PROFILE_NAME = "dil"
DIL_APPROVAL_POLICY = "never"
DIL_SANDBOX_MODE = "workspace-write"
DANGEROUS_BYPASS_FLAG = "--dangerously-bypass-approvals-and-sandbox"

DIL_PROFILE_HOME_REL = Path(".codex") / f"{DIL_PROFILE_NAME}.config.toml"

PolicyStatus = Literal["OK", "WARN", "ERROR"]


@dataclass(frozen=True, slots=True)
class DilPolicyReport:
    status: PolicyStatus
    message: str
    approval_policy: str | None = None
    sandbox_mode: str | None = None
    source: str | None = None


def herdr_codex_agent_args() -> tuple[str, ...]:
    """Extra argv appended after ``--`` on ``herdr agent start`` for Codex."""
    return ("--profile", DIL_PROFILE_NAME)


def build_herdr_codex_start_argv(
    herdr_command: str,
    agent_name: str,
    pane_id: str,
) -> list[str]:
    """Exact ``herdr agent start`` argv for a DIL Codex Implementer pane."""
    return [
        herdr_command,
        "agent",
        "start",
        agent_name,
        "--kind",
        "codex",
        "--pane",
        pane_id,
        "--",
        *herdr_codex_agent_args(),
    ]


def assert_no_dangerous_bypass(argv: Sequence[str]) -> None:
    """Raise ValueError if the dangerous bypass flag appears in argv."""
    if DANGEROUS_BYPASS_FLAG in argv:
        raise ValueError(
            f"DIL Codex launch must not use {DANGEROUS_BYPASS_FLAG}; "
            f"use profile {DIL_PROFILE_NAME!r} with sandbox {DIL_SANDBOX_MODE!r}"
        )


def inspect_dil_profile_text(text: str, *, source: str) -> DilPolicyReport:
    """Validate rendered/on-disk DIL profile TOML without reading secrets."""
    stripped = text.strip()
    if not stripped:
        return DilPolicyReport("WARN", f"{source}: empty profile", source=source)
    non_comment = "\n".join(
        line for line in stripped.splitlines() if not line.lstrip().startswith("#")
    )
    if DANGEROUS_BYPASS_FLAG in non_comment:
        return DilPolicyReport(
            "ERROR",
            f"{source}: contains forbidden {DANGEROUS_BYPASS_FLAG}",
            source=source,
        )
    try:
        payload = tomllib.loads(stripped)
    except tomllib.TOMLDecodeError as error:
        return DilPolicyReport("WARN", f"{source}: invalid TOML ({error})", source=source)
    if not isinstance(payload, Mapping):
        return DilPolicyReport("WARN", f"{source}: expected TOML table", source=source)

    approval = payload.get("approval_policy")
    sandbox = payload.get("sandbox_mode")
    approval_s = approval if isinstance(approval, str) else None
    sandbox_s = sandbox if isinstance(sandbox, str) else None

    problems: list[str] = []
    if approval_s != DIL_APPROVAL_POLICY:
        problems.append(f"approval_policy={approval_s!r} (want {DIL_APPROVAL_POLICY!r})")
    if sandbox_s != DIL_SANDBOX_MODE:
        problems.append(f"sandbox_mode={sandbox_s!r} (want {DIL_SANDBOX_MODE!r})")
    if problems:
        return DilPolicyReport(
            "WARN",
            f"{source}: " + "; ".join(problems),
            approval_policy=approval_s,
            sandbox_mode=sandbox_s,
            source=source,
        )
    return DilPolicyReport(
        "OK",
        (
            f"profile={DIL_PROFILE_NAME} approval_policy={DIL_APPROVAL_POLICY} "
            f"sandbox_mode={DIL_SANDBOX_MODE} (source={source}; "
            f"launch: herdr agent start … --kind codex -- "
            f"--profile {DIL_PROFILE_NAME})"
        ),
        approval_policy=approval_s,
        sandbox_mode=sandbox_s,
        source=source,
    )


def inspect_expected_dil_policy() -> DilPolicyReport:
    """Validate the built-in DIL policy independently of user configuration."""
    return inspect_dil_profile_text(
        f'approval_policy = "{DIL_APPROVAL_POLICY}"\nsandbox_mode = "{DIL_SANDBOX_MODE}"\n',
        source="built-in DevXKit policy",
    )


def inspect_home_dil_profile(home: Path | None = None) -> DilPolicyReport | None:
    """Optional HOME overlay check; returns None when the file is absent."""
    base = home if home is not None else Path.home()
    path = base / DIL_PROFILE_HOME_REL
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        return DilPolicyReport(
            "WARN",
            f"unable to read ~/{DIL_PROFILE_HOME_REL.as_posix()}: {error}",
            source=f"~/{DIL_PROFILE_HOME_REL.as_posix()}",
        )
    return inspect_dil_profile_text(text, source=f"~/{DIL_PROFILE_HOME_REL.as_posix()}")
