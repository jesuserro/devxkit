"""Read-only provider quota and usage inventory (schema_version 1).

Four facts are kept strictly apart and never merged or inferred from each other:
provider quota windows, historical token metrics, context, and estimated cost.
Only allowlisted fields of documented native sources are normalized; anything
unsupported is reported as ``unknown`` with a reason. Nothing here runs a model
turn, reads credential stores, scrapes a console, or calls a paid endpoint.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

QUOTA_SCHEMA_VERSION = 1
QUOTA_GENERATOR = "devxkit agent usage quota"
PROVIDERS = ("codex", "claude", "opencode", "cursor")
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 60.0
DEFAULT_STALE_AFTER_SECONDS = 1800
DEFAULT_DAYS = 7
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_LOG_LINE_BYTES = 1024 * 1024
MAX_LOG_BYTES = 256 * 1024 * 1024
_MAX_EPOCH = 4_102_444_800  # 2100-01-01; larger values are treated as malformed
_SECRET_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|AUTH", re.IGNORECASE
)
_RUN_BACKENDS = {
    "codex": ("codex",),
    "cursor": ("cursor",),
    "opencode": ("opencode", "big_pickle", "big-pickle"),
    "claude": (),
}
_NOT_A_MODEL_CALL = "no model turn, no credential read, no scraping"
_QUOTA_AXI_EFFECTS = (
    "no model turn, no scraping; DevXKit reads no credentials; opt-in quota-axi "
    "delegates to existing vendor authentication without credential refresh"
)


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return float(value)


def _count(value: Any) -> int | None:
    number = _num(value)
    if number is None or number < 0 or number != int(number):
        return None
    return int(number)


def _unknown(reason: str, **extra: Any) -> dict[str, Any]:
    return {"status": "unknown", "reason": reason, **extra}


def normalize_window(
    name: str, raw: Any, *, now: float, observed_at: float, stale_after: int
) -> dict[str, Any] | None:
    """Normalize one native window; ``None`` when ``usedPercent`` is not valid.

    ``percent_remaining`` is derived only from a valid ``usedPercent`` in 0..100.
    A window is ``stale`` once its reset time has passed or the snapshot is older
    than ``stale_after`` seconds; ``unknown`` freshness means no valid reset time.
    """
    if not isinstance(raw, dict):
        return None
    used = _num(raw.get("usedPercent"))
    if used is None or not 0 <= used <= 100:
        return None
    window: dict[str, Any] = {
        "name": name,
        "used_percent": used,
        "percent_remaining": round(100 - used, 6),
        "window_minutes": _count(raw.get("windowDurationMins")),
        "resets_at": None,
        "resets_at_epoch": None,
    }
    resets = _count(raw.get("resetsAt"))
    freshness = "unknown"
    if resets is not None and 0 < resets <= _MAX_EPOCH:
        window["resets_at"] = _iso(resets)
        window["resets_at_epoch"] = resets
        freshness = "fresh"
        if resets <= now or now - observed_at > stale_after:
            freshness = "stale"
    elif now - observed_at > stale_after:
        freshness = "stale"
    window["freshness"] = freshness
    return window


def _error_quota(source: str, reason: str) -> dict[str, Any]:
    return {"status": "error", "source": source, "reason": reason, "windows": []}


# --------------------------------------------------------------------- Codex


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, sig)
        try:
            process.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            continue


def _read_response(
    process: subprocess.Popen[bytes], request_id: int, deadline: float
) -> dict[str, Any] | None:
    """Read JSON-RPC lines until the response for ``request_id`` or the deadline."""
    assert process.stdout is not None
    fd = process.stdout.fileno()
    buffer = b""
    total = 0
    while True:
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == request_id:
                return message
        remaining = deadline - time.monotonic()
        if remaining <= 0 or total > MAX_RESPONSE_BYTES:
            return None
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            return None
        chunk = os.read(fd, 65536)
        if not chunk:
            return None
        total += len(chunk)
        buffer += chunk


def probe_codex(
    *, timeout: float = DEFAULT_TIMEOUT_SECONDS, stale_after: int = DEFAULT_STALE_AFTER_SECONDS
) -> dict[str, Any]:
    """Query ``codex app-server`` over stdio JSON-RPC for ``account/rateLimits/read``.

    Sends only ``initialize``, ``initialized`` and one read request; never starts a
    thread or turn. The child is killed on every exit path.
    """
    source = "codex app-server stdio JSON-RPC account/rateLimits/read"
    executable = shutil.which("codex")
    if executable is None:
        return _unknown("codex executable not found", source=source, windows=[])
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="devxkit-quota-") as neutral_cwd:
        try:
            process = subprocess.Popen(
                [executable, "app-server"],
                cwd=neutral_cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return _error_quota(source, "unable to start codex app-server")
        try:
            assert process.stdin is not None
            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"clientInfo": {"name": "devxkit", "version": "1"}},
                }
            ]
            try:
                process.stdin.write((json.dumps(requests[0]) + "\n").encode())
                process.stdin.flush()
                init = _read_response(process, 1, deadline)
                if init is None or "error" in init:
                    return _error_quota(source, "initialize failed or timed out")
                for message in (
                    {"method": "initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"},
                ):
                    process.stdin.write((json.dumps(message) + "\n").encode())
                process.stdin.flush()
            except OSError:
                return _error_quota(source, "app-server closed the connection")
            response = _read_response(process, 2, deadline)
        finally:
            with contextlib.suppress(OSError):
                if process.stdin:
                    process.stdin.close()
            _kill_group(process)
            if process.stdout:
                process.stdout.close()
    observed = time.time()
    if response is None:
        return _error_quota(source, f"no response within {timeout:g}s")
    if isinstance(response.get("error"), dict):
        code = _count(response["error"].get("code"))
        return _error_quota(source, f"app-server returned an error (code {code})")
    return normalize_codex_rate_limits(
        response.get("result"), observed_at=observed, now=observed, stale_after=stale_after
    )


def normalize_codex_rate_limits(
    result: Any, *, observed_at: float, now: float, stale_after: int
) -> dict[str, Any]:
    source = "codex app-server stdio JSON-RPC account/rateLimits/read"
    snapshot = result.get("rateLimits") if isinstance(result, dict) else None
    if not isinstance(snapshot, dict):
        return _error_quota(source, "response has no rateLimits object")
    windows = []
    for name in ("primary", "secondary"):
        window = normalize_window(
            name, snapshot.get(name), now=now, observed_at=observed_at, stale_after=stale_after
        )
        if window is not None:
            windows.append(window)
    quota: dict[str, Any] = {
        "status": "available" if windows else "unknown",
        "source": source,
        "observed_at": _iso(observed_at),
        "windows": windows,
        "limit_id": snapshot.get("limitId") if isinstance(snapshot.get("limitId"), str) else None,
        "plan_type": snapshot.get("planType")
        if isinstance(snapshot.get("planType"), str)
        else None,
        "rate_limit_reached_type": (
            snapshot["rateLimitReachedType"]
            if isinstance(snapshot.get("rateLimitReachedType"), str)
            else None
        ),
    }
    allowed = result.get("ordinaryUsageAllowed")
    quota["ordinary_usage_allowed"] = allowed if isinstance(allowed, bool) else None
    if not windows:
        quota["reason"] = "no window with a valid usedPercent"
    return quota


# -------------------------------------------------------------------- Claude

_CLAUDE_FIELDS = ("status", "rateLimitType", "overageStatus")


def probe_claude_log(
    path: Path, *, now: float | None = None, stale_after: int = DEFAULT_STALE_AFTER_SECONDS
) -> dict[str, Any]:
    """Extract allowlisted ``rate_limit_event`` fields from one explicit stream-json log."""
    source = "claude stream-json rate_limit_event (explicit log)"
    now = time.time() if now is None else now
    try:
        stat = path.stat()
        if not path.is_file():
            return _error_quota(source, "log path is not a regular file")
        if stat.st_size > MAX_LOG_BYTES:
            return _error_quota(source, "log exceeds the size bound")
        latest: dict[str, dict[str, Any]] = {}
        with path.open("rb") as handle:
            for line in handle:
                if len(line) > MAX_LOG_LINE_BYTES or b"rate_limit_event" not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
                    continue
                info = event.get("rate_limit_info", event)
                if isinstance(info, dict):
                    kind = info.get("rateLimitType")
                    latest[kind if isinstance(kind, str) else ""] = info
    except OSError:
        return _error_quota(source, "unable to read log")
    observed = stat.st_mtime
    if not latest:
        return _unknown("no rate_limit_event in the supplied log", source=source, windows=[])
    windows = []
    for kind in sorted(latest):
        info = latest[kind]
        entry: dict[str, Any] = {
            "name": kind or None,
            "status": info.get("status") if isinstance(info.get("status"), str) else None,
            "overage_status": (
                info["overageStatus"] if isinstance(info.get("overageStatus"), str) else None
            ),
            "is_using_overage": (
                info["isUsingOverage"] if isinstance(info.get("isUsingOverage"), bool) else None
            ),
            "resets_at": None,
            "resets_at_epoch": None,
            "freshness": "unknown",
        }
        resets = _count(info.get("resetsAt"))
        if resets is not None and 0 < resets <= _MAX_EPOCH:
            entry["resets_at"] = _iso(resets)
            entry["resets_at_epoch"] = resets
            # A stream-json event has no event timestamp. File mtime may
            # reflect unrelated later output, so it cannot establish freshness.
            entry["freshness"] = (
                "stale" if resets <= now or now - observed > stale_after else "unknown"
            )
        elif now - observed > stale_after:
            entry["freshness"] = "stale"
        windows.append(entry)
    return {
        "status": "available",
        "source": source,
        "observed_at": None,
        "log_modified_at": _iso(observed),
        "windows": windows,
        "note": "status only; event timestamp and documented used/remaining percent unavailable",
    }


_CLAUDE_STATUSLINE_WINDOWS = (("five_hour", 300), ("seven_day", 10080))
MAX_STATUSLINE_BYTES = 1024 * 1024


def probe_claude_statusline(
    path: Path, *, now: float | None = None, stale_after: int = DEFAULT_STALE_AFTER_SECONDS
) -> dict[str, Any]:
    """Read allowlisted ``rate_limits`` windows from one explicit statusline JSON snapshot.

    The snapshot is the documented JSON that Claude Code passes to a status line
    command on stdin, saved by the operator. Only ``rate_limits.five_hour`` and
    ``rate_limits.seven_day`` ``used_percentage``/``resets_at`` are read. The input
    has no capture timestamp, so freshness is ``unknown`` unless provably stale.
    """
    source = "claude statusline stdin rate_limits (explicit snapshot)"
    now = time.time() if now is None else now
    try:
        stat = path.stat()
        if not path.is_file():
            return _error_quota(source, "snapshot path is not a regular file")
        if stat.st_size > MAX_STATUSLINE_BYTES:
            return _error_quota(source, "snapshot exceeds the size bound")
        with path.open("rb") as handle:
            raw = handle.read(MAX_STATUSLINE_BYTES + 1)
    except OSError:
        return _error_quota(source, "unable to read snapshot")
    if len(raw) > MAX_STATUSLINE_BYTES:  # grew after stat; never read unbounded
        return _error_quota(source, "snapshot exceeds the size bound")
    try:
        document = json.loads(raw)
    except ValueError:
        return _error_quota(source, "snapshot is not JSON")
    if not isinstance(document, dict):
        return _error_quota(source, "snapshot is not a JSON object")
    observed = stat.st_mtime
    limits = document.get("rate_limits")
    if not isinstance(limits, dict):
        return _unknown(
            "snapshot has no rate_limits (subscriber-only; absent before the first response)",
            source=source,
            windows=[],
        )
    windows = []
    for name, minutes in _CLAUDE_STATUSLINE_WINDOWS:
        info = limits.get(name)
        if not isinstance(info, dict):
            continue
        used = _num(info.get("used_percentage"))
        if used is None or not 0 <= used <= 100:
            continue
        window: dict[str, Any] = {
            "name": name,
            "used_percent": used,
            "percent_remaining": round(100 - used, 6),
            "window_minutes": minutes,
            "resets_at": None,
            "resets_at_epoch": None,
            "freshness": "unknown",
        }
        resets = _count(info.get("resets_at"))
        if resets is not None and 0 < resets <= _MAX_EPOCH:
            window["resets_at"] = _iso(resets)
            window["resets_at_epoch"] = resets
            if resets <= now:
                window["freshness"] = "stale"
        # File mtime is only an upper bound on capture time: it can prove a
        # snapshot old, never fresh.
        if now - observed > stale_after:
            window["freshness"] = "stale"
        windows.append(window)
    quota: dict[str, Any] = {
        "status": "available" if windows else "unknown",
        "source": source,
        "observed_at": None,
        "snapshot_modified_at": _iso(observed),
        "windows": windows,
        "note": "freshness unknown: statusline input carries no capture timestamp",
    }
    if not windows:
        quota["reason"] = "no rate_limits window with a valid used_percentage"
    return quota


# ------------------------------------------------------------------ OpenCode


def probe_opencode_stats(
    days: int, *, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """Return (history, estimated_cost, reason) from ``opencode stats --json``."""
    executable = shutil.which("opencode")
    if executable is None:
        return None, None, "opencode executable not found"
    env = {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}
    try:
        completed = subprocess.run(
            [executable, "stats", "--json", "--days", str(days)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, None, "opencode stats unavailable or timed out"
    if completed.returncode != 0 or len(completed.stdout) > MAX_RESPONSE_BYTES:
        return None, None, "opencode stats failed"
    return normalize_opencode_stats(completed.stdout, days=days)


def normalize_opencode_stats(
    raw: bytes | str, *, days: int
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    try:
        data = json.loads(raw)
    except ValueError:
        return None, None, "opencode stats output is not JSON"
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict):
        return None, None, "opencode stats has no tokens object"
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    history = {
        "source": "opencode stats --json",
        "window_days": days,
        "sessions": _count(data.get("sessions")),
        "prompts": _count(data.get("prompts")),
        "input_tokens": _count(tokens.get("input")),
        "output_tokens": _count(tokens.get("output")),
        "reasoning_tokens": _count(tokens.get("reasoning")),
        "cache_read_tokens": _count(cache.get("read")),
        "cache_write_tokens": _count(cache.get("write")),
    }
    cost = _num(data.get("cost"))
    estimated = None
    if cost is not None and cost >= 0:
        estimated = {
            "amount": cost,
            "source": "opencode stats --json cost",
            "note": "estimate reported by opencode, not billing and not quota",
        }
    return history, estimated, None


# ----------------------------------------------------------------- Run history


def run_history(root: Path | None, providers_backends: tuple[str, ...], days: int) -> dict | None:
    """Aggregate existing ``.agent-runs`` usage events for the given backend names."""
    if root is None or not providers_backends:
        return None
    from .config import AgentConfigError, load_agent_config
    from .usage import (
        aggregate_backend_usage_totals,
        find_backend_usage_history,
        resolve_usage_time_window,
    )

    try:
        config = load_agent_config(root)
        since, until = resolve_usage_time_window(since=None, until=None, last=f"{days}d")
        events = [
            event
            for event in find_backend_usage_history(
                root / config.runs_dir, since=since, until=until
            )
            if event.backend in providers_backends
        ]
    except (AgentConfigError, OSError, ValueError):
        return None
    totals = aggregate_backend_usage_totals(events)
    return {
        "source": "local .agent-runs agent-run.json",
        "window_days": days,
        "events": sum(t.events for t in totals),
        "input_tokens": sum(t.input_tokens for t in totals),
        "output_tokens": sum(t.output_tokens for t in totals),
        "cache_read_tokens": sum(t.cache_read_tokens for t in totals),
        "cache_write_tokens": sum(t.cache_write_tokens for t in totals),
    }


# ---------------------------------------------------------------- Aggregation


def _codex_fallback_allowed(native: dict[str, Any]) -> bool:
    """Only an unknown/error native Codex result without a rejection may be filled."""
    return (
        native.get("status") in ("unknown", "error")
        and native.get("ordinary_usage_allowed") is not False
        and not native.get("rate_limit_reached_type")
    )


def build_inventory(
    *,
    providers: tuple[str, ...] = PROVIDERS,
    claude_log: Path | None = None,
    claude_statusline: Path | None = None,
    days: int = DEFAULT_DAYS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    stale_after: int = DEFAULT_STALE_AFTER_SECONDS,
    root: Path | None = None,
    now: float | None = None,
    quota_axi: bool = False,
) -> dict[str, Any]:
    generated = time.time() if now is None else now
    entries: list[dict[str, Any]] = []
    # Native sources keep precedence; quota-axi (opt-in) fills only the rest
    # with a single bounded call. Codex falls back only when native is
    # unknown/error, never over an explicit rejection.
    codex_native: dict[str, Any] = (
        probe_codex(timeout=timeout, stale_after=stale_after) if "codex" in providers else {}
    )
    axi: dict[str, dict[str, Any]] = {}
    if quota_axi:
        from .usage_quota_axi import probe_quota_axi

        wanted = tuple(
            p
            for p in providers
            if (p == "codex" and _codex_fallback_allowed(codex_native))
            or (p == "claude" and claude_statusline is None and claude_log is None)
            or p in ("cursor", "opencode")
        )
        axi = probe_quota_axi(wanted, timeout=timeout, stale_after=stale_after, now=now)
        # Judge against the time after the subprocesses unless ``now`` is fixed.
        generated = time.time() if now is None else now
    for provider in providers:
        history: dict[str, Any] = {}
        estimated_cost: dict[str, Any] | None = None
        context = _unknown("no supported credential-free context source")
        if provider == "codex":
            quota = codex_native
            if "codex" in axi:
                if axi["codex"]["status"] == "available" and _codex_fallback_allowed(codex_native):
                    quota = axi["codex"]
                else:
                    quota = {**codex_native, "quota_axi_reason": axi["codex"].get("reason")}
        elif provider == "claude":
            if claude_statusline is not None:
                quota = probe_claude_statusline(
                    claude_statusline, now=generated, stale_after=stale_after
                )
            elif claude_log is not None:
                quota = probe_claude_log(claude_log, now=generated, stale_after=stale_after)
            elif "claude" in axi:
                quota = axi["claude"]
            else:
                quota = _unknown(
                    "no explicit statusline snapshot (--claude-statusline) or stream-json "
                    "log (--claude-log) supplied; a model call just to check quota is not made",
                    source=None,
                    windows=[],
                )
        elif provider == "opencode":
            quota = axi.get("opencode") or _unknown(
                "OpenCode Go usage requires an explicit authorized credential; "
                "native auth stores are never read",
                source=None,
                windows=[],
            )
            native, estimated_cost, native_reason = probe_opencode_stats(days, timeout=timeout)
            history["native"] = native
            if native is None:
                history["native_reason"] = native_reason
        else:
            quota = axi.get("cursor") or _unknown(
                "no documented Cursor CLI quota source (about/status report plan, not usage)",
                source=None,
                windows=[],
            )
        history["agent_runs"] = run_history(root, _RUN_BACKENDS[provider], days)
        entries.append(
            {
                "provider": provider,
                "quota": quota,
                "history": history,
                "context": context,
                "estimated_cost": estimated_cost,
            }
        )
    return {
        "schema_version": QUOTA_SCHEMA_VERSION,
        "generator": QUOTA_GENERATOR,
        "generated_at": _iso(generated),
        "read_only": True,
        "effects": _QUOTA_AXI_EFFECTS if quota_axi else _NOT_A_MODEL_CALL,
        "stale_after_seconds": stale_after,
        "providers": entries,
    } | ({"quota_axi": True} if quota_axi else {})


def render_inventory(payload: dict[str, Any]) -> str:
    lines = [f"Usage inventory (read-only, {payload['generated_at']})"]
    for entry in payload["providers"]:
        quota = entry["quota"]
        lines.append(f"\n{entry['provider']}: quota {quota['status']}")
        if quota.get("reason"):
            lines.append(f"  reason: {quota['reason']}")
        for window in quota.get("windows", []):
            if "used_percent" in window:
                minutes = window["window_minutes"]
                minutes = "?" if minutes is None else minutes
                lines.append(
                    f"  {window['name']}: {window['percent_remaining']:g}% remaining "
                    f"({window['used_percent']:g}% used), window "
                    f"{minutes}m, "
                    f"resets {window['resets_at'] or 'unknown'} [{window['freshness']}]"
                )
            else:
                lines.append(
                    f"  {window['name'] or 'unnamed'}: status {window['status'] or 'unknown'}, "
                    f"overage {window['overage_status'] or 'unknown'}, "
                    f"resets {window['resets_at'] or 'unknown'} [{window['freshness']}]"
                )
        if quota.get("excluded_windows"):
            lines.append(f"  excluded (not model quota): {', '.join(quota['excluded_windows'])}")
        if quota.get("ordinary_usage_allowed") is not None:
            lines.append(f"  ordinary usage allowed: {quota['ordinary_usage_allowed']}")
        for label, record in entry["history"].items():
            if label.endswith("_reason"):
                continue
            if record is None:
                lines.append(
                    f"  history[{label}]: unknown "
                    f"({entry['history'].get(label + '_reason', 'no data')})"
                )
            else:
                lines.append(
                    f"  history[{label}] {record['window_days']}d: "
                    f"in {record.get('input_tokens')} out {record.get('output_tokens')} "
                    f"cache-read {record.get('cache_read_tokens')}"
                )
        lines.append(f"  context: {entry['context']['status']}")
        cost = entry["estimated_cost"]
        lines.append(
            f"  estimated cost: {cost['amount']:g} (estimate)"
            if cost
            else "  estimated cost: unknown"
        )
    return "\n".join(lines) + "\n"
