"""Read-only capability catalog for implementer agents."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..assets import mcp_manifest_path
from ..output import render_json
from ..skills.discovery import build_skills_index

CAPABILITIES_SCHEMA_VERSION = 1
CAPABILITIES_SCHEMA_FILENAME = "capabilities.schema.v1.json"
RELEASE_POLICY = (
    "Use devxkit release as the governed release publisher over git + gh. "
    "Do not use GitHub MCP to publish tags or releases."
)

McpHint = Mapping[str, tuple[str, ...]]
MCP_HINTS: dict[str, McpHint] = {
    "context7": {
        "use_when": (
            "current library and framework documentation",
            "APIs whose behavior or version may have changed",
            "upstream documentation",
            "on demand after local version sources do not answer",
        ),
        "not_for": (
            "facts about this repository's actual code",
            "repository structural analysis and cross-file impact",
            "local symbol and reference operations",
            "the first lookup for an installed package version",
        ),
    },
    "dagster": {
        "use_when": ("Dagster definitions, runs, assets, and GraphQL introspection",),
        "not_for": ("general database queries",),
    },
    "docker": {
        "use_when": ("Docker Desktop MCP tools and container workflows",),
        "not_for": ("host package installation",),
    },
    "excalidraw_canvas": {
        "use_when": ("editable Excalidraw canvas diagrams",),
        "not_for": ("general raster image generation",),
    },
    "fetch": {
        "use_when": ("read-only HTTP retrieval",),
        "not_for": ("browser interaction or authenticated workflows",),
    },
    "filesystem": {
        "use_when": ("files within the configured MCP allowlist",),
        "not_for": ("paths outside the configured allowlist",),
    },
    "git": {
        "use_when": ("repository-local Git inspection and operations",),
        "not_for": ("GitHub issues, pull requests, tags, or releases",),
    },
    "github": {
        "use_when": (
            "GitHub issues",
            "GitHub pull requests",
            "GitHub search",
            "repository files and content hosted on GitHub",
        ),
        "not_for": (
            "publishing tags",
            "publishing GitHub releases",
            "local Git operations",
        ),
    },
    "gitnexus": {
        "use_when": (
            "repository graph, structural impact, and cross-file flows",
            "architecture and blast-radius navigation after exact canonical index freshness",
        ),
        "not_for": (
            "precise LSP symbol operations",
            "sole completeness evidence for callers, tests or edit risk",
        ),
    },
    "serena": {
        "use_when": (
            "symbol-level code navigation",
            "definitions and references",
            "symbol-aware rename and refactoring",
            "code and symbol overview without reading whole files",
            "targeted semantic exploration",
            "when symbol identity matters across files",
        ),
        "not_for": (
            "repository-wide structural impact analysis",
            "graph-backed cross-file flows",
            "global architectural dependency analysis",
        ),
    },
    "grafana": {
        "use_when": ("Grafana dashboards, datasources, Explore, and incidents",),
        "not_for": ("raw service configuration management",),
    },
    "loki": {
        "use_when": ("Loki log queries and log investigation",),
        "not_for": ("metrics or distributed traces",),
    },
    "minio": {
        "use_when": ("MinIO object storage inspection and operations",),
        "not_for": ("local filesystem operations",),
    },
    "obsidian": {
        "use_when": ("Obsidian vault notes, tags, and frontmatter",),
        "not_for": ("arbitrary files outside the configured vault",),
    },
    "opentelemetry": {
        "use_when": ("OpenTelemetry semantic conventions and telemetry backends",),
        "not_for": ("application code instrumentation changes",),
    },
    "playwright": {
        "use_when": ("browser automation and rendered UI validation",),
        "not_for": ("plain HTTP retrieval",),
    },
    "postgres": {
        "use_when": ("PostgreSQL schema and query work with a configured connection",),
        "not_for": ("Trino or non-PostgreSQL engines",),
    },
    "prometheus": {
        "use_when": ("Prometheus metrics and PromQL queries",),
        "not_for": ("logs or distributed traces",),
    },
    "sequential-thinking": {
        "use_when": ("explicit structured decomposition of complex reasoning",),
        "not_for": ("repository facts or external documentation",),
    },
    "store_etl_ops": {
        "use_when": ("Store ETL operational diagnostics and project-specific workflows",),
        "not_for": ("generic orchestration outside Store ETL",),
    },
    "tempo": {
        "use_when": ("Tempo distributed trace queries and investigation",),
        "not_for": ("logs or metrics",),
    },
    "trino": {
        "use_when": ("Trino catalogs, schemas, and queries with a configured connection",),
        "not_for": ("direct PostgreSQL administration",),
    },
}

CLI_CAPABILITIES: tuple[dict[str, Any], ...] = (
    {
        "id": "devxkit",
        "command": "devxkit",
        "probe": None,
        "availability": "declared",
        "use_when": ("governed project and agent workflows",),
        "not_for": ("broad package installation or system reconciliation",),
    },
    {
        "id": "git",
        "command": "git",
        "probe": "git",
        "availability": "discovered",
        "use_when": ("local version-control operations",),
        "not_for": ("GitHub API operations",),
    },
    {
        "id": "gh",
        "command": "gh",
        "probe": "gh",
        "availability": "discovered",
        "use_when": ("GitHub issues, pull requests, tags, and releases",),
        "not_for": (),
    },
    {
        "id": "gitnexus",
        "command": "devxkit gitnexus",
        "probe": None,
        "availability": "declared",
        "use_when": ("GitNexus status and governed index operations",),
        "not_for": ("automatic index refresh without authorization",),
    },
    {
        "id": "playwright",
        "command": "devxkit playwright",
        "probe": None,
        "availability": "declared",
        "use_when": ("Docker-backed browser automation and diagnostics",),
        "not_for": ("installing browsers on the host",),
    },
    {
        "id": "docker",
        "command": "docker",
        "probe": "docker",
        "availability": "discovered",
        "use_when": ("container runtime and Compose operations",),
        "not_for": ("Docker Desktop MCP publication policy",),
    },
    {
        "id": "uv",
        "command": "uv",
        "probe": "uv",
        "availability": "discovered",
        "use_when": ("Python project environments, locks, and tools",),
        "not_for": ("system package management",),
    },
    {
        "id": "codex",
        "command": "codex",
        "probe": "codex",
        "use_when": ("Explicitly assigned coding worker",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "claude",
        "command": "claude",
        "probe": "claude",
        "use_when": ("Explicitly assigned Claude Code worker",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "opencode",
        "command": "opencode",
        "probe": "opencode",
        "use_when": ("Explicitly assigned OpenCode worker",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "cursor",
        "command": "cursor-agent",
        "probe": "cursor-agent",
        "use_when": ("Explicitly assigned Cursor CLI worker",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "nix",
        "command": "nix",
        "probe": "nix",
        "use_when": ("Inspect declarative workstation tooling",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "home-manager",
        "command": "home-manager",
        "probe": "home-manager",
        "use_when": ("Inspect or apply authorized workstation configuration",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "neon",
        "command": "neon",
        "probe": "neon",
        "use_when": ("Authorized Neon project operations",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "vercel",
        "command": "vercel",
        "probe": "vercel",
        "use_when": ("Authorized Vercel project operations",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "cloudflared",
        "command": "cloudflared",
        "probe": "cloudflared",
        "use_when": ("Authorized Cloudflare tunnel operations",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "node",
        "command": "node",
        "probe": "node",
        "use_when": ("Node.js runtime",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "npm",
        "command": "npm",
        "probe": "npm",
        "use_when": ("Node package tooling",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "python",
        "command": "python3",
        "probe": "python3",
        "use_when": ("Python runtime",),
        "not_for": ("inferring account authorization or model quota",),
    },
    {
        "id": "mise",
        "command": "mise",
        "probe": "mise",
        "availability": "discovered",
        "legacy": True,
        "use_when": ("repo-pinned CLI tools in an explicit legacy compatibility checkout",),
        "not_for": ("uv, Ruff, ty, pytest, Node, or npm ownership",),
    },
    {
        "id": "chezmoi",
        "command": "chezmoi",
        "probe": "chezmoi",
        "availability": "discovered",
        "legacy": True,
        "use_when": ("legacy dotfile inspection (retired in WorkstationKit)",),
        "not_for": ("unapproved apply operations",),
    },
)


class CapabilitiesError(RuntimeError):
    """Raised when the canonical capability sources are invalid."""


def capabilities_schema_path() -> Path:
    return Path(__file__).resolve().parent / "schemas" / CAPABILITIES_SCHEMA_FILENAME


@lru_cache
def load_capabilities_schema() -> dict[str, Any]:
    return json.loads(capabilities_schema_path().read_text(encoding="utf-8"))


def validate_capabilities_catalog(catalog: dict[str, Any]) -> None:
    """Validate a catalog against the public v1 JSON Schema."""
    import jsonschema

    jsonschema.validate(instance=catalog, schema=load_capabilities_schema())


def build_mcp_capabilities(
    manifest_path: Path,
    *,
    hints: Mapping[str, McpHint] = MCP_HINTS,
) -> list[dict[str, Any]]:
    """Build deterministic agent-facing MCP entries from the canonical manifest."""
    manifest = _load_manifest(manifest_path)
    raw_mcps = manifest.get("mcps")
    if not isinstance(raw_mcps, list):
        raise CapabilitiesError("MCP manifest must contain a mcps list")

    descriptions: dict[str, str] = {}
    for entry in raw_mcps:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise CapabilitiesError("each MCP manifest entry must have a string id")
        mcp_id = entry["id"].strip()
        if not mcp_id:
            raise CapabilitiesError("MCP manifest ids must not be empty")
        if mcp_id in descriptions:
            raise CapabilitiesError(f"duplicate MCP id in manifest: {mcp_id}")
        description = entry.get("description")
        descriptions[mcp_id] = description.strip() if isinstance(description, str) else mcp_id

    orphan_hints = sorted(set(hints) - set(descriptions))
    if orphan_hints:
        raise CapabilitiesError(
            f"MCP hints reference unknown manifest ids: {', '.join(orphan_hints)}"
        )

    result: list[dict[str, Any]] = []
    for mcp_id in sorted(descriptions):
        hint = hints.get(mcp_id)
        use_when = hint.get("use_when", ()) if hint else (descriptions[mcp_id],)
        not_for = hint.get("not_for", ()) if hint else ()
        result.append(
            {
                "id": mcp_id,
                "status": "unknown",
                "availability": "declared",
                "use_when": list(use_when),
                "not_for": list(not_for),
            }
        )
    return result


def build_cli_capabilities(
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> list[dict[str, Any]]:
    """Report command presence without executing or installing tools."""
    result: list[dict[str, Any]] = []
    for definition in CLI_CAPABILITIES:
        probe = definition["probe"]
        status = "ready" if probe is None or which(str(probe)) is not None else "missing"
        entry: dict[str, Any] = {
            "id": definition["id"],
            "command": definition["command"],
            "status": status,
            "availability": definition.get("availability", "discovered"),
            "use_when": list(definition["use_when"]),
            "not_for": list(definition["not_for"]),
        }
        if definition.get("legacy"):
            entry["legacy"] = True
        result.append(entry)
    return result


def build_skill_capabilities(start: Path) -> list[dict[str, str]]:
    """Reuse canonical skills discovery and expose effective records only."""
    index = build_skills_index(start)
    records = sorted(
        (record for record in index.records if record.effective),
        key=lambda record: (record.id, record.source),
    )
    return [
        {
            "id": record.id,
            "source": record.source,
            "status": "warn" if record.invalid_reason else "ready",
            "availability": "discovered",
        }
        for record in records
    ]


def build_capabilities(
    start: Path,
    *,
    manifest_path: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Build the public capability catalog from canonical read-only sources."""
    effective_manifest = manifest_path or mcp_manifest_path()

    return {
        "schema_version": CAPABILITIES_SCHEMA_VERSION,
        "generator": "devxkit agent capabilities",
        "mcps": build_mcp_capabilities(effective_manifest),
        "cli": build_cli_capabilities(which=which),
        "skills": build_skill_capabilities(start),
        "policies": {"releases": {"summary": RELEASE_POLICY}},
    }


def render_capabilities_json(catalog: dict[str, Any]) -> str:
    return render_json(catalog)


def render_capabilities(catalog: dict[str, Any]) -> str:
    """Render a compact human-readable catalog."""
    mcps = catalog["mcps"]
    cli = catalog["cli"]
    skills = catalog["skills"]
    release_summary = catalog["policies"]["releases"]["summary"]
    lines = ["devxkit agent capabilities", "", f"MCPs ({len(mcps)})"]
    lines.extend(_render_human_entry(item) for item in mcps)
    lines.extend(("", f"CLI ({len(cli)})"))
    lines.extend(_render_human_entry(item, include_command=True) for item in cli)
    lines.extend(("", f"Skills ({len(skills)})"))
    lines.extend(f"- {item['id']}: {item['status']} ({item['source']})" for item in skills)
    lines.extend(("", "Release policy", str(release_summary)))
    return "\n".join(lines) + "\n"


def _render_human_entry(item: Mapping[str, Any], *, include_command: bool = False) -> str:
    suffix = f" [{item['command']}]" if include_command else ""
    availability = item.get("availability", "declared")
    legacy = " (legacy)" if item.get("legacy") else ""
    use_when = "; ".join(str(value) for value in item["use_when"])
    not_for = "; ".join(str(value) for value in item["not_for"]) or "-"
    return (
        f"- {item['id']}{legacy}: {item['status']}{suffix} "
        f"| availability: {availability} | use when: {use_when} | not for: {not_for}"
    )


def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise CapabilitiesError(f"unable to read MCP manifest {path}: {error}") from error
    if not isinstance(payload, dict):
        raise CapabilitiesError("MCP manifest root must be a mapping")
    return payload
