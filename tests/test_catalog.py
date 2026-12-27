"""Tests for the human/AI catalog."""

from __future__ import annotations

import html
import json
from pathlib import Path

from typer.testing import CliRunner

from devxkit.catalog.cli import app as catalog_app
from devxkit.catalog.discovery import build_catalog, catalog_to_dict
from devxkit.catalog.html import _render_text, render_html
from devxkit.main import app

runner = CliRunner()


def test_catalog_commands_are_discovered_from_typer_tree() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    paths = {entry.path for entry in catalog.commands}
    assert "devxkit --version" not in paths  # callback, not a registered command
    assert "devxkit agent status" in paths
    assert "devxkit agent slice prepare" in paths
    assert "devxkit gitnexus status" in paths
    assert "devxkit project doctor" in paths


def test_catalog_marks_legacy_groups() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    legacy_paths = {entry.path for entry in catalog.commands if entry.legacy}
    assert any(path.startswith("devxkit dotfiles") for path in legacy_paths)
    assert any(path.startswith("devxkit profile") for path in legacy_paths)
    assert "devxkit agent status" not in legacy_paths


def test_catalog_mcps_are_declared_only() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    assert len(catalog.mcps) >= 10
    for entry in catalog.mcps:
        assert entry.status == "unknown"
        assert entry.availability == "declared"
        assert entry.use_when
        assert entry.not_for is not None


def test_catalog_cli_includes_legacy_marks() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    by_id = {entry.id: entry for entry in catalog.cli}
    assert by_id["mise"].legacy is True
    assert by_id["chezmoi"].legacy is True
    assert by_id["uv"].legacy is False


def test_catalog_skills_are_discovered() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    ids = {entry.id for entry in catalog.skills}
    assert "devxkit-agent-flow" in ids
    runbook_ids = {entry.id for entry in catalog.runbooks}
    assert "devxkit-agent-flow" in runbook_ids


def test_devxkit_agent_flow_skill_is_generalized_beyond_codex() -> None:
    from devxkit.skills.discovery import build_skills_index
    from devxkit.skills.parse import parse_skill_file

    index = build_skills_index(Path(__file__).resolve().parents[1])
    record = next(r for r in index.records if r.id == "devxkit-agent-flow" and r.effective)
    content = parse_skill_file(record.path).content.lower()
    assert "agent selection and relevo" in content
    assert "quota" in content
    assert "running != busy" in content or "running" in content
    assert "opcode" in content or "open-code" in content or "json tool events" in content
    for phrase in ("rg", "gitnexus", "serena", "ast-grep", "context7"):
        assert phrase in content


def test_packaged_code_intelligence_guidance_is_discoverable() -> None:
    from devxkit.assets import skills_root

    root = skills_root() / "devxkit"
    agent_flow = (root / "devxkit-agent-flow" / "SKILL.md").read_text(encoding="utf-8").lower()
    director = (root / "devxkit-director-flow" / "SKILL.md").read_text(encoding="utf-8").lower()
    recovery = (root / "devxkit-gitnexus-recovery" / "SKILL.md").read_text(encoding="utf-8").lower()
    assert "discover installed tools" in agent_flow
    assert "sole completeness" in agent_flow
    assert "sole completeness" in director
    assert "sole completeness" in recovery
    assert "omit callers" in recovery
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    notes = " ".join(catalog.notes).lower()
    assert "declared catalog intent" in notes
    assert "do not call them on every task" in notes


def test_catalog_json_is_valid_and_deterministic() -> None:
    root = Path(__file__).resolve().parents[1]
    first = catalog_to_dict(build_catalog(root))
    second = catalog_to_dict(build_catalog(root))
    assert first == second
    assert first["schema_version"] == 1
    assert first["generator"] == "devxkit catalog"
    assert all(isinstance(item["path"], str) for item in first["commands"])


def test_html_is_self_contained_and_escaped() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    html_text = render_html(catalog)
    assert html_text.startswith("<!DOCTYPE html>")
    assert "<script>" in html_text
    assert "<style>" in html_text
    assert "devxkit agent status" in html_text
    assert "<script src=" not in html_text
    assert '<link rel="stylesheet"' not in html_text
    # No raw unescaped HTML from descriptions.
    assert "<script>alert" not in html_text


def test_html_escapes_dynamic_content() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    html_text = render_html(catalog)
    for skill in catalog.skills:
        if skill.description:
            escaped = html.escape(skill.description)
            assert escaped in html_text


def test_text_renderer_includes_sections() -> None:
    catalog = build_catalog(Path(__file__).resolve().parents[1])
    text = _render_text(catalog)
    assert text.startswith("devxkit catalog")
    assert "Commands" in text
    assert "MCPs" in text
    assert "Skills" in text


def test_catalog_cli_text() -> None:
    result = runner.invoke(catalog_app, ["text"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "devxkit catalog" in result.stdout


def test_catalog_cli_json() -> None:
    result = runner.invoke(catalog_app, ["json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["generator"] == "devxkit catalog"


def test_catalog_cli_export_dry_run(tmp_path: Path) -> None:
    output = tmp_path / "catalog.html"
    result = runner.invoke(catalog_app, ["export", str(output), "--dry-run"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "Dry run" in result.stdout
    assert not output.exists()


def test_catalog_cli_export_writes_html(tmp_path: Path) -> None:
    output = tmp_path / "catalog.html"
    result = runner.invoke(catalog_app, ["export", str(output)])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert output.exists()
    content = output.read_text(encoding="utf-8")
    assert content.startswith("<!DOCTYPE html>")


def test_main_help_includes_catalog() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "catalog" in result.stdout


def test_current_catalog_help_effects_and_legacy():
    catalog = build_catalog()
    commands = {entry.path: entry for entry in catalog.commands}
    for name in ("agent status", "gitnexus refresh", "catalog export", "release create"):
        entry = commands[f"devxkit {name}"]
        assert entry.help
        assert entry.effects
    assert commands["devxkit catalog export"].effects == ("WRITES",)
    assert "READ_ONLY" not in commands["devxkit gitnexus refresh"].effects
    assert commands["devxkit agent callback bind"].legacy
    assert "UNCLASSIFIED" in render_html(catalog)
    assert {"codex", "claude", "opencode", "cursor", "nix", "neon", "vercel"} <= {
        x.id for x in catalog.cli
    }


def test_director_flow_skill_is_packaged_with_references_and_privacy_safe() -> None:
    import re

    from devxkit.assets import skills_root

    root = skills_root() / "devxkit" / "devxkit-director-flow"
    skill = (root / "SKILL.md").read_text()
    assert skill.startswith("---\nname: devxkit-director-flow\n")
    lowered = skill.lower()
    for phrase in ("dependency dag", "no paid", "cursor ide", "exact", "hold", "log-only"):
        assert phrase in lowered
    references = {p.name for p in (root / "references").glob("*.md")}
    assert references == {
        "checklists.md",
        "case-study.md",
        "continuity.md",
        "herdr-observation.md",
        "skill-lifecycle.md",
    }
    for path in [root / "SKILL.md", *(root / "references").glob("*.md")]:
        text = path.read_text()
        assert not re.search(r"/home/|/Users/|@[\w.-]+\.\w+|ghp_|sk-", text), path
