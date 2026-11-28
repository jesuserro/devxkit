"""Read-only harness inventory for implementer orientation."""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from devxkit.context.inspect_make import ADOPTION_TARGETS, collect_make_targets_from_root
from devxkit.context.inspect_package_scripts import inspect_package_scripts
from devxkit.gitnexus.freshness import (
    GitRunner,
    build_gitnexus_freshness,
    classify_gitnexus_freshness,
    freshness_for_inventory,
)
from devxkit.output import render_json
from devxkit.paths import maybe_workstationkit_root
from devxkit.project import configured_context_output_dir
from devxkit.skills.discovery import build_skills_index
from devxkit.tools.status import ToolchainStatusReport, build_toolchain_status

from .config import AgentConfig, AgentConfigError, load_agent_config
from .validation_targets import (
    ValidationCommandsReport,
    assess_validation_commands,
    format_validation_commands_doctor_message,
)

INVENTORY_SCHEMA_VERSION = 1
INVENTORY_GENERATOR = "devxkit agent inventory"

MutabilityEffect = Literal["READ_ONLY", "WRITES", "EXECUTES", "MUTATES_GIT", "NETWORK"]
ContextPresence = Literal["PRESENT", "MISSING", "UNKNOWN"]

__all__ = [
    "LIFECYCLE_ENTRIES",
    "build_inventory",
    "classify_gitnexus_freshness",
    "render_inventory",
    "render_inventory_json",
]


@dataclass(frozen=True, slots=True)
class LifecycleEntry:
    id: str
    command: str
    effects: tuple[MutabilityEffect, ...]
    summary: str


# Declarative mutability for implementer journey entrypoints only.
LIFECYCLE_ENTRIES: tuple[LifecycleEntry, ...] = (
    LifecycleEntry(
        id="agent_doctor",
        command="devxkit agent doctor",
        effects=("READ_ONLY",),
        summary="Workflow readiness checks",
    ),
    LifecycleEntry(
        id="agent_inventory",
        command="devxkit agent inventory",
        effects=("READ_ONLY",),
        summary="Harness inventory for the current repository",
    ),
    LifecycleEntry(
        id="agent_preflight",
        command="devxkit agent preflight",
        effects=("READ_ONLY",),
        summary="Git HEAD/branch/dirty/worktree/upstream/open-PR workspace identity",
    ),
    LifecycleEntry(
        id="agent_postflight",
        command="devxkit agent postflight",
        effects=("READ_ONLY",),
        summary="Exact HEAD plus existing validation/PR facts for an issue",
    ),
    LifecycleEntry(
        id="agent_capabilities",
        command="devxkit agent capabilities",
        effects=("READ_ONLY",),
        summary="MCP / CLI / skills catalog (not repo harness inventory)",
    ),
    LifecycleEntry(
        id="slice_prepare",
        command="devxkit agent slice prepare",
        effects=("WRITES",),
        summary="Writes .agent-runs artifacts",
    ),
    LifecycleEntry(
        id="slice_start",
        command="devxkit agent slice start",
        effects=("MUTATES_GIT",),
        summary="Creates/checks out feature branch and remote tracking",
    ),
    LifecycleEntry(
        id="agent_validate",
        command="devxkit agent validate",
        effects=("EXECUTES",),
        summary="Runs authoritative [devxkit.agent.validation] commands",
    ),
    LifecycleEntry(
        id="agent_run",
        command="devxkit agent run",
        effects=("EXECUTES", "NETWORK"),
        summary="Invokes configured agent backend",
    ),
    LifecycleEntry(
        id="context_build",
        command="devxkit context build",
        effects=("WRITES",),
        summary="Generates context pack under configured output dir",
    ),
)


@dataclass(frozen=True, slots=True)
class InventoryDeps:
    load_config: Callable[[Path], AgentConfig] = load_agent_config
    find_project_toml: Callable[[Path], Path | None] | None = None
    # Public payloads retain the ``dotfiles_root`` key for schema v1 compatibility.
    resolve_dotfiles: Callable[[], Path | None] = maybe_workstationkit_root
    build_tools: Callable[[Path, Path | None], ToolchainStatusReport] = build_toolchain_status
    build_skills: Callable[[Path], Any] = build_skills_index
    inspect_packages: Callable[[Path], Any] = inspect_package_scripts
    context_output_dir: Callable[[Path], str] = configured_context_output_dir
    collect_make_targets: Callable[[Path], set[str]] = collect_make_targets_from_root
    assess_validation: Callable[[Path, tuple[str, ...]], ValidationCommandsReport] = (
        assess_validation_commands
    )
    git_run: GitRunner | None = None


def build_inventory(root: Path, *, deps: InventoryDeps | None = None) -> dict[str, Any]:
    """Build a read-only inventory of harness offerings for ``root``."""
    effective = deps or InventoryDeps()
    resolved_root = root.expanduser().resolve()
    find_toml = effective.find_project_toml or _find_project_toml

    project_toml = find_toml(resolved_root)
    project_section = _build_project_section(resolved_root, project_toml, effective)
    validation_section = _build_validation_section(resolved_root, project_section, effective)
    native_hints = _build_native_hints(resolved_root, effective)
    tools_section = _build_tools_section(resolved_root, effective)
    skills_section = _build_skills_section(resolved_root, effective)
    context_section = _build_context_section(resolved_root, effective)
    gitnexus_section = _build_gitnexus_section(resolved_root, git_run=effective.git_run)
    lifecycle = [
        {
            "id": entry.id,
            "command": entry.command,
            "effects": list(entry.effects),
            "summary": entry.summary,
        }
        for entry in LIFECYCLE_ENTRIES
    ]
    diagnostics = [
        {
            "command": "devxkit agent doctor",
            "effects": ["READ_ONLY"],
            "purpose": "Agent workflow readiness",
        },
        {
            "command": "devxkit agent preflight",
            "effects": ["READ_ONLY"],
            "purpose": "Current Git workspace identity for isolated agents",
        },
        {
            "command": "devxkit agent postflight",
            "effects": ["READ_ONLY"],
            "purpose": "Exact HEAD + existing validation/PR summary for an issue",
        },
        {
            "command": "devxkit project doctor",
            "effects": ["READ_ONLY"],
            "purpose": "Project adoption / stack signals",
        },
        {
            "command": "devxkit tools status",
            "effects": ["READ_ONLY"],
            "purpose": "Project toolchain versions; optional legacy mise",
        },
        {
            "command": "devxkit gitnexus status",
            "effects": ["READ_ONLY"],
            "purpose": "GitNexus index freshness (structured)",
        },
        {
            "command": "devxkit skills list",
            "effects": ["READ_ONLY"],
            "purpose": "Effective skill catalog",
        },
        {
            "command": "devxkit agent capabilities",
            "effects": ["READ_ONLY"],
            "purpose": "MCP / external CLI / skills catalog",
        },
    ]

    diagnostics.append(
        {
            "command": "devxkit catalog text",
            "effects": ["READ_ONLY"],
            "purpose": "Human and AI knowledge catalog",
        }
    )
    if "gitnexus-status" in (native_hints["make"].get("adoption_targets_present") or []):
        diagnostics.append(
            {
                "command": "make gitnexus-status",
                "effects": ["READ_ONLY"],
                "purpose": "Project Makefile GitNexus diagnostics",
            }
        )

    return {
        "schema_version": INVENTORY_SCHEMA_VERSION,
        "generator": INVENTORY_GENERATOR,
        "root": str(resolved_root),
        "project": project_section,
        "lifecycle": lifecycle,
        "validation": validation_section,
        "native_hints": native_hints,
        "tools": tools_section,
        "gitnexus": gitnexus_section,
        "context": context_section,
        "skills": skills_section,
        "diagnostics": diagnostics,
    }


def render_inventory_json(inventory: Mapping[str, Any]) -> str:
    return render_json(dict(inventory))


def render_inventory(inventory: Mapping[str, Any]) -> str:
    """Compact human-readable inventory."""
    project = inventory["project"]
    validation = inventory["validation"]
    tools = inventory["tools"]
    gitnexus = inventory["gitnexus"]
    context = inventory["context"]
    skills = inventory["skills"]
    native = inventory["native_hints"]

    lines: list[str] = [
        "devxkit agent inventory (read-only)",
        f"Root: {inventory['root']}",
        "",
        "Project contract",
        f"  .project.toml       {project['project_toml']}",
    ]
    if project.get("authority"):
        lines.append(f"  authority           {project['authority']}")
    sections = project.get("sections_present") or []
    if sections:
        lines.append(f"  sections            {', '.join(sections)}")
    lines.append(f"  validation          {validation['command_count']} commands")
    lines.append(f"  runs dir            {project.get('runs_dir') or '-'}")
    if project.get("config_error"):
        lines.append(f"  config error        {project['config_error']}")

    lines.extend(("", "Lifecycle (native CI; prepared-slice commands are optional legacy)"))
    for entry in inventory["lifecycle"]:
        effects = ",".join(entry["effects"])
        lines.append(f"  {entry['command']:<28} {effects}")

    lines.extend(("", "Validation"))
    lines.append("  role                authoritative ([devxkit.agent.validation])")
    lines.append(f"  count               {validation['command_count']}")
    if validation.get("authority"):
        lines.append(f"  authority           {validation['authority']}")
    if validation.get("static_status"):
        detail = validation.get("static_detail", "")
        lines.append(f"  static check        {validation['static_status']}: {detail}")
    for command in validation.get("commands") or []:
        lines.append(f"  - {command}")

    lines.extend(("", "Native hints (evidence only)"))
    package = native.get("package_scripts") or {}
    if package.get("present"):
        scripts = package.get("scripts") or []
        shown = ", ".join(scripts[:12]) if scripts else "(none)"
        if len(scripts) > 12:
            shown += f", … (+{len(scripts) - 12})"
        lines.append(f"  package scripts     {shown}")
    else:
        lines.append("  package scripts     absent")
    make = native.get("make") or {}
    if make.get("makefile_present"):
        adoption = make.get("adoption_targets_present") or []
        adoption_text = ", ".join(adoption) if adoption else "(none of known targets)"
        lines.append(f"  make adoption        {adoption_text}")
    else:
        lines.append("  make                absent")

    lines.extend(("", "Tools"))
    if tools.get("available"):
        for owner, names in (tools.get("by_owner") or {}).items():
            label = "mise (legacy)" if owner == "mise" else owner
            lines.append(f"  {label:<6} {', '.join(names)}")
        lines.append("  details             devxkit tools status")
    else:
        lines.append(f"  status              unavailable ({tools.get('detail', 'unknown')})")
        lines.append("  details             devxkit tools status")

    lines.extend(("", "Structural analysis"))
    lines.append(f"  GitNexus index      {gitnexus['index_state']}")
    if gitnexus.get("reason"):
        lines.append(f"  reason              {gitnexus['reason']}")
    lines.append("  risk inference      not derived from freshness (see coverage skill)")
    if gitnexus["index_state"] == "STALE_VS_HEAD":
        lines.append("  stale_vs_head       informational, not a failure or risk inference")
    if gitnexus.get("hint"):
        lines.append(f"  hint                {gitnexus['hint']}")

    lines.extend(("", "Context"))
    lines.append(f"  output dir          {context.get('output_dir')}")
    lines.append(f"  status              {context.get('status')}")
    lines.append("  entrypoint          devxkit context build (WRITES, optional)")

    lines.extend(("", "Skills"))
    lines.append(f"  effective           {skills.get('effective_count', 0)}")
    lines.append(f"  entrypoint          {skills.get('entrypoint', 'devxkit skills list')}")

    lines.extend(("", "Diagnostics (pointers; not executed)"))
    for item in inventory["diagnostics"]:
        lines.append(f"  - {item['command']}  # {item['purpose']}")

    lines.append("")
    return "\n".join(lines)


def _build_project_section(
    root: Path,
    project_toml: Path | None,
    deps: InventoryDeps,
) -> dict[str, Any]:
    section: dict[str, Any] = {
        "root": str(root),
        "project_toml": "present" if project_toml is not None else "missing",
        "authority": str(project_toml) if project_toml is not None else None,
        "sections_present": [],
        "runs_dir": None,
        "config_error": None,
        "using_defaults": project_toml is None,
    }
    if project_toml is not None:
        section["sections_present"] = _detect_project_sections(project_toml)
    try:
        config = deps.load_config(root)
    except AgentConfigError as error:
        section["config_error"] = str(error)
        section["runs_dir"] = None
        return section
    section["runs_dir"] = config.runs_dir
    return section


def _build_validation_section(
    root: Path,
    project_section: Mapping[str, Any],
    deps: InventoryDeps,
) -> dict[str, Any]:
    try:
        config = deps.load_config(root)
        commands = config.validation_commands
        config_error = None
    except AgentConfigError as error:
        commands = ()
        config_error = str(error)

    report = deps.assess_validation(root, commands)
    status, detail = format_validation_commands_doctor_message(commands, report)
    assessments = [
        {"command": item.command, "status": item.status, "detail": item.detail}
        for item in report.assessments
    ]
    return {
        "role": "authoritative",
        "authority": project_section.get("authority"),
        "command_count": len(commands),
        "commands": list(commands),
        "static_status": status,
        "static_detail": detail,
        "assessments": assessments,
        "config_error": config_error,
        "note": (
            "Native package/Make hints are evidence only; validation commands are authoritative."
        ),
    }


def _build_native_hints(root: Path, deps: InventoryDeps) -> dict[str, Any]:
    package = deps.inspect_packages(root)
    makefile = root / "Makefile"
    make_payload: dict[str, Any]
    if makefile.is_file():
        targets = frozenset(deps.collect_make_targets(root))
        adoption = [name for name in ADOPTION_TARGETS if name in targets]
        make_payload = {
            "makefile_present": True,
            "adoption_targets_present": adoption,
            "adoption_targets_checked": list(ADOPTION_TARGETS),
        }
    else:
        make_payload = {
            "makefile_present": False,
            "adoption_targets_present": [],
            "adoption_targets_checked": list(ADOPTION_TARGETS),
        }
    return {
        "role": "evidence_only",
        "package_scripts": {
            "present": package.package_json_present,
            "scripts": list(package.scripts),
            "package_manager": package.package_manager,
            "error": package.error,
        },
        "make": make_payload,
    }


def _build_tools_section(root: Path, deps: InventoryDeps) -> dict[str, Any]:
    dotfiles_root = deps.resolve_dotfiles()
    report = deps.build_tools(root, dotfiles_root)
    by_owner: dict[str, list[str]] = {"uv": [], "mise": []}
    rows: list[dict[str, Any]] = []
    for row in report.rows:
        by_owner.setdefault(row.owner, []).append(row.name)
        rows.append(
            {
                "name": row.name,
                "owner": row.owner,
                "declared": row.declared,
                "locked": row.locked,
                "effective": row.effective,
                "status": row.status,
                "legacy": row.legacy,
            }
        )
    payload: dict[str, Any] = {
        "available": True,
        "project_root": str(report.root),
        "entrypoint": "devxkit tools status",
        "by_owner": {owner: names for owner, names in by_owner.items() if names},
        "rows": rows,
        "notes": list(report.notes),
    }
    if dotfiles_root is not None:
        payload["dotfiles_root"] = str(dotfiles_root)
    return payload


def _build_skills_section(root: Path, deps: InventoryDeps) -> dict[str, Any]:
    index = deps.build_skills(root)
    effective = [record for record in index.records if record.effective]
    return {
        "effective_count": len(effective),
        "entrypoint": "devxkit skills list",
        "note": "No semantic ranking; use skills list/show for details.",
    }


def _build_context_section(root: Path, deps: InventoryDeps) -> dict[str, Any]:
    output_dir = deps.context_output_dir(root)
    path = Path(output_dir)
    if not path.is_absolute():
        path = root / path
    if path.is_dir():
        status: ContextPresence = "PRESENT"
    elif path.exists():
        status = "UNKNOWN"
    else:
        status = "MISSING"
    return {
        "output_dir": output_dir,
        "status": status,
        "entrypoint": "devxkit context build",
        "note": (
            "Presence only; not a freshness verdict. "
            "MISSING is optional; run devxkit context build explicitly if needed."
        ),
    }


def _build_gitnexus_section(
    root: Path,
    *,
    git_run: GitRunner | None,
) -> dict[str, Any]:
    report = build_gitnexus_freshness(root, git_run=git_run)
    return freshness_for_inventory(report)


def _detect_project_sections(path: Path) -> list[str]:
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    interesting = ("project", "devxkit", "devx", "context", "db", "commands")
    return [name for name in interesting if name in payload]


def _find_project_toml(start: Path) -> Path | None:
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    while True:
        candidate = current / ".project.toml"
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None
