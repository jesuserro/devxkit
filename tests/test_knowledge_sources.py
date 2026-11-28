"""Tests for deterministic knowledge source discovery."""

import json
from pathlib import Path

from typer.testing import CliRunner

from devxkit.knowledge import discovery
from devxkit.main import app

runner = CliRunner()


def test_discover_knowledge_sources_reports_docs_and_context(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text("# project\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")

    sources, aggregate = discovery.discover_knowledge_sources(tmp_path, now=1_000_000)

    by_kind: dict[str, list[discovery.KnowledgeSource]] = {}
    for source in sources:
        by_kind.setdefault(source.kind, []).append(source)
    assert "README.md" in {s.id for s in by_kind["doc"]}
    assert "AGENTS.md" in {s.id for s in by_kind["doc"]}
    assert "docs/guide.md" in {s.id for s in by_kind["doc"]}
    assert aggregate["by_kind"]["doc"] >= 3
    context_sources = by_kind.get("context", [])
    assert len(context_sources) == 1
    assert context_sources[0].id == ".agents/context/context.json"
    assert context_sources[0].exists is False


def test_knowledge_sources_json_contract(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# agents\n", encoding="utf-8")

    result = runner.invoke(app, ["knowledge", "sources", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["schema_version"] == 1
    assert data["generator"] == "devxkit knowledge sources"
    assert data["aggregate"]["total"] >= 2
    ids = {s["id"] for s in data["sources"]}
    assert "AGENTS.md" in ids


def test_knowledge_sources_human_output(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    (tmp_path / "README.md").write_text("# project\n", encoding="utf-8")

    result = runner.invoke(app, ["knowledge", "sources"])

    assert result.exit_code == 0
    assert "devxkit knowledge sources (read-only, no implicit indexing)" in result.stdout
    assert "[doc]" in result.stdout
    assert "README.md" in result.stdout
