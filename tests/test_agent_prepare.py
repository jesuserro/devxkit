from pathlib import Path

from devxkit.agent.github import Issue
from devxkit.agent.prepare import prepare_slice
from tests.test_agent_handoff import HANDOFF


def test_prepare_generates_expected_agent_run_artifacts(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        number=123,
        title="Add OpenLibrary ingestion source",
        url="https://github.com/example/repo/issues/123",
        state="OPEN",
        body=HANDOFF,
    )

    prepared = prepare_slice(tmp_path, issue)

    assert prepared.run_dir == tmp_path / ".agent-runs" / "123"
    expected = {
        "issue.json",
        "issue.md",
        "director-contract.md",
        "implementer-handoff.md",
        "acceptance-criteria.md",
        "stop-conditions.md",
        "builder-prompt.md",
        "ops-prompt.md",
        "pr-body.md",
        "implementation-report-template.md",
        "metadata.toml",
        "karpathy",
    }
    assert {path.name for path in prepared.run_dir.iterdir()} == expected
    assert prepared.metadata.target_branch == "feature/123-add-openlibrary-ingestion-source"
    assert prepared.gitignore_warning is None

    karpathy_dir = prepared.run_dir / "karpathy"
    assert {path.name for path in karpathy_dir.iterdir()} == {
        "spec.md",
        "context-pack.md",
        "critic-checklist.md",
        "governance.md",
    }


def test_builder_prompt_and_pr_body_are_compact_and_link_issue(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        123,
        "Add OpenLibrary ingestion source",
        "https://example.test/123",
        "OPEN",
        HANDOFF,
    )

    prepared = prepare_slice(tmp_path, issue)

    builder_prompt = (prepared.run_dir / "builder-prompt.md").read_text(encoding="utf-8")
    ops_prompt = (prepared.run_dir / "ops-prompt.md").read_text(encoding="utf-8")
    pr_body = (prepared.run_dir / "pr-body.md").read_text(encoding="utf-8")
    assert "Expected branch: feature/123-add-openlibrary-ingestion-source" in builder_prompt
    assert "## Director Contract" in builder_prompt
    assert "Do not merge or deploy." in builder_prompt
    assert ".agent-runs/123/karpathy/context-pack.md" in builder_prompt
    assert ".agent-runs/123/karpathy/critic-checklist.md" in builder_prompt
    assert "devxkit agent ops pr-create 123" in ops_prompt
    assert "Do not edit code." in ops_prompt
    assert ".agent-runs/123/karpathy/spec.md" in ops_prompt
    assert "Closes #123." in pr_body


def test_prepare_generates_karpathy_artifacts_from_existing_handoff(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        123,
        "Add OpenLibrary ingestion source",
        "https://example.test/123",
        "OPEN",
        HANDOFF,
    )

    prepared = prepare_slice(tmp_path, issue)
    karpathy_dir = prepared.run_dir / "karpathy"

    spec = (karpathy_dir / "spec.md").read_text(encoding="utf-8")
    context_pack = (karpathy_dir / "context-pack.md").read_text(encoding="utf-8")
    critic = (karpathy_dir / "critic-checklist.md").read_text(encoding="utf-8")
    governance = (karpathy_dir / "governance.md").read_text(encoding="utf-8")

    assert spec.startswith("# SPEC\n")
    assert "## Objective" in spec
    assert "## Scope" in spec
    assert "## Acceptance criteria" in spec
    assert "## Validation commands" in spec
    assert "## Stop conditions" in spec
    assert "`acceptance-criteria.md`" in spec

    assert context_pack.startswith("# CONTEXT PACK\n")
    assert "- Number: 123" in context_pack
    assert "- Title: Add OpenLibrary ingestion source" in context_pack
    assert "feature/123-add-openlibrary-ingestion-source" in context_pack
    assert "`.agent-runs/123/builder-prompt.md`" in context_pack
    assert "`.agent-runs/123/acceptance-criteria.md`" in context_pack

    assert critic.startswith("# CRITIC CHECKLIST\n")
    for heading in ("## Scope control", "## Tests", "## Safety", "## Docs", "## PR readiness"):
        assert heading in critic
    assert "- [ ] The implementation stays within issue scope." in critic

    assert governance.startswith("# GOVERNANCE\n")
    assert "## Always allowed" in governance
    assert "## Ask/confirm first" in governance
    assert "## Never allowed" in governance
    assert "Real backend execution" in governance


def test_prepare_karpathy_generation_is_deterministic(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        123,
        "Add OpenLibrary ingestion source",
        "https://example.test/123",
        "OPEN",
        HANDOFF,
    )

    first = prepare_slice(tmp_path, issue)
    first_payloads = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted((first.run_dir / "karpathy").iterdir())
    }
    second = prepare_slice(tmp_path, issue)
    second_payloads = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted((second.run_dir / "karpathy").iterdir())
    }

    assert second_payloads == first_payloads


def test_prepare_only_writes_agent_run_directory(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('keep')\n", encoding="utf-8")
    issue = Issue(
        123,
        "Add OpenLibrary ingestion source",
        "https://example.test/123",
        "OPEN",
        HANDOFF,
    )

    prepare_slice(tmp_path, issue)

    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "print('keep')\n"
    assert not (tmp_path / ".git" / "refs" / "heads").exists()


def test_prepare_preserves_edited_pr_body(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        123,
        "Add OpenLibrary ingestion source",
        "https://example.test/123",
        "OPEN",
        HANDOFF,
    )
    edited = "## Summary\n\nHAND EDITED BODY — MUST SURVIVE PREPARE\n"

    prepare_slice(tmp_path, issue)
    pr_body_path = tmp_path / ".agent-runs" / "123" / "pr-body.md"
    pr_body_path.write_text(edited, encoding="utf-8")

    prepared = prepare_slice(tmp_path, issue)

    assert pr_body_path.read_text(encoding="utf-8") == edited
    assert prepared.pr_body_message is not None
    assert "preserving it" in prepared.pr_body_message
    assert "--force-pr-body" in prepared.pr_body_message


def test_prepare_force_pr_body_overwrites_edited(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        123,
        "Add OpenLibrary ingestion source",
        "https://example.test/123",
        "OPEN",
        HANDOFF,
    )
    edited = "## Summary\n\nHAND EDITED BODY\n"

    prepare_slice(tmp_path, issue)
    pr_body_path = tmp_path / ".agent-runs" / "123" / "pr-body.md"
    pr_body_path.write_text(edited, encoding="utf-8")

    prepared = prepare_slice(tmp_path, issue, force_pr_body=True)

    assert "HAND EDITED BODY" not in pr_body_path.read_text(encoding="utf-8")
    assert prepared.pr_body_message is not None
    assert "Regenerated pr-body.md" in prepared.pr_body_message
