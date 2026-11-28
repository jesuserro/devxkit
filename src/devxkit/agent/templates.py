"""Load and render versioned agent templates."""

from __future__ import annotations

from pathlib import Path

from .config import AgentConfig, load_agent_config
from .github import Issue
from .handoff import ParsedHandoff
from .metadata import SliceMetadata

_ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "templates"
DEFAULT_PR_BODY_TEMPLATE = _ASSETS_DIR / "pr-body.md"
DEFAULT_BUILDER_PROMPT_TEMPLATE = _ASSETS_DIR / "builder-prompt.md"
DEFAULT_OPS_PROMPT_TEMPLATE = _ASSETS_DIR / "ops-prompt.md"


class TemplateError(RuntimeError):
    """Raised when a configured or embedded template cannot be loaded or rendered."""


def render_pr_body(
    root: Path,
    issue_number: int,
    *,
    config: AgentConfig | None = None,
) -> str:
    """Render the PR body template for an issue using repo config or the embedded default."""
    effective = config or load_agent_config(root)
    template_path = resolve_pr_body_template_path(root, effective)
    return _render_template_file(template_path, "PR body", issue_number=issue_number)


def render_builder_prompt(
    root: Path,
    issue: Issue,
    handoff: ParsedHandoff,
    metadata: SliceMetadata,
    *,
    config: AgentConfig | None = None,
) -> str:
    """Render the builder prompt template using repo config or the embedded default."""
    effective = config or load_agent_config(root)
    template_path = resolve_builder_prompt_template_path(root, effective)
    return _render_template_file(
        template_path,
        "builder prompt",
        **_prompt_context(root, issue, handoff, metadata, effective),
    )


def render_ops_prompt(
    root: Path,
    issue: Issue,
    metadata: SliceMetadata,
    *,
    config: AgentConfig | None = None,
) -> str:
    """Render the ops prompt template using repo config or the embedded default."""
    effective = config or load_agent_config(root)
    template_path = resolve_ops_prompt_template_path(root, effective)
    return _render_template_file(
        template_path,
        "ops prompt",
        **_ops_prompt_context(root, issue, metadata, effective),
    )


def resolve_pr_body_template_path(root: Path, config: AgentConfig) -> Path:
    """Return the PR body template path from config or the embedded default."""
    return _resolve_template_path(
        root, config.pr_body_template, DEFAULT_PR_BODY_TEMPLATE, "PR body"
    )


def resolve_builder_prompt_template_path(root: Path, config: AgentConfig) -> Path:
    """Return the builder prompt template path from config or the embedded default."""
    return _resolve_template_path(
        root,
        config.builder_prompt_template,
        DEFAULT_BUILDER_PROMPT_TEMPLATE,
        "builder prompt",
    )


def resolve_ops_prompt_template_path(root: Path, config: AgentConfig) -> Path:
    """Return the ops prompt template path from config or the embedded default."""
    return _resolve_template_path(
        root,
        config.ops_prompt_template,
        DEFAULT_OPS_PROMPT_TEMPLATE,
        "ops prompt",
    )


def _resolve_template_path(
    root: Path,
    configured_path: str | None,
    default_path: Path,
    label: str,
) -> Path:
    if configured_path is None:
        return default_path
    path = (root / configured_path).resolve()
    if not path.is_file():
        raise TemplateError(f"{label} template not found: {configured_path}")
    return path


def _prompt_context(
    _root: Path,
    issue: Issue,
    handoff: ParsedHandoff,
    metadata: SliceMetadata,
    config: AgentConfig,
) -> dict[str, str]:
    issue_dir = f"{config.runs_dir}/{issue.number}"
    karpathy_dir = f"{issue_dir}/karpathy"
    return {
        "issue_number": str(issue.number),
        "issue_title": issue.title,
        "issue_url": issue.url,
        "base_branch": metadata.base_branch,
        "target_branch": metadata.target_branch,
        "technical_brief": handoff.technical_brief,
        "director_contract": handoff.director_contract,
        "implementer_handoff": handoff.implementer_handoff,
        "acceptance_criteria": handoff.acceptance_criteria,
        "stop_conditions": handoff.stop_conditions,
        "pr_body_path": f"{issue_dir}/pr-body.md",
        "implementation_report_path": f"{issue_dir}/implementation-report-template.md",
        "karpathy_spec_path": f"{karpathy_dir}/spec.md",
        "karpathy_context_pack_path": f"{karpathy_dir}/context-pack.md",
        "karpathy_critic_checklist_path": f"{karpathy_dir}/critic-checklist.md",
        "karpathy_governance_path": f"{karpathy_dir}/governance.md",
    }


def _ops_prompt_context(
    _root: Path,
    issue: Issue,
    metadata: SliceMetadata,
    config: AgentConfig,
) -> dict[str, str]:
    issue_dir = f"{config.runs_dir}/{issue.number}"
    karpathy_dir = f"{issue_dir}/karpathy"
    return {
        "issue_number": str(issue.number),
        "issue_title": issue.title,
        "issue_url": issue.url,
        "base_branch": metadata.base_branch,
        "target_branch": metadata.target_branch,
        "pr_body_path": f"{issue_dir}/pr-body.md",
        "karpathy_spec_path": f"{karpathy_dir}/spec.md",
        "karpathy_context_pack_path": f"{karpathy_dir}/context-pack.md",
        "karpathy_critic_checklist_path": f"{karpathy_dir}/critic-checklist.md",
        "karpathy_governance_path": f"{karpathy_dir}/governance.md",
    }


def _render_template_file(path: Path, label: str, **placeholders: object) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise TemplateError(f"unable to read {label} template: {path}") from error
    try:
        rendered = text.format(**placeholders)
    except KeyError as error:
        raise TemplateError(f"unknown placeholder in {label} template: {error}") from error
    except ValueError as error:
        raise TemplateError(f"invalid {label} template: {path}: {error}") from error
    if not rendered.endswith("\n"):
        rendered += "\n"
    return rendered
