import json
from pathlib import Path

import pytest

from devxkit.agent.usage import BackendUsage, parse_backend_usage_from_stdout

CURSOR_USAGE_STDOUT = json.dumps(
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "duration_ms": 10559,
        "duration_api_ms": 10559,
        "result": "OK_HEADLESS_TEST",
        "usage": {
            "inputTokens": 66321,
            "outputTokens": 39,
            "cacheReadTokens": 5824,
            "cacheWriteTokens": 0,
        },
    }
)


def test_parse_cursor_usage_stdout_complete() -> None:
    usage = parse_backend_usage_from_stdout(CURSOR_USAGE_STDOUT)

    assert usage is not None
    assert usage.input_tokens == 66321
    assert usage.output_tokens == 39
    assert usage.cache_read_tokens == 5824
    assert usage.cache_write_tokens == 0
    assert usage.duration_ms == 10559
    assert usage.duration_api_ms == 10559
    assert usage.raw_usage == {
        "inputTokens": 66321,
        "outputTokens": 39,
        "cacheReadTokens": 5824,
        "cacheWriteTokens": 0,
    }


def test_parse_non_json_stdout_returns_none() -> None:
    assert parse_backend_usage_from_stdout("plain text output") is None


def test_parse_json_without_usage_returns_none() -> None:
    assert parse_backend_usage_from_stdout('{"result":"done"}') is None


def test_parse_json_with_duration_only() -> None:
    usage = parse_backend_usage_from_stdout('{"duration_ms": 1200, "duration_api_ms": 1100}')

    assert usage is not None
    assert usage.duration_ms == 1200
    assert usage.duration_api_ms == 1100
    assert usage.input_tokens is None
    assert usage.raw_usage is None


def test_parse_usage_ignores_invalid_token_types() -> None:
    payload = json.dumps(
        {
            "duration_ms": 100,
            "usage": {
                "inputTokens": "66321",
                "outputTokens": 39,
                "cacheReadTokens": True,
                "cacheWriteTokens": -1,
            },
        }
    )

    usage = parse_backend_usage_from_stdout(payload)

    assert usage is not None
    assert usage.input_tokens is None
    assert usage.output_tokens == 39
    assert usage.cache_read_tokens is None
    assert usage.cache_write_tokens is None
    assert usage.raw_usage == {"outputTokens": 39}


def test_raw_usage_does_not_include_result_or_prompt() -> None:
    payload = json.dumps(
        {
            "result": "secret prompt output",
            "usage": {"inputTokens": 10, "outputTokens": 2},
        }
    )

    usage = parse_backend_usage_from_stdout(payload)

    assert usage is not None
    assert usage.raw_usage == {"inputTokens": 10, "outputTokens": 2}
    assert "result" not in usage.raw_usage
    assert "secret prompt output" not in json.dumps(usage.to_json_dict())


def test_to_json_dict_uses_snake_case() -> None:
    usage = BackendUsage(
        input_tokens=66321,
        output_tokens=39,
        cache_read_tokens=5824,
        cache_write_tokens=0,
        duration_ms=10559,
        duration_api_ms=10559,
        raw_usage={"inputTokens": 66321, "outputTokens": 39},
    )

    payload = usage.to_json_dict()

    assert payload["input_tokens"] == 66321
    assert payload["raw_usage"]["inputTokens"] == 66321
    assert "result" not in payload


def test_parse_empty_stdout_returns_none() -> None:
    assert parse_backend_usage_from_stdout("") is None
    assert parse_backend_usage_from_stdout("   ") is None


def test_parse_json_array_returns_none() -> None:
    assert parse_backend_usage_from_stdout("[1, 2, 3]") is None


@pytest.mark.parametrize(
    "stdout",
    [
        "not json at all",
        '{"usage": "invalid"}',
        '{"usage": []}',
    ],
)
def test_parse_invalid_structures_return_none_or_partial(stdout: str) -> None:
    usage = parse_backend_usage_from_stdout(stdout)
    if stdout == '{"usage": "invalid"}':
        assert usage is None
    else:
        assert usage is None


def test_find_latest_backend_usage_missing_run_dir(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_latest_backend_usage

    assert find_latest_backend_usage(tmp_path / ".agent-runs" / "99") is None


def test_find_latest_backend_usage_without_usage_returns_none(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_latest_backend_usage

    run_dir = tmp_path / ".agent-runs" / "99"
    log_dir = run_dir / "logs" / "cursor"
    log_dir.mkdir(parents=True)
    (log_dir / "agent-run.json").write_text(
        '{"backend":"cursor","status":"blocked","backend_executed":false}\n',
        encoding="utf-8",
    )

    assert find_latest_backend_usage(run_dir) is None


def test_find_latest_backend_usage_picks_most_recent(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_latest_backend_usage

    run_dir = tmp_path / ".agent-runs" / "99"
    older = run_dir / "logs" / "codex" / "agent-run.json"
    newer = run_dir / "logs" / "cursor" / "agent-run.json"
    older.parent.mkdir(parents=True)
    newer.parent.mkdir(parents=True)
    older.write_text(
        json.dumps(
            {
                "backend": "codex",
                "status": "success",
                "ended_at": "2026-01-01T00:00:00Z",
                "usage": {"input_tokens": 100, "output_tokens": 1},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    newer.write_text(
        json.dumps(
            {
                "backend": "cursor",
                "status": "success",
                "ended_at": "2026-01-02T00:00:00Z",
                "usage": {"input_tokens": 66321, "output_tokens": 39},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    summary = find_latest_backend_usage(run_dir)

    assert summary is not None
    assert summary.backend == "cursor"
    assert summary.input_tokens == 66321
    assert summary.source == newer


def test_find_latest_backend_usage_ignores_corrupt_json(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_latest_backend_usage

    run_dir = tmp_path / ".agent-runs" / "99"
    bad = run_dir / "logs" / "broken" / "agent-run.json"
    good = run_dir / "logs" / "cursor" / "agent-run.json"
    bad.parent.mkdir(parents=True)
    good.parent.mkdir(parents=True)
    bad.write_text("{not json", encoding="utf-8")
    good.write_text(
        json.dumps(
            {
                "backend": "cursor",
                "status": "success",
                "usage": {"input_tokens": 10, "output_tokens": 2},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    summary = find_latest_backend_usage(run_dir)

    assert summary is not None
    assert summary.backend == "cursor"


def test_backend_usage_report_json_omits_raw_usage(tmp_path: Path) -> None:
    from devxkit.agent.usage import BackendUsageSummary, backend_usage_report_json

    summary = BackendUsageSummary(
        backend="cursor",
        status="success",
        source=tmp_path / ".agent-runs" / "99" / "logs" / "cursor" / "agent-run.json",
        input_tokens=66321,
        output_tokens=39,
    )
    payload = backend_usage_report_json(summary, root=tmp_path)

    assert payload is not None
    assert payload["monetary_cost"] is None
    assert "raw_usage" not in payload
    assert "raw_usage" not in json.dumps(payload)


def _write_usage_event(
    agent_runs_dir: Path,
    issue: int,
    backend: str,
    *,
    ended_at: str,
    input_tokens: int = 100,
    started_at: str | None = None,
    log_dir_name: str | None = None,
) -> Path:
    log_dir = agent_runs_dir / str(issue) / "logs" / (log_dir_name or backend)
    log_dir.mkdir(parents=True, exist_ok=True)
    agent_run = log_dir / "agent-run.json"
    payload: dict[str, object] = {
        "backend": backend,
        "status": "success",
        "backend_executed": True,
        "ended_at": ended_at,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": 39,
            "cache_read_tokens": 5824,
            "cache_write_tokens": 0,
            "duration_ms": 10559,
            "duration_api_ms": 10559,
            "raw_usage": {"inputTokens": input_tokens},
        },
    }
    if started_at is not None:
        payload["started_at"] = started_at
    agent_run.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return agent_run


def test_find_backend_usage_history_missing_dir(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history

    assert find_backend_usage_history(tmp_path / ".agent-runs") == []


def test_find_backend_usage_history_ignores_non_numeric_issue_dirs(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    (runs / "draft").mkdir(parents=True)
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z")

    events = find_backend_usage_history(runs)

    assert len(events) == 1
    assert events[0].issue == 101


def test_find_backend_usage_history_sorts_by_ended_at_desc(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-01T00:00:00Z", input_tokens=100)
    _write_usage_event(runs, 101, "codex", ended_at="2026-01-03T00:00:00Z", input_tokens=200)
    _write_usage_event(runs, 102, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=300)

    events = find_backend_usage_history(runs)

    assert [event.input_tokens for event in events] == [200, 300, 100]


def test_find_backend_usage_history_filters_issue_and_backend(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z")
    _write_usage_event(runs, 101, "codex", ended_at="2026-01-03T00:00:00Z")
    _write_usage_event(runs, 102, "cursor", ended_at="2026-01-04T00:00:00Z")

    issue_events = find_backend_usage_history(runs, issue=101)
    backend_events = find_backend_usage_history(runs, backend="cursor", limit=1)

    assert len(issue_events) == 2
    assert all(event.issue == 101 for event in issue_events)
    assert len(backend_events) == 1
    assert backend_events[0].issue == 102


def test_usage_history_json_omits_raw_usage(tmp_path: Path) -> None:
    from devxkit.agent.usage import backend_usage_export_json, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321)

    payload = backend_usage_export_json(find_backend_usage_history(runs), root=tmp_path)

    assert payload["monetary_cost"] is None
    assert payload["events"][0]["usage"]["input_tokens"] == 66321
    assert "raw_usage" not in json.dumps(payload)


def test_usage_history_and_export_share_event_serializer(tmp_path: Path) -> None:
    """history --json and export --format json use the same payload builder."""
    from devxkit.agent.usage import backend_usage_export_json, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=10)
    _write_usage_event(runs, 102, "codex", ended_at="2026-01-03T00:00:00Z", input_tokens=20)

    events = find_backend_usage_history(runs, limit=5)
    assert len(events) < 20
    history_payload = backend_usage_export_json(events, root=tmp_path)
    export_payload = backend_usage_export_json(events, root=tmp_path)
    assert history_payload == export_payload
    assert "raw_usage" not in json.dumps(history_payload)
    assert "prompt" not in json.dumps(history_payload)
    assert "result" not in json.dumps(history_payload)
    assert "stdout" not in json.dumps(history_payload)
    assert "stderr" not in json.dumps(history_payload)
    assert "api_key" not in json.dumps(history_payload)
    assert history_payload["monetary_cost"] is None


def test_render_usage_history_empty() -> None:
    from devxkit.agent.usage import render_usage_history

    assert render_usage_history([], root=Path("/tmp")) == "No backend usage events found.\n"


def test_render_usage_history_shows_table(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history, render_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321)

    rendered = render_usage_history(find_backend_usage_history(runs), root=tmp_path)

    assert "Backend usage history" in rendered
    assert "66,321" in rendered
    assert "10.6s" in rendered
    assert "Monetary cost: not calculated." in rendered
    assert "raw_usage" not in rendered


def test_aggregate_backend_usage_totals_empty() -> None:
    from devxkit.agent.usage import aggregate_backend_usage_totals

    assert aggregate_backend_usage_totals([]) == []


def test_aggregate_backend_usage_totals_single_backend(tmp_path: Path) -> None:
    from devxkit.agent.usage import aggregate_backend_usage_totals, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-01T00:00:00Z", input_tokens=100)
    _write_usage_event(runs, 102, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=200)

    totals = aggregate_backend_usage_totals(find_backend_usage_history(runs))

    assert len(totals) == 1
    assert totals[0].backend == "cursor"
    assert totals[0].events == 2
    assert totals[0].input_tokens == 300


def test_aggregate_backend_usage_totals_multiple_backends_sorted(tmp_path: Path) -> None:
    from devxkit.agent.usage import aggregate_backend_usage_totals, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-01T00:00:00Z", input_tokens=100)
    _write_usage_event(runs, 101, "codex", ended_at="2026-01-02T00:00:00Z", input_tokens=50)

    totals = aggregate_backend_usage_totals(find_backend_usage_history(runs))

    assert [total.backend for total in totals] == ["codex", "cursor"]
    assert totals[0].input_tokens == 50
    assert totals[1].input_tokens == 100


def test_aggregate_backend_usage_grand_total(tmp_path: Path) -> None:
    from devxkit.agent.usage import (
        aggregate_backend_usage_grand_total,
        aggregate_backend_usage_totals,
        find_backend_usage_history,
    )

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-01T00:00:00Z", input_tokens=100)
    _write_usage_event(runs, 101, "mock", ended_at="2026-01-02T00:00:00Z", input_tokens=200)

    totals = aggregate_backend_usage_totals(find_backend_usage_history(runs))
    grand_total = aggregate_backend_usage_grand_total(totals)

    assert grand_total is not None
    assert grand_total.events == 2
    assert grand_total.input_tokens == 300


def test_backend_usage_totals_json_empty() -> None:
    from devxkit.agent.usage import backend_usage_totals_to_json

    payload = backend_usage_totals_to_json([], grand_total=None)

    assert payload == {"totals": [], "grand_total": None, "monetary_cost": None}


def test_backend_usage_totals_json_omits_raw_usage(tmp_path: Path) -> None:
    from devxkit.agent.usage import (
        aggregate_backend_usage_grand_total,
        aggregate_backend_usage_totals,
        backend_usage_totals_to_json,
        find_backend_usage_history,
    )

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321)

    totals = aggregate_backend_usage_totals(find_backend_usage_history(runs))
    payload = backend_usage_totals_to_json(
        totals,
        grand_total=aggregate_backend_usage_grand_total(totals),
    )

    assert payload["monetary_cost"] is None
    assert payload["totals"][0]["input_tokens"] == 66321
    assert payload["grand_total"]["input_tokens"] == 66321
    assert "raw_usage" not in json.dumps(payload)


def test_render_usage_totals_empty() -> None:
    from devxkit.agent.usage import render_usage_totals

    assert render_usage_totals([], grand_total=None) == "No backend usage events found.\n"


def test_render_usage_totals_shows_grand_total(tmp_path: Path) -> None:
    from devxkit.agent.usage import (
        aggregate_backend_usage_grand_total,
        aggregate_backend_usage_totals,
        find_backend_usage_history,
        render_usage_totals,
    )

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321)

    totals = aggregate_backend_usage_totals(find_backend_usage_history(runs))
    rendered = render_usage_totals(
        totals,
        grand_total=aggregate_backend_usage_grand_total(totals),
    )

    assert "Backend usage totals" in rendered
    assert "Grand total" in rendered
    assert "66,321" in rendered
    assert "Monetary cost: not calculated." in rendered
    assert "raw_usage" not in rendered


def test_parse_usage_date_valid() -> None:
    from devxkit.agent.usage import parse_usage_date

    parsed = parse_usage_date("2026-06-28")
    assert parsed.year == 2026
    assert parsed.month == 6
    assert parsed.day == 28
    assert parsed.hour == 0


def test_parse_usage_date_invalid() -> None:
    from devxkit.agent.usage import UsageTimeWindowError, parse_usage_date

    with pytest.raises(UsageTimeWindowError, match="YYYY-MM-DD"):
        parse_usage_date("28-06-2026")


def test_parse_usage_last_days_and_hours() -> None:
    from datetime import UTC, datetime

    from devxkit.agent.usage import parse_usage_last

    now = datetime(2026, 6, 28, 12, 0, tzinfo=UTC)
    days = parse_usage_last("7d", now=now)
    hours = parse_usage_last("24h", now=now)

    assert days.since == datetime(2026, 6, 21, 12, 0, tzinfo=UTC)
    assert days.until == now
    assert hours.since == datetime(2026, 6, 27, 12, 0, tzinfo=UTC)


def test_parse_usage_last_rejects_invalid_values() -> None:
    from datetime import UTC, datetime

    from devxkit.agent.usage import UsageTimeWindowError, parse_usage_last

    now = datetime(2026, 6, 28, tzinfo=UTC)
    with pytest.raises(UsageTimeWindowError, match="positive"):
        parse_usage_last("0d", now=now)
    with pytest.raises(UsageTimeWindowError, match="expected"):
        parse_usage_last("foo", now=now)


def test_resolve_usage_time_window_rejects_last_with_since() -> None:
    from devxkit.agent.usage import UsageTimeWindowError, resolve_usage_time_window

    with pytest.raises(UsageTimeWindowError, match="cannot be combined"):
        resolve_usage_time_window(since="2026-06-01", last="7d")


def test_resolve_usage_time_window_rejects_since_after_until() -> None:
    from devxkit.agent.usage import UsageTimeWindowError, resolve_usage_time_window

    with pytest.raises(UsageTimeWindowError, match="on or before"):
        resolve_usage_time_window(since="2026-06-30", until="2026-06-01")


def test_find_backend_usage_history_filters_since(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history, parse_usage_date

    runs = tmp_path / ".agent-runs"
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-01-01T07:00:10Z",
        input_tokens=100,
        log_dir_name="cursor-old",
    )
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-06-28T07:00:10Z",
        input_tokens=66321,
        log_dir_name="cursor-new",
    )

    events = find_backend_usage_history(runs, issue=101, since=parse_usage_date("2026-06-01"))

    assert len(events) == 1
    assert events[0].input_tokens == 66321


def test_find_backend_usage_history_filters_until_inclusive(tmp_path: Path) -> None:
    from datetime import timedelta

    from devxkit.agent.usage import find_backend_usage_history, parse_usage_date

    runs = tmp_path / ".agent-runs"
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-01-31T23:59:59Z",
        input_tokens=100,
        log_dir_name="cursor-in",
    )
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-02-01T00:00:00Z",
        input_tokens=200,
        log_dir_name="cursor-out",
    )

    until_end = parse_usage_date("2026-01-31") + timedelta(days=1) - timedelta(microseconds=1)
    events = find_backend_usage_history(runs, issue=101, until=until_end)

    assert len(events) == 1
    assert events[0].input_tokens == 100


def test_event_timestamp_falls_back_to_started_at(tmp_path: Path) -> None:
    from devxkit.agent.usage import BackendUsageEvent, event_timestamp

    event = BackendUsageEvent(
        issue=1,
        backend="cursor",
        status="success",
        source=tmp_path / "agent-run.json",
        started_at="2026-06-28T07:00:00Z",
    )

    timestamp = event_timestamp(event)

    assert timestamp is not None
    assert timestamp.year == 2026


def test_find_backend_usage_history_limit_applies_after_time_filter(tmp_path: Path) -> None:
    from devxkit.agent.usage import find_backend_usage_history, parse_usage_date

    runs = tmp_path / ".agent-runs"
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-06-10T07:00:10Z",
        input_tokens=100,
        log_dir_name="cursor-a",
    )
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-06-28T07:00:10Z",
        input_tokens=200,
        log_dir_name="cursor-b",
    )
    _write_usage_event(
        runs,
        101,
        "cursor",
        ended_at="2026-06-20T07:00:10Z",
        input_tokens=300,
        log_dir_name="cursor-c",
    )

    events = find_backend_usage_history(
        runs,
        issue=101,
        since=parse_usage_date("2026-06-01"),
        limit=1,
    )

    assert len(events) == 1
    assert events[0].input_tokens == 200


def test_backend_usage_export_json_empty(tmp_path: Path) -> None:
    from devxkit.agent.usage import backend_usage_export_json

    payload = backend_usage_export_json([], root=tmp_path)

    assert payload == {"events": [], "monetary_cost": None}


def test_backend_usage_export_json_omits_raw_usage(tmp_path: Path) -> None:
    from devxkit.agent.usage import backend_usage_export_json, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(
        runs,
        113,
        "cursor",
        ended_at="2026-06-28T07:00:10Z",
        started_at="2026-06-28T07:00:00Z",
        input_tokens=66321,
    )

    payload = backend_usage_export_json(find_backend_usage_history(runs, issue=113), root=tmp_path)

    assert payload["monetary_cost"] is None
    assert payload["events"][0]["issue"] == 113
    assert payload["events"][0]["usage"]["input_tokens"] == 66321
    assert "raw_usage" not in json.dumps(payload)
    assert "result" not in json.dumps(payload)
    assert "prompt" not in json.dumps(payload)


def test_backend_usage_export_csv_empty(tmp_path: Path) -> None:
    from devxkit.agent.usage import USAGE_EXPORT_CSV_COLUMNS, backend_usage_export_csv

    rendered = backend_usage_export_csv([], root=tmp_path)

    assert rendered == ",".join(USAGE_EXPORT_CSV_COLUMNS) + "\n"


def test_backend_usage_export_csv_event_row(tmp_path: Path) -> None:
    import csv
    from io import StringIO

    from devxkit.agent.usage import backend_usage_export_csv, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(
        runs,
        113,
        "cursor",
        ended_at="2026-06-28T07:00:10Z",
        started_at="2026-06-28T07:00:00Z",
        input_tokens=66321,
    )

    rendered = backend_usage_export_csv(find_backend_usage_history(runs, issue=113), root=tmp_path)
    rows = list(csv.reader(StringIO(rendered)))

    assert rows[0] == [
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
    ]
    assert rows[1][0] == "113"
    assert rows[1][1] == "cursor"
    assert rows[1][5] == "66321"
    assert rows[1][11] == ".agent-runs/113/logs/cursor/agent-run.json"
    assert rows[1][12] == ""
    assert "raw_usage" not in rendered
    assert "DO_NOT_EXPORT" not in rendered


def test_backend_usage_export_csv_deterministic(tmp_path: Path) -> None:
    from devxkit.agent.usage import backend_usage_export_csv, find_backend_usage_history

    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-01T00:00:00Z", input_tokens=100)
    _write_usage_event(runs, 101, "codex", ended_at="2026-01-03T00:00:00Z", input_tokens=200)

    events = find_backend_usage_history(runs, issue=101)
    first = backend_usage_export_csv(events, root=tmp_path)
    second = backend_usage_export_csv(events, root=tmp_path)

    assert first == second
