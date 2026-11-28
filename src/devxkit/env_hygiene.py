"""Read-only environment hygiene diagnostics for inherited tooling config.

This module observes and classifies process environment signals. It never unsets
variables, rewrites npmrc files, or prints configuration values.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

NpmEnvStatus = Literal["ok", "warn", "skipped"]

_NPM_CONFIG_PREFIX = "npm_config_"
_UNKNOWN_ENV_CONFIG_RE = re.compile(
    r"""Unknown env config ["']([^"']+)["']""",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class NpmEnvHygieneReport:
    """Result of inspecting npm_* environment configuration names only."""

    status: NpmEnvStatus
    env_names: tuple[str, ...]
    npm_keys: tuple[str, ...]
    detail: str


def iter_npm_config_env_names(environ: Mapping[str, str]) -> tuple[str, ...]:
    """Return process env names that look like npm config overrides."""
    names = [key for key in environ if key.casefold().startswith(_NPM_CONFIG_PREFIX)]
    return tuple(sorted(names, key=str.casefold))


def npm_config_key_from_env_name(env_name: str) -> str:
    """Map npm_config_FOO_BAR / NPM_CONFIG_FOO_BAR → foo-bar (npm's env mapping)."""
    if not env_name.casefold().startswith(_NPM_CONFIG_PREFIX):
        raise ValueError(f"not an npm config env name: {env_name}")
    suffix = env_name[len(_NPM_CONFIG_PREFIX) :]
    return suffix.replace("_", "-").casefold()


def assess_npm_env_hygiene(
    environ: Mapping[str, str],
    *,
    npm_path: str | None = None,
    runner: Callable[..., Any] | None = None,
) -> NpmEnvHygieneReport:
    """Classify inherited npm env config using the local npm CLI when available.

    Detection model:
    - Collect ``npm_config_*`` / ``NPM_CONFIG_*`` names from the given mapping.
    - Ask the local ``npm`` binary (``npm config get prefix``) and parse
      ``Unknown env config "…"`` warnings from stderr — npm is the source of truth.
    - Report variable **names** only; never values.
    - If npm is missing, skip (projects without Node should not fail).
    """
    env_names = iter_npm_config_env_names(environ)
    if not env_names:
        return NpmEnvHygieneReport(
            status="ok",
            env_names=(),
            npm_keys=(),
            detail="no npm_config_* variables in process environment",
        )

    if npm_path is not None:
        resolved_npm = npm_path or None
    else:
        # Search only within the inspected environ PATH (not the live process PATH)
        # so tests and sandboxed probes stay deterministic.
        resolved_npm = shutil.which("npm", path=environ.get("PATH", ""))
    if resolved_npm is None:
        return NpmEnvHygieneReport(
            status="skipped",
            env_names=env_names,
            npm_keys=(),
            detail="npm not available; skipped inherited npm env hygiene check",
        )

    run = runner or subprocess.run
    try:
        completed = run(
            [resolved_npm, "config", "get", "prefix"],
            capture_output=True,
            text=True,
            env=dict(environ),
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return NpmEnvHygieneReport(
            status="skipped",
            env_names=env_names,
            npm_keys=(),
            detail=f"npm probe failed; skipped ({error})",
        )

    stderr = completed.stderr or ""
    unknown_keys = tuple(
        sorted({match.casefold() for match in _UNKNOWN_ENV_CONFIG_RE.findall(stderr)})
    )
    if not unknown_keys:
        return NpmEnvHygieneReport(
            status="ok",
            env_names=env_names,
            npm_keys=(),
            detail="inherited npm_config_* variables are recognized by local npm",
        )

    flagged_names = tuple(
        name for name in env_names if npm_config_key_from_env_name(name) in unknown_keys
    )
    if not flagged_names:
        # npm warned about keys we could not map back; still surface the keys.
        return NpmEnvHygieneReport(
            status="warn",
            env_names=(),
            npm_keys=unknown_keys,
            detail=(
                "inherited npm environment configuration may be unsupported: "
                + ", ".join(unknown_keys)
                + " (source: process environment; values not shown; "
                "devxkit did not set these values)"
            ),
        )

    return NpmEnvHygieneReport(
        status="warn",
        env_names=flagged_names,
        npm_keys=unknown_keys,
        detail=(
            "inherited npm environment configuration may be unsupported: "
            + ", ".join(flagged_names)
            + " (source: process environment; values not shown; "
            "devxkit did not set these values)"
        ),
    )


def apply_npm_env_hygiene_to_project_report(report, environ: Mapping[str, str]) -> None:
    """Append npm env hygiene findings to a project DoctorReport."""
    result = assess_npm_env_hygiene(environ)
    if result.status == "ok":
        if result.env_names:
            report.ok("npm env hygiene: inherited npm_config_* recognized by local npm")
        else:
            report.ok("npm env hygiene: no npm_config_* variables detected")
        return
    if result.status == "skipped":
        report.info(result.detail)
        return
    report.warn(result.detail)
