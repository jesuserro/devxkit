"""Cross-command machine-readable JSON contract (ADR 0013)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app
from devxkit.playwright.env import ToolingStatus
from devxkit.playwright.host_route import ContainerHostRoute
from devxkit.playwright.probe import ProbeResult, Reachability
from tests.test_agent_report import _sample_report
from tests.test_agent_usage import _write_usage_event

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _assert_clean_json_stdout(result, *, exit_code: int = 0) -> object:
    assert result.exit_code == exit_code, result.stdout + result.stderr
    assert result.stdout.endswith("\n")
    assert not result.stdout.endswith("\n\n")
    assert _ANSI.search(result.stdout) is None
    assert result.stdout.lstrip().startswith("{")
    prefix = result.stdout.split("{", 1)[0]
    assert prefix.strip() == ""
    return json.loads(result.stdout)


def test_skills_list_json_contract(tmp_path: Path, monkeypatch) -> None:
    skill = tmp_path / ".agents" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Demo\n\n## When\nUse it.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEVXKIT_DOTFILES_ROOT", raising=False)
    result = runner.invoke(app, ["skills", "list", "--json"])
    data = _assert_clean_json_stdout(result)
    assert "skills" in data
    assert isinstance(data["skills"], list)


def test_skills_doctor_json_contract(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEVXKIT_DOTFILES_ROOT", raising=False)
    result = runner.invoke(app, ["skills", "doctor", "--json"])
    data = _assert_clean_json_stdout(result)
    assert "checks" in data
    assert "duplicate_ids" in data
    assert "invalid_skills" in data


def test_agent_capabilities_json_contract(monkeypatch) -> None:
    from tests.test_agent_capabilities import _sample_catalog

    monkeypatch.setattr("devxkit.agent.cli.build_capabilities", lambda _start: _sample_catalog())
    result = runner.invoke(app, ["agent", "capabilities", "--json"])
    data = _assert_clean_json_stdout(result)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit agent capabilities"


def test_agent_inventory_json_contract(monkeypatch) -> None:
    monkeypatch.setattr(
        "devxkit.agent.cli.build_inventory",
        lambda _root: {
            "schema_version": 1,
            "generator": "devxkit agent inventory",
            "root": "/tmp/demo",
            "project": {"project_toml": "missing"},
            "lifecycle": [],
            "validation": {"command_count": 0, "commands": []},
            "native_hints": {},
            "tools": {"available": False},
            "gitnexus": {"index_state": "MISSING"},
            "context": {"status": "MISSING"},
            "skills": {"effective_count": 0},
            "diagnostics": [],
        },
    )
    result = runner.invoke(app, ["agent", "inventory", "--json"])
    data = _assert_clean_json_stdout(result)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit agent inventory"
    assert "gitnexus" in data


def test_agent_preflight_json_contract(monkeypatch) -> None:
    monkeypatch.setattr(
        "devxkit.agent.cli.build_preflight_report",
        lambda _root, **_kwargs: {
            "schema_version": 1,
            "generator": "devxkit agent preflight",
            "root": "/tmp/demo",
            "head": "a" * 40,
            "branch": "feature/demo",
            "detached_head": False,
            "base_branch": "main",
            "on_shared_base": False,
            "dirty": {"dirty": False, "tracked_changes": 0, "untracked_files": 0},
            "upstream": {"name": None, "ahead": None, "behind": None, "detail": "no upstream"},
            "worktree": {
                "path": "/tmp/demo",
                "git_dir": "/tmp/demo/.git",
                "common_dir": "/tmp/demo/.git",
                "is_linked": False,
                "is_primary": True,
            },
            "worktrees": [],
            "open_pr": {"status": "skipped", "detail": "--local-only; no gh calls made"},
            "mutation_policy": {
                "refuse_shared_base_mutation": False,
                "ok_for_isolated_agent_work": True,
                "guidance": "ok",
            },
            "effects": ["READ_ONLY"],
        },
    )
    result = runner.invoke(app, ["agent", "preflight", "--local-only", "--json"])
    data = _assert_clean_json_stdout(result)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit agent preflight"
    assert data["effects"] == ["READ_ONLY"]


def test_agent_postflight_json_contract(monkeypatch) -> None:
    monkeypatch.setattr(
        "devxkit.agent.cli.build_postflight_report",
        lambda _root, issue_number, **_kwargs: {
            "schema_version": 1,
            "generator": "devxkit agent postflight",
            "issue_number": issue_number,
            "workspace": {
                "root": "/tmp/demo",
                "head": "a" * 40,
                "branch": "feature/demo",
                "dirty": {"dirty": False, "tracked_changes": 0, "untracked_files": 0},
                "upstream": {"name": None, "ahead": None, "behind": None, "detail": None},
                "on_shared_base": False,
                "mutation_policy": {
                    "refuse_shared_base_mutation": False,
                    "ok_for_isolated_agent_work": True,
                    "guidance": "ok",
                },
                "open_pr": {"status": "skipped", "detail": "--local-only"},
                "worktree": {"path": "/tmp/demo", "is_linked": False, "is_primary": True},
            },
            "slice": {"metadata_present": False},
            "validation_gates": {"evidence_present": False},
            "pr": {"source": "devxkit agent ops pr-report", "report": None},
            "scorecard": None,
            "warnings": ["pr report unavailable"],
            "notes": ["postflight is read-only and does not re-run validation commands"],
            "effects": ["READ_ONLY"],
        },
    )
    result = runner.invoke(app, ["agent", "postflight", "93", "--local-only", "--json"])
    data = _assert_clean_json_stdout(result)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit agent postflight"
    assert data["issue_number"] == 93


def test_gitnexus_status_json_contract(monkeypatch) -> None:
    from devxkit.gitnexus.freshness import GitNexusFreshnessReport, freshness_status_payload

    report = GitNexusFreshnessReport(
        index_state="POTENTIALLY_STALE",
        reason_code="working_tree_dirty",
        reason_detail="working tree differs",
        meta_path="/tmp/.gitnexus/meta.json",
        last_commit="abc",
        head="abc",
        meta_branch="main",
        current_branch="main",
        working_tree_dirty=True,
        indexed_at=None,
        root="/tmp",
    )
    monkeypatch.setattr("devxkit.gitnexus.cli.build_gitnexus_freshness", lambda _root: report)
    result = runner.invoke(app, ["gitnexus", "status", "--json"])
    data = _assert_clean_json_stdout(result)
    assert data == freshness_status_payload(report)
    assert data["generator"] == "devxkit gitnexus status"


def test_usage_history_and_export_json_match(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=11)
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    history = runner.invoke(app, ["agent", "usage", "history", "--json"])
    export = runner.invoke(app, ["agent", "usage", "export", "--format", "json"])
    history_data = _assert_clean_json_stdout(history)
    export_data = _assert_clean_json_stdout(export)
    assert history_data == export_data
    assert history_data["monetary_cost"] is None
    blob = json.dumps(history_data)
    for forbidden in ("raw_usage", "prompt", "result", "stdout", "stderr", "api_key", "secret"):
        assert forbidden not in blob


def test_usage_totals_json_contract(tmp_path: Path, monkeypatch) -> None:
    runs = tmp_path / ".agent-runs"
    _write_usage_event(runs, 101, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=5)
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    result = runner.invoke(app, ["agent", "usage", "totals", "--json"])
    data = _assert_clean_json_stdout(result)
    assert "totals" in data
    assert "grand_total" in data
    assert data["monetary_cost"] is None


def test_pr_report_local_only_json_contract(monkeypatch, tmp_path: Path) -> None:
    report = _sample_report(tmp_path)
    monkeypatch.setattr("devxkit.agent.cli.build_pr_report", lambda *_a, **_k: report)
    result = runner.invoke(app, ["agent", "ops", "pr-report", "147", "--local-only", "--json"])
    data = _assert_clean_json_stdout(result)
    assert data["github"]["queried"] is False
    assert "scorecard" in data
    assert "local" in data
    assert "PR status report" not in result.stdout


def test_playwright_resolve_and_doctor_json_contract(monkeypatch) -> None:
    tooling = ToolingStatus("/usr/bin/docker", "/bin/playwright-docker", True)
    monkeypatch.setattr("devxkit.playwright.resolve.inspect_tooling", lambda: tooling)
    monkeypatch.setattr("devxkit.playwright.doctor.inspect_tooling", lambda: tooling)
    monkeypatch.setattr(
        "devxkit.playwright.resolve.resolve_container_host_route",
        lambda **_kwargs: ContainerHostRoute("172.31.189.94", "wsl_outbound_ipv4"),
    )
    monkeypatch.setattr(
        "devxkit.playwright.resolve.probe_http",
        lambda *_a, **_k: ProbeResult(Reachability.OK, "HTTP 200"),
    )
    resolve = runner.invoke(
        app,
        ["playwright", "resolve", "--url", "http://127.0.0.1:8000", "--json"],
    )
    resolve_data = _assert_clean_json_stdout(resolve)
    assert resolve_data["bridge_required"] is True
    assert resolve_data["docker_url_preview"] is None

    doctor = runner.invoke(app, ["playwright", "doctor", "--json"])
    doctor_data = _assert_clean_json_stdout(doctor)
    assert doctor_data["status"] == "OK"
    assert doctor_data["target"] is None
    assert doctor_data["docker_probe"]["reason"] == "not_requested"


def test_event_status_json_contract(tmp_path: Path, monkeypatch) -> None:
    from tests.test_ci_runner import make_repo

    root, _head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    missing = runner.invoke(
        app, ["event", "status", "--ledger-dir", str(tmp_path / "ledger"), "--json"]
    )
    data = _assert_clean_json_stdout(missing, exit_code=1)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit event status"
    assert data["found"] is False
    assert data["read_only"] is True


def test_route_status_and_plan_json_contract(tmp_path: Path, monkeypatch) -> None:
    from tests.test_ci_runner import make_repo
    from tests.test_routing import POLICY_TOML

    root, _head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    state = tmp_path / "route-state"
    status = runner.invoke(app, ["route", "status", "--state-dir", str(state), "--json"])
    data = _assert_clean_json_stdout(status)
    assert data["reservation"] is None
    assert not state.exists()
    policy = tmp_path / "policy.toml"
    policy.write_text(POLICY_TOML)
    inventory = tmp_path / "inventory.json"
    inventory.write_text('{"generated_at": "2000-01-01T00:00:00Z", "providers": []}')
    plan = runner.invoke(
        app,
        ["route", "plan", "--policy", str(policy), "--quota-file", str(inventory), "--json"],
    )
    plan_data = _assert_clean_json_stdout(plan, exit_code=plan.exit_code)
    assert plan_data["generator"] == "devxkit route plan"
    assert plan_data["read_only"] is True
    assert plan_data["fallback"] is None


def test_ecosystem_status_json_contract(tmp_path: Path) -> None:
    from tests.test_ci_runner import make_repo

    root, head = make_repo(tmp_path, ["true"])
    inventory = tmp_path / "repos.toml"
    inventory.write_text(f'schema_version = 1\n[[repos]]\nname = "one"\npath = "{root}"\n')
    result = runner.invoke(
        app,
        [
            "ecosystem",
            "status",
            "--inventory",
            str(inventory),
            "--evidence-dir",
            str(tmp_path / "e"),
            "--ledger-dir",
            str(tmp_path / "l"),
            "--route-state-dir",
            str(tmp_path / "r"),
            "--json",
        ],
    )
    data = _assert_clean_json_stdout(result, exit_code=result.exit_code)
    assert data["generator"] == "devxkit ecosystem status"
    assert data["read_only"] is True
    assert data["repos"][0]["sources"]["git"]["data"]["head"] == head
    assert data["options"]["network"] is False
