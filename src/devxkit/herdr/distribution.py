"""Inspect and reconcile the DevXKit-owned Herdr cockpit link."""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..assets import herdr_cockpit_root

COCKPIT_PLUGIN_ID = "jesuserro.cockpit"
COCKPIT_MANIFEST_NAME = "herdr-plugin.toml"

CockpitState = Literal["missing", "current", "disabled", "wrong_source", "stale"]
ReconcileAction = Literal["unchanged", "linked", "relinked", "would_link", "would_relink"]
CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


class HerdrDistributionError(RuntimeError):
    """Raised when cockpit link state cannot be safely inspected or reconciled."""


@dataclass(frozen=True, slots=True)
class HerdrDeps:
    which: Callable[[str], str | None]
    run: CommandRunner


@dataclass(frozen=True, slots=True)
class CockpitStatus:
    state: CockpitState
    source: Path
    registered_source: Path | None
    enabled: bool | None
    warnings: tuple[str, ...]
    message: str


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    action: ReconcileAction
    previous_state: CockpitState
    status: CockpitStatus
    dry_run: bool = False
    bridge_readiness: str = "not_applicable"
    readiness_message: str = (
        "The legacy DevXKit DIL bridge autostart is disabled; Herdr remains the owner "
        "of official integration hooks."
    )


def default_herdr_deps() -> HerdrDeps:
    return HerdrDeps(which=shutil.which, run=subprocess.run)


def canonical_cockpit_source() -> Path:
    """Resolve cockpit source from an installed package or this DevXKit checkout."""
    installed = herdr_cockpit_root()
    checkout = Path(__file__).resolve().parents[3] / "integrations" / "herdr" / "jesuserro-cockpit"
    for candidate in (installed, checkout):
        resolved = candidate.resolve()
        if (resolved / COCKPIT_MANIFEST_NAME).is_file():
            _validate_source(resolved)
            return resolved
    raise HerdrDistributionError(
        "DevXKit cockpit source is missing from the installed package and checkout"
    )


def inspect_cockpit(
    *,
    source: Path | None = None,
    deps: HerdrDeps | None = None,
) -> CockpitStatus:
    """Return the current Herdr registration state without mutating it."""
    expected = (source or canonical_cockpit_source()).expanduser().resolve()
    _validate_source(expected)
    effective = deps or default_herdr_deps()
    herdr_bin = effective.which("herdr")
    if herdr_bin is None:
        raise HerdrDistributionError("herdr is not on PATH")

    completed = _run(
        effective.run,
        [herdr_bin, "plugin", "list", "--plugin", COCKPIT_PLUGIN_ID, "--json"],
        timeout=10,
    )
    payload = _successful_json(completed, operation="query Herdr cockpit plugin")
    plugins = _plugin_records(payload)
    plugin = next(
        (
            item
            for item in plugins
            if str(item.get("plugin_id") or item.get("id") or "") == COCKPIT_PLUGIN_ID
        ),
        None,
    )
    if plugin is None:
        return CockpitStatus(
            state="missing",
            source=expected,
            registered_source=None,
            enabled=None,
            warnings=(),
            message=f"{COCKPIT_PLUGIN_ID} is not linked",
        )

    registered = _registered_source(plugin)
    enabled = bool(plugin.get("enabled"))
    warnings = _warnings(plugin)
    if registered != expected:
        if not registered.exists():
            state: CockpitState = "stale"
            detail = "registered source no longer exists"
        else:
            state = "wrong_source"
            detail = "registered source is not the DevXKit-owned source"
    elif not enabled:
        state = "disabled"
        detail = "DevXKit-owned source is linked but disabled"
    else:
        state = "current"
        detail = "DevXKit-owned source is linked and enabled"

    if warnings:
        detail = f"{detail}; warnings: {'; '.join(warnings)}"
    return CockpitStatus(
        state=state,
        source=expected,
        registered_source=registered,
        enabled=enabled,
        warnings=warnings,
        message=detail,
    )


def reconcile_cockpit(
    *,
    source: Path | None = None,
    deps: HerdrDeps | None = None,
    dry_run: bool = False,
) -> ReconcileResult:
    """Idempotently link and enable the canonical cockpit source through Herdr."""
    expected = (source or canonical_cockpit_source()).expanduser().resolve()
    effective = deps or default_herdr_deps()
    before = inspect_cockpit(source=expected, deps=effective)
    if before.state == "current":
        return ReconcileResult("unchanged", before.state, before, dry_run=dry_run)

    fresh = before.state == "missing"
    if dry_run:
        action: ReconcileAction = "would_link" if fresh else "would_relink"
        return ReconcileResult(
            action,
            before.state,
            before,
            dry_run=True,
            bridge_readiness="not_checked",
            readiness_message="Dry run does not change or inspect resident bridge state.",
        )

    herdr_bin = effective.which("herdr")
    if herdr_bin is None:  # inspect_cockpit normally catches this first.
        raise HerdrDistributionError("herdr is not on PATH")
    completed = _run(
        effective.run,
        [herdr_bin, "plugin", "link", str(expected), "--enabled"],
        timeout=30,
    )
    _require_success(completed, operation="link DevXKit cockpit plugin")
    after = inspect_cockpit(source=expected, deps=effective)
    if after.state != "current":
        raise HerdrDistributionError(
            f"Herdr link completed but cockpit state is {after.state}: {after.message}"
        )
    action = "linked" if fresh else "relinked"
    return ReconcileResult(
        action,
        before.state,
        after,
        bridge_readiness="not_applicable",
        readiness_message=(
            "Relink complete. Desktop Commander remains available; the legacy DevXKit DIL "
            "bridge autostart is disabled and Herdr remains the owner of official "
            "integration hooks."
        ),
    )


def status_payload(status: CockpitStatus) -> dict[str, object]:
    needs_link = status.state != "current"
    return {
        "next_action": "devxkit herdr cockpit link" if needs_link else None,
        "plugin_id": COCKPIT_PLUGIN_ID,
        "state": status.state,
        "source": str(status.source),
        "registered_source": (
            str(status.registered_source) if status.registered_source is not None else None
        ),
        "enabled": status.enabled,
        "warnings": list(status.warnings),
        "message": status.message,
    }


def _validate_source(source: Path) -> None:
    manifest = source / COCKPIT_MANIFEST_NAME
    if not manifest.is_file():
        raise HerdrDistributionError(f"DevXKit cockpit manifest is missing: {manifest}")
    try:
        with manifest.open("rb") as handle:
            plugin_id = tomllib.load(handle).get("id")
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise HerdrDistributionError(f"DevXKit cockpit manifest is unreadable: {manifest}") from exc
    if plugin_id != COCKPIT_PLUGIN_ID:
        raise HerdrDistributionError(
            f"DevXKit cockpit manifest has unexpected id {plugin_id!r}: {manifest}"
        )


def _plugin_records(payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    result = payload.get("result")
    if not isinstance(result, Mapping) or result.get("type") != "plugin_list":
        raise HerdrDistributionError("Herdr returned an unexpected plugin list response")
    plugins = result.get("plugins")
    if not isinstance(plugins, list):
        raise HerdrDistributionError("Herdr plugin list response has no plugins array")
    return [item for item in plugins if isinstance(item, Mapping)]


def _registered_source(plugin: Mapping[str, object]) -> Path:
    raw = plugin.get("plugin_root")
    if not isinstance(raw, str) or not raw:
        manifest = plugin.get("manifest_path")
        if not isinstance(manifest, str) or not manifest:
            raise HerdrDistributionError("Herdr cockpit registration has no source path")
        raw = str(Path(manifest).parent)
    return Path(raw).expanduser().resolve()


def _warnings(plugin: Mapping[str, object]) -> tuple[str, ...]:
    raw = plugin.get("warnings", [])
    if not isinstance(raw, list):
        return ("Herdr returned malformed plugin warnings",)
    return tuple(str(item) for item in raw)


def _run(
    runner: CommandRunner,
    argv: Sequence[str],
    *,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    try:
        return runner(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HerdrDistributionError(f"Unable to run {' '.join(argv[:3])}: {exc}") from exc


def _require_success(
    completed: subprocess.CompletedProcess[str],
    *,
    operation: str,
) -> None:
    if completed.returncode == 0:
        return
    detail = (completed.stderr or completed.stdout or "unknown error").strip().splitlines()[0]
    raise HerdrDistributionError(f"Unable to {operation}: {detail}")


def _successful_json(
    completed: subprocess.CompletedProcess[str],
    *,
    operation: str,
) -> Mapping[str, object]:
    _require_success(completed, operation=operation)
    try:
        payload = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise HerdrDistributionError(f"Unable to {operation}: invalid JSON response") from exc
    if not isinstance(payload, Mapping):
        raise HerdrDistributionError(f"Unable to {operation}: invalid JSON response")
    return payload
