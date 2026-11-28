"""Read-only Herdr + cockpit readiness probes for ``devxkit agent doctor``.

These checks never install integrations, never link plugins, and never start
Desktop Commander. Missing tools report WARN so CI without Herdr stays green.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..herdr import distribution as herdr_distribution
from .codex_dil_policy import inspect_expected_dil_policy, inspect_home_dil_profile

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
ReadyStatus = Literal["OK", "WARN", "ERROR"]

COCKPIT_PLUGIN_ID = herdr_distribution.COCKPIT_PLUGIN_ID
REQUIRED_INTEGRATIONS = ("codex", "cursor")

_INTEGRATION_LINE = re.compile(
    r"^(?P<name>[a-z0-9-]+)(?:\s+\([^)]+\))?:\s+(?P<body>.+)$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ReadyCheck:
    name: str
    status: ReadyStatus
    message: str


@dataclass(frozen=True, slots=True)
class HerdrReadinessDeps:
    which: Callable[[str], str | None]
    run: CommandRunner
    home: Path | None = None


def default_herdr_deps() -> HerdrReadinessDeps:
    return HerdrReadinessDeps(which=shutil.which, run=subprocess.run)


def collect_herdr_readiness_checks(
    root: Path,
    *,
    deps: HerdrReadinessDeps | None = None,
) -> tuple[ReadyCheck, ...]:
    """Return read-only Herdr/cockpit readiness checks for ``root``."""
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    checks: list[ReadyCheck] = []

    if herdr_bin is None:
        checks.append(ReadyCheck("Herdr", "WARN", "herdr not on PATH"))
        checks.append(
            ReadyCheck(
                "Herdr integrations",
                "WARN",
                "skipped (herdr unavailable); expected codex+cursor current",
            )
        )
        checks.append(_cursor_agent_check(effective))
        checks.append(_cockpit_plugin_check(effective))
        checks.append(_codex_dil_policy_check(root, effective))
        return tuple(checks)

    version = _herdr_version(herdr_bin, effective.run)
    checks.append(ReadyCheck("Herdr", "OK", version or herdr_bin))
    checks.append(_integrations_check(herdr_bin, effective.run))
    checks.append(_cursor_agent_check(effective))
    checks.append(_cockpit_plugin_check(effective))
    checks.append(_codex_dil_policy_check(root, effective))
    return tuple(checks)


def parse_integration_status(stdout: str) -> dict[str, str]:
    """Parse ``herdr integration status`` text into name → status token."""
    parsed: dict[str, str] = {}
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _INTEGRATION_LINE.match(line)
        if match is None:
            continue
        name = match.group("name").lower()
        body = match.group("body").strip().lower()
        if body.startswith("current"):
            parsed[name] = "current"
        elif body.startswith("not installed"):
            parsed[name] = "not_installed"
        elif "outdated" in body:
            parsed[name] = "outdated"
        else:
            parsed[name] = body.split()[0] if body else "unknown"
    return parsed


def _herdr_version(herdr_bin: str, run: CommandRunner) -> str | None:
    completed = _safe_run(run, [herdr_bin, "--version"], timeout=5)
    if completed is None or completed.returncode != 0:
        return None
    text = (completed.stdout or completed.stderr or "").strip()
    return text.splitlines()[0].strip() if text else None


def _integrations_check(herdr_bin: str, run: CommandRunner) -> ReadyCheck:
    completed = _safe_run(run, [herdr_bin, "integration", "status"], timeout=10)
    if completed is None or completed.returncode != 0:
        return ReadyCheck(
            "Herdr integrations",
            "WARN",
            "unable to read herdr integration status",
        )
    statuses = parse_integration_status(completed.stdout)
    parts: list[str] = []
    worst: ReadyStatus = "OK"
    for name in REQUIRED_INTEGRATIONS:
        state = statuses.get(name)
        if state == "current":
            parts.append(f"{name}: current")
        elif state is None:
            parts.append(f"{name}: unknown")
            worst = "WARN"
        else:
            parts.append(f"{name}: {state}")
            worst = "WARN"
    return ReadyCheck("Herdr integrations", worst, "; ".join(parts))


def _cursor_agent_check(deps: HerdrReadinessDeps) -> ReadyCheck:
    path = deps.which("cursor-agent")
    if path is None:
        return ReadyCheck("cursor-agent", "WARN", "cursor-agent not on PATH")
    return ReadyCheck("cursor-agent", "OK", path)


def _cockpit_plugin_check(deps: HerdrReadinessDeps) -> ReadyCheck:
    """Inspect the canonical DevXKit cockpit registration without changing Herdr state."""
    try:
        source = herdr_distribution.canonical_cockpit_source()
        cockpit = herdr_distribution.inspect_cockpit(
            source=source,
            deps=herdr_distribution.HerdrDeps(which=deps.which, run=deps.run),
        )
    except herdr_distribution.HerdrDistributionError as error:
        return ReadyCheck(
            "Herdr cockpit plugin",
            "WARN",
            str(error),
        )

    details = [f"{cockpit.state}: {cockpit.message}", f"expected source: {cockpit.source}"]
    if cockpit.registered_source is not None and cockpit.registered_source != cockpit.source:
        details.append(f"registered source: {cockpit.registered_source}")
    if cockpit.state != "current":
        details.append("run devxkit herdr cockpit link to reconcile")
    status: ReadyStatus = "OK" if cockpit.state == "current" else "WARN"
    return ReadyCheck("Herdr cockpit plugin", status, "; ".join(details))


def _codex_dil_policy_check(root: Path, deps: HerdrReadinessDeps) -> ReadyCheck:
    """Surface intended DIL Codex approval/sandbox policy without reading secrets."""
    del root
    repo = inspect_expected_dil_policy()
    home_report = inspect_home_dil_profile(deps.home)
    if home_report is not None and home_report.status != "OK" and repo.status == "OK":
        return ReadyCheck(
            "Codex DIL policy",
            home_report.status,
            f"{repo.message}; HOME overlay: {home_report.message}",
        )
    if home_report is not None and home_report.status == "OK" and repo.status == "OK":
        return ReadyCheck(
            "Codex DIL policy",
            "OK",
            f"{repo.message}; HOME overlay matches",
        )
    if repo.status != "OK":
        return ReadyCheck("Codex DIL policy", repo.status, repo.message)
    hint = "configure ~/.codex/dil.config.toml with the documented policy"
    return ReadyCheck(
        "Codex DIL policy",
        "OK",
        f"{repo.message}; HOME overlay absent ({hint})",
    )


def _safe_run(
    run: CommandRunner,
    argv: Sequence[str],
    *,
    timeout: int,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
