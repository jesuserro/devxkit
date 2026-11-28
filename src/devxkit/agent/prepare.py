"""Generate local runtime artifacts for an agent slice."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .config import (
    DEFAULT_BASE_BRANCH,
    DEFAULT_RUNS_DIR,
    AgentConfig,
    load_agent_config,
    target_branch_name,
)
from .github import Issue
from .handoff import parse_handoff
from .karpathy import write_karpathy_artifacts
from .metadata import SliceMetadata, write_metadata
from .pr_body import write_pr_body_file
from .slice_skills import (
    load_project_enabled_skills,
    merge_required_skills,
    resolve_required_skills,
)
from .templates import render_builder_prompt, render_ops_prompt, render_pr_body

# Backward-compatible aliases for tests and imports.
BASE_BRANCH = DEFAULT_BASE_BRANCH
RUNS_DIR = DEFAULT_RUNS_DIR


@dataclass(frozen=True)
class PreparedSlice:
    run_dir: Path
    metadata: SliceMetadata
    gitignore_warning: str | None
    pr_body_message: str | None = None


def prepare_slice(
    root: Path,
    issue: Issue,
    *,
    config: AgentConfig | None = None,
    required_skills: tuple[str, ...] | None = None,
    force_pr_body: bool = False,
) -> PreparedSlice:
    """Write the local runtime artifacts for a validated issue."""
    if issue.state.upper() != "OPEN":
        raise ValueError(f"issue #{issue.number} is not open")
    effective = config or load_agent_config(root)
    handoff = parse_handoff(issue.body, title=issue.title)
    project_enabled = load_project_enabled_skills(root)
    merged_skills = merge_required_skills(
        project_enabled,
        handoff.required_skills,
        required_skills or (),
    )
    skill_records = resolve_required_skills(root, merged_skills)
    run_dir = root / effective.runs_dir / str(issue.number)
    run_dir.mkdir(parents=True, exist_ok=True)

    target_branch = target_branch_name(effective, issue.number, _slug(issue.title))
    metadata = SliceMetadata(
        issue_number=issue.number,
        issue_title=issue.title,
        issue_url=issue.url,
        base_branch=effective.base_branch,
        target_branch=target_branch,
        status="prepared",
        created_by="devxkit agent slice prepare",
        required_skills=merged_skills,
    )

    (run_dir / "issue.json").write_text(_issue_json(issue), encoding="utf-8")
    (run_dir / "issue.md").write_text(issue.body.rstrip() + "\n", encoding="utf-8")
    (run_dir / "director-contract.md").write_text(
        handoff.director_contract.rstrip() + "\n", encoding="utf-8"
    )
    (run_dir / "implementer-handoff.md").write_text(
        handoff.implementer_handoff.rstrip() + "\n", encoding="utf-8"
    )
    (run_dir / "acceptance-criteria.md").write_text(
        handoff.acceptance_criteria.rstrip() + "\n", encoding="utf-8"
    )
    (run_dir / "stop-conditions.md").write_text(
        handoff.stop_conditions.rstrip() + "\n", encoding="utf-8"
    )
    (run_dir / "builder-prompt.md").write_text(
        render_builder_prompt(root, issue, handoff, metadata, config=effective),
        encoding="utf-8",
    )
    (run_dir / "ops-prompt.md").write_text(
        render_ops_prompt(root, issue, metadata, config=effective),
        encoding="utf-8",
    )
    pr_body_result = write_pr_body_file(
        run_dir / "pr-body.md",
        render_pr_body(root, issue.number, config=effective),
        force=force_pr_body,
    )
    (run_dir / "implementation-report-template.md").write_text(
        render_implementation_report_template(), encoding="utf-8"
    )
    write_metadata(run_dir, metadata)
    write_karpathy_artifacts(
        run_dir,
        issue=issue,
        handoff=handoff,
        metadata=metadata,
        runs_dir=effective.runs_dir,
        skill_records=skill_records,
        project_root=root,
    )

    warning = None
    if not _agent_runs_gitignored(root, effective.runs_dir):
        warning = f"{effective.runs_dir}/ is not listed in .gitignore"
    return PreparedSlice(
        run_dir=run_dir,
        metadata=metadata,
        gitignore_warning=warning,
        pr_body_message=pr_body_result.message,
    )


def render_implementation_report_template() -> str:
    return """# Implementation Report

## Changes
-

## Tests
-

## Validation
-

## Risks
-

## Deviations
-
"""


def _issue_json(issue: Issue) -> str:
    payload = {
        "number": issue.number,
        "title": issue.title,
        "url": issue.url,
        "state": issue.state,
        "body": issue.body,
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def slug_from_issue_title(title: str) -> str:
    """Build a branch slug from an issue title."""
    return _slug(title)


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:60].strip("-") or "slice"


def _agent_runs_gitignored(root: Path, runs_dir: str) -> bool:
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return False
    content = gitignore.read_text(encoding="utf-8", errors="replace")
    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip().rstrip("/")
        if line in {runs_dir, f"/{runs_dir}"}:
            return True
    return False
