"""Derived Karpathy-style artifacts for prepared agent slices."""

from __future__ import annotations

from pathlib import Path

from ..skills.models import SkillRecord
from .github import Issue
from .handoff import ParsedHandoff
from .metadata import SliceMetadata
from .slice_skills import render_required_skills_section

KARPATHY_DIR = "karpathy"
KARPATHY_ARTIFACTS = (
    "spec.md",
    "context-pack.md",
    "critic-checklist.md",
    "governance.md",
)


def write_karpathy_artifacts(
    run_dir: Path,
    *,
    issue: Issue,
    handoff: ParsedHandoff,
    metadata: SliceMetadata,
    runs_dir: str,
    skill_records: tuple[SkillRecord, ...] = (),
    project_root: Path | None = None,
) -> None:
    """Write deterministic derived SPEC/CRITIC/GOVERNANCE artifacts."""
    karpathy_dir = run_dir / KARPATHY_DIR
    karpathy_dir.mkdir(parents=True, exist_ok=True)
    issue_dir = f"{runs_dir}/{issue.number}"
    index = None
    dotfiles_root = None
    if project_root is not None:
        from ..skills.discovery import build_skills_index

        index = build_skills_index(project_root)
        dotfiles_root = index.paths.dotfiles_root
    payloads = {
        "spec.md": render_spec(handoff),
        "context-pack.md": render_context_pack(
            issue,
            metadata,
            issue_dir,
            skill_records=skill_records,
            project_root=project_root or Path.cwd(),
            dotfiles_root=dotfiles_root,
        ),
        "critic-checklist.md": render_critic_checklist(),
        "governance.md": render_governance(),
    }
    for filename in KARPATHY_ARTIFACTS:
        (karpathy_dir / filename).write_text(payloads[filename], encoding="utf-8")


def render_spec(handoff: ParsedHandoff) -> str:
    """Render a compact derived spec from the validated handoff sections."""
    return "\n".join(
        (
            "# SPEC",
            "",
            "## Objective",
            _summary_lines(handoff.technical_brief),
            "",
            "## Scope",
            _summary_lines(handoff.implementer_handoff),
            "",
            "## Out of scope",
            "- See `director-contract.md` and `stop-conditions.md` for explicit boundaries.",
            "",
            "## Acceptance criteria",
            _bullet_reference("acceptance-criteria.md"),
            "",
            "## Validation commands",
            "- Run focused tests for changed devxkit agent behavior.",
            "- Run `devxkit agent validate <issue>` before PR creation.",
            "- Wait for remote CI to pass before merge.",
            "",
            "## Stop conditions",
            _bullet_reference("stop-conditions.md"),
            "",
        )
    )


def render_context_pack(
    issue: Issue,
    metadata: SliceMetadata,
    issue_dir: str,
    *,
    skill_records: tuple[SkillRecord, ...] = (),
    project_root: Path,
    dotfiles_root: Path | None = None,
) -> str:
    """Render a compact local context pack without duplicating the whole handoff."""
    artifacts = (
        "builder-prompt.md",
        "ops-prompt.md",
        "pr-body.md",
        "metadata.toml",
        "issue.md",
        "director-contract.md",
        "implementer-handoff.md",
        "acceptance-criteria.md",
        "stop-conditions.md",
    )
    artifact_lines = "\n".join(f"- `{issue_dir}/{name}`" for name in artifacts)
    skills_section = render_required_skills_section(
        skill_records,
        project_root=project_root,
        dotfiles_root=dotfiles_root,
    )
    sections = [
        "# CONTEXT PACK",
        "",
        "## Issue",
        f"- Number: {issue.number}",
        f"- Title: {issue.title}",
        f"- URL: {issue.url}" if issue.url else "- URL: n/a",
        "",
        "## Target branch",
        metadata.target_branch,
        "",
        "## Base branch",
        metadata.base_branch,
        "",
        "## Existing run artifacts",
        artifact_lines,
        "",
        "## Relevant workflow commands",
        f"- `devxkit agent validate {issue.number}`",
        f"- `devxkit agent ops pr-create {issue.number} --dry-run`",
        f"- `devxkit agent ops pr-report {issue.number} --local-only --json`",
    ]
    if skills_section:
        sections.extend(["", skills_section.rstrip()])
    sections.extend(
        [
            "",
            "## Notes for implementer",
            "- Treat the handoff and `.project.toml` as the source of truth.",
            "- Use this pack as a routing map, not as a replacement for local artifacts.",
            "- Do not run real external backends unless the issue explicitly allows it.",
            "",
        ]
    )
    return "\n".join(sections)


def render_critic_checklist() -> str:
    return """# CRITIC CHECKLIST

## Scope control
- [ ] The implementation stays within issue scope.
- [ ] Out-of-scope items were not implemented.

## Tests
- [ ] Focused tests were added/updated.
- [ ] Validation commands pass.
- [ ] CI is green.

## Safety
- [ ] No secrets were committed.
- [ ] No backend real execution happened unless explicitly allowed.
- [ ] Costly backends were not used without confirmation.

## Docs
- [ ] User-facing docs were updated when behavior changed.

## PR readiness
- [ ] PR body is accurate.
- [ ] Scorecard is ready.
"""


def render_governance() -> str:
    return """# GOVERNANCE

## Always allowed
- Read files.
- Run read-only inspection commands.
- Run tests/validation commands.
- Create local reports inside `.agent-runs`.

## Ask/confirm first
- Real backend execution.
- API-key/costly backend usage.
- Push.
- PR creation.
- Merge.
- Any destructive cleanup.

## Never allowed
- Commit secrets.
- Print API keys.
- Auto-switch backends by default.
- Use Big Pickle for code/tests/docs changes.
- Merge with red CI.
- Deploy from `devxkit agent`.
"""


def _summary_lines(text: str, *, max_lines: int = 6) -> str:
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        if line.startswith(("-", "*")):
            lines.append(f"- {line.lstrip('-* ').strip()}")
        else:
            lines.append(f"- {line}")
        if len(lines) >= max_lines:
            break
    return "\n".join(lines) if lines else "- See source handoff artifacts."


def _bullet_reference(path: str) -> str:
    return f"- See `{path}` for the full derived section from the handoff."
