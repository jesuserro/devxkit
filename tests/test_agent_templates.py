from pathlib import Path

import pytest

from devxkit.agent.config import AgentConfig
from devxkit.agent.github import Issue
from devxkit.agent.handoff import parse_handoff
from devxkit.agent.metadata import SliceMetadata
from devxkit.agent.pr_body import analyze_pr_body
from devxkit.agent.templates import (
    DEFAULT_BUILDER_PROMPT_TEMPLATE,
    DEFAULT_OPS_PROMPT_TEMPLATE,
    DEFAULT_PR_BODY_TEMPLATE,
    TemplateError,
    render_builder_prompt,
    render_ops_prompt,
    render_pr_body,
    resolve_pr_body_template_path,
)
from tests.test_agent_handoff import HANDOFF

GOLDEN_DEFAULT_PR_BODY_123 = """## Summary

Closes #123.

## Implementation Report

### Changes
-

### Database / Liquibase
-

### Tests
-

### Fixtures / Seeds
-

### Validation
```bash
# commands run
```

### Risks
-

### Deviations from Director Contract
-
"""


def _sample_issue() -> Issue:
    return Issue(
        number=123,
        title="Add OpenLibrary ingestion source",
        url="https://example.test/123",
        state="OPEN",
        body=HANDOFF,
    )


def _sample_metadata() -> SliceMetadata:
    return SliceMetadata(
        issue_number=123,
        issue_title="Add OpenLibrary ingestion source",
        issue_url="https://example.test/123",
        base_branch="dev",
        target_branch="feature/123-add-openlibrary-ingestion-source",
        status="prepared",
        created_by="devxkit agent slice prepare",
    )


def test_default_embedded_pr_body_matches_legacy_golden(tmp_path: Path) -> None:
    rendered = render_pr_body(tmp_path, 123)
    assert rendered == GOLDEN_DEFAULT_PR_BODY_123


def test_default_embedded_template_file_exists() -> None:
    assert DEFAULT_PR_BODY_TEMPLATE.is_file()


def test_default_embedded_builder_and_ops_templates_exist() -> None:
    assert DEFAULT_BUILDER_PROMPT_TEMPLATE.is_file()
    assert DEFAULT_OPS_PROMPT_TEMPLATE.is_file()


def test_render_pr_body_uses_configured_template(tmp_path: Path) -> None:
    custom_dir = tmp_path / "templates"
    custom_dir.mkdir()
    custom_path = custom_dir / "pr-body.md"
    custom_path.write_text(
        "## Summary\n\nCustom template for #{issue_number}.\n\n### Changes\n-\n",
        encoding="utf-8",
    )
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.templates]\npr_body = "templates/pr-body.md"\n',
        encoding="utf-8",
    )

    rendered = render_pr_body(tmp_path, 57)

    assert rendered == "## Summary\n\nCustom template for #57.\n\n### Changes\n-\n"
    assert (
        resolve_pr_body_template_path(
            tmp_path, AgentConfig(pr_body_template="templates/pr-body.md")
        )
        == custom_path.resolve()
    )


def test_render_pr_body_missing_configured_template_raises(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.templates]\npr_body = "missing/pr-body.md"\n',
        encoding="utf-8",
    )

    with pytest.raises(TemplateError, match="PR body template not found"):
        render_pr_body(tmp_path, 1)


def test_render_pr_body_unknown_placeholder_raises(tmp_path: Path) -> None:
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    (template_dir / "pr-body.md").write_text("Hello {unknown}\n", encoding="utf-8")
    config = AgentConfig(pr_body_template="templates/pr-body.md")

    with pytest.raises(TemplateError, match="unknown placeholder"):
        render_pr_body(tmp_path, 1, config=config)


def test_default_builder_prompt_contains_critical_blocks(tmp_path: Path) -> None:
    prompt = render_builder_prompt(
        tmp_path,
        _sample_issue(),
        parse_handoff(HANDOFF),
        _sample_metadata(),
    )

    assert "# Builder Prompt — Issue #123" in prompt
    assert "Base branch: dev" in prompt
    assert "Expected branch: feature/123-add-openlibrary-ingestion-source" in prompt
    assert "## Hard Rules" in prompt
    assert "Do not merge or deploy." in prompt
    assert "## Director Contract" in prompt
    assert "One vertical slice" in prompt
    assert "## Implementer Handoff" in prompt
    assert "## Acceptance Criteria" in prompt
    assert "## Stop Conditions" in prompt
    assert "## Additional Karpathy Artifacts" in prompt
    assert ".agent-runs/123/karpathy/context-pack.md" in prompt
    assert ".agent-runs/123/karpathy/critic-checklist.md" in prompt
    assert "## Required Output" in prompt
    assert "devxkit agent validate 123" in prompt
    assert "one final" in prompt
    assert "--request-closure" not in prompt


def test_default_ops_prompt_contains_critical_blocks(tmp_path: Path) -> None:
    prompt = render_ops_prompt(tmp_path, _sample_issue(), _sample_metadata())

    assert "# Ops Prompt — Issue #123" in prompt
    assert "## Allowed" in prompt
    assert "devxkit agent ops pr-create 123" in prompt
    assert "## Not Allowed" in prompt
    assert "Do not edit code." in prompt
    assert "Do not merge." in prompt
    assert "Base branch: dev" in prompt
    assert "Expected branch: feature/123-add-openlibrary-ingestion-source" in prompt
    assert ".agent-runs/123/karpathy/spec.md" in prompt
    assert ".agent-runs/123/karpathy/governance.md" in prompt


def test_render_builder_prompt_uses_configured_template(tmp_path: Path) -> None:
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    (template_dir / "builder-prompt.md").write_text(
        "Custom builder for #{issue_number}: {director_contract}\n",
        encoding="utf-8",
    )
    config = AgentConfig(builder_prompt_template="templates/builder-prompt.md")

    prompt = render_builder_prompt(
        tmp_path,
        _sample_issue(),
        parse_handoff(HANDOFF),
        _sample_metadata(),
        config=config,
    )

    assert prompt.startswith("Custom builder for #123:")
    assert "One vertical slice" in prompt


def test_render_ops_prompt_uses_configured_template(tmp_path: Path) -> None:
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    (template_dir / "ops-prompt.md").write_text(
        "Ops for #{issue_number} at {pr_body_path}\n",
        encoding="utf-8",
    )
    config = AgentConfig(ops_prompt_template="templates/ops-prompt.md")

    prompt = render_ops_prompt(tmp_path, _sample_issue(), _sample_metadata(), config=config)

    assert prompt == "Ops for #123 at .agent-runs/123/pr-body.md\n"


def test_render_builder_prompt_missing_template_raises(tmp_path: Path) -> None:
    config = AgentConfig(builder_prompt_template="missing/builder-prompt.md")
    with pytest.raises(TemplateError, match="builder prompt template not found"):
        render_builder_prompt(
            tmp_path,
            _sample_issue(),
            parse_handoff(HANDOFF),
            _sample_metadata(),
            config=config,
        )


def test_render_ops_prompt_unknown_placeholder_raises(tmp_path: Path) -> None:
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    (template_dir / "ops-prompt.md").write_text("Missing {unknown}\n", encoding="utf-8")
    config = AgentConfig(ops_prompt_template="templates/ops-prompt.md")

    with pytest.raises(TemplateError, match="unknown placeholder"):
        render_ops_prompt(tmp_path, _sample_issue(), _sample_metadata(), config=config)


def test_analyze_pr_body_detects_unfilled_default_template(tmp_path: Path) -> None:
    body = render_pr_body(tmp_path, 123)

    status = analyze_pr_body(body, 123, root=tmp_path)

    assert not status.ready
    assert any("template" in issue for issue in status.issues)


def test_analyze_pr_body_detects_unfilled_custom_template(tmp_path: Path) -> None:
    template_dir = tmp_path / "templates"
    template_dir.mkdir()
    (template_dir / "pr-body.md").write_text(
        "## Summary\n\nCloses #{issue_number}.\n\n### Notes\n-\n",
        encoding="utf-8",
    )
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.templates]\npr_body = "templates/pr-body.md"\n',
        encoding="utf-8",
    )
    body = render_pr_body(tmp_path, 99)

    status = analyze_pr_body(body, 99, root=tmp_path)

    assert not status.ready
    assert any("template" in issue for issue in status.issues)
