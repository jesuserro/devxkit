from pathlib import Path

import pytest

from devxkit.skills.config import SkillsConfigError, load_skills_config


def test_load_skills_config_empty_when_missing_project_toml(tmp_path: Path) -> None:
    config = load_skills_config(tmp_path)

    assert config.paths == ()
    assert config.enabled == ()


def test_load_skills_config_parses_enabled(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.skills]\nenabled = ["devxkit-agent-flow", "devxkit-safe-stash"]\n',
        encoding="utf-8",
    )

    config = load_skills_config(tmp_path)

    assert config.enabled == ("devxkit-agent-flow", "devxkit-safe-stash")
    assert config.paths == ()


def test_load_skills_config_parses_paths_and_enabled(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.skills]\npaths = [".agents/skills-extra"]\nenabled = ["devxkit-agent-flow"]\n',
        encoding="utf-8",
    )

    config = load_skills_config(tmp_path)

    assert config.paths == (".agents/skills-extra",)
    assert config.enabled == ("devxkit-agent-flow",)


def test_load_skills_config_rejects_non_list_enabled(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.skills]\nenabled = "devxkit-agent-flow"\n',
        encoding="utf-8",
    )

    with pytest.raises(SkillsConfigError, match="enabled must be a list"):
        load_skills_config(tmp_path)


def test_load_skills_config_rejects_non_string_enabled_entry(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.skills]\nenabled = [1]\n",
        encoding="utf-8",
    )

    with pytest.raises(SkillsConfigError, match="must be a string"):
        load_skills_config(tmp_path)


def test_load_skills_config_rejects_empty_enabled_entry(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.skills]\nenabled = ["devxkit-agent-flow", "  "]\n',
        encoding="utf-8",
    )

    with pytest.raises(SkillsConfigError, match="empty strings"):
        load_skills_config(tmp_path)


def test_load_skills_config_rejects_non_list_paths(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.skills]\npaths = ".agents/skills-extra"\n',
        encoding="utf-8",
    )

    with pytest.raises(SkillsConfigError, match="paths must be a list"):
        load_skills_config(tmp_path)
