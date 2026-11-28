"""Offline fixture tests for read-only agent preflight / postflight."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.preflight import (
    PreflightError,
    build_postflight_report,
    build_preflight_report,
    render_preflight,
)
from devxkit.main import app

runner = CliRunner()
ISSUE = 93
FEATURE = "feature/93-agent-workflow-preflight"


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        text=True,
        capture_output=True,
    )
    return completed.stdout.strip()


def _repo(tmp_path: Path, *, branch: str = "main") -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test User")
    (root / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    (root / ".project.toml").write_text(
        '[devxkit.agent]\nbase_branch = "main"\nruns_dir = ".agent-runs"\n',
        encoding="utf-8",
    )
    (root / "README.md").write_text("baseline\n", encoding="utf-8")
    _git(root, "add", ".gitignore", ".project.toml", "README.md")
    _git(root, "commit", "-m", "baseline")
    if branch != "main":
        _git(root, "checkout", "-b", branch)
    return root


def _prepared_slice(root: Path) -> Path:
    run_dir = root / ".agent-runs" / str(ISSUE)
    run_dir.mkdir(parents=True)
    write_metadata(
        run_dir,
        SliceMetadata(
            issue_number=ISSUE,
            issue_title="Agent workflow preflight",
            issue_url=f"https://github.com/example/devxkit/issues/{ISSUE}",
            base_branch="main",
            target_branch=FEATURE,
            status="prepared",
            created_by="test",
        ),
    )
    (run_dir / "pr-body.md").write_text(
        "## Summary\n\nAdd preflight.\n\nCloses #93.\n",
        encoding="utf-8",
    )
    return run_dir


def test_preflight_reports_clean_feature_branch(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    report = build_preflight_report(root, local_only=True)

    assert report["schema_version"] == 1
    assert report["generator"] == "devxkit agent preflight"
    assert report["branch"] == FEATURE
    assert report["on_shared_base"] is False
    assert report["dirty"]["dirty"] is False
    assert report["worktree"]["is_primary"] is True
    assert report["mutation_policy"]["ok_for_isolated_agent_work"] is True
    assert report["mutation_policy"]["refuse_shared_base_mutation"] is False
    assert report["open_pr"]["status"] == "skipped"
    assert len(report["worktrees"]) == 1
    assert report["worktrees"][0]["branch"] == FEATURE


def test_preflight_refuses_shared_main_primary_worktree(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch="main")
    report = build_preflight_report(root, local_only=True)

    assert report["on_shared_base"] is True
    assert report["mutation_policy"]["ok_for_isolated_agent_work"] is False
    assert report["mutation_policy"]["refuse_shared_base_mutation"] is True
    assert "REFUSE mutations on shared main" in report["mutation_policy"]["guidance"]
    human = render_preflight(report)
    assert "OK for isolated agent work: no" in human


def test_preflight_reports_dirty_and_linked_worktree(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch="main")
    linked = tmp_path / "linked"
    _git(root, "worktree", "add", "-b", FEATURE, str(linked))
    (linked / "dirty.txt").write_text("change\n", encoding="utf-8")

    report = build_preflight_report(linked, local_only=True)

    assert report["branch"] == FEATURE
    assert report["dirty"]["dirty"] is True
    assert report["dirty"]["untracked_files"] >= 1
    assert report["worktree"]["is_linked"] is True
    assert report["worktree"]["is_primary"] is False
    assert report["mutation_policy"]["ok_for_isolated_agent_work"] is True
    paths = {item["path"] for item in report["worktrees"]}
    assert str(root.resolve()) in paths or any(Path(p).resolve() == root.resolve() for p in paths)
    assert any(Path(p).resolve() == linked.resolve() for p in paths)


def test_preflight_upstream_without_tracking(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    report = build_preflight_report(root, local_only=True)
    assert report["upstream"]["name"] is None


def test_preflight_soft_degrades_when_gh_unavailable(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch=FEATURE)

    def boom(_cwd: Path, _branch: str) -> int | None:
        raise __import__("devxkit.agent.github", fromlist=["GitHubCliError"]).GitHubCliError(
            "gh auth failed"
        )

    from devxkit.agent.preflight import PreflightDeps

    report = build_preflight_report(
        root,
        local_only=False,
        deps=PreflightDeps(find_open_pr=boom),
    )
    assert report["open_pr"]["status"] == "unavailable"
    assert "gh auth failed" in report["open_pr"]["detail"]


def test_preflight_open_pr_found(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    from devxkit.agent.preflight import PreflightDeps

    report = build_preflight_report(
        root,
        local_only=False,
        deps=PreflightDeps(
            find_open_pr=lambda _cwd, _branch: 42,
            view_pr=lambda _cwd, number: {
                "number": number,
                "url": "https://example.test/pr/42",
                "state": "OPEN",
                "isDraft": True,
                "headRefOid": "a" * 40,
            },
        ),
    )
    assert report["open_pr"]["status"] == "found"
    assert report["open_pr"]["number"] == 42
    assert report["open_pr"]["is_draft"] is True


def test_preflight_errors_outside_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(PreflightError, match="not inside a Git repository"):
        build_preflight_report(tmp_path, local_only=True)


def test_postflight_summarizes_head_and_existing_gates(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    run_dir = _prepared_slice(root)
    head = _git(root, "rev-parse", "HEAD")
    (run_dir / "validation-evidence.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "issue_number": ISSUE,
                "base_head": head,
                "passed": True,
                "commands": [{"command": "test", "exit_code": 0, "passed": True}],
            }
        ),
        encoding="utf-8",
    )

    report = build_postflight_report(root, ISSUE, local_only=True)

    assert report["generator"] == "devxkit agent postflight"
    assert report["workspace"]["head"] == head
    assert report["workspace"]["branch"] == FEATURE
    assert report["slice"]["metadata_present"] is True
    assert report["validation_gates"]["evidence_present"] is True
    assert report["validation_gates"]["passed"] is True
    assert report["scorecard"] is not None
    assert report["scorecard"]["overall"] == "local_only"
    assert any("does not re-run validation" in note for note in report["notes"])


def test_postflight_soft_missing_metadata(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    report = build_postflight_report(root, ISSUE, local_only=True)
    assert report["slice"]["metadata_present"] is False
    assert report["validation_gates"]["evidence_present"] is False
    assert report["warnings"]


def test_cli_preflight_json_local_only(tmp_path: Path, monkeypatch) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    monkeypatch.chdir(root)
    result = runner.invoke(app, ["agent", "preflight", "--local-only", "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["branch"] == FEATURE
    assert payload["open_pr"]["status"] == "skipped"
    assert payload["effects"] == ["READ_ONLY"]


def test_cli_postflight_json_local_only(tmp_path: Path, monkeypatch) -> None:
    root = _repo(tmp_path, branch=FEATURE)
    _prepared_slice(root)
    monkeypatch.chdir(root)
    result = runner.invoke(app, ["agent", "postflight", str(ISSUE), "--local-only", "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["issue_number"] == ISSUE
    assert payload["workspace"]["branch"] == FEATURE


def test_cli_preflight_help() -> None:
    result = runner.invoke(app, ["agent", "preflight", "--help"])
    # Typer/Rich can elide options in narrow CI terminals. The runnable
    # --local-only/--json contract is asserted in dedicated CLI tests above.
    assert result.exit_code == 0
    assert "preflight" in result.stdout.lower()


def test_preflight_does_not_mutate_git(tmp_path: Path) -> None:
    root = _repo(tmp_path, branch="main")
    before = _git(root, "status", "--porcelain")
    head_before = _git(root, "rev-parse", "HEAD")
    build_preflight_report(root, local_only=True)
    assert _git(root, "status", "--porcelain") == before
    assert _git(root, "rev-parse", "HEAD") == head_before
    assert _git(root, "branch", "--show-current") == "main"
