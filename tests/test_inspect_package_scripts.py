"""Tests for package.json script discovery hints."""

import json
from pathlib import Path

from devxkit.context.inspect_package_scripts import (
    inspect_package_scripts,
    render_package_scripts_section,
)
from devxkit.context.inspect_tests import inspect_tests


def test_no_package_json_tmp(tmp_path: Path) -> None:
    inspection = inspect_package_scripts(tmp_path)

    assert inspection.package_json_present is False
    rendered = "\n".join(render_package_scripts_section(inspection))
    assert "No package.json detected" in rendered


def test_package_without_scripts(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")

    inspection = inspect_package_scripts(tmp_path)

    assert inspection.scripts == ()
    rendered = "\n".join(render_package_scripts_section(inspection))
    assert "scripts: none declared" in rendered


def test_discovers_test_and_check_scripts(tmp_path: Path) -> None:
    payload = {
        "packageManager": "pnpm@9.0.0",
        "scripts": {
            "test": "vitest run",
            "check": "tsc -p .",
            "test:unit": "vitest run unit",
            "build": "vite build",
        },
    }
    (tmp_path / "package.json").write_text(json.dumps(payload), encoding="utf-8")

    inspection = inspect_package_scripts(tmp_path)

    assert inspection.package_manager == "pnpm"
    assert inspection.scripts == ("build", "check", "test", "test:unit")
    rendered = "\n".join(render_package_scripts_section(inspection))
    assert "`test` → `pnpm run test`" in rendered
    assert "`check` → `pnpm run check`" in rendered
    assert "`test:unit` → `pnpm run test:unit`" in rendered
    assert "vitest" not in rendered  # script bodies are not inlined as authorization


def test_unknown_package_manager_lists_names_only(tmp_path: Path) -> None:
    payload = {"scripts": {"test": "node test.js"}}
    (tmp_path / "package.json").write_text(json.dumps(payload), encoding="utf-8")

    rendered = "\n".join(render_package_scripts_section(inspect_package_scripts(tmp_path)))

    assert "packageManager: unknown" in rendered
    assert "`test`" in rendered
    assert "npm run" not in rendered
    assert "pnpm run" not in rendered


def test_explicit_npm_package_manager(tmp_path: Path) -> None:
    payload = {"packageManager": "npm@10.9.0", "scripts": {"test": "node --test"}}
    (tmp_path / "package.json").write_text(json.dumps(payload), encoding="utf-8")

    rendered = "\n".join(render_package_scripts_section(inspect_package_scripts(tmp_path)))

    assert "`npm`" in rendered or "packageManager: `npm`" in rendered
    assert "`test` → `npm run test`" in rendered


def test_invalid_json_reports_error(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{not-json", encoding="utf-8")

    inspection = inspect_package_scripts(tmp_path)

    assert inspection.error == "package.json is not valid JSON"
    rendered = "\n".join(render_package_scripts_section(inspection))
    assert "not valid JSON" in rendered


def test_inspect_tests_includes_package_scripts(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps({"packageManager": "npm@10", "scripts": {"test": "echo ok"}}),
        encoding="utf-8",
    )

    rendered = inspect_tests(tmp_path, ())

    assert "## Package scripts" in rendered
    assert "`test` → `npm run test`" in rendered
    assert "not automatic authorization" in rendered


def test_inspect_tests_without_package_json_unchanged_core(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    rendered = inspect_tests(tmp_path, ("test", "devxkit-check"))

    assert "tests/: yes" in rendered
    assert "`make test`" in rendered
    assert "No package.json detected" in rendered


def test_discovery_does_not_rewrite_project_config(tmp_path: Path) -> None:
    package = tmp_path / "package.json"
    original = json.dumps({"scripts": {"test": "echo ok"}}, indent=2) + "\n"
    package.write_text(original, encoding="utf-8")
    project = tmp_path / ".project.toml"
    project.write_text(
        '[devxkit.agent.validation]\ncommands = ["make test-ci"]\n', encoding="utf-8"
    )

    inspect_package_scripts(tmp_path)
    inspect_tests(tmp_path, ())

    assert package.read_text(encoding="utf-8") == original
    assert project.read_text(encoding="utf-8") == (
        '[devxkit.agent.validation]\ncommands = ["make test-ci"]\n'
    )
