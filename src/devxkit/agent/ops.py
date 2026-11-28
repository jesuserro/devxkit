"""Operational commands for prepared agent slices."""

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import github
from .config import load_agent_config
from .metadata import SliceMetadata, read_metadata
from .pr_body import PrBodyStatus, analyze_pr_body, effective_pr_body


class PrCreateError(RuntimeError):
    """Raised when a PR cannot be created safely."""


@dataclass(frozen=True)
class PrCreatePlan:
    root: Path
    issue_number: int
    title: str
    base_branch: str
    current_branch: str
    body_file: Path
    effective_body: str
    body_status: PrBodyStatus
    can_create_pr: bool
    branch_pushed: bool = True
    push_command: str = ""
    create_pr_blockers: tuple[str, ...] = ()


def build_pr_create_plan(cwd: Path, issue_number: int) -> PrCreatePlan:
    """Validate local state and compute the effective PR payload without mutating files."""
    root = github.git_root(cwd)
    config = load_agent_config(root)
    run_dir = root / config.runs_dir / str(issue_number)
    metadata = read_metadata(run_dir)
    if metadata.issue_number != issue_number:
        raise PrCreateError("metadata issue_number does not match requested issue")

    body_file = run_dir / "pr-body.md"
    if not body_file.is_file():
        raise PrCreateError(f"PR body not found: {body_file}")

    branch = github.current_branch(root)
    if branch == metadata.base_branch:
        raise PrCreateError(f"refusing to create PR from base branch {metadata.base_branch}")
    issue_pattern = re.compile(rf"(^|[^0-9]){issue_number}([^0-9]|$)")
    if issue_pattern.search(branch) is None:
        raise PrCreateError(
            f"current branch '{branch}' does not appear associated with issue #{issue_number}"
        )
    if not github.has_changes_against(root, metadata.base_branch):
        raise PrCreateError(f"no commits or changes found against {metadata.base_branch}")

    body = body_file.read_text(encoding="utf-8")
    body_status = analyze_pr_body(body, issue_number, root=root)
    branch_pushed = github.branch_has_upstream(root)
    push_command = f"git push -u origin {branch}"
    create_pr_blockers = _pr_create_blockers(
        body_status=body_status,
        branch_pushed=branch_pushed,
    )
    return PrCreatePlan(
        root=root,
        issue_number=issue_number,
        title=_pr_title(metadata),
        base_branch=metadata.base_branch,
        current_branch=branch,
        body_file=body_file,
        effective_body=effective_pr_body(body, issue_number),
        body_status=body_status,
        can_create_pr=not create_pr_blockers,
        branch_pushed=branch_pushed,
        push_command=push_command,
        create_pr_blockers=create_pr_blockers,
    )


def create_pr_for_issue(cwd: Path, issue_number: int) -> str:
    """Create or safely update the Draft PR for a prepared issue."""
    plan = build_pr_create_plan(cwd, issue_number)
    _validate_pr_create_ready(plan)
    config = load_agent_config(plan.root)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as handle:
        handle.write(plan.effective_body)
        body_path = Path(handle.name)
    try:
        existing_pr = github.find_open_pr_for_branch(plan.root, plan.current_branch)
        if existing_pr is not None:
            identity = github.view_pr_publication(plan.root, existing_pr)
            if identity.get("state") != "OPEN":
                raise PrCreateError(f"existing PR #{existing_pr} is no longer open")
            if identity.get("isDraft") is not True:
                raise PrCreateError(
                    f"existing PR #{existing_pr} is already non-draft; refusing to mutate "
                    "human Ready-for-Review state"
                )
            if identity.get("headRefName") != plan.current_branch:
                raise PrCreateError(
                    f"existing PR #{existing_pr} head branch does not match {plan.current_branch!r}"
                )
            if identity.get("baseRefName") != plan.base_branch:
                raise PrCreateError(
                    f"existing PR #{existing_pr} base branch does not match {plan.base_branch!r}"
                )
            return github.update_pr(
                plan.root,
                pr_number=existing_pr,
                title=plan.title,
                body_file=body_path,
            )
        return github.create_pr(
            plan.root,
            base_branch=plan.base_branch,
            title=plan.title,
            body_file=body_path,
            assignees=config.github_pr.assignees,
            labels=config.github_pr.labels,
            milestone=config.github_pr.milestone,
            label_catalog=config.github_labels.catalog,
            create_missing_labels=config.github_labels.create_missing,
            project=config.github_project,
        )
    finally:
        body_path.unlink(missing_ok=True)


def _pr_title(metadata: SliceMetadata) -> str:
    return f"#{metadata.issue_number} {metadata.issue_title}"


def _pr_create_blockers(
    *,
    body_status: PrBodyStatus,
    branch_pushed: bool,
) -> tuple[str, ...]:
    blockers: list[str] = []
    if not body_status.ready:
        blockers.append("PR body is not ready for creation; fill pr-body.md before creating PR")
        blockers.extend(body_status.issues)
    if not branch_pushed:
        blockers.append("branch has no upstream remote")
    return tuple(blockers)


def _validate_pr_create_ready(plan: PrCreatePlan) -> None:
    if plan.can_create_pr:
        return
    issues = "\n".join(f"- {issue}" for issue in plan.create_pr_blockers)
    message = f"PR cannot be created yet:\n{issues}"
    if not plan.branch_pushed:
        message = f"{message}\n\nPush command:\n{plan.push_command}"
    raise PrCreateError(message)
