"""Opt-in adapter for an already-installed ``quota-axi`` CLI (``--quota-axi``).

DevXKit makes at most one bounded call to the external CLI with
``--no-credential-refresh --json --max-age 90s`` and normalizes only allowlisted
window fields. quota-axi itself delegates to the existing vendor authentication
of the CLIs it reports on; DevXKit never reads credentials, never asks for a
refresh, keychain prompt or Claude inference, never installs quota-axi and never
treats a ``QUOTA_AXI_SNAPSHOT`` fixture as live data (the variable is removed
from the child environment). Missing, malformed, ambiguous, future or stale
evidence is reported as ``unknown`` or ``stale``; percentages are never derived
from anything but a valid ``percentRemaining``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime
from typing import Any

QUOTA_AXI_SCHEMA_VERSION = 5
QUOTA_AXI_MAX_AGE = "90s"
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
FUTURE_TOLERANCE_SECONDS = 5
SOURCE = (
    "quota-axi --no-credential-refresh --json (external CLI; it delegates to the "
    "existing vendor authentication; DevXKit reads no credentials)"
)
_MAX_EPOCH = 4_102_444_800
# DevXKit provider -> quota-axi provider.
AXI_PROVIDER = {
    "claude": "claude",
    "codex": "codex",
    "cursor": "cursor",
    "opencode": "opencode-go",
}
# Allowlisted implementation-quota windows: id -> (window_minutes, scope).
# Windows not listed here (e.g. Cursor spend_limit and grok_bot) are never
# treated as model quota; they are only named in ``excluded_windows``.
WINDOWS: dict[str, dict[str, tuple[int | None, str]]] = {
    "claude": {"five_hour": (300, "session"), "seven_day": (10080, "weekly")},
    "codex": {"five_hour": (300, "session"), "weekly": (10080, "weekly")},
    "cursor": {
        "included_usage": (None, "monthly included plan usage"),
        "auto_usage": (None, "monthly Auto-model usage (not equivalent to API usage)"),
        "api_usage": (None, "monthly API/named-model usage (not equivalent to Auto usage)"),
    },
    "opencode": {
        "rolling": (None, "rolling (duration not reported)"),
        "weekly": (10080, "weekly"),
        "monthly": (None, "monthly"),
    },
}


def _unknown(reason: str) -> dict[str, Any]:
    return {"status": "unknown", "source": SOURCE, "reason": reason, "windows": []}


def _error(reason: str) -> dict[str, Any]:
    return {"status": "error", "source": SOURCE, "reason": reason, "windows": []}


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(value: Any) -> float | None:
    """Parse an ISO-8601 timestamp with an explicit offset; ``None`` otherwise."""
    if not isinstance(value, str) or not 10 <= len(value) <= 40:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    epoch = stamp.timestamp()
    return epoch if 0 < epoch <= _MAX_EPOCH else None


def _remaining(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # Range-check before float(): a huge int would overflow; NaN/inf fail here.
    if not 0 <= value <= 100:
        return None
    return float(value)


def run_quota_axi(
    axi_providers: list[str], *, timeout: float
) -> tuple[dict[str, Any] | None, str | None, str]:
    """One bounded call; returns (document, failure_reason, failure_status)."""
    executable = shutil.which("quota-axi")
    if executable is None:
        return None, "quota-axi executable not found (not installed by DevXKit)", "unknown"
    env = {k: v for k, v in os.environ.items() if k != "QUOTA_AXI_SNAPSHOT"}
    command = [
        executable,
        "--provider",
        ",".join(axi_providers),
        "--no-credential-refresh",
        "--json",
        "--max-age",
        QUOTA_AXI_MAX_AGE,
    ]
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"quota-axi did not finish within {timeout:g}s", "error"
    except OSError:
        return None, "unable to start quota-axi", "error"
    if completed.returncode != 0:
        return None, f"quota-axi exited with status {completed.returncode}", "error"
    if len(completed.stdout) > MAX_OUTPUT_BYTES:
        return None, "quota-axi output exceeds the size bound", "error"
    try:
        document = json.loads(completed.stdout)
    except ValueError:
        return None, "quota-axi output is not JSON", "error"
    if not isinstance(document, dict):
        return None, "quota-axi output is not a JSON object", "error"
    return document, None, ""


def normalize_quota_axi(
    document: Any, providers: tuple[str, ...], *, now: float, stale_after: int
) -> dict[str, dict[str, Any]]:
    """Normalize allowlisted quota-axi fields per DevXKit provider."""
    if not isinstance(document, dict):
        return {p: _error("quota-axi output is not a JSON object") for p in providers}
    if document.get("schemaVersion") != QUOTA_AXI_SCHEMA_VERSION:
        return {
            p: _unknown(
                f"unsupported quota-axi schemaVersion (expected {QUOTA_AXI_SCHEMA_VERSION})"
            )
            for p in providers
        }
    generated = parse_timestamp(document.get("generatedAt"))
    if generated is None:
        return {p: _unknown("quota-axi generatedAt missing or malformed") for p in providers}
    if generated > now + FUTURE_TOLERANCE_SECONDS:
        return {p: _unknown("quota-axi generatedAt is in the future") for p in providers}
    entries = document.get("providers")
    if not isinstance(entries, list):
        return {p: _unknown("quota-axi output has no providers list") for p in providers}
    out: dict[str, dict[str, Any]] = {}
    for provider in providers:
        name = AXI_PROVIDER[provider]
        matches = [e for e in entries if isinstance(e, dict) and e.get("provider") == name]
        if not matches:
            out[provider] = _unknown(f"quota-axi reported no {name} entry")
        elif len(matches) > 1:
            out[provider] = _unknown(f"quota-axi reported several {name} lanes (ambiguous)")
        else:
            out[provider] = _normalize_entry(
                provider, matches[0], generated=generated, now=now, stale_after=stale_after
            )
    return out


def _normalize_entry(
    provider: str, entry: dict[str, Any], *, generated: float, now: float, stale_after: int
) -> dict[str, Any]:
    if entry.get("notSetUp") is True:
        return _unknown("quota-axi reports the provider as not set up")
    # quota-axi 0.1.67 nests ``reused``/``refreshedAt`` inside ``state``.
    raw_state = entry.get("state")
    state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
    reused = state.get("reused") is True
    observed = generated
    if reused or "refreshedAt" in state:
        refreshed = parse_timestamp(state.get("refreshedAt"))
        if refreshed is None:
            return _unknown("quota-axi reused reading has no valid refreshedAt")
        if refreshed > now + FUTURE_TOLERANCE_SECONDS or refreshed > generated + 1:
            return _unknown("quota-axi refreshedAt is in the future")
        observed = refreshed
    provider_fresh = state.get("status") == "fresh" and state.get("stale") is False
    provider_stale = state.get("stale") is True or now - observed > stale_after
    raw_windows = entry.get("windows")
    if not isinstance(raw_windows, list):
        return _unknown("quota-axi entry has no windows list")
    allow = WINDOWS[provider]
    seen: dict[str, list[dict[str, Any]]] = {}
    excluded: list[str] = []
    for raw in raw_windows:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            continue
        if raw["id"] in allow:
            seen.setdefault(raw["id"], []).append(raw)
        elif len(excluded) < 32 and raw["id"].isidentifier() and len(raw["id"]) <= 64:
            excluded.append(raw["id"])
    windows: list[dict[str, Any]] = []
    missing: list[str] = []
    for window_id, (minutes, scope) in allow.items():
        candidates = seen.get(window_id, [])
        remaining = _remaining(candidates[0].get("percentRemaining")) if candidates else None
        if len(candidates) != 1 or remaining is None:
            missing.append(window_id)
            continue
        resets = parse_timestamp(candidates[0].get("resetsAt"))
        freshness = "unknown"
        if provider_stale or (resets is not None and resets <= now):
            freshness = "stale"
        elif provider_fresh and resets is not None:
            freshness = "fresh"
        windows.append(
            {
                "name": window_id,
                "scope": scope,
                "used_percent": round(100 - remaining, 6),
                "percent_remaining": remaining,
                "window_minutes": minutes,
                "resets_at": _iso(resets) if resets is not None else None,
                "resets_at_epoch": int(resets) if resets is not None else None,
                "freshness": freshness,
            }
        )
    quota: dict[str, Any] = {
        "status": "available" if windows and not missing else "unknown",
        "source": SOURCE,
        "observed_at": _iso(observed),
        "reused": reused,
        "windows": windows,
    }
    if missing:
        quota["reason"] = "allowlisted window(s) missing, duplicated or malformed: " + ", ".join(
            missing
        )
    if excluded:
        quota["excluded_windows"] = excluded
        quota["excluded_note"] = "not implementation-model quota (e.g. spend or bot limits)"
    return quota


def probe_quota_axi(
    providers: tuple[str, ...], *, timeout: float, stale_after: int, now: float | None = None
) -> dict[str, dict[str, Any]]:
    """Make the single bounded quota-axi call for ``providers`` and normalize it."""
    if not providers:
        return {}
    document, reason, status = run_quota_axi([AXI_PROVIDER[p] for p in providers], timeout=timeout)
    if document is None:
        make = _error if status == "error" else _unknown
        return {p: make(reason or "quota-axi unavailable") for p in providers}
    return normalize_quota_axi(
        document, providers, now=time.time() if now is None else now, stale_after=stale_after
    )
