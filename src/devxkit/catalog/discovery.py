"""Build a deterministic catalog from canonical DevXKit sources."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from typer.main import Typer, get_command

from ..agent.capabilities import (
    MCP_HINTS,
    build_cli_capabilities,
    build_mcp_capabilities,
)
from ..agent.inventory import LIFECYCLE_ENTRIES
from ..assets import mcp_manifest_path
from ..skills.discovery import build_skills_index
from .models import Catalog, CliEntry, CommandEntry, McpEntry, RunbookEntry, SkillEntry

LEGACY_GROUP_PREFIXES = (
    "dotfiles",
    "profile",
    "agent dispatch",
    "agent callback",
    "agent slice",
    "agent ops",
    "agent run",
    "agent validate",
)

# Extra safety metadata, not a second CLI inventory. Unclassified != read-only.
COMMAND_EFFECTS = {
    "devxkit agent status": ("READ_ONLY",),
    "devxkit agent tail": ("READ_ONLY",),
    "devxkit tools status": ("READ_ONLY",),
    "devxkit gitnexus status": ("READ_ONLY",),
    "devxkit gitnexus refresh": ("WRITES", "EXECUTES"),
    "devxkit gitnexus analyze": ("WRITES", "EXECUTES"),
    "devxkit gitnexus refresh-pending": ("WRITES", "EXECUTES"),
    "devxkit catalog text": ("READ_ONLY",),
    "devxkit catalog json": ("READ_ONLY",),
    "devxkit catalog export": ("WRITES",),
    "devxkit agent usage quota": ("READ_ONLY", "EXECUTES"),
    "devxkit task list": ("READ_ONLY", "NETWORK"),
    "devxkit task plan": ("READ_ONLY", "NETWORK"),
    "devxkit ci plan": ("READ_ONLY",),
    "devxkit ci status": ("READ_ONLY",),
    "devxkit ci observe": ("READ_ONLY",),
    "devxkit ci run": ("WRITES", "EXECUTES"),
    "devxkit ci recover": ("WRITES", "EXECUTES"),
    "devxkit event poll": ("WRITES", "NETWORK"),
    "devxkit event run-once": ("WRITES", "NETWORK"),
    "devxkit event status": ("READ_ONLY",),
    "devxkit event wait-receipt": ("READ_ONLY",),
    "devxkit event write-receipt": ("WRITES",),
    "devxkit event wake-private": ("WRITES", "NETWORK"),
    "devxkit ecosystem status": ("READ_ONLY", "EXECUTES", "NETWORK"),
    "devxkit dashboard build": ("WRITES", "EXECUTES", "NETWORK"),
    "devxkit route plan": ("READ_ONLY", "EXECUTES"),
    "devxkit route status": ("READ_ONLY",),
    "devxkit route claim": ("WRITES",),
    "devxkit route handoff": ("WRITES",),
    "devxkit workers plan": ("READ_ONLY",),
    "devxkit workers status": ("READ_ONLY", "EXECUTES", "NETWORK"),
    "devxkit workers run": ("WRITES", "EXECUTES", "NETWORK"),
    "devxkit workers evidence": ("READ_ONLY", "EXECUTES", "NETWORK"),
    "devxkit herdr native-observe": ("READ_ONLY", "EXECUTES"),
    "devxkit herdr native-launch": ("WRITES", "EXECUTES"),
    "devxkit herdr osc7501 contract": ("READ_ONLY",),
    "devxkit herdr osc7501 encode": ("READ_ONLY",),
    "devxkit herdr osc7501 decode": ("READ_ONLY",),
    "devxkit herdr cockpit status": ("READ_ONLY", "EXECUTES"),
    "devxkit herdr cockpit panes": ("READ_ONLY", "EXECUTES"),
    "devxkit herdr cockpit observe": ("WRITES", "EXECUTES"),
    "devxkit herdr cockpit reconcile": ("WRITES", "EXECUTES"),
    "devxkit herdr cockpit cleanup": ("WRITES", "EXECUTES"),
    "devxkit herdr cockpit link": ("WRITES", "EXECUTES"),
    "devxkit delivery gate": ("READ_ONLY", "NETWORK"),
    "devxkit delivery status": ("READ_ONLY", "NETWORK"),
    "devxkit delivery preflight": ("READ_ONLY", "NETWORK"),
    "devxkit release plan": ("READ_ONLY",),
    "devxkit release create": ("MUTATES_GIT", "NETWORK"),
    "devxkit skills install": ("WRITES",),
    "devxkit skills export": ("WRITES",),
    "devxkit context refresh": ("WRITES", "NETWORK"),
    "devxkit db snapshot": ("WRITES", "NETWORK"),
}


def build_catalog(root: Path | None = None) -> Catalog:
    """Build the catalog from the Typer tree, manifests, and skill discovery."""
    from ..main import app as main_app

    start = root or Path.cwd()
    commands = _build_command_entries(main_app)
    mcps = _build_mcp_entries()
    cli = _build_cli_entries()
    skills = _build_skill_entries(start)
    runbooks = _build_runbook_entries(skills)
    notes = (
        "Commands are discovered from the real Typer tree; no manually maintained second list.",
        "MCP statuses are declared intent only; runtime availability is not verified.",
        "Declared catalog intent, native client discovery and observed tool calls "
        "are separate evidence. Discover installed tools; do not call them on every task.",
        "CLI presence is discovered from PATH; no auth probes or secret inspection.",
        "Skills are discovered from packaged and project-local sources; "
        "discovery does not prove harness loading.",
        "Current workflow: ChatGPT Director -> authorized CLI worker -> isolated worktree "
        "-> native tests -> PR -> automatic CI -> merge -> final gate. "
        "DIL is frozen; no callback, bridge, or Delivery Pack is required.",
        "Unclassified effects are unknown, not read-only. Inspect command --help before execution.",
        "Runbooks: use devxkit skills show ID for the full portable procedure; "
        "repository docs/runbooks/ covers the Director workflow and final gate.",
    )
    return Catalog(
        commands=commands,
        mcps=mcps,
        cli=cli,
        skills=skills,
        runbooks=runbooks,
        notes=notes,
    )


def _build_command_entries(app: Typer, prefix: str = "devxkit") -> tuple[CommandEntry, ...]:
    entries: list[CommandEntry] = []
    effects_by_command: dict[str, tuple[str, ...]] = {
        entry.command: entry.effects for entry in LIFECYCLE_ENTRIES
    }
    effects_by_command.update(COMMAND_EFFECTS)

    def visit(node: Any, path: str) -> None:
        if getattr(node, "hidden", False):
            return
        children = getattr(node, "commands", None)
        if children:
            for name, child in sorted(children.items()):
                visit(child, f"{path} {name}")
            return
        legacy = any(
            path == f"devxkit {item}" or path.startswith(f"devxkit {item} ")
            for item in LEGACY_GROUP_PREFIXES
        )
        entries.append(
            CommandEntry(
                path=path,
                help=_first_line(node.help or node.short_help or ""),
                effects=effects_by_command.get(path, ("UNCLASSIFIED",)),
                legacy=legacy,
            )
        )

    visit(get_command(app), prefix)
    return tuple(entries)


def _build_mcp_entries() -> tuple[McpEntry, ...]:
    manifest_path = mcp_manifest_path()
    raw_mcps = build_mcp_capabilities(manifest_path, hints=MCP_HINTS)
    return tuple(
        McpEntry(
            id=item["id"],
            description=_mcp_description(item["id"], manifest_path),
            status=item["status"],
            availability=item.get("availability", "declared"),
            use_when=tuple(item["use_when"]),
            not_for=tuple(item["not_for"]),
        )
        for item in raw_mcps
    )


def _mcp_description(mcp_id: str, manifest_path: Path) -> str:
    import yaml

    try:
        payload = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return mcp_id
    if not isinstance(payload, dict):
        return mcp_id
    for entry in payload.get("mcps", ()):
        if isinstance(entry, dict) and entry.get("id") == mcp_id:
            description = entry.get("description")
            if isinstance(description, str):
                return description
    return mcp_id


def _build_cli_entries() -> tuple[CliEntry, ...]:
    raw_cli = build_cli_capabilities()
    return tuple(
        CliEntry(
            id=item["id"],
            command=item["command"],
            status=item["status"],
            availability=item.get("availability", "discovered"),
            legacy=bool(item.get("legacy")),
            use_when=tuple(item["use_when"]),
            not_for=tuple(item["not_for"]),
        )
        for item in raw_cli
    )


def _build_skill_entries(start: Path) -> tuple[SkillEntry, ...]:
    index = build_skills_index(start)
    records = sorted(index.records, key=lambda record: (record.id, record.source))
    return tuple(
        SkillEntry(
            id=record.id,
            title=record.title,
            description=record.description,
            source=record.source,
            status="warn" if record.invalid_reason else "ready",
            availability="discovered",
            effective=record.effective,
            invalid_reason=record.invalid_reason,
        )
        for record in records
    )


def _build_runbook_entries(skills: tuple[SkillEntry, ...]) -> tuple[RunbookEntry, ...]:
    return tuple(
        RunbookEntry(
            id=skill.id,
            title=skill.title,
            source=skill.source,
            kind="skill",
            description=skill.description,
        )
        for skill in skills
        if skill.effective and not skill.invalid_reason
    )


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0].strip() if lines else ""


def catalog_to_dict(catalog: Catalog) -> dict[str, Any]:
    return {
        "schema_version": catalog.schema_version,
        "generator": catalog.generator,
        "commands": [
            {
                "path": entry.path,
                "help": entry.help,
                "effects": list(entry.effects),
                "legacy": entry.legacy,
            }
            for entry in catalog.commands
        ],
        "mcps": [
            {
                "id": entry.id,
                "description": entry.description,
                "status": entry.status,
                "availability": entry.availability,
                "use_when": list(entry.use_when),
                "not_for": list(entry.not_for),
            }
            for entry in catalog.mcps
        ],
        "cli": [
            {
                "id": entry.id,
                "command": entry.command,
                "status": entry.status,
                "availability": entry.availability,
                "legacy": entry.legacy,
                "use_when": list(entry.use_when),
                "not_for": list(entry.not_for),
            }
            for entry in catalog.cli
        ],
        "skills": [
            {
                "id": entry.id,
                "title": entry.title,
                "description": entry.description,
                "source": entry.source,
                "status": entry.status,
                "availability": entry.availability,
                "effective": entry.effective,
                "invalid_reason": entry.invalid_reason,
            }
            for entry in catalog.skills
        ],
        "runbooks": [
            {
                "id": entry.id,
                "title": entry.title,
                "source": entry.source,
                "kind": entry.kind,
                "description": entry.description,
            }
            for entry in catalog.runbooks
        ],
        "notes": list(catalog.notes),
    }
