from pathlib import Path

import pytest

from devxkit.agent.config import AgentConfig
from devxkit.agent.github import Issue
from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.start import (
    GitState,
    SliceStartError,
    _parse_porcelain_status,
    build_slice_start_plan,
    dirty_working_tree_message,
    execute_slice_start_plan,
    start_slice,
    stash_working_tree,
)
from tests.test_agent_handoff import HANDOFF


def _metadata(
    *,
    issue_number: int = 63,
    base_branch: str = "dev",
    target_branch: str = "feature/63-add-openlibrary-ingestion-source",
) -> SliceMetadata:
    return SliceMetadata(
        issue_number=issue_number,
        issue_title="Add OpenLibrary ingestion source",
        issue_url=f"https://example.test/{issue_number}",
        base_branch=base_branch,
        target_branch=target_branch,
        status="prepared",
        created_by="devxkit agent slice prepare",
    )


def _git_state(
    *,
    current_branch: str = "dev",
    working_tree_clean: bool = True,
    has_tracked_changes: bool | None = None,
    has_untracked_files: bool | None = None,
    local_branches: tuple[str, ...] = ("dev",),
    remote_branches: tuple[str, ...] = ("dev",),
) -> GitState:
    if has_tracked_changes is None:
        has_tracked_changes = not working_tree_clean
    if has_untracked_files is None:
        has_untracked_files = False
    return GitState(
        current_branch=current_branch,
        working_tree_clean=working_tree_clean,
        has_tracked_changes=has_tracked_changes,
        has_untracked_files=has_untracked_files,
        local_branches=frozenset(local_branches),
        remote_branches=frozenset(remote_branches),
    )


def _write_metadata(tmp_path: Path, metadata: SliceMetadata) -> Path:
    run_dir = tmp_path / ".agent-runs" / str(metadata.issue_number)
    run_dir.mkdir(parents=True)
    write_metadata(run_dir, metadata)
    return run_dir


def test_build_slice_start_plan_dry_run_without_metadata(tmp_path: Path) -> None:
    issue = Issue(
        63, "Add OpenLibrary ingestion source", "https://example.test/63", "OPEN", HANDOFF
    )
    config = AgentConfig(base_branch="dev", branch_prefix="feature")

    plan = build_slice_start_plan(
        tmp_path,
        63,
        config=config,
        git_state=_git_state(),
        issue=issue,
    )

    assert plan.would_prepare is True
    assert plan.base_branch == "dev"
    assert plan.target_branch == "feature/63-add-openlibrary-ingestion-source"
    assert plan.would_create_branch is True
    assert plan.would_create_tracking_branch is False
    assert plan.would_checkout_base is False
    assert plan.would_pull_ff_only is True


def test_build_slice_start_plan_with_existing_metadata(tmp_path: Path) -> None:
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)
    config = AgentConfig()

    plan = build_slice_start_plan(
        tmp_path,
        63,
        config=config,
        git_state=_git_state(current_branch="dev"),
        metadata=metadata,
    )

    assert plan.would_prepare is False
    assert plan.base_branch == "dev"
    assert plan.target_branch == metadata.target_branch
    assert plan.would_create_branch is True
    assert plan.would_create_tracking_branch is False


def test_build_slice_start_plan_existing_target_branch_checks_out_only(tmp_path: Path) -> None:
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)

    plan = build_slice_start_plan(
        tmp_path,
        63,
        git_state=_git_state(
            current_branch="dev",
            local_branches=("dev", metadata.target_branch),
        ),
        metadata=metadata,
    )

    assert plan.target_branch_exists is True
    assert plan.would_create_branch is False
    assert plan.would_create_tracking_branch is False
    assert plan.would_checkout_base is False
    assert plan.would_pull_ff_only is False
    assert plan.would_checkout_target is True


def test_build_slice_start_plan_remote_only_feature_tracks_origin(tmp_path: Path) -> None:
    """Reproduce prior gap: remote feature must not be recreated from base."""
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)

    plan = build_slice_start_plan(
        tmp_path,
        63,
        git_state=_git_state(
            current_branch="dev",
            local_branches=("dev",),
            remote_branches=("dev", metadata.target_branch),
        ),
        metadata=metadata,
    )

    assert plan.target_branch_exists is False
    assert plan.target_branch_exists_on_remote is True
    assert plan.would_create_tracking_branch is True
    assert plan.would_create_branch is False
    assert plan.would_checkout_base is False
    assert plan.would_pull_ff_only is False
    assert plan.would_checkout_target is True


def test_build_slice_start_plan_respects_configured_base_and_prefix(tmp_path: Path) -> None:
    issue = Issue(9, "Custom branch", "https://example.test/9", "OPEN", HANDOFF)
    config = AgentConfig(base_branch="main", branch_prefix="feat")

    plan = build_slice_start_plan(
        tmp_path,
        9,
        config=config,
        git_state=_git_state(
            current_branch="main", local_branches=("main",), remote_branches=("main",)
        ),
        issue=issue,
    )

    assert plan.base_branch == "main"
    assert plan.target_branch == "feat/9-custom-branch"


def test_build_slice_start_plan_missing_base_branch_raises(tmp_path: Path) -> None:
    metadata = _metadata(base_branch="missing")

    with pytest.raises(SliceStartError, match="base branch not found"):
        build_slice_start_plan(
            tmp_path,
            63,
            git_state=_git_state(local_branches=(), remote_branches=()),
            metadata=metadata,
        )


def test_start_slice_aborts_on_dirty_working_tree(tmp_path: Path, monkeypatch) -> None:
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)
    monkeypatch.setattr(
        "devxkit.agent.start.inspect_git",
        lambda _root: _git_state(
            working_tree_clean=False,
            has_tracked_changes=True,
            has_untracked_files=True,
        ),
    )

    with pytest.raises(SliceStartError, match="git stash push -u") as exc_info:
        start_slice(tmp_path, 63)

    assert "No changes were modified." in str(exc_info.value)
    assert "untracked files" in str(exc_info.value)


def test_dirty_working_tree_message_recommends_stash_u() -> None:
    message = dirty_working_tree_message(
        issue_number=63,
        has_tracked_changes=False,
        has_untracked_files=True,
    )

    assert 'git stash push -u -m "wip before devxkit slice 63"' in message
    assert "devxkit agent slice start 63" in message
    assert "git stash pop" in message
    assert "No changes were modified." in message


def test_parse_porcelain_status_detects_untracked() -> None:
    has_tracked, has_untracked = _parse_porcelain_status("?? tmp-untracked.txt\n M tracked.py\n")

    assert has_tracked is True
    assert has_untracked is True


def test_stash_working_tree_uses_u_flag(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args, *, cwd, allow_failure=False):
        _ = cwd, allow_failure
        calls.append(list(args))
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("devxkit.agent.start.github._run", fake_run)

    stash_working_tree(tmp_path, 63)

    assert calls == [["git", "stash", "push", "-u", "-m", "wip before devxkit slice 63"]]
    assert "clean" not in " ".join(calls[0])


def test_start_slice_with_stash_cleans_untracked_tree(tmp_path: Path, monkeypatch) -> None:
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)
    states = [
        _git_state(
            working_tree_clean=False,
            has_tracked_changes=False,
            has_untracked_files=True,
        ),
        _git_state(),
    ]
    calls: list[int] = []

    def fake_inspect(_root):
        return states.pop(0)

    monkeypatch.setattr("devxkit.agent.start.inspect_git", fake_inspect)
    monkeypatch.setattr(
        "devxkit.agent.start.stash_working_tree",
        lambda _root, issue: calls.append(issue),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.execute_slice_start_plan",
        lambda *_args, **_kwargs: None,
    )

    start_slice(tmp_path, 63, stash=True)

    assert calls == [63]


def test_start_slice_dry_run_does_not_prepare_or_touch_git(tmp_path: Path, monkeypatch) -> None:
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)
    monkeypatch.setattr("devxkit.agent.start.inspect_git", lambda _root: _git_state())
    monkeypatch.setattr(
        "devxkit.agent.start.execute_slice_start_plan",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not execute")),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.prepare_slice",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not prepare")),
    )

    plan = start_slice(tmp_path, 63, dry_run=True)

    assert plan.would_prepare is False
    assert plan.target_branch == metadata.target_branch


def test_start_slice_dry_run_without_metadata_fetches_issue_only(
    tmp_path: Path, monkeypatch
) -> None:
    issue = Issue(
        63, "Add OpenLibrary ingestion source", "https://example.test/63", "OPEN", HANDOFF
    )
    monkeypatch.setattr(
        "devxkit.agent.start.inspect_git",
        lambda _root: _git_state(
            current_branch="main",
            local_branches=("main",),
            remote_branches=("main",),
        ),
    )
    monkeypatch.setattr("devxkit.agent.start.github.view_issue", lambda _root, _number: issue)
    monkeypatch.setattr(
        "devxkit.agent.start.prepare_slice",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not prepare")),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.execute_slice_start_plan",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not execute")),
    )

    plan = start_slice(tmp_path, 63, dry_run=True)

    assert plan.would_prepare is True
    assert plan.base_branch == "main"
    assert plan.target_branch == "feature/63-add-openlibrary-ingestion-source"


def test_start_slice_prepares_when_metadata_missing(tmp_path: Path, monkeypatch) -> None:
    metadata = _metadata(base_branch="main")
    issue = Issue(63, metadata.issue_title, metadata.issue_url, "OPEN", HANDOFF)
    calls: list[str] = []

    monkeypatch.setattr(
        "devxkit.agent.start.inspect_git",
        lambda _root: _git_state(
            current_branch="main",
            local_branches=("main",),
            remote_branches=("main",),
        ),
    )
    monkeypatch.setattr("devxkit.agent.start.github.view_issue", lambda _root, _number: issue)

    def fake_prepare(_root, _issue, *, config=None):
        _ = config
        calls.append("prepare")
        run_dir = _write_metadata(tmp_path, metadata)
        from devxkit.agent.prepare import PreparedSlice

        return PreparedSlice(run_dir=run_dir, metadata=metadata, gitignore_warning=None)

    monkeypatch.setattr("devxkit.agent.start.prepare_slice", fake_prepare)
    monkeypatch.setattr(
        "devxkit.agent.start.execute_slice_start_plan",
        lambda _root, _plan: calls.append("execute"),
    )

    start_slice(tmp_path, 63)

    assert calls == ["prepare", "execute"]


def test_execute_slice_start_plan_creates_branch_from_base(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, str]] = []
    plan = build_slice_start_plan(
        tmp_path,
        63,
        git_state=_git_state(current_branch="dev"),
        metadata=_metadata(),
    )

    monkeypatch.setattr(
        "devxkit.agent.start.checkout_branch",
        lambda _root, branch: calls.append(("checkout", branch)),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.pull_ff_only",
        lambda _root, branch: calls.append(("pull", branch)),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.create_branch",
        lambda _root, branch: calls.append(("create", branch)),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.create_tracking_branch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not track")),
    )

    execute_slice_start_plan(tmp_path, plan)

    assert calls == [("pull", "dev"), ("create", "feature/63-add-openlibrary-ingestion-source")]


def test_execute_slice_start_plan_remote_only_tracks_origin(tmp_path: Path, monkeypatch) -> None:
    metadata = _metadata()
    plan = build_slice_start_plan(
        tmp_path,
        63,
        git_state=_git_state(
            current_branch="dev",
            local_branches=("dev",),
            remote_branches=("dev", metadata.target_branch),
        ),
        metadata=metadata,
    )
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr(
        "devxkit.agent.start.create_tracking_branch",
        lambda _root, branch: calls.append(("track", branch)),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.create_branch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("must not create from base")
        ),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.checkout_branch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not checkout base")),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.pull_ff_only",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not pull base")),
    )

    execute_slice_start_plan(tmp_path, plan)

    assert calls == [("track", metadata.target_branch)]


def test_create_tracking_branch_uses_origin_ref(tmp_path: Path, monkeypatch) -> None:
    from devxkit.agent.start import create_tracking_branch

    calls: list[list[str]] = []

    def fake_run(args, *, cwd, allow_failure=False):
        _ = cwd, allow_failure
        calls.append(list(args))
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("devxkit.agent.start.github._run", fake_run)

    create_tracking_branch(tmp_path, "feature/63-example")

    assert calls == [["git", "checkout", "-b", "feature/63-example", "origin/feature/63-example"]]
    assert "--force" not in " ".join(calls[0])
    assert "reset" not in " ".join(calls[0])
    assert "rebase" not in " ".join(calls[0])


def test_start_slice_remote_only_dry_run_does_not_mutate(tmp_path: Path, monkeypatch) -> None:
    metadata = _metadata()
    _write_metadata(tmp_path, metadata)
    monkeypatch.setattr(
        "devxkit.agent.start.inspect_git",
        lambda _root: _git_state(
            current_branch="dev",
            local_branches=("dev",),
            remote_branches=("dev", metadata.target_branch),
        ),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.execute_slice_start_plan",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not execute")),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.create_tracking_branch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not track")),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.create_branch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not create")),
    )

    plan = start_slice(tmp_path, 63, dry_run=True)

    assert plan.would_create_tracking_branch is True
    assert plan.would_create_branch is False
    assert plan.target_branch_exists_on_remote is True


def test_execute_slice_start_plan_existing_branch_only_checkout(
    tmp_path: Path, monkeypatch
) -> None:
    metadata = _metadata()
    plan = build_slice_start_plan(
        tmp_path,
        63,
        git_state=_git_state(
            current_branch="dev",
            local_branches=("dev", metadata.target_branch),
        ),
        metadata=metadata,
    )
    calls: list[str] = []

    monkeypatch.setattr(
        "devxkit.agent.start.checkout_branch",
        lambda _root, branch: calls.append(branch),
    )
    monkeypatch.setattr(
        "devxkit.agent.start.create_branch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not create")),
    )

    execute_slice_start_plan(tmp_path, plan)

    assert calls == [metadata.target_branch]
