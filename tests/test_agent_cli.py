from pathlib import Path

from typer.testing import CliRunner

from devxkit.agent.config import GitHubLabelDefinition, GitHubProjectConfig
from devxkit.agent.ops import PrCreatePlan
from devxkit.agent.pr_body import PrBodyStatus
from devxkit.main import app
from tests.cli_assertions import assert_command_options
from tests.test_agent_handoff import HANDOFF

runner = CliRunner()


def test_help_shows_agent_group() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "agent" in result.stdout


def test_slice_start_help() -> None:
    result = runner.invoke(app, ["agent", "slice", "start", "--help"])

    assert result.exit_code == 0
    assert "Prepare if needed and switch to the expected feature branch." in result.stdout
    assert_command_options(app, ("agent", "slice", "start"), includes=("--dry-run", "--stash"))


def test_issue_command_reads_clipboard_and_creates_issue(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr("devxkit.agent.cli.read_clipboard", lambda: HANDOFF)

    def fake_create_issue(
        _cwd: Path,
        *,
        title: str,
        body: str,
        labels: tuple[str, ...] = (),
        assignees: tuple[str, ...] = (),
        milestone: str | None = None,
        strict_labels: bool = False,
        **_github_options: object,
    ) -> int:
        _ = labels, assignees, milestone, strict_labels
        calls.append((title, body))
        return 123

    monkeypatch.setattr("devxkit.agent.cli.create_issue", fake_create_issue)

    result = runner.invoke(app, ["agent", "slice", "issue", "--from-clipboard"])

    assert result.exit_code == 0
    assert "Created issue #123" in result.stdout
    assert "devxkit agent slice prepare 123" in result.stdout
    assert calls == [("Add OpenLibrary ingestion source", HANDOFF.strip())]


def test_issue_command_reads_stdin_body(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_create_issue(
        _cwd: Path,
        *,
        title: str,
        body: str,
        labels: tuple[str, ...] = (),
        assignees: tuple[str, ...] = (),
        milestone: str | None = None,
        strict_labels: bool = False,
        **_github_options: object,
    ) -> int:
        _ = labels, assignees, milestone, strict_labels
        calls.append((title, body))
        return 124

    monkeypatch.setattr("devxkit.agent.cli.create_issue", fake_create_issue)

    result = runner.invoke(
        app,
        ["agent", "slice", "issue", "--title", "Manual title", "--body", "-"],
        input=HANDOFF,
    )

    assert result.exit_code == 0
    assert "Created issue #124" in result.stdout
    assert calls == [("Manual title", HANDOFF.strip())]


def test_issue_command_dry_run_reads_stdin_without_creating_issue(monkeypatch) -> None:
    def unexpected_create_issue(
        _cwd: Path,
        *,
        _title: str,
        _body: str,
        labels: tuple[str, ...] = (),
        assignees: tuple[str, ...] = (),
        milestone: str | None = None,
        strict_labels: bool = False,
        **_github_options: object,
    ) -> int:
        _ = labels, assignees, milestone, strict_labels
        raise AssertionError("dry-run must not create a GitHub issue")

    monkeypatch.setattr("devxkit.agent.cli.create_issue", unexpected_create_issue)

    result = runner.invoke(
        app,
        ["agent", "slice", "issue", "--dry-run", "--body", "-"],
        input=HANDOFF,
    )

    assert result.exit_code == 0
    assert "Dry run: would create GitHub issue" in result.stdout
    assert "Title:" in result.stdout
    assert "Add OpenLibrary ingestion source" in result.stdout
    assert "Body:" in result.stdout
    assert "valid handoff detected" in result.stdout
    assert "devxkit agent slice prepare <issue-number>" in result.stdout


def test_issue_command_passes_configured_github_issue_metadata(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.project]\n"
        'owner = "jesuserro"\n'
        'title = "Dotfiles"\n'
        "number = 9\n"
        "\n"
        "[devxkit.agent.github.labels]\n"
        "create_missing = true\n"
        "\n"
        "[devxkit.agent.github.labels.catalog.type_feature]\n"
        'name = "type:feature"\n'
        'color = "1D76DB"\n'
        'description = "New functionality"\n'
        "\n"
        "[devxkit.agent.github.issue]\n"
        'assignees = ["jesuserro"]\n'
        'labels = ["type:feature"]\n'
        'milestone = "AI"\n',
        encoding="utf-8",
    )
    calls: list[dict[str, object]] = []

    def fake_create_issue(
        _cwd: Path,
        *,
        title: str,
        body: str,
        labels: tuple[str, ...] = (),
        assignees: tuple[str, ...] = (),
        milestone: str | None = None,
        strict_labels: bool = False,
        label_catalog: tuple[object, ...] = (),
        create_missing_labels: bool = False,
        project: object | None = None,
    ) -> int:
        calls.append(
            {
                "title": title,
                "body": body,
                "labels": labels,
                "assignees": assignees,
                "milestone": milestone,
                "strict_labels": strict_labels,
                "label_catalog": label_catalog,
                "create_missing_labels": create_missing_labels,
                "project": project,
            }
        )
        return 125

    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.cli.create_issue", fake_create_issue)

    result = runner.invoke(
        app,
        ["agent", "slice", "issue", "--title", "Manual title", "--body", "-"],
        input=HANDOFF,
    )

    assert result.exit_code == 0
    assert calls == [
        {
            "title": "Manual title",
            "body": HANDOFF.strip(),
            "labels": ("type:feature",),
            "assignees": ("jesuserro",),
            "milestone": "AI",
            "strict_labels": True,
            "label_catalog": (
                GitHubLabelDefinition(
                    name="type:feature",
                    color="1D76DB",
                    description="New functionality",
                ),
            ),
            "create_missing_labels": True,
            "project": GitHubProjectConfig(owner="jesuserro", title="Dotfiles", number=9),
        }
    ]


def test_issue_command_requires_exactly_one_body_source() -> None:
    result = runner.invoke(
        app,
        ["agent", "slice", "issue", "--from-clipboard", "--body", HANDOFF],
    )

    assert result.exit_code == 1
    assert "choose exactly one body source" in result.stderr


def test_issue_command_accepts_valid_skills(monkeypatch, tmp_path: Path) -> None:
    from tests.test_agent_slice_skills import _skills_fixture

    project = _skills_fixture(tmp_path, monkeypatch)
    calls: list[tuple[str, str]] = []

    def fake_create_issue(
        _cwd: Path,
        *,
        title: str,
        body: str,
        **_kwargs: object,
    ) -> int:
        calls.append((title, body))
        return 126

    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)
    monkeypatch.setattr("devxkit.agent.cli.create_issue", fake_create_issue)

    result = runner.invoke(
        app,
        [
            "agent",
            "slice",
            "issue",
            "--title",
            "Skills issue",
            "--body",
            "-",
            "--skills",
            "devxkit-agent-flow,devxkit-agent-flow,devxkit-safe-stash",
        ],
        input=HANDOFF,
    )

    assert result.exit_code == 0
    assert calls
    _title, body = calls[0]
    assert "Required skills:" in body
    assert "- devxkit-agent-flow" in body
    assert "- devxkit-safe-stash" in body


def test_issue_command_rejects_unknown_skill(monkeypatch, tmp_path: Path) -> None:
    from tests.test_agent_slice_skills import _skills_fixture

    project = _skills_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)

    result = runner.invoke(
        app,
        [
            "agent",
            "slice",
            "issue",
            "--title",
            "Bad skills",
            "--body",
            "-",
            "--skills",
            "missing-skill",
        ],
        input=HANDOFF,
    )

    assert result.exit_code == 1
    assert "Unknown skill: missing-skill" in result.stderr
    assert "devxkit skills list" in result.stderr


def test_issue_command_dry_run_shows_required_skills(monkeypatch, tmp_path: Path) -> None:
    from tests.test_agent_slice_skills import _skills_fixture

    project = _skills_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)

    result = runner.invoke(
        app,
        [
            "agent",
            "slice",
            "issue",
            "--dry-run",
            "--body",
            "-",
            "--skills",
            "devxkit-agent-flow",
        ],
        input=HANDOFF,
    )

    assert result.exit_code == 0
    assert "Required skills:" in result.stdout
    assert "- devxkit-agent-flow" in result.stdout


def test_issue_command_merges_project_enabled_defaults(monkeypatch, tmp_path: Path) -> None:
    from tests.test_agent_slice_skills import _skills_fixture, _write_project_enabled

    project = _skills_fixture(tmp_path, monkeypatch)
    dotfiles = tmp_path / "dotfiles"
    from tests.test_agent_slice_skills import _write_skill

    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-gitnexus-recovery",
        skill_id="devxkit-gitnexus-recovery",
    )
    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-pr-reporting",
        skill_id="devxkit-pr-reporting",
    )
    _write_project_enabled(project, ("devxkit-agent-flow", "devxkit-safe-stash"))
    calls: list[tuple[str, str]] = []

    def fake_create_issue(
        _cwd: Path,
        *,
        title: str,
        body: str,
        **_kwargs: object,
    ) -> int:
        calls.append((title, body))
        return 127

    handoff_with_skill = HANDOFF + "\nRequired skills:\n- devxkit-gitnexus-recovery\n"
    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)
    monkeypatch.setattr("devxkit.agent.cli.create_issue", fake_create_issue)

    result = runner.invoke(
        app,
        [
            "agent",
            "slice",
            "issue",
            "--title",
            "Enabled defaults issue",
            "--body",
            "-",
            "--skills",
            "devxkit-pr-reporting",
        ],
        input=handoff_with_skill,
    )

    assert result.exit_code == 0
    _title, body = calls[0]
    assert body.index("- devxkit-agent-flow") < body.index("- devxkit-safe-stash")
    assert body.index("- devxkit-safe-stash") < body.index("- devxkit-gitnexus-recovery")
    assert body.index("- devxkit-gitnexus-recovery") < body.index("- devxkit-pr-reporting")


def test_issue_command_rejects_unknown_project_enabled_default(monkeypatch, tmp_path: Path) -> None:
    from tests.test_agent_slice_skills import _skills_fixture, _write_project_enabled

    project = _skills_fixture(tmp_path, monkeypatch)
    _write_project_enabled(project, ("missing-project-default-skill",))
    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)

    result = runner.invoke(
        app,
        ["agent", "slice", "issue", "--title", "Bad default", "--body", "-"],
        input=HANDOFF,
    )

    assert result.exit_code == 1
    assert "Unknown skill: missing-project-default-skill" in result.stderr


def test_prepare_command_accepts_skills(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.github import Issue
    from tests.test_agent_slice_skills import _skills_fixture

    project = _skills_fixture(tmp_path, monkeypatch)
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(77, "Prepare skills", "https://example.test/77", "OPEN", HANDOFF)

    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)
    monkeypatch.setattr("devxkit.agent.cli.view_issue", lambda _root, _number: issue)

    result = runner.invoke(
        app,
        ["agent", "slice", "prepare", "77", "--skills", "devxkit-agent-flow"],
    )

    assert result.exit_code == 0
    assert "Expected branch:" in result.stdout
    assert "Next:" in result.stdout
    assert "devxkit agent slice start 77" in result.stdout
    assert "artifacts only" in result.stdout
    context_pack = (project / ".agent-runs" / "77" / "karpathy" / "context-pack.md").read_text(
        encoding="utf-8"
    )
    assert "## Required skills" in context_pack
    assert "devxkit-agent-flow" in context_pack


def test_prepare_command_accepts_local_skill(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.github import Issue
    from tests.test_agent_slice_skills import _skills_fixture, _write_skill

    project = _skills_fixture(tmp_path, monkeypatch)
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    _write_skill(
        project / ".agents" / "skills" / "project-local-test-skill",
        skill_id="project-local-test-skill",
        description="Local skill for CLI prepare.",
    )
    issue = Issue(78, "Prepare local skill", "https://example.test/78", "OPEN", HANDOFF)

    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: project)
    monkeypatch.setattr("devxkit.agent.cli.view_issue", lambda _root, _number: issue)

    result = runner.invoke(
        app,
        ["agent", "slice", "prepare", "78", "--skills", "project-local-test-skill"],
    )

    assert result.exit_code == 0
    context_pack = (project / ".agent-runs" / "78" / "karpathy" / "context-pack.md").read_text(
        encoding="utf-8"
    )
    assert "| project-local-test-skill | local |" in context_pack
    assert ".agents/skills/project-local-test-skill/SKILL.md" in context_pack


def test_prepare_help_shows_force_pr_body() -> None:
    result = runner.invoke(app, ["agent", "slice", "prepare", "--help"])

    assert result.exit_code == 0
    assert_command_options(app, ("agent", "slice", "prepare"), includes=("--force-pr-body",))


def test_prepare_command_preserves_edited_pr_body(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.github import Issue

    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(88, "Preserve pr body", "https://example.test/88", "OPEN", HANDOFF)
    edited = "## Summary\n\nHAND EDITED BODY — MUST SURVIVE PREPARE\n"

    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.cli.view_issue", lambda _root, _number: issue)

    runner.invoke(app, ["agent", "slice", "prepare", "88"])
    pr_body_path = tmp_path / ".agent-runs" / "88" / "pr-body.md"
    pr_body_path.write_text(edited, encoding="utf-8")

    result = runner.invoke(app, ["agent", "slice", "prepare", "88"])

    assert result.exit_code == 0
    assert pr_body_path.read_text(encoding="utf-8") == edited
    assert "preserving it" in result.stdout
    assert "--force-pr-body" in result.stdout


def test_prepare_command_force_pr_body_overwrites(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.github import Issue

    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(89, "Force pr body", "https://example.test/89", "OPEN", HANDOFF)
    edited = "## Summary\n\nHAND EDITED BODY\n"

    monkeypatch.setattr("devxkit.agent.cli.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.cli.view_issue", lambda _root, _number: issue)

    runner.invoke(app, ["agent", "slice", "prepare", "89"])
    pr_body_path = tmp_path / ".agent-runs" / "89" / "pr-body.md"
    pr_body_path.write_text(edited, encoding="utf-8")

    result = runner.invoke(app, ["agent", "slice", "prepare", "89", "--force-pr-body"])

    assert result.exit_code == 0
    assert "HAND EDITED BODY" not in pr_body_path.read_text(encoding="utf-8")
    assert "Regenerated pr-body.md" in result.stdout


def test_pr_create_dry_run_renders_preview(monkeypatch, tmp_path: Path) -> None:
    body_status = PrBodyStatus(
        ready=True,
        has_close_marker=False,
        will_append_close_marker=True,
        issues=(),
    )
    plan = PrCreatePlan(
        root=tmp_path,
        issue_number=39,
        title="#39 agent-loop-lite dry-run and next-command hardening",
        base_branch="dev",
        current_branch="feature/39-agent-loop-lite-dry-run-next-command",
        body_file=tmp_path / ".agent-runs" / "39" / "pr-body.md",
        effective_body="## Summary\n\nCloses #39.\n",
        body_status=body_status,
        can_create_pr=True,
    )

    def fake_build_plan(_cwd: Path, issue_number: int) -> PrCreatePlan:
        assert issue_number == 39
        return plan

    def unexpected_create_pr(_cwd: Path, _issue_number: int) -> str:
        raise AssertionError("dry-run must not create a GitHub PR")

    monkeypatch.setattr("devxkit.agent.cli.build_pr_create_plan", fake_build_plan)
    monkeypatch.setattr("devxkit.agent.cli.create_pr_for_issue", unexpected_create_pr)

    result = runner.invoke(app, ["agent", "ops", "pr-create", "39", "--dry-run"])

    assert result.exit_code == 0
    assert "Dry run: would create GitHub PR" in result.stdout
    assert "#39" in result.stdout
    assert "dev" in result.stdout
    assert "feature/39-agent-loop-lite-dry-run-next-command" in result.stdout
    assert ".agent-runs/39/pr-body.md" in result.stdout
    assert "PR body status:" in result.stdout
    assert "READY" in result.stdout
    assert "Can create PR:" in result.stdout
    assert "yes" in result.stdout
    assert "devxkit agent ops pr-create 39" in result.stdout


def test_pr_create_dry_run_reports_not_ready_body(monkeypatch, tmp_path: Path) -> None:
    body_status = PrBodyStatus(
        ready=False,
        has_close_marker=False,
        will_append_close_marker=True,
        issues=("summary section is empty",),
    )
    plan = PrCreatePlan(
        root=tmp_path,
        issue_number=40,
        title="#40 pr body validation",
        base_branch="dev",
        current_branch="feature/40-pr-body-validation",
        body_file=tmp_path / ".agent-runs" / "40" / "pr-body.md",
        effective_body="## Summary\n\n",
        body_status=body_status,
        can_create_pr=False,
    )

    def fake_build_plan(_cwd: Path, issue_number: int) -> PrCreatePlan:
        assert issue_number == 40
        return plan

    monkeypatch.setattr("devxkit.agent.cli.build_pr_create_plan", fake_build_plan)

    result = runner.invoke(app, ["agent", "ops", "pr-create", "40", "--dry-run"])

    assert result.exit_code == 0
    assert "NOT READY" in result.stdout
    assert "summary section is empty" in result.stdout
    assert "Can create PR:" in result.stdout
    assert "no" in result.stdout
    assert "edit .agent-runs/40/pr-body.md" in result.stdout


def test_pr_create_dry_run_reports_missing_upstream(monkeypatch, tmp_path: Path) -> None:
    branch = "feature/41-push-guidance"
    push_command = f"git push -u origin {branch}"
    body_status = PrBodyStatus(
        ready=False,
        has_close_marker=False,
        will_append_close_marker=True,
        issues=("summary section is empty",),
    )
    plan = PrCreatePlan(
        root=tmp_path,
        issue_number=41,
        title="#41 push guidance",
        base_branch="dev",
        current_branch=branch,
        body_file=tmp_path / ".agent-runs" / "41" / "pr-body.md",
        effective_body="## Summary\n\n",
        body_status=body_status,
        can_create_pr=False,
        branch_pushed=False,
        push_command=push_command,
        create_pr_blockers=(
            "PR body is not ready for creation; fill pr-body.md before creating PR",
            "summary section is empty",
            "branch has no upstream remote",
        ),
    )

    monkeypatch.setattr("devxkit.agent.cli.build_pr_create_plan", lambda _cwd, _issue: plan)

    result = runner.invoke(app, ["agent", "ops", "pr-create", "41", "--dry-run"])

    assert result.exit_code == 0
    assert "Branch pushed:" in result.stdout
    assert "no" in result.stdout
    assert "Push command:" in result.stdout
    assert push_command in result.stdout
    assert "Can create PR:" in result.stdout
    assert "Reason:" in result.stdout
    assert "summary section is empty" in result.stdout
    assert "branch has no upstream remote" in result.stdout
    assert f"Next command:\n{push_command}" in result.stdout


def test_pr_report_renders_local_report(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.pr_body import PrBodyStatus
    from devxkit.agent.report import MergeReadyVerdict, PrReport, PrResolution

    report = PrReport(
        issue_number=47,
        title="Add PR status report helper",
        issue_url="https://github.com/example/repo/issues/47",
        base_branch="dev",
        target_branch="feature/47-add-pr-status-report-helper",
        current_branch="feature/47-add-pr-status-report-helper",
        root=tmp_path,
        runs_dir=".agent-runs",
        run_dir=tmp_path / ".agent-runs" / "47",
        has_local_changes=True,
        body_file=tmp_path / ".agent-runs" / "47" / "pr-body.md",
        body_status=PrBodyStatus(
            ready=True,
            has_close_marker=True,
            will_append_close_marker=False,
            issues=(),
        ),
        can_create_pr=False,
        github_pr=None,
        github_skipped=True,
        local_errors=("current branch mismatch",),
        merge_ready=MergeReadyVerdict(False, "GitHub queries skipped"),
        pr_resolution=PrResolution(
            None, "feature/47-add-pr-status-report-helper", "slice_metadata_branch"
        ),
    )

    def fake_build_report(
        _cwd: Path, issue_number: int, *, local_only: bool = False, **_kwargs: object
    ) -> PrReport:
        assert issue_number == 47
        assert local_only
        return report

    monkeypatch.setattr("devxkit.agent.cli.build_pr_report", fake_build_report)

    result = runner.invoke(app, ["agent", "ops", "pr-report", "47", "--local-only"])

    assert result.exit_code == 0
    assert "PR status report (read-only)" in result.stdout
    assert "#47" in result.stdout
    assert "PR body status:" in result.stdout
    assert "READY" in result.stdout
    assert "GitHub queries: skipped (--local-only; no gh calls made)" in result.stdout
    assert "skipped (--local-only)" in result.stdout
    assert "Merge ready: no (GitHub queries skipped)" in result.stdout
    assert "Scorecard" in result.stdout
    assert "Overall: local_only" in result.stdout


def _write_usage_fixture(agent_runs_dir: Path, issue: int, backend: str = "cursor") -> None:
    import json

    log_dir = agent_runs_dir / str(issue) / "logs" / backend
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "backend": backend,
        "status": "success",
        "backend_executed": True,
        "started_at": "2026-06-28T07:00:00Z",
        "ended_at": "2026-06-28T07:00:10Z",
        "usage": {
            "input_tokens": 66321,
            "output_tokens": 39,
            "cache_read_tokens": 5824,
            "cache_write_tokens": 0,
            "duration_ms": 10559,
            "duration_api_ms": 10559,
            "raw_usage": {"inputTokens": 66321},
        },
    }
    (log_dir / "agent-run.json").write_text(json.dumps(payload) + "\n", encoding="utf-8")


def test_usage_history_help() -> None:
    result = runner.invoke(app, ["agent", "usage", "history", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("agent", "usage", "history"),
        includes=("--issue", "--backend", "--limit", "--json", "--since", "--until", "--last"),
    )


def test_usage_history_empty(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)

    result = runner.invoke(app, ["agent", "usage", "history"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "No backend usage events found."


def test_usage_history_human_table(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    _write_usage_fixture(tmp_path / ".agent-runs", 101)

    result = runner.invoke(app, ["agent", "usage", "history", "--issue", "101"])

    assert result.exit_code == 0
    assert "Backend usage history" in result.stdout
    assert "66,321" in result.stdout
    assert "10.6s" in result.stdout
    assert "Monetary cost: not calculated." in result.stdout
    assert "raw_usage" not in result.stdout


def test_usage_history_json(monkeypatch, tmp_path: Path) -> None:
    import json

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    _write_usage_fixture(tmp_path / ".agent-runs", 101)

    result = runner.invoke(app, ["agent", "usage", "history", "--issue", "101", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["monetary_cost"] is None
    assert payload["events"][0]["issue"] == 101
    assert payload["events"][0]["usage"]["input_tokens"] == 66321
    assert "raw_usage" not in result.stdout
    assert "prompt" not in result.stdout.lower()


def _write_totals_fixture(
    agent_runs_dir: Path,
    issue: int,
    backend: str,
    *,
    input_tokens: int,
    output_tokens: int = 39,
    cache_read_tokens: int = 5824,
    duration_ms: int = 10559,
    duration_api_ms: int = 10559,
) -> None:
    import json

    log_dir = agent_runs_dir / str(issue) / "logs" / backend
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "backend": backend,
        "status": "success",
        "backend_executed": True,
        "started_at": "2026-06-28T07:00:00Z",
        "ended_at": "2026-06-28T07:00:10Z",
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read_tokens,
            "cache_write_tokens": 0,
            "duration_ms": duration_ms,
            "duration_api_ms": duration_api_ms,
            "raw_usage": {"inputTokens": input_tokens},
        },
    }
    (log_dir / "agent-run.json").write_text(json.dumps(payload) + "\n", encoding="utf-8")


def test_usage_totals_help() -> None:
    result = runner.invoke(app, ["agent", "usage", "totals", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("agent", "usage", "totals"),
        includes=("--issue", "--backend", "--json", "--since", "--until", "--last"),
    )


def test_usage_totals_empty(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)

    result = runner.invoke(app, ["agent", "usage", "totals"])

    assert result.exit_code == 0
    assert result.stdout.strip() == "No backend usage events found."


def test_usage_totals_empty_json(monkeypatch, tmp_path: Path) -> None:
    import json

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)

    result = runner.invoke(app, ["agent", "usage", "totals", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["totals"] == []
    assert payload["grand_total"] is None
    assert payload["monetary_cost"] is None


def test_usage_totals_human_table(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_totals_fixture(runs, 101, "cursor", input_tokens=66321)
    _write_totals_fixture(
        runs,
        101,
        "mock",
        input_tokens=100,
        cache_read_tokens=0,
        duration_ms=2000,
        duration_api_ms=1500,
    )

    result = runner.invoke(app, ["agent", "usage", "totals", "--issue", "101"])

    assert result.exit_code == 0
    assert "Backend usage totals" in result.stdout
    assert "Grand total" in result.stdout
    assert "66,321" in result.stdout
    assert "Monetary cost: not calculated." in result.stdout
    assert "raw_usage" not in result.stdout


def test_usage_totals_backend_filter(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_totals_fixture(runs, 101, "cursor", input_tokens=66321)
    _write_totals_fixture(runs, 101, "mock", input_tokens=100)

    result = runner.invoke(
        app, ["agent", "usage", "totals", "--issue", "101", "--backend", "cursor"]
    )

    assert result.exit_code == 0
    assert "cursor" in result.stdout
    assert "mock" not in result.stdout.split("Backend usage totals", 1)[1]


def test_usage_totals_json(monkeypatch, tmp_path: Path) -> None:
    import json

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_totals_fixture(runs, 101, "cursor", input_tokens=66321)
    _write_totals_fixture(
        runs,
        101,
        "mock",
        input_tokens=100,
        cache_read_tokens=0,
        duration_ms=2000,
        duration_api_ms=1500,
    )

    result = runner.invoke(app, ["agent", "usage", "totals", "--issue", "101", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["monetary_cost"] is None
    assert payload["grand_total"]["input_tokens"] == 66421
    assert len(payload["totals"]) == 2
    assert "raw_usage" not in result.stdout


def _write_time_window_fixture(
    agent_runs_dir: Path,
    issue: int,
    log_dir_name: str,
    *,
    ended_at: str,
    input_tokens: int,
) -> None:
    import json

    log_dir = agent_runs_dir / str(issue) / "logs" / log_dir_name
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "backend": "cursor",
        "status": "success",
        "backend_executed": True,
        "started_at": ended_at.replace("10Z", "00Z"),
        "ended_at": ended_at,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": 39,
            "cache_read_tokens": 5824,
            "cache_write_tokens": 0,
            "duration_ms": 10559,
            "duration_api_ms": 10559,
        },
    }
    (log_dir / "agent-run.json").write_text(json.dumps(payload) + "\n", encoding="utf-8")


def test_usage_history_since_filter(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_time_window_fixture(
        runs, 101, "cursor-old", ended_at="2026-01-01T07:00:10Z", input_tokens=100
    )
    _write_time_window_fixture(
        runs, 101, "cursor-new", ended_at="2026-06-28T07:00:10Z", input_tokens=66321
    )

    result = runner.invoke(
        app, ["agent", "usage", "history", "--issue", "101", "--since", "2026-06-01"]
    )

    assert result.exit_code == 0
    assert "66,321" in result.stdout
    assert "100" not in result.stdout


def test_usage_totals_since_filter_json(monkeypatch, tmp_path: Path) -> None:
    import json

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_time_window_fixture(
        runs, 101, "cursor-old", ended_at="2026-01-01T07:00:10Z", input_tokens=100
    )
    _write_time_window_fixture(
        runs, 101, "cursor-new", ended_at="2026-06-28T07:00:10Z", input_tokens=66321
    )

    result = runner.invoke(
        app, ["agent", "usage", "totals", "--issue", "101", "--json", "--since", "2026-06-01"]
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["grand_total"]["input_tokens"] == 66321
    assert payload["monetary_cost"] is None
    assert "raw_usage" not in result.stdout


def test_usage_history_until_filter(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_time_window_fixture(
        runs, 101, "cursor-old", ended_at="2026-01-01T07:00:10Z", input_tokens=100
    )
    _write_time_window_fixture(
        runs, 101, "cursor-new", ended_at="2026-06-28T07:00:10Z", input_tokens=66321
    )

    result = runner.invoke(
        app, ["agent", "usage", "history", "--issue", "101", "--until", "2026-01-31"]
    )

    assert result.exit_code == 0
    assert "100" in result.stdout
    assert "66,321" not in result.stdout


def test_usage_history_empty_window(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_time_window_fixture(
        runs, 101, "cursor-new", ended_at="2026-06-28T07:00:10Z", input_tokens=66321
    )

    result = runner.invoke(
        app, ["agent", "usage", "history", "--issue", "101", "--until", "2026-01-01"]
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "No backend usage events found."


def test_validate_command_shows_workspace_devxkit_warning(monkeypatch) -> None:
    from devxkit.agent.validate import GitMetadataWriteProbe
    from devxkit.agent.workspace_devxkit import WorkspaceDevxkitState

    monkeypatch.setattr(
        "devxkit.agent.cli.detect_workspace_devxkit_state",
        lambda _root: WorkspaceDevxkitState(status="warn", has_local_changes=True),
    )
    monkeypatch.setattr(
        "devxkit.agent.cli.validate_slice",
        lambda *_args, **_kwargs: __import__(
            "devxkit.agent.validate", fromlist=["ValidationReport"]
        ).ValidationReport(
            issue_number=125,
            target_branch="feature/125-x",
            commands=(),
        ),
    )
    monkeypatch.setattr("devxkit.agent.cli.validation_exit_code", lambda _report: 0)
    monkeypatch.setattr(
        "devxkit.agent.cli.probe_git_metadata_writability",
        lambda _root: GitMetadataWriteProbe(
            writable=True,
            paths=(),
            detail="Git metadata is writable",
        ),
    )

    result = runner.invoke(app, ["agent", "validate", "125"])

    assert result.exit_code == 0
    assert "uv run --project tools/devxkit devxkit agent validate 125" in result.stdout


def test_usage_rejects_last_with_since() -> None:
    result = runner.invoke(
        app, ["agent", "usage", "history", "--since", "2026-06-01", "--last", "7d"]
    )

    assert result.exit_code != 0
    assert "cannot be combined" in result.stdout + result.stderr


def test_usage_rejects_invalid_date() -> None:
    result = runner.invoke(app, ["agent", "usage", "totals", "--since", "not-a-date"])

    assert result.exit_code != 0
    assert "YYYY-MM-DD" in result.stdout + result.stderr


def test_usage_export_help() -> None:
    result = runner.invoke(app, ["agent", "usage", "export", "--help"])

    assert result.exit_code == 0
    assert_command_options(
        app,
        ("agent", "usage", "export"),
        includes=("--format", "--issue", "--backend", "--since", "--until", "--last"),
    )


def test_usage_export_json_empty(monkeypatch, tmp_path: Path) -> None:
    import json

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)

    result = runner.invoke(app, ["agent", "usage", "export", "--format", "json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload == {"events": [], "monetary_cost": None}


def test_usage_export_json_with_fixture(monkeypatch, tmp_path: Path) -> None:
    import json

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    _write_usage_fixture(tmp_path / ".agent-runs", 113)

    result = runner.invoke(app, ["agent", "usage", "export", "--format", "json", "--issue", "113"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["events"][0]["usage"]["input_tokens"] == 66321
    assert payload["monetary_cost"] is None
    assert "raw_usage" not in result.stdout
    assert "DO_NOT_EXPORT" not in result.stdout


def test_usage_export_csv_with_fixture(monkeypatch, tmp_path: Path) -> None:
    import csv
    from io import StringIO

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    _write_usage_fixture(tmp_path / ".agent-runs", 113)

    result = runner.invoke(app, ["agent", "usage", "export", "--format", "csv", "--issue", "113"])

    assert result.exit_code == 0
    rows = list(csv.reader(StringIO(result.stdout)))
    assert len(rows) == 2
    assert rows[0][0] == "issue"
    assert rows[1][0] == "113"
    assert rows[1][5] == "66321"
    assert "raw_usage" not in result.stdout


def test_usage_export_csv_empty(monkeypatch, tmp_path: Path) -> None:
    import csv
    from io import StringIO

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)

    result = runner.invoke(app, ["agent", "usage", "export", "--format", "csv"])

    assert result.exit_code == 0
    rows = list(csv.reader(StringIO(result.stdout)))
    assert len(rows) == 1
    assert rows[0][0] == "issue"


def test_usage_export_rejects_invalid_format() -> None:
    result = runner.invoke(app, ["agent", "usage", "export", "--format", "xml"])

    assert result.exit_code != 0
    assert "json or csv" in result.stdout + result.stderr


def test_usage_export_rejects_last_with_since() -> None:
    result = runner.invoke(
        app, ["agent", "usage", "export", "--since", "2026-06-01", "--last", "7d"]
    )

    assert result.exit_code != 0
    assert "cannot be combined" in result.stdout + result.stderr


def test_usage_export_backend_filter(monkeypatch, tmp_path: Path) -> None:
    import csv
    from io import StringIO

    monkeypatch.setattr("devxkit.agent.usage_cli.git_root", lambda _cwd: tmp_path)
    runs = tmp_path / ".agent-runs"
    _write_totals_fixture(runs, 101, "cursor", input_tokens=66321)
    _write_totals_fixture(runs, 101, "mock", input_tokens=100)

    result = runner.invoke(
        app,
        ["agent", "usage", "export", "--format", "csv", "--issue", "101", "--backend", "cursor"],
    )

    assert result.exit_code == 0
    rows = list(csv.reader(StringIO(result.stdout)))
    assert len(rows) == 2
    assert rows[1][1] == "cursor"
    assert rows[1][5] == "66321"
