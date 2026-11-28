from pathlib import Path

import pytest

from devxkit.context.config import load_context_config
from devxkit.context.inspect_config import inspect_config
from devxkit.context.inspect_docker import inspect_docker
from devxkit.context.inspect_fastapi import inspect_fastapi
from devxkit.context.inspect_make import inspect_make, parse_make_targets
from devxkit.context.inspect_python import inspect_python
from devxkit.context.inspect_structure import inspect_structure, inspect_structure_result


def test_structure_excludes_generated_and_cache_directories(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("pass\n", encoding="utf-8")
    for directory in (".git", ".venv", "node_modules", ".pytest_cache", ".ruff_cache"):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / "secret.txt").write_text("hidden\n", encoding="utf-8")
    (tmp_path / ".agents" / "context").mkdir(parents=True)
    (tmp_path / ".agents" / "context" / "old.md").write_text("old\n", encoding="utf-8")
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "example.md").write_text("skill\n", encoding="utf-8")

    rendered = inspect_structure(tmp_path, tmp_path / ".agents" / "context")

    assert "src/app.py" in rendered
    assert "secret.txt" not in rendered
    assert ".agents/context" not in rendered
    assert ".agents/skills/example.md" not in rendered
    assert ".agents/skills/" in rendered
    assert "collapsed; contents omitted" in rendered


def test_structure_collapses_agents_skills_to_preserve_structure_budget(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'example'\n", encoding="utf-8")
    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
    (tmp_path / ".agents" / "context").mkdir(parents=True)
    (tmp_path / ".agents" / "context" / "README.md").write_text("generated\n", encoding="utf-8")
    for skill, files in (
        ("skill_a", ("SKILL.md", "file1.md")),
        ("skill_b", ("SKILL.md",)),
    ):
        skill_dir = tmp_path / ".agents" / "skills" / skill
        skill_dir.mkdir(parents=True)
        for filename in files:
            (skill_dir / filename).write_text("content\n", encoding="utf-8")

    result = inspect_structure_result(
        tmp_path,
        tmp_path / ".agents" / "context",
        max_entries=20,
    )

    rendered = result.rendered
    assert "src/app/main.py" in rendered
    assert "docs/README.md" in rendered
    assert ".agents/skills/" in rendered
    assert "collapsed; contents omitted" in rendered
    assert ".agents/skills/skill_a/SKILL.md" not in rendered
    assert ".agents/skills/skill_b/SKILL.md" not in rendered
    assert ".agents/context/README.md" not in rendered
    assert result.truncated is False


def test_structure_excludes_legacy_agent_context_directory(tmp_path: Path) -> None:
    (tmp_path / "src" / "app.py").parent.mkdir(parents=True)
    (tmp_path / "src" / "app.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / ".agent" / "context").mkdir(parents=True)
    (tmp_path / ".agent" / "context" / "old.md").write_text("old\n", encoding="utf-8")

    rendered = inspect_structure(tmp_path, tmp_path / ".agent" / "context")

    assert "src/app.py" in rendered
    assert ".agent/context" not in rendered


def test_make_inspector_lists_simple_root_and_included_targets(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text(
        "include devxkit.mk\n\ntest check:\n\t@true\n\n.PHONY: hidden\n",
        encoding="utf-8",
    )
    (tmp_path / "devxkit.mk").write_text(
        "devxkit-check:\n\t@true\n\nbats-docs: dependency\n\t@true\n",
        encoding="utf-8",
    )

    assert parse_make_targets((tmp_path / "Makefile").read_text()) == ("check", "test")
    rendered, targets = inspect_make(tmp_path)
    assert targets == ("bats-docs", "check", "devxkit-check", "test")
    assert "`devxkit-check`" in rendered


def test_python_inspector_detects_uv_ruff_pytest_and_dependencies(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
dependencies = ["typer>=0.12", "fastapi>=0.115"]

[tool.ruff]
line-length = 100

[tool.pytest.ini_options]
testpaths = ["tests"]
""".strip(),
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").touch()
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()

    rendered = inspect_python(tmp_path)

    for signal in ("uv.lock: yes", "Ruff configuration: yes", "pytest configuration: yes"):
        assert signal in rendered
    assert "Typer dependency: yes" in rendered
    assert "FastAPI dependency: yes" in rendered


def test_config_inspector_reports_presence_without_reading_secret_values(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("API_TOKEN=must-not-appear\n", encoding="utf-8")
    (tmp_path / "secrets.sops.yaml").write_text("password: decrypted-value\n", encoding="utf-8")

    rendered, warnings = inspect_config(tmp_path)

    assert ".env present: yes" in rendered
    assert "secrets.sops.yaml" in rendered
    assert "must-not-appear" not in rendered
    assert "decrypted-value" not in rendered
    assert ".env is present without .env.example or .env-example" in warnings


def test_config_inspector_accepts_env_example_variants(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("API_TOKEN=must-not-appear\n", encoding="utf-8")

    for example_name in (".env.example", ".env-example"):
        example_path = tmp_path / example_name
        if example_name == ".env-example":
            (tmp_path / ".env.example").unlink(missing_ok=True)
        else:
            (tmp_path / ".env-example").unlink(missing_ok=True)
        example_path.write_text("API_TOKEN=\n", encoding="utf-8")

        rendered, warnings = inspect_config(tmp_path)

        assert f"{example_name} present: yes" in rendered
        assert "must-not-appear" not in rendered
        assert not any("without .env.example" in warning for warning in warnings)


def test_make_inspector_lists_nested_first_level_includes(tmp_path: Path) -> None:
    (tmp_path / "tools" / "mk").mkdir(parents=True)
    (tmp_path / "Makefile").write_text(
        "include tools/mk/devxkit.mk\n\ntest:\n\t@true\n",
        encoding="utf-8",
    )
    (tmp_path / "tools" / "mk" / "devxkit.mk").write_text(
        "agent-context:\n\t@true\n\ndevxkit-doctor:\n\t@true\n",
        encoding="utf-8",
    )

    rendered, targets = inspect_make(tmp_path)

    assert "agent-context" in targets
    assert "devxkit-doctor" in targets
    assert "tools/mk/devxkit.mk" in rendered


def test_fastapi_inspector_is_static_and_finds_likely_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["fastapi>=0.115"]\n', encoding="utf-8"
    )
    (tmp_path / "README.md").write_text("Run with uvicorn example:app\n", encoding="utf-8")
    source = tmp_path / "app.py"
    source.write_text(
        "from fastapi import APIRouter, FastAPI\n"
        "app = FastAPI()\nrouter = APIRouter()\napp.include_router(router)\n"
        "open('must-not-exist', 'w').write('executed')\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    rendered = inspect_fastapi(tmp_path)

    assert "Shallow static detection" in rendered
    assert "FastAPI dependency: yes" in rendered
    assert "app.py" in rendered
    assert "FastAPI(" in rendered
    assert "APIRouter(" in rendered
    assert "include_router" in rendered
    assert "Run hint detected: yes" in rendered
    assert not (tmp_path / "must-not-exist").exists()


def test_docker_inspector_is_static_and_finds_compose_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (tmp_path / "compose.yaml").write_text(
        "services:\n  api:\n    build: .\n  worker:\n    image: example\n",
        encoding="utf-8",
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Docker must not be executed")

    monkeypatch.setattr("subprocess.run", forbidden)

    rendered = inspect_docker(tmp_path)

    assert "Static-only detection" in rendered
    assert "Dockerfile: yes" in rendered
    assert "compose.yaml" in rendered
    assert "`api`" in rendered
    assert "`worker`" in rendered
    assert "Docker was not executed" in rendered


def test_structure_limits_depth_and_entry_count(tmp_path: Path) -> None:
    deep = tmp_path / "one" / "two" / "three"
    deep.mkdir(parents=True)
    (deep / "deep.txt").touch()
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).touch()

    depth_result = inspect_structure_result(
        tmp_path,
        tmp_path / ".agent/context",
        max_depth=2,
        max_entries=100,
        exclude=(),
    )
    entry_result = inspect_structure_result(
        tmp_path,
        tmp_path / ".agent/context",
        max_depth=10,
        max_entries=2,
        exclude=(),
    )

    assert "one/two/" in depth_result.rendered
    assert "deep.txt" not in depth_result.rendered
    assert depth_result.truncated is True
    assert "Entries shown: 2" in entry_result.rendered
    assert entry_result.truncated is True


def test_depth_truncation_keeps_scanning_sibling_entries(tmp_path: Path) -> None:
    deep = tmp_path / "a_deep" / "nested"
    deep.mkdir(parents=True)
    (deep / "hidden.txt").touch()
    (tmp_path / "z_visible.txt").touch()

    result = inspect_structure_result(
        tmp_path,
        tmp_path / ".agent/context",
        max_depth=1,
        max_entries=100,
        exclude=(),
    )

    assert result.truncated is True
    assert "hidden.txt" not in result.rendered
    assert "z_visible.txt" in result.rendered


def test_invalid_optional_context_config_warns_and_uses_defaults(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".project.toml").write_text(
        """
[context]
include_fastapi = "yes"

[context.structure]
max_depth = 0
max_entries = "many"
exclude = "node_modules"
""".strip(),
        encoding="utf-8",
    )

    config = load_context_config(tmp_path)

    assert config.include_fastapi is True
    assert config.structure_max_depth == 4
    assert config.structure_max_entries == 800
    assert "node_modules" in config.structure_exclude
    assert len(config.warnings) == 4


def test_agent_context_make_target_delegates_to_devxkit_target() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    content = (repo_root / "mk" / "devxkit-project.mk").read_text(encoding="utf-8")

    assert "agent-context:" in content
    assert "$(DEVXKIT) context build" in content
