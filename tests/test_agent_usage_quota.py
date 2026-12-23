"""Tests for the read-only provider quota inventory."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent import usage_quota as q
from devxkit.main import app

NOW = 1_800_000_000.0


def _window(raw: object, observed: float = NOW) -> dict | None:
    return q.normalize_window("primary", raw, now=NOW, observed_at=observed, stale_after=1800)


def test_percent_remaining_derived_from_used() -> None:
    win = _window({"usedPercent": 25, "windowDurationMins": 300, "resetsAt": int(NOW) + 60})
    assert win is not None
    assert win["percent_remaining"] == 75
    assert win["freshness"] == "fresh"
    assert win["resets_at"].endswith("Z")


@pytest.mark.parametrize(
    "raw",
    [None, "x", {}, {"usedPercent": True}, {"usedPercent": "5"}, {"usedPercent": -1},
     {"usedPercent": 101}, {"usedPercent": float("nan")}, {"remaining": 5}],
)  # fmt: skip
def test_invalid_used_percent_is_dropped_not_guessed(raw: object) -> None:
    assert _window(raw) is None


def test_stale_when_reset_passed_or_snapshot_old_and_unknown_without_reset() -> None:
    assert _window({"usedPercent": 1, "resetsAt": int(NOW) - 1})["freshness"] == "stale"  # type: ignore[index]
    assert _window({"usedPercent": 1, "resetsAt": int(NOW) + 9}, NOW - 4000)["freshness"] == "stale"  # type: ignore[index]
    unknown = _window({"usedPercent": 1, "resetsAt": "soon"})
    assert unknown is not None and unknown["freshness"] == "unknown"
    assert unknown["resets_at"] is None


def test_codex_normalization_allowlists_fields() -> None:
    result = {
        "ordinaryUsageAllowed": True,
        "rateLimits": {
            "limitId": "codex",
            "planType": "plus",
            "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": int(NOW) + 5},
            "secondary": {"usedPercent": "bad"},
            "credits": {"balance": "0E-10"},
        },
        "accountId": "SECRET-ACCOUNT",
        "rateLimitResetCredits": {"credits": [{"id": "SECRET-CREDIT"}]},
    }
    quota = q.normalize_codex_rate_limits(result, observed_at=NOW, now=NOW, stale_after=1800)
    text = json.dumps(quota)
    assert quota["status"] == "available"
    assert [w["name"] for w in quota["windows"]] == ["primary"]
    assert quota["ordinary_usage_allowed"] is True
    assert "SECRET" not in text and "balance" not in text


def test_codex_malformed_responses() -> None:
    for result in (None, [], {"rateLimits": "x"}):
        got = q.normalize_codex_rate_limits(result, observed_at=NOW, now=NOW, stale_after=1)
        assert got["status"] == "error"
    empty = q.normalize_codex_rate_limits(
        {"rateLimits": {"primary": {"usedPercent": None}}}, observed_at=NOW, now=NOW, stale_after=1
    )
    assert empty["status"] == "unknown" and empty["windows"] == []


def _fake_codex(tmp_path: Path, body: str, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "codex"
    script.write_text(f"#!{sys.executable}\n{body}")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path))


_FAKE_SERVER = """
import json, sys
assert sys.argv[1:] == ["app-server"]
seen = []
for line in sys.stdin:
    m = json.loads(line)
    seen.append(m.get("method"))
    if m.get("method") == "initialize":
        print(json.dumps({"method": "configWarning", "params": {}}), flush=True)
        print(json.dumps({"id": m["id"], "result": {}}), flush=True)
    elif m.get("method") == "account/rateLimits/read":
        assert seen == ["initialize", "initialized", "account/rateLimits/read"], seen
        print(json.dumps({"id": m["id"], "result": {"rateLimits": {"primary":
            {"usedPercent": 40, "windowDurationMins": 300, "resetsAt": 4000000000}}}}), flush=True)
"""


def test_probe_codex_protocol_order_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_codex(tmp_path, _FAKE_SERVER, monkeypatch)
    quota = q.probe_codex(timeout=10)
    assert quota["status"] == "available"
    assert quota["windows"][0]["percent_remaining"] == 60


def test_probe_codex_timeout_kills_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = tmp_path / "pid"
    _fake_codex(
        tmp_path,
        f"import os, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
        monkeypatch,
    )
    quota = q.probe_codex(timeout=1)
    assert quota["status"] == "error"
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        import os

        os.kill(pid, 0)


def test_probe_codex_missing_binary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert q.probe_codex()["status"] == "unknown"


def test_probe_codex_rpc_error_hides_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_codex(
        tmp_path,
        "import json, sys\nfor l in sys.stdin:\n m = json.loads(l)\n"
        " if 'id' in m: print(json.dumps({'id': m['id'], 'error': {'code': -32601,"
        " 'message': 'token=abc'}}), flush=True)\n",
        monkeypatch,
    )
    quota = q.probe_codex(timeout=5)
    assert quota["status"] == "error" and "abc" not in json.dumps(quota)


def test_claude_log_allowlist_and_stale(tmp_path: Path) -> None:
    log = tmp_path / "run.jsonl"
    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": "allowed",
            "resetsAt": int(NOW) + 100,
            "rateLimitType": "five_hour",
            "isUsingOverage": False,
            "overageStatus": "rejected",
            "email": "secret@example.com",
        },
        "session_id": "SECRET",
    }
    log.write_text(
        "not json rate_limit_event\n"
        + json.dumps({"type": "assistant", "message": "SECRET transcript"})
        + "\n"
        + json.dumps(event)
        + "\n"
    )
    import os

    os.utime(log, (NOW, NOW))
    quota = q.probe_claude_log(log, now=NOW + 10)
    text = json.dumps(quota)
    assert quota["status"] == "available"
    assert quota["windows"][0]["name"] == "five_hour"
    assert quota["windows"][0]["freshness"] == "unknown"
    assert quota["observed_at"] is None
    assert quota["log_modified_at"] is not None
    assert quota["windows"][0]["is_using_overage"] is False
    assert "SECRET" not in text and "secret@" not in text
    assert "used_percent" not in text  # never guessed
    stale = q.probe_claude_log(log, now=NOW + 99999)
    assert stale["windows"][0]["freshness"] == "stale"


def test_claude_log_unknown_and_errors(tmp_path: Path) -> None:
    empty = tmp_path / "e.jsonl"
    empty.write_text('{"type":"result"}\n')
    assert q.probe_claude_log(empty)["status"] == "unknown"
    assert q.probe_claude_log(tmp_path / "missing")["status"] == "error"
    assert q.probe_claude_log(tmp_path)["status"] == "error"


def test_claude_statusline_allowlist_and_freshness(tmp_path: Path) -> None:
    import os

    snap = tmp_path / "statusline.json"
    snap.write_text(
        json.dumps(
            {
                "session_id": "SECRET",
                "transcript_path": "/private/SECRET.jsonl",
                "cost": {"total_cost_usd": 1.5},
                "context_window": {"used_percentage": 42},
                "rate_limits": {
                    "five_hour": {"used_percentage": 23.5, "resets_at": int(NOW) + 100},
                    "seven_day": {"used_percentage": 140, "resets_at": int(NOW) + 100},
                    "spend_limit": {"used_percentage": 5, "used_usd": 9},
                },
            }
        )
    )
    os.utime(snap, (NOW, NOW))
    quota = q.probe_claude_statusline(snap, now=NOW + 10)
    text = json.dumps(quota)
    assert quota["status"] == "available" and quota["observed_at"] is None
    assert [w["name"] for w in quota["windows"]] == ["five_hour"]  # invalid 140 dropped
    window = quota["windows"][0]
    assert window["percent_remaining"] == 76.5 and window["window_minutes"] == 300
    assert window["freshness"] == "unknown"  # never fresh without a capture time
    assert "SECRET" not in text and "42" not in text and "used_usd" not in text
    assert q.probe_claude_statusline(snap, now=NOW + 99999)["windows"][0]["freshness"] == "stale"
    os.utime(snap, (NOW + 500, NOW + 500))
    passed = q.probe_claude_statusline(snap, now=NOW + 600)
    assert passed["windows"][0]["freshness"] == "stale"  # reset passed


@pytest.mark.parametrize(
    ("content", "status"),
    [
        ('{"model": {}}', "unknown"),
        ('{"rate_limits": {"five_hour": {"used_percentage": "x"}}}', "unknown"),
        ("not json", "error"),
        ("[1]", "error"),
    ],
)
def test_claude_statusline_unknown_and_malformed(tmp_path: Path, content: str, status: str) -> None:
    snap = tmp_path / "s.json"
    snap.write_text(content)
    assert q.probe_claude_statusline(snap)["status"] == status
    assert q.probe_claude_statusline(tmp_path / "missing")["status"] == "error"
    assert q.probe_claude_statusline(tmp_path)["status"] == "error"


def test_claude_statusline_size_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snap = tmp_path / "s.json"
    snap.write_text('{"rate_limits": {}}' + " " * 64)
    assert q.probe_claude_statusline(snap)["status"] == "unknown"
    monkeypatch.setattr(q, "MAX_STATUSLINE_BYTES", 16)
    assert q.probe_claude_statusline(snap)["reason"] == "snapshot exceeds the size bound"


def test_cli_claude_statusline_opt_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    snap = tmp_path / "s.json"
    snap.write_text(json.dumps({"rate_limits": {"seven_day": {"used_percentage": 10}}}))
    args = ["agent", "usage", "quota", "--provider", "claude", "--json"]
    result = CliRunner().invoke(app, [*args, "--claude-statusline", str(snap)])
    assert result.exit_code == 0
    window = json.loads(result.stdout)["providers"][0]["quota"]["windows"][0]
    assert window["name"] == "seven_day" and window["freshness"] == "unknown"
    default = CliRunner().invoke(app, args)
    assert json.loads(default.stdout)["providers"][0]["quota"]["status"] == "unknown"


def test_opencode_stats_normalization_allowlist() -> None:
    raw = json.dumps(
        {
            "sessions": 2,
            "prompts": 3,
            "tokens": {"input": 10, "output": 5, "reasoning": 1, "cache": {"read": 7, "write": 0}},
            "cost": 0.5,
            "tools": {"secret": "x"},
        }
    )
    history, cost, reason = q.normalize_opencode_stats(raw, days=7)
    assert reason is None and history is not None
    assert history["input_tokens"] == 10 and history["cache_read_tokens"] == 7
    assert "tools" not in json.dumps(history)
    assert cost is not None and "estimate" in cost["note"]
    assert q.normalize_opencode_stats("nope", days=7)[2] is not None
    assert q.normalize_opencode_stats('{"tokens":[]}', days=7)[0] is None
    _, no_cost, _ = q.normalize_opencode_stats('{"tokens":{"input":-1},"cost":"x"}', days=7)
    assert no_cost is None


def test_inventory_unknowns_and_separation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))  # no codex/opencode available
    payload = q.build_inventory(root=None, now=NOW)
    assert payload["schema_version"] == 1 and payload["read_only"] is True
    by_name = {p["provider"]: p for p in payload["providers"]}
    assert set(by_name) == set(q.PROVIDERS)
    for entry in by_name.values():
        assert set(entry) == {"provider", "quota", "history", "context", "estimated_cost"}
        assert entry["context"]["status"] == "unknown"
    assert by_name["cursor"]["quota"]["status"] == "unknown"
    assert by_name["opencode"]["quota"]["status"] == "unknown"
    assert by_name["opencode"]["history"]["native"] is None
    assert by_name["claude"]["quota"]["status"] == "unknown"
    assert by_name["codex"]["quota"]["status"] == "unknown"


def test_cli_json_and_text_and_bad_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["agent", "usage", "quota", "--provider", "cursor", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["providers"][0]["provider"] == "cursor"
    text = runner.invoke(app, ["agent", "usage", "quota"])
    assert text.exit_code == 0 and "cursor: quota unknown" in text.stdout
    assert runner.invoke(app, ["agent", "usage", "quota", "--provider", "x"]).exit_code != 0
