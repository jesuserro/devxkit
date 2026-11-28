from pathlib import Path

import pytest

from devxkit.agent.config import GitHubLabelDefinition, GitHubProjectConfig
from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.ops import (
    PrCreateError,
    build_pr_create_plan,
    create_pr_for_issue,
)
from devxkit.agent.templates import render_pr_body
from tests.test_agent_pr_body import _valid_pr_body


def _prepared_run(root: Path, *, issue_number: int = 123, pr_body: bool = True) -> Path:
    run_dir = root / ".agent-runs" / str(issue_number)
    run_dir.mkdir(parents=True)
    write_metadata(
        run_dir,
        SliceMetadata(
            issue_number=issue_number,
            issue_title="Add OpenLibrary ingestion source",
            issue_url=f"https://github.com/example/repo/issues/{issue_number}",
            base_branch="dev",
            target_branch=f"feature/{issue_number}-add-openlibrary-ingestion-source",
            status="prepared",
            created_by="devxkit agent slice prepare",
        ),
    )
    if pr_body:
        (run_dir / "pr-body.md").write_text(_valid_pr_body(issue_number), encoding="utf-8")
    return run_dir


def test_pr_create_aborts_on_dev_branch(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: "dev")

    with pytest.raises(PrCreateError, match="base branch dev"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_aborts_without_pr_body(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path, pr_body=False)
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)

    with pytest.raises(PrCreateError, match="PR body not found"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_aborts_without_metadata(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / ".agent-runs" / "123").mkdir(parents=True)
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)

    with pytest.raises(RuntimeError, match="metadata not found"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_aborts_on_wrong_branch(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: "feature/12-other")

    with pytest.raises(PrCreateError, match="does not appear associated"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_aborts_without_changes_against_dev(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.current_branch",
        lambda _cwd: "feature/123-add-openlibrary-ingestion-source",
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: False,
    )

    with pytest.raises(PrCreateError, match="no commits or changes"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_dry_run_plan_validates_without_mutating_body(
    monkeypatch, tmp_path: Path
) -> None:
    run_dir = _prepared_run(tmp_path)
    body_file = run_dir / "pr-body.md"
    original = body_file.read_text(encoding="utf-8")
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.current_branch",
        lambda _cwd: "feature/123-add-openlibrary-ingestion-source",
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)

    plan = build_pr_create_plan(tmp_path, 123)

    assert plan.issue_number == 123
    assert plan.base_branch == "dev"
    assert plan.current_branch == "feature/123-add-openlibrary-ingestion-source"
    assert plan.body_file == body_file
    assert plan.branch_pushed
    assert plan.push_command == "git push -u origin feature/123-add-openlibrary-ingestion-source"
    assert plan.create_pr_blockers == ()
    assert plan.can_create_pr
    assert plan.body_status.ready
    assert "Closes #123." in plan.effective_body
    assert body_file.read_text(encoding="utf-8") == original


def test_pr_create_dry_run_plan_blocks_without_upstream(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    branch = "feature/123-add-openlibrary-ingestion-source"
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: branch)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: False)

    plan = build_pr_create_plan(tmp_path, 123)

    assert not plan.branch_pushed
    assert plan.push_command == f"git push -u origin {branch}"
    assert not plan.can_create_pr
    assert "branch has no upstream remote" in plan.create_pr_blockers


def test_pr_create_validates_branch_and_creates_pr(monkeypatch, tmp_path: Path) -> None:
    run_dir = _prepared_run(tmp_path)
    original = (run_dir / "pr-body.md").read_text(encoding="utf-8")

    def fake_create_pr(
        _cwd: Path,
        *,
        base_branch: str,
        title: str,
        body_file: Path,
        assignees: tuple[str, ...] = (),
        labels: tuple[str, ...] = (),
        milestone: str | None = None,
        **_github_options: object,
    ) -> str:
        assert assignees == ()
        assert labels == ()
        assert milestone is None
        assert base_branch == "dev"
        assert title == "#123 Add OpenLibrary ingestion source"
        assert body_file != run_dir / "pr-body.md"
        assert "Closes #123." in body_file.read_text(encoding="utf-8")
        return "https://github.com/example/repo/pull/9"

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.current_branch",
        lambda _cwd: "feature/123-add-openlibrary-ingestion-source",
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr("devxkit.agent.ops.github.find_open_pr_for_branch", lambda *_args: None)
    monkeypatch.setattr("devxkit.agent.ops.github.create_pr", fake_create_pr)

    url = create_pr_for_issue(tmp_path, 123)

    assert url == "https://github.com/example/repo/pull/9"
    assert (run_dir / "pr-body.md").read_text(encoding="utf-8") == original


def test_pr_create_reuses_existing_draft_pr(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    branch = "feature/123-add-openlibrary-ingestion-source"
    edits: list[tuple[int, str, str]] = []

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: branch)
    monkeypatch.setattr("devxkit.agent.ops.github.has_changes_against", lambda _cwd, _base: True)
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr("devxkit.agent.ops.github.find_open_pr_for_branch", lambda _cwd, _branch: 9)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.view_pr_publication",
        lambda _cwd, _number: {
            "number": 9,
            "url": "https://github.com/example/repo/pull/9",
            "state": "OPEN",
            "isDraft": True,
            "headRefName": branch,
            "baseRefName": "dev",
        },
    )

    def fake_update(_cwd: Path, *, pr_number: int, title: str, body_file: Path) -> str:
        edits.append((pr_number, title, body_file.read_text(encoding="utf-8")))
        return "https://github.com/example/repo/pull/9"

    monkeypatch.setattr("devxkit.agent.ops.github.update_pr", fake_update)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.create_pr",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("existing Draft PR must be reused")
        ),
    )

    first = create_pr_for_issue(tmp_path, 123)
    second = create_pr_for_issue(tmp_path, 123)

    assert first == second == "https://github.com/example/repo/pull/9"
    assert [edit[0] for edit in edits] == [9, 9]
    assert all("Closes #123." in edit[2] for edit in edits)


def test_pr_create_refuses_existing_non_draft_pr(monkeypatch, tmp_path: Path) -> None:
    _prepared_run(tmp_path)
    branch = "feature/123-add-openlibrary-ingestion-source"
    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: branch)
    monkeypatch.setattr("devxkit.agent.ops.github.has_changes_against", lambda _cwd, _base: True)
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr("devxkit.agent.ops.github.find_open_pr_for_branch", lambda _cwd, _branch: 9)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.view_pr_publication",
        lambda _cwd, _number: {
            "number": 9,
            "url": "https://github.com/example/repo/pull/9",
            "state": "OPEN",
            "isDraft": False,
            "headRefName": branch,
            "baseRefName": "dev",
        },
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.update_pr",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("human-promoted PR must not be mutated")
        ),
    )

    with pytest.raises(PrCreateError, match="already non-draft"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_passes_configured_github_pr_metadata(monkeypatch, tmp_path: Path) -> None:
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
        "[devxkit.agent.github.pr]\n"
        'assignees = ["jesuserro"]\n'
        'labels = ["type:feature"]\n'
        'milestone = "AI"\n',
        encoding="utf-8",
    )
    run_dir = _prepared_run(tmp_path)

    def fake_create_pr(
        _cwd: Path,
        *,
        base_branch: str,
        title: str,
        body_file: Path,
        assignees: tuple[str, ...] = (),
        labels: tuple[str, ...] = (),
        milestone: str | None = None,
        label_catalog: tuple[GitHubLabelDefinition, ...] = (),
        create_missing_labels: bool = False,
        project: GitHubProjectConfig | None = None,
    ) -> str:
        assert base_branch == "dev"
        assert title == "#123 Add OpenLibrary ingestion source"
        assert body_file != run_dir / "pr-body.md"
        assert assignees == ("jesuserro",)
        assert labels == ("type:feature",)
        assert milestone == "AI"
        assert label_catalog == (
            GitHubLabelDefinition(
                name="type:feature",
                color="1D76DB",
                description="New functionality",
            ),
        )
        assert create_missing_labels
        assert project == GitHubProjectConfig(owner="jesuserro", title="Dotfiles", number=9)
        return "https://github.com/example/repo/pull/10"

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.current_branch",
        lambda _cwd: "feature/123-add-openlibrary-ingestion-source",
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr("devxkit.agent.ops.github.find_open_pr_for_branch", lambda *_args: None)
    monkeypatch.setattr("devxkit.agent.ops.github.create_pr", fake_create_pr)

    url = create_pr_for_issue(tmp_path, 123)

    assert url == "https://github.com/example/repo/pull/10"


def test_pr_create_aborts_without_upstream_before_temp_body_or_gh(
    monkeypatch, tmp_path: Path
) -> None:
    _prepared_run(tmp_path)
    branch = "feature/123-add-openlibrary-ingestion-source"

    def unexpected_create_pr(*_args, **_kwargs) -> str:
        raise AssertionError("gh pr create must not run without upstream")

    def unexpected_temp_body(*_args, **_kwargs):
        raise AssertionError("temp PR body must not be created without upstream")

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: branch)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: False)
    monkeypatch.setattr("devxkit.agent.ops.github.create_pr", unexpected_create_pr)
    monkeypatch.setattr("devxkit.agent.ops.tempfile.NamedTemporaryFile", unexpected_temp_body)

    with pytest.raises(PrCreateError) as error:
        create_pr_for_issue(tmp_path, 123)

    message = str(error.value)
    assert "branch has no upstream remote" in message
    assert f"git push -u origin {branch}" in message


def test_pr_create_aborts_when_pr_body_is_still_template(monkeypatch, tmp_path: Path) -> None:
    run_dir = _prepared_run(tmp_path)
    (run_dir / "pr-body.md").write_text(render_pr_body(tmp_path, 123), encoding="utf-8")

    def unexpected_create_pr(
        _cwd: Path,
        *,
        _base_branch: str,
        _title: str,
        _body_file: Path,
        **_metadata: object,
    ) -> str:
        raise AssertionError("template PR body must not create a GitHub PR")

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.current_branch",
        lambda _cwd: "feature/123-add-openlibrary-ingestion-source",
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)
    monkeypatch.setattr("devxkit.agent.ops.github.create_pr", unexpected_create_pr)

    with pytest.raises(PrCreateError, match="PR body is not ready"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_aborts_when_summary_is_empty(monkeypatch, tmp_path: Path) -> None:
    run_dir = _prepared_run(tmp_path)
    (run_dir / "pr-body.md").write_text("## Summary\n\n", encoding="utf-8")

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.current_branch",
        lambda _cwd: "feature/123-add-openlibrary-ingestion-source",
    )
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: True)

    with pytest.raises(PrCreateError, match="summary section is empty"):
        create_pr_for_issue(tmp_path, 123)


def test_pr_create_reports_all_blockers_when_body_and_upstream_fail(
    monkeypatch, tmp_path: Path
) -> None:
    run_dir = _prepared_run(tmp_path)
    (run_dir / "pr-body.md").write_text("## Summary\n\n", encoding="utf-8")
    branch = "feature/123-add-openlibrary-ingestion-source"

    monkeypatch.setattr("devxkit.agent.ops.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.ops.github.current_branch", lambda _cwd: branch)
    monkeypatch.setattr(
        "devxkit.agent.ops.github.has_changes_against",
        lambda _cwd, _base: True,
    )
    monkeypatch.setattr("devxkit.agent.ops.github.branch_has_upstream", lambda _cwd: False)

    with pytest.raises(PrCreateError) as error:
        create_pr_for_issue(tmp_path, 123)

    message = str(error.value)
    assert "PR body is not ready" in message
    assert "summary section is empty" in message
    assert "branch has no upstream remote" in message
    assert f"git push -u origin {branch}" in message
