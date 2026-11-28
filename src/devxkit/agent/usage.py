"""Parse structured backend usage metrics from stdout JSON."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_USAGE_FIELD_MAP = (
    ("inputTokens", "input_tokens"),
    ("outputTokens", "output_tokens"),
    ("cacheReadTokens", "cache_read_tokens"),
    ("cacheWriteTokens", "cache_write_tokens"),
)


@dataclass(frozen=True, slots=True)
class BackendUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    duration_ms: int | None = None
    duration_api_ms: int | None = None
    raw_usage: dict[str, Any] | None = None

    def to_json_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.input_tokens is not None:
            payload["input_tokens"] = self.input_tokens
        if self.output_tokens is not None:
            payload["output_tokens"] = self.output_tokens
        if self.cache_read_tokens is not None:
            payload["cache_read_tokens"] = self.cache_read_tokens
        if self.cache_write_tokens is not None:
            payload["cache_write_tokens"] = self.cache_write_tokens
        if self.duration_ms is not None:
            payload["duration_ms"] = self.duration_ms
        if self.duration_api_ms is not None:
            payload["duration_api_ms"] = self.duration_api_ms
        if self.raw_usage is not None:
            payload["raw_usage"] = dict(self.raw_usage)
        return payload

    def has_data(self) -> bool:
        return bool(self.to_json_dict())


def parse_backend_usage_from_stdout(stdout: str) -> BackendUsage | None:
    """Return usage metrics when stdout is a JSON object with optional usage fields."""
    stripped = stdout.strip()
    if not stripped:
        return None

    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None

    if not isinstance(payload, dict):
        return None

    usage_obj = payload.get("usage")
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    raw_usage: dict[str, Any] | None = None

    if isinstance(usage_obj, dict):
        raw_usage = {}
        for source_key, attr in _USAGE_FIELD_MAP:
            value = _non_negative_int(usage_obj.get(source_key))
            if value is None:
                continue
            raw_usage[source_key] = value
            if attr == "input_tokens":
                input_tokens = value
            elif attr == "output_tokens":
                output_tokens = value
            elif attr == "cache_read_tokens":
                cache_read_tokens = value
            elif attr == "cache_write_tokens":
                cache_write_tokens = value
        if not raw_usage:
            raw_usage = None

    duration_ms = _non_negative_int(payload.get("duration_ms"))
    duration_api_ms = _non_negative_int(payload.get("duration_api_ms"))

    usage = BackendUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        duration_ms=duration_ms,
        duration_api_ms=duration_api_ms,
        raw_usage=raw_usage,
    )
    if not usage.has_data():
        return None
    return usage


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


DEFAULT_USAGE_HISTORY_LIMIT = 20
_LAST_DURATION_PATTERN = re.compile(r"^(\d+)([dh])$")


class UsageTimeWindowError(ValueError):
    """Raised when usage time-window CLI arguments are invalid."""


@dataclass(frozen=True, slots=True)
class UsageTimeWindow:
    since: datetime | None = None
    until: datetime | None = None


@dataclass(frozen=True, slots=True)
class BackendUsageEvent:
    issue: int
    backend: str
    status: str | None
    source: Path
    started_at: str | None = None
    ended_at: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    duration_ms: int | None = None
    duration_api_ms: int | None = None


def parse_usage_date(value: str) -> datetime:
    """Parse YYYY-MM-DD as UTC midnight."""
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError as error:
        raise UsageTimeWindowError(f"invalid date {value!r}; expected YYYY-MM-DD") from error
    return parsed.replace(tzinfo=UTC)


def parse_usage_last(value: str, *, now: datetime) -> UsageTimeWindow:
    """Parse a relative duration such as 7d or 24h."""
    match = _LAST_DURATION_PATTERN.fullmatch(value.strip())
    if match is None:
        raise UsageTimeWindowError(f"invalid --last duration {value!r}; expected e.g. 7d or 24h")

    amount = int(match.group(1))
    unit = match.group(2)
    if amount <= 0:
        raise UsageTimeWindowError(f"invalid --last duration {value!r}; value must be positive")

    reference = _ensure_utc(now)
    if unit == "d":
        since = reference - timedelta(days=amount)
    else:
        since = reference - timedelta(hours=amount)
    return UsageTimeWindow(since=since, until=reference)


def resolve_usage_time_window(
    *,
    since: str | None = None,
    until: str | None = None,
    last: str | None = None,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Resolve CLI time filters into normalized UTC datetimes."""
    if last is not None:
        if since is not None or until is not None:
            raise UsageTimeWindowError("--last cannot be combined with --since or --until")
        window = parse_usage_last(last, now=now or datetime.now(UTC))
        return window.since, window.until

    since_dt = parse_usage_date(since) if since is not None else None
    until_dt = _usage_date_until_end(until) if until is not None else None
    if since_dt is not None and until_dt is not None and since_dt > until_dt:
        raise UsageTimeWindowError("--since must be on or before --until")
    return since_dt, until_dt


def event_timestamp(event: BackendUsageEvent) -> datetime | None:
    """Return the effective event timestamp using ended_at, started_at, or mtime."""
    for raw in (event.ended_at, event.started_at):
        if isinstance(raw, str) and raw.strip():
            parsed = _parse_iso_timestamp(raw)
            if parsed is not None:
                return parsed
    try:
        mtime = event.source.stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(mtime, tz=UTC)


def filter_backend_usage_events_by_time(
    events: Sequence[BackendUsageEvent],
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[BackendUsageEvent]:
    """Keep only events whose effective timestamp falls within the window."""
    if since is None and until is None:
        return list(events)

    filtered: list[BackendUsageEvent] = []
    for event in events:
        timestamp = event_timestamp(event)
        if timestamp is None:
            continue
        if since is not None and timestamp < since:
            continue
        if until is not None and timestamp > until:
            continue
        filtered.append(event)
    return filtered


def find_backend_usage_history(
    agent_runs_dir: Path,
    *,
    issue: int | None = None,
    backend: str | None = None,
    limit: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[BackendUsageEvent]:
    """Return local backend usage events from agent-run.json files, newest first."""
    if not agent_runs_dir.is_dir():
        return []

    normalized_backend = backend.strip() if backend else None
    events: list[tuple[tuple[Any, ...], BackendUsageEvent]] = []

    if issue is not None:
        issue_dirs = [agent_runs_dir / str(issue)]
    else:
        issue_dirs = sorted(agent_runs_dir.iterdir(), key=lambda path: path.name)

    for issue_dir in issue_dirs:
        if not issue_dir.is_dir():
            continue
        try:
            issue_number = int(issue_dir.name)
        except ValueError:
            continue
        if issue_number <= 0:
            continue

        for agent_run_path in sorted(issue_dir.glob("logs/*/agent-run.json")):
            try:
                payload = json.loads(agent_run_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(payload, dict):
                continue
            usage = payload.get("usage")
            if not isinstance(usage, dict) or not usage:
                continue

            event = _event_from_agent_run(issue_number, agent_run_path, payload)
            if normalized_backend and event.backend != normalized_backend:
                continue
            events.append((_agent_run_recency_key(payload, agent_run_path), event))

    events.sort(key=lambda item: item[0], reverse=True)
    ordered = [event for _, event in events]
    ordered = filter_backend_usage_events_by_time(ordered, since=since, until=until)
    if limit is not None:
        return ordered[:limit]
    return ordered


def backend_usage_export_json(events: Sequence[BackendUsageEvent], *, root: Path) -> dict[str, Any]:
    """Serialize usage events for history --json and export --format json (same shape)."""
    return {
        "events": [_usage_event_to_json(event, root=root) for event in events],
        "monetary_cost": None,
    }


USAGE_EXPORT_CSV_COLUMNS: tuple[str, ...] = (
    "issue",
    "backend",
    "status",
    "started_at",
    "ended_at",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "duration_ms",
    "duration_api_ms",
    "source",
    "monetary_cost",
)


def backend_usage_export_csv(events: Sequence[BackendUsageEvent], *, root: Path) -> str:
    """Render usage events as deterministic CSV without raw_usage or secrets."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(USAGE_EXPORT_CSV_COLUMNS)
    for event in events:
        writer.writerow(
            [
                event.issue,
                event.backend,
                event.status or "",
                event.started_at or "",
                event.ended_at or "",
                _csv_cell(event.input_tokens),
                _csv_cell(event.output_tokens),
                _csv_cell(event.cache_read_tokens),
                _csv_cell(event.cache_write_tokens),
                _csv_cell(event.duration_ms),
                _csv_cell(event.duration_api_ms),
                _relative_path(root, event.source),
                "",
            ]
        )
    return buffer.getvalue()


def _csv_cell(value: int | None) -> str | int:
    if value is None:
        return ""
    return value


def render_usage_history(events: list[BackendUsageEvent], *, root: Path) -> str:
    if not events:
        return "No backend usage events found.\n"

    headers = (
        "Issue",
        "Backend",
        "Status",
        "Input",
        "Output",
        "Cache read",
        "Cache write",
        "Duration",
        "Source",
    )
    rows = [
        (
            str(event.issue),
            event.backend,
            event.status or "-",
            format_token_display(event.input_tokens),
            format_token_display(event.output_tokens),
            format_token_display(event.cache_read_tokens),
            format_token_display(event.cache_write_tokens),
            format_duration_display(event.duration_ms),
            _relative_path(root, event.source),
        )
        for event in events
    ]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]

    def _format_row(cells: tuple[str, ...]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells))

    lines = [
        "Backend usage history",
        "",
        _format_row(headers),
        _format_row(tuple("-" * width for width in widths)),
    ]
    lines.extend(_format_row(row) for row in rows)
    lines.extend(["", "Monetary cost: not calculated.", ""])
    return "\n".join(lines)


def format_token_display(value: int | None) -> str:
    if value is None:
        return "-"
    return f"{value:,}"


def format_duration_display(duration_ms: int | None) -> str:
    if duration_ms is None:
        return "-"
    return f"{duration_ms / 1000:.1f}s"


@dataclass(frozen=True, slots=True)
class BackendUsageTotal:
    backend: str
    events: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    duration_ms: int
    duration_api_ms: int


@dataclass(frozen=True, slots=True)
class BackendUsageGrandTotal:
    events: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    duration_ms: int
    duration_api_ms: int


def aggregate_backend_usage_totals(
    events: Sequence[BackendUsageEvent],
) -> list[BackendUsageTotal]:
    """Aggregate usage events by backend, sorted alphabetically."""
    grouped: dict[str, list[BackendUsageEvent]] = defaultdict(list)
    for event in events:
        grouped[event.backend].append(event)

    totals: list[BackendUsageTotal] = []
    for backend in sorted(grouped):
        backend_events = grouped[backend]
        totals.append(
            BackendUsageTotal(
                backend=backend,
                events=len(backend_events),
                input_tokens=_sum_optional_int(event.input_tokens for event in backend_events),
                output_tokens=_sum_optional_int(event.output_tokens for event in backend_events),
                cache_read_tokens=_sum_optional_int(
                    event.cache_read_tokens for event in backend_events
                ),
                cache_write_tokens=_sum_optional_int(
                    event.cache_write_tokens for event in backend_events
                ),
                duration_ms=_sum_optional_int(event.duration_ms for event in backend_events),
                duration_api_ms=_sum_optional_int(
                    event.duration_api_ms for event in backend_events
                ),
            )
        )
    return totals


def aggregate_backend_usage_grand_total(
    totals: Sequence[BackendUsageTotal],
) -> BackendUsageGrandTotal | None:
    if not totals:
        return None

    return BackendUsageGrandTotal(
        events=sum(total.events for total in totals),
        input_tokens=sum(total.input_tokens for total in totals),
        output_tokens=sum(total.output_tokens for total in totals),
        cache_read_tokens=sum(total.cache_read_tokens for total in totals),
        cache_write_tokens=sum(total.cache_write_tokens for total in totals),
        duration_ms=sum(total.duration_ms for total in totals),
        duration_api_ms=sum(total.duration_api_ms for total in totals),
    )


def backend_usage_totals_to_json(
    totals: Sequence[BackendUsageTotal],
    *,
    grand_total: BackendUsageGrandTotal | None,
) -> dict[str, Any]:
    return {
        "totals": [_usage_total_to_json(total) for total in totals],
        "grand_total": _usage_grand_total_to_json(grand_total),
        "monetary_cost": None,
    }


def render_usage_totals(
    totals: Sequence[BackendUsageTotal],
    *,
    grand_total: BackendUsageGrandTotal | None,
) -> str:
    if not totals or grand_total is None:
        return "No backend usage events found.\n"

    headers = (
        "Backend",
        "Events",
        "Input",
        "Output",
        "Cache read",
        "Cache write",
        "Duration",
        "API duration",
    )
    rows = [
        (
            total.backend,
            str(total.events),
            format_token_display(total.input_tokens),
            format_token_display(total.output_tokens),
            format_token_display(total.cache_read_tokens),
            format_token_display(total.cache_write_tokens),
            format_duration_display(total.duration_ms),
            format_duration_display(total.duration_api_ms),
        )
        for total in totals
    ]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]

    def _format_row(cells: tuple[str, ...]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells))

    lines = [
        "Backend usage totals",
        "",
        _format_row(headers),
        _format_row(tuple("-" * width for width in widths)),
    ]
    lines.extend(_format_row(row) for row in rows)
    lines.extend(
        [
            "",
            "Grand total",
            f"  Events: {grand_total.events:,}",
            f"  Input tokens: {grand_total.input_tokens:,}",
            f"  Output tokens: {grand_total.output_tokens:,}",
            f"  Cache read tokens: {grand_total.cache_read_tokens:,}",
            f"  Cache write tokens: {grand_total.cache_write_tokens:,}",
            f"  Duration: {format_duration_display(grand_total.duration_ms)}",
            f"  API duration: {format_duration_display(grand_total.duration_api_ms)}",
            "  Monetary cost: not calculated.",
            "",
        ]
    )
    return "\n".join(lines)


def _sum_optional_int(values: Iterable[int | None]) -> int:
    return sum(value or 0 for value in values)


def _usage_total_to_json(total: BackendUsageTotal) -> dict[str, Any]:
    return {
        "backend": total.backend,
        "events": total.events,
        "input_tokens": total.input_tokens,
        "output_tokens": total.output_tokens,
        "cache_read_tokens": total.cache_read_tokens,
        "cache_write_tokens": total.cache_write_tokens,
        "duration_ms": total.duration_ms,
        "duration_api_ms": total.duration_api_ms,
        "monetary_cost": None,
    }


def _usage_grand_total_to_json(
    grand_total: BackendUsageGrandTotal | None,
) -> dict[str, Any] | None:
    if grand_total is None:
        return None

    return {
        "events": grand_total.events,
        "input_tokens": grand_total.input_tokens,
        "output_tokens": grand_total.output_tokens,
        "cache_read_tokens": grand_total.cache_read_tokens,
        "cache_write_tokens": grand_total.cache_write_tokens,
        "duration_ms": grand_total.duration_ms,
        "duration_api_ms": grand_total.duration_api_ms,
        "monetary_cost": None,
    }


@dataclass(frozen=True, slots=True)
class BackendUsageSummary:
    backend: str
    status: str | None
    source: Path
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    duration_ms: int | None = None
    duration_api_ms: int | None = None


def find_latest_backend_usage(run_dir: Path) -> BackendUsageSummary | None:
    """Return the most recent agent-run.json entry that captured backend usage."""
    try:
        issue_number = int(run_dir.name)
    except ValueError:
        return None

    events = find_backend_usage_history(run_dir.parent, issue=issue_number, limit=1)
    if not events:
        return None

    event = events[0]
    return BackendUsageSummary(
        backend=event.backend,
        status=event.status,
        source=event.source,
        input_tokens=event.input_tokens,
        output_tokens=event.output_tokens,
        cache_read_tokens=event.cache_read_tokens,
        cache_write_tokens=event.cache_write_tokens,
        duration_ms=event.duration_ms,
        duration_api_ms=event.duration_api_ms,
    )


def backend_usage_report_json(
    summary: BackendUsageSummary | None,
    *,
    root: Path,
) -> dict[str, Any] | None:
    """Serialize backend usage for pr-report JSON output."""
    if summary is None:
        return None

    usage_payload = {
        "input_tokens": summary.input_tokens,
        "output_tokens": summary.output_tokens,
        "cache_read_tokens": summary.cache_read_tokens,
        "cache_write_tokens": summary.cache_write_tokens,
        "duration_ms": summary.duration_ms,
        "duration_api_ms": summary.duration_api_ms,
    }

    return {
        "backend": summary.backend,
        "status": summary.status,
        "source": _relative_path(root, summary.source),
        "usage": usage_payload,
        "monetary_cost": None,
    }


def format_token_count(value: int | None) -> str:
    if value is None:
        return "unknown"
    return f"{value:,}"


def format_duration_seconds(duration_ms: int | None) -> str:
    if duration_ms is None:
        return "unknown"
    return f"{duration_ms / 1000:.1f}s"


def _event_from_agent_run(
    issue_number: int,
    agent_run_path: Path,
    payload: dict[str, Any],
) -> BackendUsageEvent:
    usage = payload.get("usage")
    usage_dict = usage if isinstance(usage, dict) else {}
    backend = payload.get("backend")
    status = payload.get("status")
    started_at = payload.get("started_at")
    ended_at = payload.get("ended_at")
    return BackendUsageEvent(
        issue=issue_number,
        backend=str(backend)
        if isinstance(backend, str) and backend.strip()
        else agent_run_path.parent.name,
        status=status if isinstance(status, str) else None,
        source=agent_run_path,
        started_at=started_at if isinstance(started_at, str) else None,
        ended_at=ended_at if isinstance(ended_at, str) else None,
        input_tokens=_non_negative_int(usage_dict.get("input_tokens")),
        output_tokens=_non_negative_int(usage_dict.get("output_tokens")),
        cache_read_tokens=_non_negative_int(usage_dict.get("cache_read_tokens")),
        cache_write_tokens=_non_negative_int(usage_dict.get("cache_write_tokens")),
        duration_ms=_non_negative_int(usage_dict.get("duration_ms")),
        duration_api_ms=_non_negative_int(usage_dict.get("duration_api_ms")),
    )


def _usage_event_to_json(event: BackendUsageEvent, *, root: Path) -> dict[str, Any]:
    return {
        "issue": event.issue,
        "backend": event.backend,
        "status": event.status,
        "source": _relative_path(root, event.source),
        "started_at": event.started_at,
        "ended_at": event.ended_at,
        "usage": {
            "input_tokens": event.input_tokens,
            "output_tokens": event.output_tokens,
            "cache_read_tokens": event.cache_read_tokens,
            "cache_write_tokens": event.cache_write_tokens,
            "duration_ms": event.duration_ms,
            "duration_api_ms": event.duration_api_ms,
        },
        "monetary_cost": None,
    }


def _agent_run_recency_key(payload: dict[str, Any], agent_run_path: Path) -> tuple[Any, ...]:
    for field in ("ended_at", "started_at"):
        timestamp = payload.get(field)
        if isinstance(timestamp, str) and timestamp.strip():
            return (1, timestamp, str(agent_run_path))
    try:
        mtime = agent_run_path.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (0, mtime, str(agent_run_path))


def _relative_path(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _usage_date_until_end(value: str) -> datetime:
    start = parse_usage_date(value)
    return start + timedelta(days=1) - timedelta(microseconds=1)


def _parse_iso_timestamp(value: str) -> datetime | None:
    normalized = value.strip()
    if not normalized:
        return None
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
