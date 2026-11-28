"""Focused tests for bounded nested Python/uv discovery."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app
from devxkit.nested_python import discover_nested_python_projects
from devxkit.project_capabilities import detect_capabilities

runner = CliRunner()


def _write_nested_uv_project(path: Path, *, name: str = "nested", python: str = "3.12") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (path / "uv.lock").write_text("# uv lock\n", encoding="utf-8")
    (path / ".python-version").write_text(f"{python}\n", encoding="utf-8")


def test_root_python_project_unchanged(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "root"\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("# lock\n", encoding="utf-8")

    messages = {result.message for result in detect_capabilities(tmp_path)}
    assert "Python project: detected (pyproject.toml)" in messages
    assert "uv project: detected (uv.lock)" in messages
    assert not any(msg.startswith("Nested Python/uv project:") for msg in messages)
    assert discover_nested_python_projects(tmp_path) == ()


def test_mixed_repo_nested_python_uv(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{}\n", encoding="utf-8")
    nested = tmp_path / "services" / "control-plane"
    _write_nested_uv_project(nested, name="control-plane")

    before = {
        (path.relative_to(nested).as_posix(), path.read_bytes())
        for path in nested.rglob("*")
        if path.is_file()
    }

    results = detect_capabilities(tmp_path)
    messages = {result.message for result in results}

    assert "Python project: detected (nested: services/control-plane/pyproject.toml)" in messages
    assert "uv project: detected (nested: services/control-plane/uv.lock)" in messages
    assert (
        "Nested Python/uv project: detected "
        "(services/control-plane: pyproject.toml, uv.lock, .python-version=3.12)"
    ) in messages

    after = {
        (path.relative_to(nested).as_posix(), path.read_bytes())
        for path in nested.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_multiple_nested_python_projects(tmp_path: Path) -> None:
    _write_nested_uv_project(tmp_path / "services" / "a", name="a", python="3.11")
    _write_nested_uv_project(tmp_path / "services" / "b", name="b", python="3.12")

    discovered = discover_nested_python_projects(tmp_path)
    assert [item.path for item in discovered] == ["services/a", "services/b"]

    messages = {result.message for result in detect_capabilities(tmp_path)}
    assert "Python project: detected (nested: 2 projects; " in next(
        msg for msg in messages if msg.startswith("Python project: detected (nested:")
    )
    assert any("services/a:" in msg for msg in messages)
    assert any("services/b:" in msg for msg in messages)


def test_ignores_vendor_build_cache_trees(tmp_path: Path) -> None:
    for vendor in ("node_modules", "build", "dist", ".venv", ".git", "__pycache__"):
        _write_nested_uv_project(tmp_path / vendor / "pkg", name=vendor)

    assert discover_nested_python_projects(tmp_path) == ()
    messages = {result.message for result in detect_capabilities(tmp_path)}
    assert "Python project: not detected" in messages


def test_skips_examples_and_fixtures_false_positives(tmp_path: Path) -> None:
    _write_nested_uv_project(tmp_path / "examples" / "demo", name="demo")
    _write_nested_uv_project(tmp_path / "fixtures" / "sample", name="sample")
    # Bare pyproject without uv/.python-version under services is not first-class.
    bare = tmp_path / "services" / "toy"
    bare.mkdir(parents=True)
    (bare / "pyproject.toml").write_text('[project]\nname = "toy"\n', encoding="utf-8")

    assert discover_nested_python_projects(tmp_path) == ()


def test_project_doctor_json_includes_nested_ownership(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "package.json").write_text("{}\n", encoding="utf-8")
    _write_nested_uv_project(tmp_path / "services" / "control-plane", name="cp")

    result = runner.invoke(app, ["project", "doctor", "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == 1
    assert payload["result"] == "PASS"
    assert payload["nested_python_uv_projects"] == [
        {
            "path": "services/control-plane",
            "markers": ["pyproject.toml", "uv.lock", ".python-version"],
            "has_uv": True,
            "python_version": "3.12",
        }
    ]
    labels = {item["label"] for item in payload["capabilities"]}
    assert "Nested Python/uv project" in labels
