from pathlib import Path

import pytest

from devxkit.context.config import load_context_config
from devxkit.context.models import DEFAULT_CONTEXT_OUTPUT_DIR, LEGACY_CONTEXT_OUTPUT_DIR


def _project_root(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Example\n", encoding="utf-8")


def test_default_context_output_dir_is_agents_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_root(tmp_path)
    monkeypatch.chdir(tmp_path)

    config = load_context_config(tmp_path)

    assert config.output_dir == (tmp_path / DEFAULT_CONTEXT_OUTPUT_DIR).resolve()


def test_explicit_legacy_agent_context_output_dir_still_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_root(tmp_path)
    (tmp_path / ".project.toml").write_text(
        f'[context]\noutput_dir = "{LEGACY_CONTEXT_OUTPUT_DIR}"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    config = load_context_config(tmp_path)

    assert config.output_dir == (tmp_path / LEGACY_CONTEXT_OUTPUT_DIR).resolve()


def test_template_project_toml_uses_agents_context(dotfiles_root: Path) -> None:
    template = (dotfiles_root / "templates" / "project" / ".project.toml").read_text(
        encoding="utf-8"
    )

    assert 'output_dir = ".agents/context"' in template
    assert ".agents/context" in template
    assert ".devxkit.toml" not in template


def test_default_structure_collapsed_dirs_includes_agents_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project_root(tmp_path)
    monkeypatch.chdir(tmp_path)

    config = load_context_config(tmp_path)

    assert ".agents/skills" in config.structure_collapsed_dirs


def test_marker_project_root_wins_over_ancestor_git(tmp_path: Path) -> None:
    ancestor = tmp_path / "ancestor"
    project = ancestor / "nested" / "project"
    project.mkdir(parents=True)
    (project / "README.md").write_text("# Nested\n", encoding="utf-8")
    (ancestor / ".git").mkdir()

    config = load_context_config(project)

    assert config.project_root == project.resolve()
    assert config.output_dir == (project / DEFAULT_CONTEXT_OUTPUT_DIR).resolve()


@pytest.fixture
def dotfiles_root() -> Path:
    return Path(__file__).resolve().parents[1]
