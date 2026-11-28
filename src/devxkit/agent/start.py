"""Start a prepared agent slice on the expected feature branch."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import github
from .config import AgentConfig, load_agent_config, target_branch_name
from .github import Issue
from .metadata import SliceMetadata, metadata_path, read_metadata
from .prepare import prepare_slice, slug_from_issue_title


class SliceStartError(RuntimeError):
    """Raised when a slice cannot be started safely."""


@dataclass(frozen=True, slots=True)
class GitState:
    current_branch: str
    working_tree_clean: bool
    has_tracked_changes: bool
    has_untracked_files: bool
    local_branches: frozenset[str]
    remote_branches: frozenset[str]


@dataclass(frozen=True, slots=True)
class SliceStartPlan:
    issue_number: int
    base_branch: str
    target_branch: str
    run_dir: Path
    would_prepare: bool
    current_branch: str
    working_tree_clean: bool
    target_branch_exists: bool
    target_branch_exists_on_remote: bool
    would_checkout_base: bool
    would_pull_ff_only: bool
    would_create_branch: bool
    would_create_tracking_branch: bool
    would_checkout_target: bool


def build_slice_start_plan(
    root: Path,
    issue_number: int,
    *,
    config: AgentConfig | None = None,
    git_state: GitState | None = None,
    metadata: SliceMetadata | None = None,
    issue: Issue | None = None,
) -> SliceStartPlan:
    """Compute a slice start plan without mutating Git or the filesystem."""
    effective = config or load_agent_config(root)
    run_dir = root / effective.runs_dir / str(issue_number)
    has_metadata = metadata_path(run_dir).is_file()
    state = git_state or inspect_git(root)

    if metadata is None and has_metadata:
        metadata = read_metadata(run_dir)

    would_prepare = not has_metadata
    if metadata is not None:
        base_branch = metadata.base_branch
        target_branch = metadata.target_branch
    else:
        if issue is None:
            raise SliceStartError(
                "slice metadata missing; fetch the open issue or run slice prepare first"
            )
        base_branch = effective.base_branch
        target_branch = target_branch_name(
            effective,
            issue_number,
            slug_from_issue_title(issue.title),
        )

    target_local = target_branch in state.local_branches
    target_remote = target_branch in state.remote_branches
    base_local = base_branch in state.local_branches
    base_remote = base_branch in state.remote_branches

    if not base_local and not base_remote:
        raise SliceStartError(f"base branch not found locally or on origin: {base_branch}")

    if target_local:
        would_checkout_base = False
        would_pull = False
        would_create = False
        would_track_remote = False
        would_checkout_target = state.current_branch != target_branch
    elif target_remote:
        # Remote-only feature: track origin/<feature>; do not recreate from base.
        would_checkout_base = False
        would_pull = False
        would_create = False
        would_track_remote = True
        would_checkout_target = True
    else:
        would_checkout_base = state.current_branch != base_branch
        would_pull = base_remote
        would_create = True
        would_track_remote = False
        would_checkout_target = True

    return SliceStartPlan(
        issue_number=issue_number,
        base_branch=base_branch,
        target_branch=target_branch,
        run_dir=run_dir,
        would_prepare=would_prepare,
        current_branch=state.current_branch,
        working_tree_clean=state.working_tree_clean,
        target_branch_exists=target_local,
        target_branch_exists_on_remote=target_remote,
        would_checkout_base=would_checkout_base,
        would_pull_ff_only=would_pull,
        would_create_branch=would_create,
        would_create_tracking_branch=would_track_remote,
        would_checkout_target=would_checkout_target,
    )


def start_slice(
    root: Path,
    issue_number: int,
    *,
    dry_run: bool = False,
    stash: bool = False,
) -> SliceStartPlan:
    """Prepare if needed and move the repo to the expected feature branch."""
    config = load_agent_config(root)
    run_dir = root / config.runs_dir / str(issue_number)
    has_metadata = metadata_path(run_dir).is_file()
    state = inspect_git(root)

    if not state.working_tree_clean:
        if stash and not dry_run:
            stash_working_tree(root, issue_number)
            state = inspect_git(root)
        if not state.working_tree_clean:
            raise SliceStartError(
                dirty_working_tree_message(
                    issue_number=issue_number,
                    has_tracked_changes=state.has_tracked_changes,
                    has_untracked_files=state.has_untracked_files,
                    stash_available=stash,
                )
            )

    issue: Issue | None = None
    metadata: SliceMetadata | None = None

    if has_metadata:
        metadata = read_metadata(run_dir)
    elif dry_run:
        issue = github.view_issue(root, issue_number)
    else:
        issue = github.view_issue(root, issue_number)
        prepared = prepare_slice(root, issue, config=config)
        metadata = prepared.metadata

    plan = build_slice_start_plan(
        root,
        issue_number,
        config=config,
        git_state=state,
        metadata=metadata,
        issue=issue,
    )

    if dry_run:
        return plan

    execute_slice_start_plan(root, plan)
    return plan


def execute_slice_start_plan(root: Path, plan: SliceStartPlan) -> None:
    """Apply Git operations for a previously validated slice start plan."""
    if plan.target_branch_exists:
        if plan.would_checkout_target:
            checkout_branch(root, plan.target_branch)
        return

    if plan.would_create_tracking_branch:
        create_tracking_branch(root, plan.target_branch)
        return

    if plan.would_checkout_base:
        ensure_local_branch(root, plan.base_branch)
        checkout_branch(root, plan.base_branch)

    if plan.would_pull_ff_only:
        pull_ff_only(root, plan.base_branch)

    if plan.would_create_branch:
        create_branch(root, plan.target_branch)


def inspect_git(root: Path) -> GitState:
    """Collect local Git state needed for slice start planning."""
    current = github.current_branch(root)
    status = github._run(["git", "status", "--porcelain"], cwd=root)
    has_tracked_changes, has_untracked_files = _parse_porcelain_status(status.stdout)
    local = _branch_names(
        github._run(
            ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads"],
            cwd=root,
        ).stdout
    )
    remote = _branch_names(
        github._run(
            ["git", "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"],
            cwd=root,
        ).stdout,
        remote=True,
    )
    return GitState(
        current_branch=current,
        working_tree_clean=not status.stdout.strip(),
        has_tracked_changes=has_tracked_changes,
        has_untracked_files=has_untracked_files,
        local_branches=frozenset(local),
        remote_branches=frozenset(remote),
    )


def stash_working_tree(root: Path, issue_number: int) -> None:
    """Stash tracked and untracked changes before slice start."""
    message = f"wip before devxkit slice {issue_number}"
    github._run(["git", "stash", "push", "-u", "-m", message], cwd=root)


def dirty_working_tree_message(
    *,
    issue_number: int,
    has_tracked_changes: bool,
    has_untracked_files: bool,
    stash_available: bool = False,
) -> str:
    """Return guidance when slice start requires a clean working tree."""
    lines = [
        "Working tree is not clean.",
        "",
        "`devxkit agent slice start` requires a clean tree before creating/switching branches.",
    ]
    if has_tracked_changes and has_untracked_files:
        lines.append("Your changes may include tracked modifications and untracked files.")
    elif has_untracked_files:
        lines.append("Your changes may include untracked files.")
    elif has_tracked_changes:
        lines.append("Your changes may include tracked modifications.")
    else:
        lines.append("Your working tree has uncommitted changes.")

    lines.extend(
        [
            "",
            "Recommended safe stash:",
            "",
            f'  git stash push -u -m "wip before devxkit slice {issue_number}"',
            f"  devxkit agent slice start {issue_number}",
            "  git stash pop",
            "",
            "Or pass --stash to run `git stash push -u` automatically.",
            "",
            "No changes were modified.",
        ]
    )
    if stash_available:
        lines.insert(-2, "Automatic stash did not leave a clean working tree.")
    return "\n".join(lines)


def checkout_branch(root: Path, branch: str) -> None:
    github._run(["git", "checkout", branch], cwd=root)


def ensure_local_branch(root: Path, branch: str) -> None:
    state = inspect_git(root)
    if branch in state.local_branches:
        return
    remote_ref = f"origin/{branch}"
    if branch not in state.remote_branches:
        raise SliceStartError(f"base branch not found locally or on origin: {branch}")
    github._run(["git", "checkout", "-b", branch, remote_ref], cwd=root)


def pull_ff_only(root: Path, branch: str) -> None:
    state = inspect_git(root)
    if branch not in state.remote_branches:
        return
    github._run(["git", "pull", "--ff-only", "origin", branch], cwd=root)


def create_branch(root: Path, branch: str) -> None:
    github._run(["git", "checkout", "-b", branch], cwd=root)


def create_tracking_branch(root: Path, branch: str) -> None:
    """Create a local branch that tracks an existing origin/<branch> tip."""
    remote_ref = f"origin/{branch}"
    github._run(["git", "checkout", "-b", branch, remote_ref], cwd=root)


def _parse_porcelain_status(output: str) -> tuple[bool, bool]:
    has_tracked_changes = False
    has_untracked_files = False
    for line in output.splitlines():
        if not line.strip():
            continue
        if line.startswith("??"):
            has_untracked_files = True
        else:
            has_tracked_changes = True
    return has_tracked_changes, has_untracked_files


def _branch_names(output: str, *, remote: bool = False) -> set[str]:
    names: set[str] = set()
    for raw_line in output.splitlines():
        name = raw_line.strip()
        if not name:
            continue
        if remote:
            if name.startswith("origin/"):
                name = name.removeprefix("origin/")
            if name == "HEAD" or "->" in name:
                continue
        names.add(name)
    return names
