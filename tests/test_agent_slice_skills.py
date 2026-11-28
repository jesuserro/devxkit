import stat
from pathlib import Path

import pytest

from devxkit.agent.github import Issue
from devxkit.agent.metadata import read_metadata
from devxkit.agent.prepare import prepare_slice
from devxkit.agent.slice_skills import (
    SkillsError,
    append_required_skills_section,
    dedupe_skill_ids,
    load_project_enabled_skills,
    merge_required_skills,
    merge_skill_ids,
    parse_required_skills_from_body,
    parse_skills_csv,
    render_required_skills_section,
    resolve_required_skills,
    validate_required_skills_for_slice,
)
from tests.test_agent_handoff import HANDOFF


def _write_executable(path: Path, body: str = "exit 0") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write_skill(directory: Path, *, skill_id: str, description: str = "Fixture skill.") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    content = (
        f"---\nname: {skill_id}\ndescription: {description}\n---\n\n"
        f"# {skill_id}\n\n"
        "## Commands\n\n"
        f"- `devxkit agent doctor`\n"
        f"- `devxkit skills show {skill_id}`\n"
    )
    skill_md = directory / "SKILL.md"
    skill_md.write_text(content, encoding="utf-8")
    return skill_md


def _skills_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dotfiles = tmp_path / "dotfiles"
    project = tmp_path / "project"
    _write_executable(dotfiles / "scripts" / "profile-current.sh")
    (project / ".git").mkdir(parents=True)
    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-agent-flow",
        skill_id="devxkit-agent-flow",
        description="End-to-end devxkit agent slice workflow.",
    )
    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-safe-stash",
        skill_id="devxkit-safe-stash",
        description="Safe git stash before slice start.",
    )
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))
    return project


def test_parse_skills_csv_deduplicates() -> None:
    assert parse_skills_csv("devxkit-agent-flow,devxkit-agent-flow,devxkit-safe-stash") == (
        "devxkit-agent-flow",
        "devxkit-safe-stash",
    )


def test_parse_skills_csv_rejects_empty() -> None:
    with pytest.raises(SkillsError, match="empty"):
        parse_skills_csv("")
    with pytest.raises(SkillsError, match="empty entries"):
        parse_skills_csv("devxkit-agent-flow,,")


def test_merge_skill_ids_preserves_first_group_order() -> None:
    assert merge_skill_ids(("a", "b"), ("b", "c")) == ("a", "b", "c")


def test_merge_required_skills_project_handoff_cli_order() -> None:
    assert merge_required_skills(
        ("devxkit-agent-flow", "devxkit-safe-stash"),
        ("devxkit-gitnexus-recovery", "devxkit-agent-flow"),
        ("devxkit-pr-reporting", "devxkit-safe-stash"),
    ) == (
        "devxkit-agent-flow",
        "devxkit-safe-stash",
        "devxkit-gitnexus-recovery",
        "devxkit-pr-reporting",
    )


def test_parse_required_skills_from_body() -> None:
    body = "x\n\nRequired skills:\n- devxkit-agent-flow\n- devxkit-safe-stash — note\n"
    assert parse_required_skills_from_body(body) == ("devxkit-agent-flow", "devxkit-safe-stash")


def test_append_required_skills_section_replaces_existing_block() -> None:
    body = "handoff\n\nRequired skills:\n- devxkit-gitnexus-recovery\n"
    updated = append_required_skills_section(
        body,
        ("devxkit-agent-flow", "devxkit-safe-stash", "devxkit-gitnexus-recovery"),
    )
    assert updated.index("devxkit-agent-flow") < updated.index("devxkit-safe-stash")
    assert updated.index("devxkit-safe-stash") < updated.index("devxkit-gitnexus-recovery")
    assert "- devxkit-agent-flow" in updated
    assert updated.count("Required skills:") == 1


def test_resolve_required_skills_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    with pytest.raises(SkillsError, match="Unknown skill: missing-skill"):
        resolve_required_skills(project, ("missing-skill",))


def test_render_required_skills_section_includes_table_and_excerpt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    records = resolve_required_skills(project, ("devxkit-agent-flow",))
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )
    assert "## Required skills" in section
    assert "| devxkit-agent-flow | global |" in section
    assert "End-to-end devxkit agent slice workflow." in section
    assert "`devxkit agent doctor`" in section
    assert "Full skill: `devxkit skills show devxkit-agent-flow`" in section
    assert "# devxkit agent flow" not in section


def test_prepare_persists_skills_and_context_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(42, "Skills slice", "https://example.test/42", "OPEN", HANDOFF)

    prepared = prepare_slice(
        project,
        issue,
        required_skills=("devxkit-agent-flow", "devxkit-safe-stash"),
    )

    metadata = read_metadata(prepared.run_dir)
    assert metadata.required_skills == ("devxkit-agent-flow", "devxkit-safe-stash")
    metadata_text = (prepared.run_dir / "metadata.toml").read_text(encoding="utf-8")
    assert "[skills]" in metadata_text
    assert '"devxkit-agent-flow"' in metadata_text

    context_pack = (prepared.run_dir / "karpathy" / "context-pack.md").read_text(encoding="utf-8")
    assert "## Required skills" in context_pack
    assert "devxkit-agent-flow" in context_pack
    assert "devxkit-safe-stash" in context_pack


def test_prepare_without_skills_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(42, "No skills", "https://example.test/42", "OPEN", HANDOFF)

    prepared = prepare_slice(project, issue)

    metadata = read_metadata(prepared.run_dir)
    assert metadata.required_skills == ()
    context_pack = (prepared.run_dir / "karpathy" / "context-pack.md").read_text(encoding="utf-8")
    assert "## Required skills" not in context_pack


def test_dedupe_skill_ids() -> None:
    assert dedupe_skill_ids(["a", "a", "b"]) == ("a", "b")


def test_validate_required_skills_fails_on_missing_context_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent.metadata import SliceMetadata, write_metadata

    project = _skills_fixture(tmp_path, monkeypatch)
    metadata = SliceMetadata(
        issue_number=5,
        issue_title="x",
        issue_url="https://example.test/5",
        base_branch="dev",
        target_branch="feature/5-x",
        status="prepared",
        created_by="test",
        required_skills=("devxkit-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "5"
    run_dir.mkdir(parents=True)
    write_metadata(run_dir, metadata)

    result = validate_required_skills_for_slice(run_dir, project, metadata)

    assert result.status == "fail"
    assert "context-pack.md missing" in result.issues[0]


def test_validate_required_skills_fails_on_missing_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent.metadata import SliceMetadata, write_metadata

    project = _skills_fixture(tmp_path, monkeypatch)
    metadata = SliceMetadata(
        issue_number=6,
        issue_title="x",
        issue_url="https://example.test/6",
        base_branch="dev",
        target_branch="feature/6-x",
        status="prepared",
        created_by="test",
        required_skills=("devxkit-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "6"
    (run_dir / "karpathy").mkdir(parents=True)
    write_metadata(run_dir, metadata)
    (run_dir / "karpathy" / "context-pack.md").write_text("# CONTEXT PACK\n", encoding="utf-8")

    result = validate_required_skills_for_slice(run_dir, project, metadata)

    assert result.status == "fail"
    assert "missing Required skills section" in result.issues[0]


def test_resolve_local_skill_returns_local_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "local-agent-flow",
        skill_id="local-agent-flow",
        description="Project-local agent flow.",
    )

    records = resolve_required_skills(project, ("local-agent-flow",))

    assert len(records) == 1
    assert records[0].source == "local"
    assert records[0].path.name == "SKILL.md"


def test_render_local_skill_shows_agents_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "project-local-test-skill",
        skill_id="project-local-test-skill",
        description="Local test skill for context-pack.",
    )
    records = resolve_required_skills(project, ("project-local-test-skill",))
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )

    assert "| project-local-test-skill | local |" in section
    assert ".agents/skills/project-local-test-skill/SKILL.md" in section
    assert "Local test skill for context-pack." in section
    assert "#### project-local-test-skill" in section


def test_local_override_global_in_context_pack_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "devxkit-agent-flow",
        skill_id="devxkit-agent-flow",
        description="Local override of devxkit-agent-flow.",
    )

    records = resolve_required_skills(project, ("devxkit-agent-flow",))
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )

    assert records[0].source == "local"
    assert "| devxkit-agent-flow | local |" in section
    assert ".agents/skills/devxkit-agent-flow/SKILL.md" in section
    assert "Local override of devxkit-agent-flow." in section
    assert "End-to-end devxkit agent slice workflow." not in section


def test_prepare_with_local_skill_persists_metadata_and_context_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    _write_skill(
        project / ".agents" / "skills" / "project-local-test-skill",
        skill_id="project-local-test-skill",
        description="Local skill attached via prepare.",
    )
    issue = Issue(43, "Local skills slice", "https://example.test/43", "OPEN", HANDOFF)

    prepared = prepare_slice(
        project,
        issue,
        required_skills=("project-local-test-skill", "devxkit-agent-flow"),
    )

    metadata = read_metadata(prepared.run_dir)
    assert metadata.required_skills == ("project-local-test-skill", "devxkit-agent-flow")

    context_pack = (prepared.run_dir / "karpathy" / "context-pack.md").read_text(encoding="utf-8")
    assert "| project-local-test-skill | local |" in context_pack
    assert ".agents/skills/project-local-test-skill/SKILL.md" in context_pack
    assert "| devxkit-agent-flow | global |" in context_pack


def test_validate_local_skill_passes_when_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent.metadata import SliceMetadata, write_metadata

    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "local-agent-flow",
        skill_id="local-agent-flow",
    )
    metadata = SliceMetadata(
        issue_number=8,
        issue_title="Local skill validate",
        issue_url="https://example.test/8",
        base_branch="dev",
        target_branch="feature/8-local",
        status="prepared",
        created_by="test",
        required_skills=("local-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "8"
    (run_dir / "karpathy").mkdir(parents=True)
    write_metadata(run_dir, metadata)
    records = resolve_required_skills(project, metadata.required_skills)
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )
    (run_dir / "karpathy" / "context-pack.md").write_text(
        f"# CONTEXT PACK\n\n{section}",
        encoding="utf-8",
    )

    result = validate_required_skills_for_slice(run_dir, project, metadata)

    assert result.status == "pass"
    assert result.skills == ("local-agent-flow",)


def test_validate_fails_when_local_skill_removed_after_prepare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent.metadata import SliceMetadata, write_metadata

    project = _skills_fixture(tmp_path, monkeypatch)
    local_dir = project / ".agents" / "skills" / "local-agent-flow"
    _write_skill(local_dir, skill_id="local-agent-flow")
    metadata = SliceMetadata(
        issue_number=9,
        issue_title="Removed local skill",
        issue_url="https://example.test/9",
        base_branch="dev",
        target_branch="feature/9-local",
        status="prepared",
        created_by="test",
        required_skills=("local-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "9"
    (run_dir / "karpathy").mkdir(parents=True)
    write_metadata(run_dir, metadata)
    records = resolve_required_skills(project, metadata.required_skills)
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )
    (run_dir / "karpathy" / "context-pack.md").write_text(
        f"# CONTEXT PACK\n\n{section}",
        encoding="utf-8",
    )

    import shutil

    shutil.rmtree(local_dir)

    result = validate_required_skills_for_slice(run_dir, project, metadata)

    assert result.status == "fail"
    assert "unknown skill 'local-agent-flow'" in result.issues[0]


def test_validate_fails_when_local_id_missing_from_context_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent.metadata import SliceMetadata, write_metadata

    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "local-agent-flow",
        skill_id="local-agent-flow",
    )
    metadata = SliceMetadata(
        issue_number=10,
        issue_title="Missing from pack",
        issue_url="https://example.test/10",
        base_branch="dev",
        target_branch="feature/10-local",
        status="prepared",
        created_by="test",
        required_skills=("local-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "10"
    (run_dir / "karpathy").mkdir(parents=True)
    write_metadata(run_dir, metadata)
    (run_dir / "karpathy" / "context-pack.md").write_text(
        "## Required skills\n\n| devxkit-agent-flow | global | path |\n",
        encoding="utf-8",
    )

    result = validate_required_skills_for_slice(run_dir, project, metadata)

    assert result.status == "fail"
    assert "missing required skill: local-agent-flow" in result.issues[0]


def test_validate_required_skills_rejects_renamed_heading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent.metadata import SliceMetadata, write_metadata

    project = _skills_fixture(tmp_path, monkeypatch)
    metadata = SliceMetadata(
        issue_number=7,
        issue_title="x",
        issue_url="https://example.test/7",
        base_branch="dev",
        target_branch="feature/7-x",
        status="prepared",
        created_by="test",
        required_skills=("devxkit-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "7"
    (run_dir / "karpathy").mkdir(parents=True)
    write_metadata(run_dir, metadata)
    (run_dir / "karpathy" / "context-pack.md").write_text(
        "# CONTEXT PACK\n\n## Required skills removed for test\n\n"
        "| devxkit-agent-flow | global | path |\n",
        encoding="utf-8",
    )

    result = validate_required_skills_for_slice(run_dir, project, metadata)

    assert result.status == "fail"
    assert "missing Required skills section" in result.issues[0]


def _write_project_enabled(project: Path, enabled: tuple[str, ...]) -> None:
    lines = ", ".join(f'"{skill_id}"' for skill_id in enabled)
    (project / ".project.toml").write_text(
        f"[devxkit.skills]\nenabled = [{lines}]\n",
        encoding="utf-8",
    )


def test_prepare_merges_project_enabled_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    dotfiles = tmp_path / "dotfiles"
    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-gitnexus-recovery",
        skill_id="devxkit-gitnexus-recovery",
    )
    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-pr-reporting",
        skill_id="devxkit-pr-reporting",
    )
    _write_project_enabled(project, ("devxkit-agent-flow", "devxkit-gitnexus-recovery"))
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    handoff = HANDOFF + "\nRequired skills:\n- devxkit-safe-stash\n"
    issue = Issue(44, "Enabled defaults", "https://example.test/44", "OPEN", handoff)

    prepared = prepare_slice(
        project,
        issue,
        required_skills=("devxkit-pr-reporting",),
    )

    assert prepared.metadata.required_skills == (
        "devxkit-agent-flow",
        "devxkit-gitnexus-recovery",
        "devxkit-safe-stash",
        "devxkit-pr-reporting",
    )
    context_pack = (prepared.run_dir / "karpathy" / "context-pack.md").read_text(encoding="utf-8")
    assert "| devxkit-agent-flow | global |" in context_pack
    assert "| devxkit-gitnexus-recovery | global |" in context_pack


def test_prepare_fails_on_unknown_project_enabled_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    _write_project_enabled(project, ("missing-project-default-skill",))
    issue = Issue(45, "Bad default", "https://example.test/45", "OPEN", HANDOFF)

    with pytest.raises(SkillsError, match="Unknown skill: missing-project-default-skill"):
        prepare_slice(project, issue)


def test_load_project_enabled_skills_reads_project_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    _write_project_enabled(project, ("devxkit-agent-flow", "devxkit-safe-stash"))

    assert load_project_enabled_skills(project) == ("devxkit-agent-flow", "devxkit-safe-stash")


def test_prepare_with_local_skill_as_project_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "local-default-skill",
        skill_id="local-default-skill",
        description="Local project default.",
    )
    _write_project_enabled(project, ("local-default-skill",))
    (project / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(46, "Local default", "https://example.test/46", "OPEN", HANDOFF)

    prepared = prepare_slice(project, issue)

    context_pack = (prepared.run_dir / "karpathy" / "context-pack.md").read_text(encoding="utf-8")
    assert prepared.metadata.required_skills == ("local-default-skill",)
    assert "| local-default-skill | local |" in context_pack
    assert ".agents/skills/local-default-skill/SKILL.md" in context_pack
