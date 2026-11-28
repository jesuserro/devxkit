import stat
from pathlib import Path

import pytest

from devxkit.skills.discovery import build_skills_index, filter_records, resolve_effective_skill
from devxkit.skills.doctor import build_doctor_report, doctor_exit_code
from devxkit.skills.parse import parse_skill_file, validation_reason


def _write_executable(path: Path, body: str = "exit 0") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write_skill(directory: Path, *, skill_id: str | None = None, body: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    slug = skill_id or directory.name
    content = body or (
        f"---\nname: {slug}\ndescription: Fixture skill.\n---\n\n"
        f"# {slug.replace('-', ' ').title()}\n\n## When to Use\n\nUse it.\n"
    )
    skill_md = directory / "SKILL.md"
    skill_md.write_text(content, encoding="utf-8")
    return skill_md


def _fixture_layout(tmp_path: Path) -> tuple[Path, Path]:
    dotfiles = tmp_path / "dotfiles"
    project = tmp_path / "project"
    _write_executable(dotfiles / "scripts" / "profile-current.sh")
    (project / ".git").mkdir(parents=True)
    return dotfiles, project


def test_global_skills_are_discovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(dotfiles / "ai" / "assets" / "skills" / "ops" / "global-skill")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)

    global_record = next(record for record in index.records if record.id == "global-skill")
    assert global_record.source == "global"
    assert global_record.category == "ops"


def test_local_agents_skills_are_discovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(project / ".agents" / "skills" / "local-skill")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)

    assert any(record.id == "local-skill" and record.source == "local" for record in index.records)


def test_legacy_agent_skills_are_marked_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(project / ".agent" / "skills" / "legacy-skill")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)

    assert index.legacy_local_present is True
    legacy_records = [record for record in index.records if record.id == "legacy-skill"]
    assert legacy_records and legacy_records[0].source == "legacy_local"


def test_local_overrides_global_by_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    global_shared = dotfiles / "ai" / "assets" / "skills" / "ops" / "shared-skill"
    _write_skill(global_shared, body="# Shared\n\n## Global\n")
    _write_skill(
        project / ".agents" / "skills" / "shared-skill",
        body="# Shared\n\n## Local\n",
    )
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)
    effective = resolve_effective_skill(index, "shared-skill")

    assert effective is not None
    assert effective.source == "local"
    assert "## Local" in effective.path.read_text(encoding="utf-8")


def test_show_resolution_prefers_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(dotfiles / "ai" / "assets" / "skills" / "ops" / "winner")
    _write_skill(project / ".agents" / "skills" / "winner", body="# Winner\n\n## Local wins\n")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)
    effective = resolve_effective_skill(index, "winner")

    assert effective is not None
    assert "Local wins" in parse_skill_file(effective.path).content


def test_config_paths_add_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(project / ".agents" / "skills-extra" / "configured-skill")
    (project / ".project.toml").write_text(
        '[devxkit.skills]\npaths = [".agents/skills-extra"]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)

    configured = [record for record in index.records if record.id == "configured-skill"]
    assert configured and configured[0].source == "config"


def test_home_agents_skills_are_not_project_local(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    _write_skill(fake_home / ".agents" / "skills" / "external-skill")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))
    monkeypatch.setenv("HOME", str(fake_home))

    index = build_skills_index(project)

    assert not any(record.id == "external-skill" for record in index.records)
    assert index.paths.external_agents_skills is not None


def test_frontmatter_name_is_used_when_valid(tmp_path: Path) -> None:
    skill_md = _write_skill(
        tmp_path / "skill",
        body="---\nname: custom-id\ndescription: Custom.\n---\n\n# Title\n\n## When\n",
    )
    parsed = parse_skill_file(skill_md)

    assert parsed.skill_id == "custom-id"
    assert parsed.description == "Custom."


def test_skill_without_frontmatter_is_valid(tmp_path: Path) -> None:
    skill_md = _write_skill(tmp_path / "plain-skill", body="# Plain Skill\n\n## When\nUse it.\n")
    parsed = parse_skill_file(skill_md)

    assert parsed.skill_id == "plain-skill"
    assert parsed.frontmatter_name is None
    assert parsed.frontmatter_name_invalid is False
    assert validation_reason(parsed) is None


def test_invalid_frontmatter_name_falls_back_to_directory(tmp_path: Path) -> None:
    skill_md = _write_skill(
        tmp_path / "dir-name",
        body="---\nname: Bad Name\ndescription: Custom.\n---\n\n# Title\n\n## When\n",
    )
    parsed = parse_skill_file(skill_md)

    assert parsed.skill_id == "dir-name"
    assert validation_reason(parsed) == "invalid frontmatter name 'Bad Name'; expected kebab-case"


def test_missing_heading_marks_invalid(tmp_path: Path) -> None:
    skill_md = _write_skill(tmp_path / "broken", body="No heading here\n\n## Section\n")
    parsed = parse_skill_file(skill_md)

    assert validation_reason(parsed) == "missing title heading (# ...)"


def test_filter_records_by_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(dotfiles / "ai" / "assets" / "skills" / "ops" / "global-one")
    _write_skill(project / ".agents" / "skills" / "local-one")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)
    global_only = filter_records(index.records, source="global")
    local_only = filter_records(index.records, source="local")

    assert {record.id for record in global_only} == {"global-one"}
    assert {record.id for record in local_only} == {"local-one"}


def test_devxkit_agent_flow_local_overrides_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(
        dotfiles / "ai" / "assets" / "skills" / "devxkit" / "devxkit-agent-flow",
        body=(
            "---\nname: devxkit-agent-flow\ndescription: Global agent flow.\n---\n\n"
            "# devxkit agent flow\n\n## Global\n"
        ),
    )
    _write_skill(
        project / ".agents" / "skills" / "devxkit-agent-flow",
        body=(
            "---\nname: devxkit-agent-flow\ndescription: Local agent flow override.\n---\n\n"
            "# devxkit agent flow\n\n## Local\n"
        ),
    )
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    index = build_skills_index(project)
    effective = resolve_effective_skill(index, "devxkit-agent-flow")
    local_only = filter_records(index.records, source="local")

    assert effective is not None
    assert effective.source == "local"
    assert "Local agent flow override." in parse_skill_file(effective.path).content
    assert {record.id for record in local_only} == {"devxkit-agent-flow"}


def test_doctor_reports_legacy_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dotfiles, project = _fixture_layout(tmp_path)
    _write_skill(project / ".agent" / "skills" / "legacy-skill")
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEVXKIT_DOTFILES_ROOT", str(dotfiles))

    report = build_doctor_report(project)

    legacy = next(check for check in report.checks if check.name == "Legacy .agent/skills")
    assert legacy.state == "WARN"
    assert doctor_exit_code(report, strict=True) == 1
