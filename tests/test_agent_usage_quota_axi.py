"""Tests for the opt-in quota-axi adapter (synthetic fixtures only)."""

from __future__ import annotations

import copy
import json
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent import usage_quota as q
from devxkit.agent import usage_quota_axi as axi
from devxkit.main import app
from devxkit.routing.selection import judge_quota

NOW = 1_800_000_000.0


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")


def _w(window_id: str, remaining: object = 80, resets: float | None = NOW + 3600) -> dict:
    window: dict = {"id": window_id, "label": window_id, "percentRemaining": remaining}
    if resets is not None:
        window["resetsAt"] = _iso(resets)
    return window


def _entry(provider: str, windows: list[dict], **extra: object) -> dict:
    return {
        "provider": provider,
        "plan": "synthetic",
        "accountKeys": ["SECRET-ACCOUNT-KEY"],
        "accountLocator": "/home/someone/.secret-path",
        "state": {"status": "fresh", "stale": False},
        "windows": windows,
        **extra,
    }


def _doc(generated: float = NOW - 10) -> dict:
    return {
        "schemaVersion": 5,
        "generatedAt": _iso(generated),
        "providers": [
            _entry("claude", [_w("five_hour", 90), _w("seven_day", 88)]),
            _entry("codex", [_w("five_hour", 100), _w("weekly", 32)]),
            _entry(
                "cursor",
                [
                    _w("included_usage", 90),
                    _w("auto_usage", 90),
                    _w("api_usage", 85),
                    {**_w("spend_limit", 100), "spentUsd": 0, "limitUsd": 100},
                    _w("grok_bot", 100, resets=None),
                ],
            ),
            _entry("opencode-go", [_w("rolling", 100), _w("weekly", 100), _w("monthly", 100)]),
        ],
    }


ALL = ("claude", "codex", "cursor", "opencode")


def _norm(doc: object, providers: tuple[str, ...] = ALL, stale_after: int = 1800) -> dict:
    return axi.normalize_quota_axi(doc, providers, now=NOW, stale_after=stale_after)


def test_fresh_allowlist_and_no_identity_leak() -> None:
    out = _norm(_doc())
    assert all(out[p]["status"] == "available" for p in ALL)
    claude = {w["name"]: w for w in out["claude"]["windows"]}
    assert claude["five_hour"]["percent_remaining"] == 90
    assert claude["five_hour"]["used_percent"] == 10
    assert claude["five_hour"]["window_minutes"] == 300
    assert claude["seven_day"]["freshness"] == "fresh"
    assert [w["name"] for w in out["codex"]["windows"]] == ["five_hour", "weekly"]
    assert [w["name"] for w in out["opencode"]["windows"]] == ["rolling", "weekly", "monthly"]
    assert out["opencode"]["windows"][0]["window_minutes"] is None
    text = json.dumps(out)
    for leak in ("SECRET-ACCOUNT-KEY", ".secret-path", "accountKey", "synthetic", "spentUsd"):
        assert leak not in text
    assert "delegates" in out["claude"]["source"]
    assert judge_quota(out["codex"])["state"] == "verified"


def test_cursor_windows_distinct_and_spend_not_quota() -> None:
    cursor = _norm(_doc())["cursor"]
    names = [w["name"] for w in cursor["windows"]]
    assert names == ["included_usage", "auto_usage", "api_usage"]
    scopes = {w["name"]: w["scope"] for w in cursor["windows"]}
    assert scopes["auto_usage"] != scopes["api_usage"]
    assert cursor["excluded_windows"] == ["spend_limit", "grok_bot"]
    # Headroom is bounded by the lowest allowlisted window, never by spend_limit.
    assert judge_quota(cursor)["headroom"] == 85


def test_cached_reading_uses_nested_state_refreshed_at() -> None:
    # Real quota-axi 0.1.67 cache shape: reused/refreshedAt live inside state.
    doc = _doc()
    state = {
        "status": "fresh",
        "stale": False,
        "refreshedAt": _iso(NOW - 60).replace("Z", ".670Z"),
        "reused": True,
    }
    doc["providers"][0]["state"] = state
    claude = _norm(doc)["claude"]
    assert claude["reused"] is True and claude["observed_at"] == _iso(NOW - 60)
    assert claude["windows"][0]["freshness"] == "fresh"
    # Top-level reused/refreshedAt are not the contract and are ignored.
    top = _doc()
    top["providers"][0].update(reused=True, refreshedAt=_iso(NOW - 4000))
    assert _norm(top)["claude"]["reused"] is False
    state["refreshedAt"] = _iso(NOW - 4000)
    assert all(w["freshness"] == "stale" for w in _norm(doc)["claude"]["windows"])
    state.pop("refreshedAt")
    assert _norm(doc)["claude"]["status"] == "unknown"  # reused without timestamp
    state["refreshedAt"] = "garbage"
    assert _norm(doc)["claude"]["status"] == "unknown"
    state["refreshedAt"] = _iso(NOW + 600)
    assert _norm(doc)["claude"]["status"] == "unknown"


def test_stale_states() -> None:
    old = _norm(_doc(generated=NOW - 4000))
    assert all(w["freshness"] == "stale" for w in old["codex"]["windows"])
    assert judge_quota(old["codex"])["state"] == "unverified"
    doc = _doc()
    doc["providers"][1]["state"] = {"status": "stale", "stale": True}
    assert all(w["freshness"] == "stale" for w in _norm(doc)["codex"]["windows"])
    doc = _doc()
    doc["providers"][1]["windows"][0]["resetsAt"] = _iso(NOW - 1)
    assert _norm(doc)["codex"]["windows"][0]["freshness"] == "stale"
    doc = _doc()
    doc["providers"][1]["state"] = {}
    assert all(w["freshness"] == "unknown" for w in _norm(doc)["codex"]["windows"])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schemaVersion=4),
        lambda d: d.pop("schemaVersion"),
        lambda d: d.update(generatedAt="yesterday"),
        lambda d: d.update(generatedAt="2026-12-25T10:00:00"),  # no offset
        lambda d: d.update(generatedAt=_iso(NOW + 3600)),  # future
        lambda d: d.update(providers={}),
    ],
)
def test_document_level_negative_cases_are_unknown(mutate) -> None:
    doc = _doc()
    mutate(doc)
    out = _norm(doc)
    assert all(out[p]["status"] == "unknown" and out[p]["windows"] == [] for p in ALL)


def test_provider_level_negative_cases() -> None:
    assert _norm("x")["claude"]["status"] == "error"
    doc = _doc()
    doc["providers"].append(copy.deepcopy(doc["providers"][0]))
    assert "ambiguous" in _norm(doc)["claude"]["reason"]
    doc = _doc()
    doc["providers"] = doc["providers"][1:]
    assert _norm(doc)["claude"]["status"] == "unknown"
    doc = _doc()
    doc["providers"][0]["notSetUp"] = True
    assert _norm(doc)["claude"]["status"] == "unknown"
    doc = _doc()
    doc["providers"][0]["windows"] = None
    assert _norm(doc)["claude"]["status"] == "unknown"


@pytest.mark.parametrize(
    "bad", [None, "90", -1, 101, float("nan"), float("inf"), True, 10**400, -(10**400)]
)
def test_malformed_percent_is_never_invented(bad: object) -> None:
    doc = _doc()
    doc["providers"][0]["windows"][1]["percentRemaining"] = bad
    claude = _norm(doc)["claude"]
    assert claude["status"] == "unknown" and "seven_day" in claude["reason"]
    assert [w["name"] for w in claude["windows"]] == ["five_hour"]
    assert judge_quota(claude)["state"] == "unverified"


def test_duplicate_or_missing_window_and_bad_reset() -> None:
    doc = _doc()
    doc["providers"][1]["windows"].append(_w("weekly", 10))
    assert _norm(doc)["codex"]["status"] == "unknown"
    doc = _doc()
    doc["providers"][1]["windows"][0]["resetsAt"] = "soon"
    window = _norm(doc)["codex"]["windows"][0]
    assert window["resets_at"] is None and window["freshness"] == "unknown"


# ----------------------------------------------------------------- subprocess


def _fake_axi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    script = tmp_path / "quota-axi"
    script.write_text(f"#!{sys.executable}\n{body}")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path))
    return tmp_path / "argv.json"


def test_single_bounded_call_flags_and_snapshot_env_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "argv.json"
    doc = _doc(generated=NOW)
    body = (
        "import json, os, sys\n"
        f"p = {str(record)!r}\n"
        "calls = json.load(open(p)) if os.path.exists(p) else []\n"
        "calls.append({'argv': sys.argv[1:], 'snap': os.environ.get('QUOTA_AXI_SNAPSHOT')})\n"
        "json.dump(calls, open(p, 'w'))\n"
        f"print({json.dumps(json.dumps(doc))})\n"
    )
    _fake_axi(tmp_path, monkeypatch, body)
    monkeypatch.setenv("QUOTA_AXI_SNAPSHOT", str(tmp_path / "fixture.json"))
    out = axi.probe_quota_axi(ALL, timeout=10, stale_after=1800, now=NOW)
    assert out["cursor"]["status"] == "available"
    calls = json.loads(record.read_text())
    assert len(calls) == 1 and calls[0]["snap"] is None
    argv = calls[0]["argv"]
    assert argv == [
        "--provider",
        "claude,codex,cursor,opencode-go",
        "--no-credential-refresh",
        "--json",
        "--max-age",
        "90s",
    ]
    for forbidden in ("--allow-claude-inference", "--allow-keychain-prompt", "--full"):
        assert forbidden not in argv


def test_missing_binary_is_explicit_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    out = axi.probe_quota_axi(("cursor",), timeout=5, stale_after=1800)
    assert out["cursor"]["status"] == "unknown" and "not found" in out["cursor"]["reason"]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("import time\ntime.sleep(30)\n", "within"),
        ("import sys\nsys.exit(3)\n", "status 3"),
        ("print('not json')\n", "not JSON"),
        ("print('[]')\n", "not a JSON object"),
    ],
)
def test_failures_degrade_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, fragment: str
) -> None:
    _fake_axi(tmp_path, monkeypatch, body)
    out = axi.probe_quota_axi(("opencode",), timeout=1, stale_after=1800)
    assert out["opencode"]["status"] == "error" and fragment in out["opencode"]["reason"]


def test_inventory_without_flag_never_calls_quota_axi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _fake_axi(
        tmp_path, monkeypatch, f"open({str(tmp_path / 'argv.json')!r}, 'w').write('x')\n"
    )
    payload = q.build_inventory(root=None, now=NOW)
    assert not record.exists() and "quota_axi" not in payload
    by = {p["provider"]: p["quota"] for p in payload["providers"]}
    assert by["cursor"]["status"] == "unknown" and by["cursor"]["source"] is None


def test_inventory_precedence_native_and_explicit_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, ...]] = []

    def fake_probe(providers, **_):
        seen.append(providers)
        return _norm(_doc(), providers)

    native = {"status": "available", "source": "native", "windows": []}
    monkeypatch.setattr(q, "probe_codex", lambda **_: native)
    monkeypatch.setattr(axi, "probe_quota_axi", fake_probe)
    statusline = tmp_path / "sl.json"
    statusline.write_text(json.dumps({"rate_limits": {"five_hour": {"used_percentage": 5}}}))
    payload = q.build_inventory(root=None, now=NOW, quota_axi=True, claude_statusline=statusline)
    assert seen == [("opencode", "cursor")]
    by = {p["provider"]: p["quota"] for p in payload["providers"]}
    assert by["codex"]["source"] == "native"
    assert "statusline" in by["claude"]["source"]
    assert by["cursor"]["status"] == "available" and payload["quota_axi"] is True
    assert "delegates to existing vendor authentication" in payload["effects"]
    assert "no credential read" not in payload["effects"]
    assert q.build_inventory(root=None, now=NOW, providers=("cursor",))["effects"] == (
        q._NOT_A_MODEL_CALL
    )

    # Native Codex unavailable -> quota-axi fills it; failing quota-axi keeps native.
    seen.clear()
    monkeypatch.setattr(q, "probe_codex", lambda **_: {"status": "unknown", "windows": []})
    payload = q.build_inventory(root=None, now=NOW, quota_axi=True, providers=("codex",))
    assert seen == [("codex",)] and "quota-axi" in payload["providers"][0]["quota"]["source"]
    monkeypatch.setattr(axi, "probe_quota_axi", lambda p, **_: {x: axi._error("boom") for x in p})
    quota = q.build_inventory(root=None, now=NOW, quota_axi=True, providers=("codex",))[
        "providers"
    ][0]["quota"]
    assert quota["status"] == "unknown" and quota["quota_axi_reason"] == "boom"


@pytest.mark.parametrize(
    "native",
    [
        {"status": "available", "ordinary_usage_allowed": False, "windows": []},
        {"status": "available", "rate_limit_reached_type": "primary", "windows": []},
        {"status": "unknown", "ordinary_usage_allowed": False, "windows": []},
        {"status": "error", "rate_limit_reached_type": "secondary", "windows": []},
    ],
)
def test_codex_explicit_rejection_is_never_substituted(
    monkeypatch: pytest.MonkeyPatch, native: dict
) -> None:
    seen: list[tuple[str, ...]] = []

    def fake_probe(providers, **_):
        seen.append(providers)
        return _norm(_doc(), providers)

    monkeypatch.setattr(q, "probe_codex", lambda **_: native)
    monkeypatch.setattr(axi, "probe_quota_axi", fake_probe)
    quota = q.build_inventory(root=None, now=NOW, quota_axi=True, providers=("codex",))[
        "providers"
    ][0]["quota"]
    assert seen == [()] and quota is native
    if native.get("ordinary_usage_allowed") is False:
        assert judge_quota(quota)["state"] == "exhausted"


def test_post_subprocess_time_used_when_now_not_fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([NOW, NOW + 30, NOW + 30, NOW + 30])
    monkeypatch.setattr(q.time, "time", lambda: next(clock))
    monkeypatch.setattr(q, "probe_codex", lambda **_: {"status": "unknown", "windows": []})
    received: list[object] = []

    def fake_probe(providers, *, now, **_):
        received.append(now)
        # External generatedAt 20s after DevXKit started: valid against real time.
        return axi.normalize_quota_axi(
            _doc(generated=NOW + 20), providers, now=NOW + 30, stale_after=1800
        )

    monkeypatch.setattr(axi, "probe_quota_axi", fake_probe)
    payload = q.build_inventory(root=None, quota_axi=True, providers=("cursor",))
    assert received == [None]
    assert payload["generated_at"] == q._iso(NOW + 30)
    assert payload["providers"][0]["quota"]["status"] == "available"


def test_cli_flag_and_route_plan_quota_file_cost_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(q, "probe_codex", lambda **_: {"status": "unknown", "windows": []})
    monkeypatch.setattr(
        axi,
        "probe_quota_axi",
        lambda p, *, stale_after, **_: axi.normalize_quota_axi(
            _doc(generated=time.time() - 10), p, now=time.time(), stale_after=stale_after
        ),
    )
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["agent", "usage", "quota", "--quota-axi", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert "SECRET-ACCOUNT-KEY" not in result.stdout
    by = {p["provider"]: p["quota"] for p in payload["providers"]}
    assert by["cursor"]["status"] == "available"
    # Cursor quota evidence never relaxes the cost policy in route plan.
    inventory = tmp_path / "inv.json"
    inventory.write_text(result.stdout)
    policy = tmp_path / "policy.toml"
    policy.write_text(
        "[devxkit.routing]\nschema_version = 1\nsubscription_only = true\n\n"
        '[[devxkit.routing.candidates]]\nprovider = "cursor"\nmodel = "auto"\n'
        'billing = "subscription"\ncapabilities = ["implement"]\n'
        'max_complexity = "high"\npriority = 10\n'
    )
    wt = tmp_path / "wt"
    wt.mkdir()
    import subprocess

    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    plan = runner.invoke(
        app,
        [
            "route",
            "plan",
            "--policy",
            str(policy),
            "--quota-file",
            str(inventory),
            "--worktree",
            str(wt),
            "--capability",
            "implement",
            "--json",
        ],
    )
    data = json.loads(plan.stdout)
    assert data["selected"] is None, plan.stdout
    assert "cost_policy_required" in json.dumps(data)


def _route_with_saved(tmp_path: Path, quota: dict, stale_after: str) -> dict:
    import subprocess

    inventory = tmp_path / "inv.json"
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    inventory.write_text(
        json.dumps({"generated_at": stamp, "providers": [{"provider": "codex", "quota": quota}]})
    )
    policy = tmp_path / "policy.toml"
    policy.write_text(
        "[devxkit.routing]\nschema_version = 1\nsubscription_only = true\n\n"
        '[[devxkit.routing.candidates]]\nprovider = "codex"\nmodel = "gpt-x"\n'
        'billing = "subscription"\ncapabilities = ["implement"]\n'
        'max_complexity = "high"\npriority = 10\n'
    )
    wt = tmp_path / "wt"
    wt.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    result = CliRunner().invoke(
        app,
        [
            "route", "plan", "--policy", str(policy), "--quota-file", str(inventory),
            "--worktree", str(wt), "--capability", "implement",
            "--stale-after", stale_after, "--json",
        ],
    )  # fmt: skip
    assert result.exit_code in (0, 1), result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("observed_offset", "fragment"),
    [
        (-120, "older than --stale-after"),  # generated_at fresh, reused reading expired
        (None, "missing or malformed"),
        ("bad", "missing or malformed"),
        (3600, "in the future"),
    ],
)
def test_saved_quota_axi_entry_checks_its_own_observed_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, observed_offset: object, fragment: str
) -> None:
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    (tmp_path / "codex").write_text("#!/bin/sh\n")
    (tmp_path / "codex").chmod(0o755)
    now = time.time()
    quota = axi.normalize_quota_axi(_doc(generated=now), ("codex",), now=now, stale_after=1800)[
        "codex"
    ]
    quota["windows"] = [
        {**w, "resets_at_epoch": int(now) + 3600, "freshness": "fresh"} for w in quota["windows"]
    ]
    fresh = _route_with_saved(tmp_path, dict(quota), "60")
    assert fresh["selected"]["provider"] == "codex"
    if observed_offset is None:
        quota.pop("observed_at")
    elif observed_offset == "bad":
        quota["observed_at"] = "yesterday"
    else:
        assert isinstance(observed_offset, int)
        quota["observed_at"] = datetime.fromtimestamp(now + observed_offset, tz=UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    data = _route_with_saved(tmp_path, quota, "60")
    assert data["selected"] is None
    assert fragment in json.dumps(data)
