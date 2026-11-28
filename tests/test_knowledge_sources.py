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


def test_knowledge_manifest_non_object_does_not_crash(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    context_dir = tmp_path / ".agents" / "context"
    context_dir.mkdir(parents=True)
    (context_dir / "context.json").write_text("[1, 2, 3]\n", encoding="utf-8")

    sources, _ = discovery.discover_knowledge_sources(tmp_path, now=1_000_000)
    context = [s for s in sources if s.kind == "context"]
    assert len(context) == 1
    assert context[0].exists is True
    assert context[0].generator == "unreadable"


def test_knowledge_manifest_arbitrary_generator_not_echoed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    context_dir = tmp_path / ".agents" / "context"
    context_dir.mkdir(parents=True)
    secret = "sk-very-secret-openai-key-should-not-leak"
    (context_dir / "context.json").write_text(
        json.dumps({"generator": secret, "extra": {"nested": secret}}),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["knowledge", "sources"])

    assert result.exit_code == 0
    assert secret not in result.stdout
    assert "unreadable" in result.stdout


def test_knowledge_docs_skip_escaping_symlinks_and_excluded_dirs(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(root)
    (root / ".project.toml").write_text(
        '[project]\nname = "test"\n\n'
        "[context.structure]\n"
        'exclude = [".agents/context", ".git", "docs/vendor"]\n',
        encoding="utf-8",
    )
    docs = root / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("# guide\n", encoding="utf-8")
    vendor = docs / "vendor"
    vendor.mkdir()
    (vendor / "secret.md").write_text("# secret\n", encoding="utf-8")

    (outside / "leaked.md").write_text("# leaked\n", encoding="utf-8")
    (docs / "escape.md").symlink_to(outside / "leaked.md")
    (docs / "linked").symlink_to(outside)

    sources, _ = discovery.discover_knowledge_sources(root, now=1_000_000)
    doc_ids = {s.id for s in sources if s.kind == "doc"}
    assert "docs/guide.md" in doc_ids
    assert "docs/vendor/secret.md" not in doc_ids
    assert "docs/escape.md" not in doc_ids
    assert not any("leaked" in doc_id for doc_id in doc_ids)
