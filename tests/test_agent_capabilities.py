from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from typer.testing import CliRunner

from devxkit.agent.capabilities import (
    MCP_HINTS,
    CapabilitiesError,
    build_capabilities,
    build_cli_capabilities,
    build_mcp_capabilities,
    build_skill_capabilities,
    capabilities_schema_path,
    render_capabilities,
    validate_capabilities_catalog,
)
from devxkit.assets import mcp_manifest_path
from devxkit.main import app
from devxkit.skills.models import SkillRecord

runner = CliRunner()
REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = mcp_manifest_path()

EXPECTED_MCP_IDS = {
    "context7",
    "dagster",
    "docker",
    "excalidraw_canvas",
    "fetch",
    "filesystem",
    "git",
    "github",
    "gitnexus",
    "grafana",
    "loki",
    "minio",
    "obsidian",
    "opentelemetry",
    "playwright",
    "postgres",
    "prometheus",
    "sequential-thinking",
    "serena",
    "store_etl_ops",
    "tempo",
    "trino",
}


def _sample_catalog() -> dict[str, object]:
    return {
        "schema_version": 1,
        "generator": "devxkit agent capabilities",
        "mcps": [
            {
                "id": "github",
                "status": "unknown",
                "use_when": ["GitHub issues and pull requests"],
                "not_for": ["publishing tags or releases"],
            }
        ],
        "cli": [
            {
                "id": "gh",
                "command": "gh",
                "status": "ready",
                "use_when": ["GitHub issues, pull requests, tags, and releases"],
                "not_for": [],
            }
        ],
        "skills": [{"id": "devxkit-agent-flow", "source": "global", "status": "ready"}],
        "policies": {
            "releases": {
                "summary": (
                    "Publish tags/releases with git + gh; when devxkit release exists, use it "
                    "as the governed wrapper. Do not use GitHub MCP to publish releases."
                )
            }
        },
    }


def test_manifest_build_is_deterministic_and_complete() -> None:
    first = build_mcp_capabilities(MANIFEST_PATH)
    second = build_mcp_capabilities(MANIFEST_PATH)

    ids = [item["id"] for item in first]
    assert first == second
    assert ids == sorted(ids)
    assert set(ids) == EXPECTED_MCP_IDS
    assert len(ids) == len(set(ids))
    assert len(ids) == 22
    assert all(
        set(item) == {"id", "status", "availability", "use_when", "not_for"} for item in first
    )


def test_orphan_mcp_hint_is_rejected() -> None:
    orphan_hints = {
        **MCP_HINTS,
        "not_in_manifest": {"use_when": ("never",), "not_for": ()},
    }

    with pytest.raises(CapabilitiesError, match="not_in_manifest"):
        build_mcp_capabilities(MANIFEST_PATH, hints=orphan_hints)


def test_cli_status_uses_read_only_command_presence_probe() -> None:
    available = {"git", "gh", "docker", "chezmoi"}

    def fake_which(command: str) -> str | None:
        return f"/usr/bin/{command}" if command in available else None

    capabilities = {item["id"]: item for item in build_cli_capabilities(which=fake_which)}

    assert capabilities["git"]["status"] == "ready"
    assert capabilities["git"]["availability"] == "discovered"
    assert capabilities["gh"]["status"] == "ready"
    assert capabilities["uv"]["status"] == "missing"
    assert capabilities["uv"]["availability"] == "discovered"
    assert capabilities["mise"]["status"] == "missing"
    assert capabilities["mise"]["legacy"] is True
    assert capabilities["mise"]["availability"] == "discovered"
    assert capabilities["chezmoi"]["legacy"] is True
    assert capabilities["devxkit"]["status"] == "ready"
    assert capabilities["devxkit"]["availability"] == "declared"
    assert capabilities["playwright"]["command"] == "devxkit playwright"


def test_skills_reuse_existing_discovery(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    records = (
        SkillRecord(
            id="valid-skill",
            title="Valid",
            description=None,
            source="global",
            path=tmp_path / "valid" / "SKILL.md",
        ),
        SkillRecord(
            id="invalid-skill",
            title="Invalid",
            description=None,
            source="local",
            path=tmp_path / "invalid" / "SKILL.md",
            invalid_reason="missing description",
        ),
        SkillRecord(
            id="overridden-skill",
            title="Overridden",
            description=None,
            source="global",
            path=tmp_path / "overridden" / "SKILL.md",
            effective=False,
        ),
    )
    calls: list[Path] = []

    def fake_build_skills_index(start: Path):
        calls.append(start)
        return SimpleNamespace(records=records)

    monkeypatch.setattr(
        "devxkit.agent.capabilities.build_skills_index",
        fake_build_skills_index,
    )

    assert build_skill_capabilities(tmp_path) == [
        {"id": "invalid-skill", "source": "local", "status": "warn", "availability": "discovered"},
        {"id": "valid-skill", "source": "global", "status": "ready", "availability": "discovered"},
    ]
    assert calls == [tmp_path]


def test_release_policy_excludes_github_mcp() -> None:
    catalog = build_capabilities(REPO_ROOT, manifest_path=MANIFEST_PATH)
    summary = catalog["policies"]["releases"]["summary"]
    github = next(item for item in catalog["mcps"] if item["id"] == "github")

    assert "git + gh" in summary
    assert "Do not use GitHub MCP" in summary
    assert "publishing tags" in github["not_for"]
    assert "publishing GitHub releases" in github["not_for"]


def test_context7_policy_routes_upstream_docs_not_repository_analysis() -> None:
    mcps = {item["id"]: item for item in build_mcp_capabilities(MANIFEST_PATH)}
    context7 = mcps["context7"]
    use_when = " ".join(context7["use_when"]).lower()
    not_for = " ".join(context7["not_for"]).lower()

    assert "current library and framework documentation" in use_when
    assert "behavior or version may have changed" in use_when
    assert "upstream documentation" in use_when
    assert "local version sources" in use_when
    assert "this repository's actual code" in not_for
    assert "installed package version" in not_for
    assert "structural analysis and cross-file impact" in not_for
    assert "local symbol and reference operations" in not_for


def test_github_policy_routes_collaboration_not_git_or_release_publication() -> None:
    catalog = build_capabilities(REPO_ROOT, manifest_path=MANIFEST_PATH)
    github = next(item for item in catalog["mcps"] if item["id"] == "github")
    use_when = " ".join(github["use_when"]).lower()
    not_for = " ".join(github["not_for"]).lower()
    release_summary = catalog["policies"]["releases"]["summary"]

    for expected in ("github issues", "github pull requests", "github search", "repository files"):
        assert expected in use_when
    for expected in ("publishing tags", "publishing github releases", "local git operations"):
        assert expected in not_for
    assert "git + gh" in release_summary
    assert "Do not use GitHub MCP" in release_summary


def test_serena_and_gitnexus_policies_are_complementary() -> None:
    mcps = {item["id"]: item for item in build_mcp_capabilities(MANIFEST_PATH)}
    serena = mcps["serena"]
    gitnexus = mcps["gitnexus"]
    serena_use_when = " ".join(serena["use_when"]).lower()
    serena_not_for = " ".join(serena["not_for"]).lower()
    gitnexus_use_when = " ".join(gitnexus["use_when"]).lower()

    for expected in ("symbol-level", "definitions", "references", "rename", "overview"):
        assert expected in serena_use_when
    for expected in ("repository-wide structural impact", "graph-backed cross-file flows"):
        assert expected in serena_not_for
    assert "global architectural dependency analysis" in serena_not_for
    for expected in ("repository graph", "structural impact", "cross-file flows"):
        assert expected in gitnexus_use_when
    assert "exact canonical index freshness" in gitnexus_use_when
    gitnexus_not_for = " ".join(gitnexus["not_for"]).lower()
    assert "sole completeness" in gitnexus_not_for
    assert "when symbol identity matters across files" in serena_use_when


def test_catalog_validates_against_versioned_schema() -> None:
    catalog = build_capabilities(REPO_ROOT, manifest_path=MANIFEST_PATH)

    assert capabilities_schema_path().is_file()
    validate_capabilities_catalog(catalog)
    schema = json.loads(capabilities_schema_path().read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)

    invalid = {**catalog, "schema_version": 2}
    with pytest.raises(jsonschema.ValidationError):
        validate_capabilities_catalog(invalid)


def test_human_renderer_smoke() -> None:
    rendered = render_capabilities(_sample_catalog())

    assert rendered.startswith("devxkit agent capabilities\n")
    assert "MCPs (1)" in rendered
    assert "CLI (1)" in rendered
    assert "Skills (1)" in rendered
    assert "Release policy" in rendered
    assert rendered.endswith("\n")


def test_capabilities_json_is_pure_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.agent.cli.build_capabilities", lambda _start: _sample_catalog())

    result = runner.invoke(app, ["agent", "capabilities", "--json"])

    assert result.exit_code == 0, result.stdout + result.stderr
    assert result.stdout == json.dumps(_sample_catalog(), indent=2, ensure_ascii=False) + "\n"
    assert result.stdout.endswith("\n")
    assert not result.stdout.endswith("\n\n")


def test_capabilities_human_cli_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.agent.cli.build_capabilities", lambda _start: _sample_catalog())

    result = runner.invoke(app, ["agent", "capabilities"])

    assert result.exit_code == 0, result.stdout + result.stderr
    assert result.stdout.startswith("devxkit agent capabilities\n")
