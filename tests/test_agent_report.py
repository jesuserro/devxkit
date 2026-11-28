import json
from dataclasses import replace
from pathlib import Path

import pytest

from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.pr_body import PrBodyStatus
from devxkit.agent.report import (
    GitHubPrSummary,
    MergeReadyVerdict,
    PrCheckSummary,
    PrReport,
    PrResolution,
    build_pr_report,
    build_scorecard,
    evaluate_merge_ready,
    format_merge_ready_verdict,
    pr_report_to_dict,
    render_pr_report_json,
    resolve_pr_for_report,
)
from tests.test_agent_pr_body import _valid_pr_body


def _prepared_run(root: Path, *, issue_number: int = 147) -> Path:
    run_dir = root / ".agent-runs" / str(issue_number)
    run_dir.mkdir(parents=True)
    write_metadata(
        run_dir,
        SliceMetadata(
            issue_number=issue_number,
            issue_title="Add PR status report helper",
            issue_url=f"https://github.com/example/repo/issues/{issue_number}",
            base_branch="dev",
            target_branch=f"feature/{issue_number}-add-pr-status-report-helper",
            status="prepared",
            created_by="devxkit agent slice prepare",
        ),
    )
    (run_dir / "pr-body.md").write_text(_valid_pr_body(issue_number), encoding="utf-8")
    return run_dir


def _ready_body_status() -> PrBodyStatus:
    return PrBodyStatus(
        ready=True,
        has_close_marker=True,
        will_append_close_marker=False,
        issues=(),
    )


def _open_pr(
    *,
    merge_state: str = "CLEAN",
    is_draft: bool = False,
    state: str = "OPEN",
    merged: bool = False,
    checks: tuple[PrCheckSummary, ...] = (
        PrCheckSummary(name="validate", state="success", url=None),
    ),
) -> GitHubPrSummary:
    return GitHubPrSummary(
        number=148,
        url="https://github.com/example/repo/pull/148",
        state=state,
        merge_state_status=merge_state,
        is_draft=is_draft,
        checks=checks,
        merged=merged,
    )


def test_build_pr_report_local_only(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)

    report = build_pr_report(tmp_path, 147, local_only=True)

    assert report.issue_number == 147
    assert report.github_skipped
    assert report.github_pr is None
    assert report.has_local_changes
    assert report.body_status is not None
    assert report.body_status.ready
    assert not report.merge_ready.ready
    assert report.merge_ready.reason == "GitHub queries skipped"


def test_build_pr_report_with_github_pr(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr(
        "devxkit.agent.report.github.find_pr_for_branch",
        lambda _cwd, _branch: 148,
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.view_pr_summary",
        lambda _cwd, _number: {
            "number": 148,
            "url": "https://github.com/example/repo/pull/148",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "statusCheckRollup": [
                {
                    "__typename": "CheckRun",
                    "name": "validate",
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                    "detailsUrl": "https://example.com/check",
                }
            ],
        },
    )

    report = build_pr_report(tmp_path, 147, local_only=False)

    assert report.github_pr is not None
    assert report.github_pr.number == 148
    assert report.merge_ready.ready
    assert format_merge_ready_verdict(report.merge_ready) == "Merge ready: yes"


def test_pr_report_json_keeps_shape_when_upstream_missing(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: False)

    payload = pr_report_to_dict(build_pr_report(tmp_path, 147, local_only=True))

    assert payload["local"]["can_create_pr"] is False
    assert set(payload["local"]) == {
        "root",
        "base_branch",
        "target_branch",
        "current_branch",
        "runs_dir",
        "run_dir",
        "metadata_exists",
        "pr_body_path",
        "pr_body_status",
        "has_local_changes_vs_base",
        "can_create_pr",
        "local_errors",
    }
    assert "branch_pushed" not in payload["local"]
    assert "push_command" not in payload["local"]


def test_pr_report_json_keeps_shape_with_github_metadata_config(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.issue]\n"
        'assignees = ["jesuserro"]\n'
        "\n"
        "[devxkit.agent.github.pr]\n"
        'assignees = ["jesuserro"]\n'
        'labels = ["enhancement"]\n',
        encoding="utf-8",
    )
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)

    payload = pr_report_to_dict(build_pr_report(tmp_path, 147, local_only=True))

    assert set(payload["local"]) == {
        "root",
        "base_branch",
        "target_branch",
        "current_branch",
        "runs_dir",
        "run_dir",
        "metadata_exists",
        "pr_body_path",
        "pr_body_status",
        "has_local_changes_vs_base",
        "can_create_pr",
        "local_errors",
    }
    assert "github_metadata" not in payload["local"]
    assert "metadata" not in payload["github"]


def test_build_pr_report_requires_metadata(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)

    with pytest.raises(RuntimeError, match="metadata not found"):
        build_pr_report(tmp_path, 147, local_only=True)


def test_merge_ready_no_pr_remote() -> None:
    verdict = evaluate_merge_ready(
        github_skipped=False,
        github_pr=None,
        body_status=_ready_body_status(),
        has_local_changes=True,
        local_errors=(),
    )

    assert not verdict.ready
    assert verdict.reason == "no PR found for current branch"


def test_merge_ready_draft_pr() -> None:
    verdict = evaluate_merge_ready(
        github_skipped=False,
        github_pr=_open_pr(is_draft=True),
        body_status=_ready_body_status(),
        has_local_changes=True,
        local_errors=(),
    )

    assert not verdict.ready
    assert verdict.reason == "draft PR"


def test_merge_ready_checks_pending() -> None:
    verdict = evaluate_merge_ready(
        github_skipped=False,
        github_pr=_open_pr(checks=(PrCheckSummary(name="validate", state="queued", url=None),)),
        body_status=_ready_body_status(),
        has_local_changes=True,
        local_errors=(),
    )

    assert not verdict.ready
    assert verdict.reason == "checks pending"


def test_merge_ready_checks_failed() -> None:
    verdict = evaluate_merge_ready(
        github_skipped=False,
        github_pr=_open_pr(checks=(PrCheckSummary(name="validate", state="failure", url=None),)),
        body_status=_ready_body_status(),
        has_local_changes=True,
        local_errors=(),
    )

    assert not verdict.ready
    assert verdict.reason == "check validate failed"


def test_merge_ready_merge_state_unstable() -> None:
    verdict = evaluate_merge_ready(
        github_skipped=False,
        github_pr=_open_pr(merge_state="UNSTABLE"),
        body_status=_ready_body_status(),
        has_local_changes=True,
        local_errors=(),
    )

    assert not verdict.ready
    assert verdict.reason == "merge state UNSTABLE"


def test_merge_ready_yes_when_all_conditions_met() -> None:
    verdict = evaluate_merge_ready(
        github_skipped=False,
        github_pr=_open_pr(),
        body_status=_ready_body_status(),
        has_local_changes=True,
        local_errors=(),
    )

    assert verdict.ready
    assert format_merge_ready_verdict(verdict) == "Merge ready: yes"


def _sample_report(tmp_path: Path, *, github_skipped: bool = True) -> PrReport:
    run_dir = tmp_path / ".agent-runs" / "147"
    target_branch = "feature/147-add-pr-status-report-helper"
    pr_resolution = PrResolution(
        pr_number=148 if not github_skipped else None,
        branch=target_branch,
        source="slice_metadata_branch" if not github_skipped else "missing",
    )
    return PrReport(
        issue_number=147,
        title="Add JSON export for pr-report",
        issue_url="https://github.com/example/repo/issues/147",
        base_branch="dev",
        target_branch=target_branch,
        current_branch=target_branch,
        root=tmp_path,
        runs_dir=".agent-runs",
        run_dir=run_dir,
        has_local_changes=True,
        body_file=run_dir / "pr-body.md",
        body_status=_ready_body_status(),
        can_create_pr=True,
        github_pr=None if github_skipped else _open_pr(),
        github_skipped=github_skipped,
        local_errors=(),
        merge_ready=MergeReadyVerdict(
            not github_skipped,
            "GitHub queries skipped" if github_skipped else None,
        ),
        pr_resolution=pr_resolution,
    )


def test_pr_report_to_dict_local_only(tmp_path: Path) -> None:
    payload = pr_report_to_dict(_sample_report(tmp_path, github_skipped=True))

    assert payload["issue"]["number"] == 147
    assert payload["local"]["base_branch"] == "dev"
    assert payload["local"]["metadata_exists"] is True
    assert payload["local"]["pr_body_status"] == "READY"
    assert payload["github"]["queried"] is False
    assert payload["github"]["reason"] == "local_only"
    assert payload["merge_ready"]["ready"] is False
    assert payload["merge_ready"]["reason"] == "GitHub queries skipped"
    assert payload["backend_usage"] is None
    scorecard = payload["scorecard"]
    assert scorecard["overall"] == "local_only"
    assert scorecard["merge_ready"] is False
    assert scorecard["reason"]
    assert scorecard["github_queried"] is False
    assert scorecard["checks_passed"] is None
    assert scorecard["warnings"] == ["GitHub queries skipped"]


def test_scorecard_ready_when_merge_ready(tmp_path: Path) -> None:
    scorecard = build_scorecard(_sample_report(tmp_path, github_skipped=False))

    assert scorecard["overall"] == "ready"
    assert scorecard["merge_ready"] is True
    assert scorecard["reason"] == "checks passed and PR body is ready."
    assert scorecard["pr_state"] == "OPEN"
    assert scorecard["merged"] is False
    assert scorecard["checks_passed"] is True
    assert scorecard["checks_pending"] is False
    assert scorecard["checks_failed"] is False


def test_scorecard_waiting_when_checks_pending(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        github_pr=_open_pr(checks=(PrCheckSummary(name="validate", state="queued", url=None),)),
        merge_ready=MergeReadyVerdict(False, "checks pending"),
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "waiting_for_checks"
    assert scorecard["merge_ready"] is False
    assert "pending" in scorecard["reason"]
    assert scorecard["checks_pending"] is True
    assert scorecard["checks_failed"] is False


def test_scorecard_not_ready_when_pr_body_not_ready(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        body_status=PrBodyStatus(
            ready=False,
            has_close_marker=False,
            will_append_close_marker=True,
            issues=("summary section is empty",),
        ),
        merge_ready=MergeReadyVerdict(False, "PR body not ready"),
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "not_ready"
    assert scorecard["merge_ready"] is False
    assert scorecard["pr_body_ready"] is False
    assert "PR body not ready" in scorecard["errors"]


def test_scorecard_not_ready_when_checks_failed(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        github_pr=_open_pr(checks=(PrCheckSummary(name="validate", state="failure", url=None),)),
        merge_ready=MergeReadyVerdict(False, "check validate failed"),
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "not_ready"
    assert scorecard["merge_ready"] is False
    assert scorecard["checks_failed"] is True
    assert scorecard["checks_passed"] is False


def test_scorecard_already_merged(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        github_pr=_open_pr(state="CLOSED", merged=True),
        merge_ready=MergeReadyVerdict(False, "PR #148 already merged"),
        has_local_changes=False,
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "already_merged"
    assert scorecard["merge_ready"] is False
    assert scorecard["merged"] is True
    assert "already merged" in scorecard["reason"]


def test_scorecard_closed_without_merge(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        github_pr=_open_pr(state="CLOSED", merged=False),
        merge_ready=MergeReadyVerdict(False, "PR #148 closed without merge"),
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "closed"
    assert scorecard["merge_ready"] is False
    assert scorecard["merged"] is False
    assert "closed without merge" in scorecard["reason"]


def test_scorecard_missing_pr(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        github_pr=None,
        merge_ready=MergeReadyVerdict(False, "no PR found for current branch"),
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "missing_pr"
    assert scorecard["merge_ready"] is False
    assert scorecard["pr_state"] is None
    assert "no PR found" in scorecard["reason"]


def test_scorecard_not_ready_when_checks_passed_but_merge_blocked(tmp_path: Path) -> None:
    report = replace(
        _sample_report(tmp_path, github_skipped=False),
        has_local_changes=False,
        merge_ready=MergeReadyVerdict(False, "no local changes vs base"),
    )

    scorecard = build_scorecard(report)

    assert scorecard["overall"] == "not_ready"
    assert scorecard["merge_ready"] is False
    assert scorecard["checks_passed"] is True
    assert "no local changes vs base" in scorecard["reason"]


def test_pr_report_json_includes_scorecard(tmp_path: Path) -> None:
    payload = json.loads(render_pr_report_json(_sample_report(tmp_path)))

    assert "scorecard" in payload
    assert payload["scorecard"]["overall"] == "local_only"


def test_pr_report_human_output_includes_scorecard(monkeypatch, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from devxkit.main import app

    report = _sample_report(tmp_path)
    monkeypatch.setattr("devxkit.agent.cli.build_pr_report", lambda *_args, **_kwargs: report)

    result = CliRunner().invoke(app, ["agent", "ops", "pr-report", "147", "--local-only"])

    assert result.exit_code == 0
    assert "PR status report (read-only)" in result.stdout
    assert "Scorecard" in result.stdout
    assert "Overall: local_only" in result.stdout
    assert "Reason:" in result.stdout
    assert "Merge ready: no (GitHub queries skipped)" in result.stdout


def test_pr_report_to_dict_with_github_pr(tmp_path: Path) -> None:
    payload = pr_report_to_dict(_sample_report(tmp_path, github_skipped=False))

    assert payload["github"]["queried"] is True
    assert payload["github"]["pr_number"] == 148
    assert payload["github"]["checks"] == [{"name": "validate", "status": "SUCCESS", "url": None}]
    assert payload["merge_ready"]["ready"] is True
    assert payload["merge_ready"]["reason"] == "ready"


def test_render_pr_report_json_is_valid_json(tmp_path: Path) -> None:
    rendered = render_pr_report_json(_sample_report(tmp_path))

    assert rendered.endswith("\n")
    assert "PR status report" not in rendered
    payload = json.loads(rendered)
    assert payload["issue"]["title"] == "Add JSON export for pr-report"


def test_pr_report_cli_json_local_only(monkeypatch, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from devxkit.main import app
    from tests.cli_assertions import assert_command_options

    report = _sample_report(tmp_path)

    monkeypatch.setattr("devxkit.agent.cli.build_pr_report", lambda *_args, **_kwargs: report)

    result = CliRunner().invoke(app, ["agent", "ops", "pr-report", "147", "--local-only", "--json"])

    assert result.exit_code == 0
    assert "PR status report" not in result.stdout
    payload = json.loads(result.stdout)
    assert payload["github"]["queried"] is False
    assert payload["backend_usage"] is None
    assert_command_options(app, ("agent", "ops", "pr-report"), includes=("--json",))


def _write_agent_run_usage(
    run_dir: Path,
    backend: str,
    *,
    ended_at: str,
    input_tokens: int = 100,
) -> Path:
    log_dir = run_dir / "logs" / backend
    log_dir.mkdir(parents=True, exist_ok=True)
    agent_run = log_dir / "agent-run.json"
    agent_run.write_text(
        json.dumps(
            {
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
                    "raw_usage": {
                        "inputTokens": input_tokens,
                        "outputTokens": 39,
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return agent_run


def test_build_pr_report_includes_latest_backend_usage(monkeypatch, tmp_path: Path) -> None:
    run_dir = _prepared_run(tmp_path)
    _write_agent_run_usage(run_dir, "codex", ended_at="2026-01-01T00:00:00Z", input_tokens=1000)
    _write_agent_run_usage(run_dir, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)

    report = build_pr_report(tmp_path, 147, local_only=True)

    assert report.backend_usage is not None
    assert report.backend_usage.backend == "cursor"
    assert report.backend_usage.input_tokens == 66321


def test_pr_report_json_includes_backend_usage(monkeypatch, tmp_path: Path) -> None:
    run_dir = _prepared_run(tmp_path)
    agent_run = _write_agent_run_usage(
        run_dir, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321
    )
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)

    payload = pr_report_to_dict(build_pr_report(tmp_path, 147, local_only=True))

    assert payload["backend_usage"]["backend"] == "cursor"
    assert payload["backend_usage"]["usage"]["input_tokens"] == 66321
    assert payload["backend_usage"]["monetary_cost"] is None
    assert payload["backend_usage"]["source"] == str(agent_run.relative_to(tmp_path))
    assert "raw_usage" not in json.dumps(payload["backend_usage"])


def test_pr_report_human_shows_backend_usage(monkeypatch, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from devxkit.main import app

    run_dir = _prepared_run(tmp_path)
    _write_agent_run_usage(run_dir, "cursor", ended_at="2026-01-02T00:00:00Z", input_tokens=66321)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)

    result = CliRunner().invoke(app, ["agent", "ops", "pr-report", "147", "--local-only"])

    assert result.exit_code == 0
    assert "Backend usage" in result.stdout
    assert "Input tokens: 66,321" in result.stdout
    assert "Duration: 10.6s" in result.stdout
    assert "Monetary cost: not calculated" in result.stdout
    assert "raw_usage" not in result.stdout


def test_build_pr_report_explicit_pr_from_dev(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.current_branch", lambda _cwd: "dev")
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: False,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr(
        "devxkit.agent.report.github.view_pr_summary",
        lambda _cwd, number: {
            "number": number,
            "url": f"https://github.com/example/repo/pull/{number}",
            "state": "CLOSED",
            "isDraft": False,
            "mergeStateStatus": "UNKNOWN",
            "mergedAt": "2026-01-01T00:00:00Z",
            "statusCheckRollup": [],
        },
    )
    find_calls: list[str] = []

    def fake_find(_cwd, branch: str) -> int | None:
        find_calls.append(branch)
        return 37 if branch == "dev" else None

    monkeypatch.setattr("devxkit.agent.report.github.find_pr_for_branch", fake_find)

    report = build_pr_report(tmp_path, 147, local_only=False, pr_number=112)

    assert report.pr_resolution.source == "explicit_pr"
    assert report.pr_resolution.pr_number == 112
    assert report.github_pr is not None
    assert report.github_pr.number == 112
    assert find_calls == []
    scorecard = build_scorecard(report)
    assert scorecard["overall"] == "already_merged"
    assert scorecard["reason"] == "PR #112 is already merged into dev."


def test_build_pr_report_prefers_slice_branch_over_current_branch(
    monkeypatch, tmp_path: Path
) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.current_branch", lambda _cwd: "dev")
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: False,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)
    find_calls: list[str] = []

    def fake_find(_cwd, branch: str) -> int | None:
        find_calls.append(branch)
        if branch == "feature/147-add-pr-status-report-helper":
            return 148
        if branch == "dev":
            return 37
        return None

    monkeypatch.setattr("devxkit.agent.report.github.find_pr_for_branch", fake_find)
    monkeypatch.setattr(
        "devxkit.agent.report.github.view_pr_summary",
        lambda _cwd, number: {
            "number": number,
            "url": f"https://github.com/example/repo/pull/{number}",
            "state": "CLOSED" if number == 148 else "OPEN",
            "isDraft": False,
            "mergeStateStatus": "UNKNOWN",
            "mergedAt": "2026-01-01T00:00:00Z" if number == 148 else None,
            "statusCheckRollup": [],
        },
    )

    report = build_pr_report(tmp_path, 147, local_only=False)

    assert report.pr_resolution.source == "slice_metadata_branch"
    assert report.github_pr is not None
    assert report.github_pr.number == 148
    assert find_calls == ["feature/147-add-pr-status-report-helper"]
    assert build_scorecard(report)["reason"] == "PR #148 is already merged into dev."


def test_build_pr_report_current_branch_fallback(monkeypatch, tmp_path: Path) -> None:
    run_dir = _prepared_run(tmp_path)
    metadata = SliceMetadata(
        issue_number=147,
        issue_title="Add PR status report helper",
        issue_url="https://github.com/example/repo/issues/147",
        base_branch="dev",
        target_branch="",
        status="prepared",
        created_by="devxkit agent slice prepare",
    )
    write_metadata(run_dir, metadata)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.report.github.current_branch",
        lambda _cwd: "feature/147-add-pr-status-report-helper",
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr(
        "devxkit.agent.report.github.find_pr_for_branch",
        lambda _cwd, branch: 148 if branch == "feature/147-add-pr-status-report-helper" else None,
    )
    monkeypatch.setattr(
        "devxkit.agent.report.github.view_pr_summary",
        lambda _cwd, _number: {
            "number": 148,
            "url": "https://github.com/example/repo/pull/148",
            "state": "OPEN",
            "isDraft": False,
            "mergeStateStatus": "CLEAN",
            "statusCheckRollup": [
                {
                    "__typename": "CheckRun",
                    "name": "validate",
                    "conclusion": "success",
                    "status": "completed",
                }
            ],
        },
    )

    report = build_pr_report(tmp_path, 147, local_only=False)

    assert report.pr_resolution.source == "current_branch_fallback"
    assert report.github_pr is not None
    assert report.github_pr.number == 148


def test_build_pr_report_explicit_pr_not_found(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.report.github.current_branch", lambda _cwd: "dev")
    monkeypatch.setattr(
        "devxkit.agent.report.github.has_changes_against",
        lambda _cwd, _base: False,
    )
    monkeypatch.setattr("devxkit.agent.report.github.branch_has_upstream", lambda _cwd: True)

    def raise_not_found(_cwd, _number):
        from devxkit.agent.github import GitHubCliError

        raise GitHubCliError("gh pr view failed")

    monkeypatch.setattr("devxkit.agent.report.github.view_pr_summary", raise_not_found)

    with pytest.raises(RuntimeError, match="PR #999 not found or inaccessible"):
        build_pr_report(tmp_path, 147, local_only=False, pr_number=999)


def test_pr_report_json_includes_pr_resolution(tmp_path: Path) -> None:
    payload = pr_report_to_dict(_sample_report(tmp_path, github_skipped=False))

    assert payload["pr_resolution"] == {
        "source": "slice_metadata_branch",
        "pr_number": 148,
        "branch": "feature/147-add-pr-status-report-helper",
    }
    assert payload["pr"]["number"] == 148


def test_resolve_pr_for_report_explicit_pr() -> None:
    resolution = resolve_pr_for_report(
        Path("/tmp"),
        issue_number=147,
        target_branch="feature/147-x",
        current_branch="dev",
        explicit_pr=112,
    )

    assert resolution == PrResolution(112, "feature/147-x", "explicit_pr")


def test_pr_report_cli_accepts_pr_flag(monkeypatch, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from devxkit.main import app
    from tests.cli_assertions import assert_command_options

    report = _sample_report(tmp_path, github_skipped=False)
    captured: dict[str, object] = {}

    def fake_build(*_args, **kwargs):
        captured.update(kwargs)
        return report

    monkeypatch.setattr("devxkit.agent.cli.build_pr_report", fake_build)

    result = CliRunner().invoke(app, ["agent", "ops", "pr-report", "147", "--pr", "112", "--json"])
    assert result.exit_code == 0
    assert captured.get("pr_number") == 112
    payload = json.loads(result.stdout)
    assert payload["pr"]["number"] == 148
    assert payload["pr_resolution"]["source"] == "slice_metadata_branch"
    assert_command_options(app, ("agent", "ops", "pr-report"), includes=("--pr", "--json"))


def test_pr_report_cli_rejects_non_positive_pr() -> None:
    from typer.testing import CliRunner

    from devxkit.main import app

    result = CliRunner().invoke(app, ["agent", "ops", "pr-report", "147", "--pr", "0"])
    assert result.exit_code != 0
