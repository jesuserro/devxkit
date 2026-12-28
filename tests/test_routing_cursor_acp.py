"""Opt-in Cursor ACP transport on the existing read-only route plan."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.agent import usage_quota_axi
from devxkit.agent.observability import ProcFS
from devxkit.main import app
from devxkit.routing import reservation
from devxkit.routing.policy import PolicyError, parse_policy
from devxkit.routing.selection import select_route
from tests.test_routing import ALL_CLI, POLICY_TOML, UNKNOWN, FakeProc, fresh, policy, route

cli = CliRunner()

ACP_POLICY = """
[devxkit.routing]
schema_version = 1
subscription_only = true

[[devxkit.routing.candidates]]
provider = "cursor"
model = "auto"
billing = "subscription"
capabilities = ["implement"]
max_complexity = "high"
priority = 10
allow_unverified_quota = false
cost_authorized = true
transport = "cursor-acp"
"""

ALL_TOOLS = {"acpx": True, "wsk-cursor-agent": True}


def acp_policy(text: str = ACP_POLICY) -> Any:
    from tomllib import loads

    return parse_policy(loads(text))


def acp_route(
    quota: dict[str, Any] | None,
    *,
    cli_ev: dict[str, Any] | None = None,
    tools: dict[str, bool] | None = ALL_TOOLS,
    pol: Any = None,
) -> dict[str, Any]:
    return select_route(
        pol or acp_policy(),
        complexity="medium",
        capabilities=frozenset(["implement"]),
        cli=cli_ev or ALL_CLI,
        quota={"cursor": quota},
        tools=tools,
    )


def git(root: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return done.stdout.strip()


@pytest.fixture
def wt(tmp_path: Path) -> Path:
    root = tmp_path / "work tree"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "f.txt").write_text("one\n")
    git(root, "add", "f.txt")
    git(root, "commit", "-q", "-m", "init")
    return root.resolve()


def stub_which(monkeypatch: pytest.MonkeyPatch, present: set[str]) -> None:
    def which(name: str, *_args: object, **_kwargs: object) -> str | None:
        return f"/fixture/bin/{name}" if name in present else None

    monkeypatch.setattr(shutil, "which", which)


def write_inventory(path: Path, quota: dict[str, Any], *, generated_at: str | None = None) -> None:
    stamp = generated_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(
        json.dumps({"generated_at": stamp, "providers": [{"provider": "cursor", "quota": quota}]})
    )


def plan_args(pol: Path, worktree: Path, state: Path, quota: Path) -> list[str]:
    return [
        "route",
        "plan",
        "--policy",
        str(pol),
        "--worktree",
        str(worktree),
        "--state-dir",
        str(state),
        "--quota-file",
        str(quota),
        "--capability",
        "implement",
        "--json",
    ]


def test_observed_rejection_overrides_only_the_attempted_pair_until_expiry(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_which(monkeypatch, {"cursor-agent", "acpx", "wsk-cursor-agent", "codex"})
    pol = tmp_path / "policy.toml"
    codex = POLICY_TOML[: POLICY_TOML.index('[[devxkit.routing.candidates]]\nprovider = "claude"')]
    pol.write_text(
        codex + ACP_POLICY[ACP_POLICY.index("[[") :].replace("priority = 10", "priority = 5")
    )
    inventory = tmp_path / "inv.json"
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    cursor = dict(fresh(63), source=usage_quota_axi.SOURCE, observed_at=stamp)
    original = json.dumps(
        {
            "generated_at": stamp,
            "providers": [
                {"provider": "cursor", "quota": cursor},
                {"provider": "codex", "quota": fresh()},
            ],
        }
    )
    inventory.write_text(original)
    args = [*plan_args(pol, wt, tmp_path / "state", inventory), "--task", "108"]
    baseline = cli.invoke(app, args)
    assert baseline.exit_code == 0
    assert json.loads(baseline.stdout)["selected"]["acp_model"] == "default[]"

    observation = "cursor,auto,t145,2020-01-01T00:00:00Z,"
    active = cli.invoke(app, [*args, "--resource-exhausted", observation + "2099-01-01T00:00:00Z"])
    assert active.exit_code == 0
    data = json.loads(active.stdout)
    assert data["selected"]["provider"] == "codex"
    assert data["excluded"][0]["reasons"] == ["observed_resource_exhausted"]
    assert data["excluded"][0]["quota"]["headroom_percent"] == 63
    assert data["observed_rejections"][0]["attempt"] == "t145"
    assert data["observed_rejections"][0]["task"] == 108
    assert data["observed_rejections"][0]["active"] is True
    assert data["fallback"] is None and "operator_next" not in data
    assert inventory.read_text() == original

    expired = cli.invoke(app, [*args, "--resource-exhausted", observation + stamp])
    assert expired.exit_code == 0
    data = json.loads(expired.stdout)
    assert data["selected"]["provider"] == "cursor"
    assert data["observed_rejections"][0]["active"] is False
    other = cli.invoke(app, [*args[:-1], "109"])
    assert json.loads(other.stdout)["selected"]["provider"] == "cursor"
    missing_task = cli.invoke(app, [*args[:-2], "--resource-exhausted", observation + stamp])
    assert missing_task.exit_code == 2
    message = re.sub(r"\x1b\[[0-9;]*m|│", "", missing_task.output)
    assert "requires --task" in " ".join(message.split())

    cursor["windows"][0]["resets_at_epoch"] = 1
    write_inventory(inventory, cursor)
    stale = cli.invoke(app, [*args, "--resource-exhausted", observation + stamp])
    assert stale.exit_code == 1
    cursor_entry = next(
        e for e in json.loads(stale.stdout)["excluded"] if e["provider"] == "cursor"
    )
    assert cursor_entry["reasons"] == ["quota_unverified"]


def test_rejection_does_not_block_another_model() -> None:
    pol = acp_policy(
        ACP_POLICY
        + ACP_POLICY[ACP_POLICY.index("[[") :]
        .replace('model = "auto"', 'model = "other"')
        .replace('transport = "cursor-acp"', "")
    )
    plan = select_route(
        pol,
        complexity="medium",
        capabilities=frozenset(["implement"]),
        cli=ALL_CLI,
        quota={"cursor": fresh(63)},
        tools=ALL_TOOLS,
        rejected={("cursor", "auto")},
    )
    assert plan["selected"]["model"] == "other"


@pytest.mark.parametrize(
    "observation",
    [
        "cursor,auto",
        "cursor,default[],t145,2026-01-01T00:00:00Z,2099-01-01T00:00:00Z",
        "cursor,auto,,2026-01-01T00:00:00Z,2099-01-01T00:00:00Z",
        "cursor,auto,t145,2026-01-01T00:00:00Z,invalid",
        "cursor,auto,t145,2098-01-01T00:00:00Z,2099-01-01T00:00:00Z",
        "cursor,auto,t145,2026-01-01T00:00:00Z,2026-01-01T00:00:00Z",
    ],
)
def test_invalid_rejection_refuses_plan(tmp_path: Path, wt: Path, observation: str) -> None:
    pol = tmp_path / "policy.toml"
    pol.write_text(ACP_POLICY)
    args = plan_args(pol, wt, tmp_path / "state", tmp_path / "missing")
    result = cli.invoke(app, [*args, "--task", "108", "--resource-exhausted", observation])
    assert result.exit_code == 2
    assert "quota file" not in result.output


def test_cursor_acp_maps_auto_to_default_model_and_keeps_fallback_null() -> None:
    result = acp_route(fresh())
    selected = result["selected"]
    assert selected["provider"] == "cursor"
    assert selected["model"] == "auto"
    assert selected["transport"] == "cursor-acp"
    assert selected["acp_model"] == "default[]"
    assert selected["acp_model_label"] == "Auto"
    assert selected["billing"] == "subscription"
    assert selected["quota"]["state"] == "verified"
    assert result["fallback"] is None


@pytest.mark.parametrize(
    "tools, missing",
    [
        ({"acpx": False, "wsk-cursor-agent": True}, "acpx_not_installed"),
        ({"acpx": True, "wsk-cursor-agent": False}, "wsk_cursor_agent_not_installed"),
        ({"acpx": False, "wsk-cursor-agent": False}, "acpx_not_installed"),
        (None, "acpx_not_installed"),
    ],
)
def test_missing_acp_tools_exclude_with_clear_reasons(
    tools: dict[str, bool] | None, missing: str
) -> None:
    result = acp_route(fresh(), tools=tools)
    assert result["selected"] is None and result["fallback"] is None
    reasons = result["excluded"][0]["reasons"]
    assert missing in reasons
    if tools is None or not tools.get("wsk-cursor-agent"):
        assert "wsk_cursor_agent_not_installed" in reasons


def test_missing_cursor_agent_still_excludes_acp_candidate() -> None:
    result = acp_route(fresh(), cli_ev={**ALL_CLI, "cursor": {"installed": False}})
    assert "cli_not_installed" in result["excluded"][0]["reasons"]


@pytest.mark.parametrize(
    "replacement, needle",
    [
        ('provider = "claude"\nmodel = "auto"', "cursor, model auto"),
        ('provider = "cursor"\nmodel = "composer"', "cursor, model auto"),
        ('billing = "metered"', "billing subscription"),
        ('transport = "native"', "cursor-acp"),
    ],
)
def test_transport_is_refused_for_wrong_provider_model_or_billing(
    replacement: str, needle: str
) -> None:
    text = ACP_POLICY
    if replacement.startswith("provider"):
        text = text.replace('provider = "cursor"\nmodel = "auto"', replacement)
    elif replacement.startswith("billing"):
        text = text.replace('billing = "subscription"', replacement)
    else:
        text = text.replace('transport = "cursor-acp"', replacement)
    with pytest.raises(PolicyError, match=needle):
        acp_policy(text)


def test_cost_denial_excludes_cursor_acp() -> None:
    denied = acp_policy(ACP_POLICY.replace("cost_authorized = true\n", ""))
    result = acp_route(fresh(), pol=denied)
    assert result["selected"] is None
    assert "cost_policy_required" in result["excluded"][0]["reasons"]


def test_exhausted_quota_excludes_cursor_acp() -> None:
    result = acp_route(fresh(0))
    assert result["selected"] is None
    assert result["excluded"][0]["reasons"] == ["quota_exhausted"]


@pytest.mark.parametrize(
    "quota",
    [
        UNKNOWN,
        {"status": "available", "windows": [{"percent_remaining": 80, "freshness": "stale"}]},
        None,
    ],
)
def test_stale_or_unknown_quota_excludes_cursor_acp_even_if_unverified_allowed(quota) -> None:
    allowed = acp_policy(
        ACP_POLICY.replace("allow_unverified_quota = false", "allow_unverified_quota = true")
    )
    result = acp_route(quota, pol=allowed)
    assert result["selected"] is None
    assert "quota_unverified" in result["excluded"][0]["reasons"]


def test_ordinary_cursor_candidate_does_not_require_acp_tools() -> None:
    authorized = parse_policy(
        __import__("tomllib").loads(
            POLICY_TOML.replace(
                'model = "auto"\nbilling = "subscription"',
                'model = "auto"\nbilling = "subscription"\ncost_authorized = true',
            )
        )
    )
    quota = {"cursor": fresh(), "codex": fresh()}
    before = route(quota, pol=authorized)
    after = select_route(
        authorized,
        complexity="medium",
        capabilities=frozenset(["implement"]),
        cli=ALL_CLI,
        quota=quota,
        tools=None,
    )
    assert before == after
    cursor = next(entry for entry in after["ranked"] if entry["provider"] == "cursor")
    assert "transport" not in cursor
    assert policy().candidates[-1].transport is None


def test_cli_plan_cursor_acp_is_read_only_and_emits_exact_transport(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_which(monkeypatch, {"cursor-agent", "acpx", "wsk-cursor-agent"})
    pol = tmp_path / "policy.toml"
    pol.write_text(ACP_POLICY)
    inventory = tmp_path / "inv.json"
    write_inventory(inventory, fresh())
    state = tmp_path / "state"
    result = cli.invoke(app, plan_args(pol, wt, state, inventory))
    data = json.loads(result.stdout)
    assert result.exit_code == 0, result.stdout
    selected = data["selected"]
    assert selected["transport"] == "cursor-acp"
    assert selected["model"] == "auto"
    assert selected["acp_model"] == "default[]"
    assert selected["acp_model_label"] == "Auto"
    assert data["fallback"] is None
    assert data["launch_plan"]["launched"] is False
    assert data["launch_plan"]["reservation_created"] is False
    assert data["transport_tools"]["acpx"] == "/fixture/bin/acpx"
    assert data["transport_tools"]["wsk-cursor-agent"] == "/fixture/bin/wsk-cursor-agent"
    nxt = data["operator_next"]
    assert nxt["launched"] is False
    assert nxt["worktree"] == str(wt)
    assert nxt["preflight"] == "devxkit agent preflight --local-only --json"
    assert nxt["launcher_check"] == "wsk-cursor-agent --check must PASS before launch"
    assert nxt["path_lookup_is_identity"] is False
    assert nxt["agent_command"] == "wsk-cursor-agent acp --trust"
    assert nxt["model"] == "Auto"
    assert nxt["acp_model"] == "default[]"
    assert nxt["herdr_native_status"] == "not claimed"
    assert nxt["fallback"] is None
    assert nxt["cost_authorized"] is True
    assert nxt["billing"] == "subscription"
    assert "HOLD" in nxt["ownership"]
    assert not state.exists()


def test_cli_plan_without_transport_keeps_ordinary_keys(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_which(monkeypatch, {"codex", "claude", "opencode", "cursor-agent"})
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "inv.json"
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    inventory.write_text(
        json.dumps({"generated_at": stamp, "providers": [{"provider": "codex", "quota": fresh()}]})
    )
    state = tmp_path / "state"
    result = cli.invoke(app, plan_args(pol, wt, state, inventory))
    data = json.loads(result.stdout)
    assert result.exit_code == 0, result.stdout
    assert data["selected"]["provider"] == "codex"
    assert "transport" not in data["selected"]
    assert "transport_tools" not in data
    assert "operator_next" not in data
    assert data["launch_plan"]["launched"] is False
    assert "claim" in data["launch_plan"]["next"]
    assert not state.exists()


def test_cli_plan_missing_acp_tool_excludes_without_writes(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_which(monkeypatch, {"cursor-agent", "wsk-cursor-agent"})
    pol = tmp_path / "policy.toml"
    pol.write_text(ACP_POLICY)
    inventory = tmp_path / "inv.json"
    write_inventory(inventory, fresh())
    state = tmp_path / "state"
    result = cli.invoke(app, plan_args(pol, wt, state, inventory))
    data = json.loads(result.stdout)
    assert result.exit_code == 1
    assert data["selected"] is None
    assert "acpx_not_installed" in data["excluded"][0]["reasons"]
    assert data["launch_plan"]["launched"] is False
    assert "operator_next" not in data
    assert not state.exists()


def _acp_plan(
    tmp_path: Path,
    wt: Path,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    worktree: Path | None = None,
) -> dict:
    stub_which(monkeypatch, {"cursor-agent", "acpx", "wsk-cursor-agent"})
    pol = tmp_path / "policy.toml"
    pol.write_text(ACP_POLICY)
    inventory = tmp_path / "inv.json"
    write_inventory(inventory, fresh())
    result = cli.invoke(app, plan_args(pol, worktree or wt, state, inventory))
    data = json.loads(result.stdout)
    data["_exit"] = result.exit_code
    return data


def _assert_blocked_acp(data: dict, reason: str) -> None:
    assert data["_exit"] == 0, data
    assert data["selected"]["transport"] == "cursor-acp"
    assert data["selected"]["acp_model"] == "default[]"
    assert data["ranked"][0]["transport"] == "cursor-acp"
    assert data["launch_plan"]["recommendation"] == "do_not_launch"
    assert reason in data["launch_plan"]["reasons"]
    assert data["launch_plan"]["launched"] is False
    assert "operator_next" not in data


def test_cli_plan_omits_operator_next_when_worktree_reserved(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state" / "routing"
    proc = FakeProc(tmp_path / "proc")
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: proc.fs)
    proc.add(500, agent="cursor-agent", cwd=wt)
    reservation.claim(
        wt,
        state,
        acp_policy(),
        proc.fs,
        task=122513,
        worker="cursor-1",
        provider="cursor",
        model="auto",
        pid=500,
        expected_head=git(wt, "rev-parse", "HEAD"),
        confirm=True,
    )
    before = (state / reservation.worktree_identity(wt)["key"] / "reservation.json").read_bytes()
    data = _acp_plan(tmp_path, wt, state, monkeypatch)
    _assert_blocked_acp(data, "worktree_already_reserved")
    after = (state / reservation.worktree_identity(wt)["key"] / "reservation.json").read_bytes()
    assert after == before


def test_cli_plan_omits_operator_next_when_another_agent_is_present(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    proc = FakeProc(tmp_path / "proc")
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: proc.fs)
    proc.add(500, agent="cursor-agent", cwd=wt)
    data = _acp_plan(tmp_path, wt, state, monkeypatch)
    _assert_blocked_acp(data, "agent_process_present")
    assert not state.exists()


def test_cli_plan_omits_operator_next_when_procfs_unavailable(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = ProcFS(str(tmp_path / "missing-proc"), uid=os.getuid(), clk_tck=100)
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: gone)
    state = tmp_path / "state"
    data = _acp_plan(tmp_path, wt, state, monkeypatch)
    _assert_blocked_acp(data, "process_evidence_unknown")
    assert not state.exists()


def test_cli_plan_omits_operator_next_when_worktree_is_not_root(
    tmp_path: Path, wt: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nested = wt / "nested"
    nested.mkdir()
    state = tmp_path / "state"
    data = _acp_plan(tmp_path, wt, state, monkeypatch, worktree=nested)
    _assert_blocked_acp(data, "ownership_unknown")
    assert data["ownership"]["unavailable"] == ["not_a_worktree_root"]
    assert not state.exists()
