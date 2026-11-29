"""Fixture tests for the read-only GitHub task inventory (no network)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.tasks import cli as task_cli
from devxkit.tasks import github_source as gs
from devxkit.tasks.graph import classify, plan_waves

cli = CliRunner()
R = "o/r"


def issue(n: int, state: str = "open", deps: int | None = 0, **extra: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "number": n,
        "state": state,
        "title": f"T{n}",
        "body": "SECRET-BODY",
        "html_url": f"https://github.com/{R}/issues/{n}",
        "labels": [{"name": "b"}, {"name": "a"}],
        "updated_at": "2026-01-01T00:00:00Z",
        "milestone": {"number": 5, "title": "M", "state": "open"},
    }
    if deps is not None:
        raw["issue_dependencies_summary"] = {"total_blocked_by": deps}
    return {**raw, **extra}


def edge(n: int, state: str = "open", repo: str = R) -> dict[str, Any]:
    return {"number": n, "state": state, "repository_url": f"https://api.github.com/repos/{repo}"}


class Fake:
    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes, self.calls = routes, []

    def __call__(self, path: str, _params: dict[str, str]) -> Any:
        self.calls.append(path)
        value = self.routes[path]
        if isinstance(value, Exception):
            raise value
        return value


def run(routes: dict[str, Any], **kwargs: Any):
    fake = Fake(routes)
    inv = gs.collect([(R, "explicit")], fetch=fake, **kwargs)
    classify(inv)
    return inv, fake


def states(inv) -> dict[int, str]:
    return {t.number: t.readiness for t in inv.tasks}


def test_pagination_pages_are_merged_and_pull_requests_skipped() -> None:
    inv, _ = run({f"/repos/{R}/issues": [[issue(1), issue(2, pull_request={})], [issue(3)]]})
    assert [t.number for t in inv.tasks] == [1, 3]
    assert inv.sources[0].pull_requests_skipped == 1
    assert states(inv) == {1: "ready", 3: "ready"}


def test_closed_dependency_satisfies_and_open_blocks() -> None:
    inv, fake = run(
        {
            f"/repos/{R}/issues": [[issue(1), issue(2, deps=1), issue(3, deps=2)]],
            f"/repos/{R}/issues/2/dependencies/blocked_by": [[edge(9, "closed")]],
            f"/repos/{R}/issues/3/dependencies/blocked_by": [[edge(9, "closed"), edge(1)]],
        }
    )
    assert states(inv) == {1: "ready", 2: "ready", 3: "blocked"}
    assert len(fake.calls) == 3  # only issues with a non-zero summary are queried
    waves, unsched = plan_waves(inv)
    assert waves == [[f"{R}#1", f"{R}#2"], [f"{R}#3"]] and unsched == []


def test_cycle_fails_closed_not_ready_and_is_reported() -> None:
    inv, _ = run(
        {
            f"/repos/{R}/issues": [[issue(1, deps=1), issue(2, deps=1), issue(3, deps=1)]],
            f"/repos/{R}/issues/1/dependencies/blocked_by": [[edge(2)]],
            f"/repos/{R}/issues/2/dependencies/blocked_by": [[edge(1)]],
            f"/repos/{R}/issues/3/dependencies/blocked_by": [[edge(3)]],
        }
    )
    assert inv.cycles == [[f"{R}#1", f"{R}#2"], [f"{R}#3"]]
    assert {c["code"] for c in inv.problems} == {"dependency_cycle"}
    _, unsched = plan_waves(inv)
    assert unsched == [f"{R}#1", f"{R}#2", f"{R}#3"]


def test_unreadable_dependencies_and_unknown_state_are_unknown() -> None:
    bad = {"number": 7, "repository_url": "https://evil.example/x"}
    inv, _ = run(
        {
            f"/repos/{R}/issues": [[issue(1, deps=1), issue(2, deps=1), issue(3, deps=1)]],
            f"/repos/{R}/issues/1/dependencies/blocked_by": gs.TaskSourceError("403"),
            f"/repos/{R}/issues/2/dependencies/blocked_by": [[bad]],
            f"/repos/{R}/issues/3/dependencies/blocked_by": [[{**edge(8), "state": "weird"}]],
        }
    )
    assert states(inv) == {1: "unknown", 2: "unknown", 3: "unknown"}
    assert not [p for p in inv.problems if p["code"] == "dependency_cycle"]


def test_cross_repo_ref_uses_exact_identity_without_guessing() -> None:
    inv, _ = run(
        {
            f"/repos/{R}/issues": [[issue(1, deps=1), issue(2, deps=1)]],
            f"/repos/{R}/issues/1/dependencies/blocked_by": [[edge(1, "open", "Other/Repo")]],
            f"/repos/{R}/issues/2/dependencies/blocked_by": [[edge(1, "closed", "Other/Repo")]],
        }
    )
    by = {t.number: t for t in inv.tasks}
    assert by[1].dependencies[0].ref == "other/repo#1"  # type: ignore[index]
    assert states(inv) == {1: "blocked", 2: "ready"}


def test_dependency_call_budget_is_bounded_and_fails_closed() -> None:
    inv, fake = run(
        {
            f"/repos/{R}/issues": [[issue(1, deps=1), issue(2, deps=1)]],
            f"/repos/{R}/issues/1/dependencies/blocked_by": [[edge(9, "closed")]],
        },
        max_dependency_calls=1,
    )
    assert states(inv) == {1: "ready", 2: "unknown"}
    assert inv.sources[0].dependency_calls_skipped == 1 and len(fake.calls) == 2


def test_issue_cap_marks_truncated_incomplete() -> None:
    inv, _ = run({f"/repos/{R}/issues": [[issue(1), issue(2)]]}, max_issues=1)
    assert len(inv.tasks) == 1 and inv.sources[0].truncated
    assert inv.problems[0]["code"] == "truncated"


def test_pr_head_evidence_and_checks_are_exact_not_inferred() -> None:
    sha = "a" * 40
    pr = {
        "number": 4,
        "title": "P",
        "html_url": "u",
        "head": {"sha": sha, "ref": "f"},
        "base": {"ref": "main"},
    }
    pr2 = {**pr, "number": 5, "head": {"sha": "b" * 40, "ref": "g"}}
    inv, _ = run(
        {
            f"/repos/{R}/issues": [[issue(1)]],
            f"/repos/{R}/pulls": [[pr, pr2]],
            f"/repos/{R}/commits/{sha}/check-runs": [
                {"check_runs": [{"status": "completed", "conclusion": "success"}]}
            ],
        },
        include_prs=True,
        max_pr_checks=1,
    )
    first, second = inv.pull_requests or []
    assert first.checks and first.checks["status"] == "success" and first.checks["head_sha"] == sha
    assert second.checks is None  # not queried => never reported as success


@pytest.mark.parametrize(
    ("runs", "status"),
    [
        ([], "none"),
        ([{"status": "in_progress"}], "pending"),
        (
            [
                {"status": "completed", "conclusion": "success"},
                {"status": "completed", "conclusion": "failure"},
            ],
            "failure",
        ),
    ],
)
def test_check_status_mapping(runs: list[dict], status: str) -> None:
    fetch = Fake({f"/repos/{R}/commits/x/check-runs": [{"check_runs": runs}]})
    assert gs._checks_for(R, "x", fetch)["status"] == status


def test_cli_json_has_no_body_and_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = {
        f"/repos/{R}/issues": [[issue(1, deps=1), issue(2, deps=1)]],
        f"/repos/{R}/issues/1/dependencies/blocked_by": [[edge(2)]],
        f"/repos/{R}/issues/2/dependencies/blocked_by": [[edge(1)]],
    }
    monkeypatch.setattr(gs, "gh_fetcher", lambda _t: Fake(routes))
    result = cli.invoke(app, ["task", "plan", "--repo", R, "--json"])
    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == 1 and payload["read_only"] is True
    assert payload["complete"] is False and payload["kind"] == "task_plan"
    assert "SECRET-BODY" not in result.stdout and "body" not in result.stdout
    text = cli.invoke(app, ["task", "list", "--repo", R])
    assert text.exit_code == 3 and "cycle:" in text.stdout


def test_cli_source_failure_is_exit_1_and_bad_repo_is_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gs, "gh_fetcher", lambda _t: Fake({f"/repos/{R}/issues": gs.TaskSourceError("boom")})
    )
    assert cli.invoke(app, ["task", "list", "--repo", R]).exit_code == 1
    assert cli.invoke(app, ["task", "list", "--repo", "not a repo"]).exit_code == 2
    assert cli.invoke(app, ["task", "list", "--repo", R, "--state", "x"]).exit_code == 2


def test_milestone_filter_is_local_and_keeps_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    other = issue(2, milestone={"number": 9, "title": "Z", "state": "open"})
    monkeypatch.setattr(
        gs, "gh_fetcher", lambda _t: Fake({f"/repos/{R}/issues": [[issue(1), other]]})
    )
    payload = json.loads(
        cli.invoke(app, ["task", "list", "--repo", R, "--milestone", "Z", "--json"]).stdout
    )
    assert [t["number"] for t in payload["tasks"]] == [2]


def test_gh_fetcher_is_get_only_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any):
        seen.update(argv=argv, **kw)

        class Done:
            returncode, stdout, stderr = 0, "[[]]", ""

        return Done()

    monkeypatch.setattr(gs.shutil, "which", lambda _: "/usr/bin/gh")
    monkeypatch.setattr(gs.subprocess, "run", fake_run)
    assert gs.gh_fetcher(7)(f"/repos/{R}/issues", {"state": "open"}) == [[]]
    assert seen["argv"][:5] == ["gh", "api", "--method", "GET", "--paginate"]
    assert seen["timeout"] == 7 and seen["shell"] is False
    assert "-X" not in seen["argv"] and "POST" not in seen["argv"]


def test_origin_default_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_cli, "_origin_repo", lambda: "x/y")
    assert task_cli._resolve_repos(None) == [("x/y", "git-origin")]


def test_inconsistent_dependency_snapshot_is_unknown() -> None:
    inv, _ = run(
        {
            f"/repos/{R}/issues": [[issue(1, deps=1), issue(2, "weird"), issue(3, deps=1)]],
            f"/repos/{R}/issues/1/dependencies/blocked_by": [[]],
            f"/repos/{R}/issues/3/dependencies/blocked_by": [[edge(2, "closed")]],
        }
    )
    assert states(inv) == {1: "unknown", 2: "unknown", 3: "unknown"}
    assert plan_waves(inv)[0] == []
