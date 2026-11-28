"""Resolve and validate required skills for agent slices."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..compat import canonical_skill_id
from ..skills.discovery import build_skills_index, display_path, resolve_effective_skill
from ..skills.models import SkillRecord
from ..skills.parse import parse_skill_file
from .metadata import SliceMetadata, metadata_path

MAX_COMMAND_EXCERPT = 4
REQUIRED_SKILLS_HEADING = "## Required skills"
CONTEXT_PACK_FILENAME = "karpathy/context-pack.md"


class SkillsError(ValueError):
    """Raised when skill ids are invalid or ambiguous."""


def parse_skills_csv(value: str | None) -> tuple[str, ...]:
    """Parse a comma-separated `--skills` argument."""
    if value is None:
        return ()
    cleaned = value.strip()
    if not cleaned:
        raise SkillsError("skills list is empty; omit --skills or pass comma-separated ids")
    ids: list[str] = []
    for part in cleaned.split(","):
        item = part.strip()
        if not item:
            raise SkillsError("skills list contains empty entries")
        ids.append(item)
    return dedupe_skill_ids(ids)


def dedupe_skill_ids(skill_ids: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for skill_id in skill_ids:
        if skill_id not in seen:
            seen.add(skill_id)
            ordered.append(skill_id)
    return tuple(ordered)


def merge_skill_ids(*groups: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Merge skill id groups preserving order; earlier groups win on duplicates."""
    ordered: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for skill_id in group:
            if skill_id not in seen:
                seen.add(skill_id)
                ordered.append(skill_id)
    return tuple(ordered)


def merge_required_skills(
    project_enabled: tuple[str, ...] | list[str],
    handoff_required: tuple[str, ...] | list[str],
    cli_skills: tuple[str, ...] | list[str],
) -> tuple[str, ...]:
    """Merge project defaults, handoff skills, and CLI skills in that order."""
    return merge_skill_ids(project_enabled, handoff_required, cli_skills)


def load_project_enabled_skills(root: Path) -> tuple[str, ...]:
    """Return declared default skill ids from `[devxkit.skills].enabled`."""
    from ..skills.config import load_skills_config

    return load_skills_config(root).enabled


def parse_required_skills_from_body(body: str) -> tuple[str, ...]:
    """Parse an optional `Required skills:` block from a handoff or issue body."""
    match = re.search(
        r"(?im)^Required skills:\s*\n((?:[ \t]*[-*][ \t]+[^\n]+\n?)*)",
        body,
    )
    if not match:
        return ()
    ids: list[str] = []
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped.startswith(("-", "*")):
            continue
        item = stripped.lstrip("-*").strip()
        skill_id = item.split("—", 1)[0].split("--", 1)[0].strip()
        if skill_id:
            ids.append(skill_id)
    return dedupe_skill_ids(ids)


def append_required_skills_section(body: str, skill_ids: tuple[str, ...]) -> str:
    """Insert or replace the Required skills block with the effective skill list."""
    if not skill_ids:
        return body
    block_lines = ["Required skills:", *(f"- {skill_id}" for skill_id in skill_ids)]
    block = "\n".join(block_lines)
    match = re.search(
        r"(?im)^Required skills:\s*\n((?:[ \t]*[-*][ \t]+[^\n]+\n?)*)",
        body,
    )
    if match:
        prefix = body[: match.start()].rstrip()
        suffix = body[match.end() :].lstrip("\n")
        parts = [part for part in (prefix, block, suffix) if part]
        return "\n\n".join(parts).rstrip() + "\n"
    return body.rstrip() + "\n\n" + block + "\n"


def resolve_required_skills(root: Path, skill_ids: tuple[str, ...]) -> tuple[SkillRecord, ...]:
    """Validate skill ids against discovery and return effective records."""
    if not skill_ids:
        return ()
    index = build_skills_index(root)
    records: list[SkillRecord] = []
    for skill_id in skill_ids:
        record = resolve_effective_skill(index, skill_id)
        if record is None:
            raise SkillsError(f"Unknown skill: {skill_id}\nRun: devxkit skills list")
        records.append(record)
    return tuple(records)


def extract_skill_commands(
    skill_path: Path, *, limit: int = MAX_COMMAND_EXCERPT
) -> tuple[str, ...]:
    """Extract a few `devxkit ...` commands from the skill's Commands section."""
    parsed = parse_skill_file(skill_path)
    commands: list[str] = []
    in_commands = False
    for raw_line in parsed.content.splitlines():
        line = raw_line.strip()
        if line.startswith("## Commands"):
            in_commands = True
            continue
        if in_commands and line.startswith("## "):
            break
        if not in_commands:
            continue
        if line.startswith("- `") and "`" in line[3:]:
            command = line[3:].split("`", 1)[0].strip()
            if command.startswith("devxkit "):
                commands.append(command)
        if len(commands) >= limit:
            break
    return tuple(commands)


def render_required_skills_section(
    records: tuple[SkillRecord, ...],
    *,
    project_root: Path,
    dotfiles_root: Path | None,
) -> str:
    """Render the Required skills section for context-pack.md."""
    if not records:
        return ""

    lines = [
        "## Required skills",
        "",
        "These skills are command-first recipes for this slice.",
        "",
        "| Skill | Source | Path |",
        "| --- | --- | --- |",
    ]
    for record in records:
        path = display_path(
            record.path,
            project_root=project_root,
            dotfiles_root=dotfiles_root,
        )
        lines.append(f"| {record.id} | {record.source} | {path} |")

    lines.extend(["", "### Skill excerpts", ""])
    for record in records:
        parsed = parse_skill_file(record.path)
        lines.append(f"#### {record.id}")
        if parsed.description:
            lines.append("")
            lines.append(parsed.description)
        commands = extract_skill_commands(record.path)
        if commands:
            lines.append("")
            lines.append("Commands:")
            lines.extend(f"- `{command}`" for command in commands)
        lines.append("")
        lines.append(f"Full skill: `devxkit skills show {record.id}`")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


@dataclass(frozen=True)
class RequiredSkillsValidation:
    """Result of validating declared required skills for a prepared slice."""

    status: str
    skills: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.status != "fail"

    @property
    def summary(self) -> str:
        if self.status == "skip":
            return "none declared"
        if self.status == "pass":
            count = len(self.skills)
            return f"{count} resolve and are present in context-pack"
        return self.issues[0] if self.issues else "validation failed"


def validate_required_skills_for_slice(
    run_dir: Path,
    project_root: Path,
    metadata: SliceMetadata,
) -> RequiredSkillsValidation:
    """Validate metadata required skills against discovery and context-pack."""
    issues = list(_metadata_skills_format_issues(run_dir))
    required = metadata.required_skills

    if not required:
        if issues:
            return RequiredSkillsValidation(status="fail", issues=tuple(issues))
        return RequiredSkillsValidation(status="skip")

    if len(required) != len(set(required)):
        issues.append("duplicate required skills in metadata")

    if issues:
        return RequiredSkillsValidation(status="fail", skills=required, issues=tuple(issues))

    index = build_skills_index(project_root)
    for skill_id in required:
        if resolve_effective_skill(index, skill_id) is None:
            issues.append(f"unknown skill {skill_id!r}")

    if issues:
        issues.append("Run: devxkit skills list")
        return RequiredSkillsValidation(status="fail", skills=required, issues=tuple(issues))

    context_pack = run_dir / CONTEXT_PACK_FILENAME
    if not context_pack.is_file():
        return RequiredSkillsValidation(
            status="fail",
            skills=required,
            issues=(
                "context-pack.md missing",
                f"Run: devxkit agent slice prepare {metadata.issue_number}",
            ),
        )

    content = context_pack.read_text(encoding="utf-8")
    if not _has_required_skills_section(content):
        return RequiredSkillsValidation(
            status="fail",
            skills=required,
            issues=(
                "context-pack.md missing Required skills section",
                f"Run: devxkit agent slice prepare {metadata.issue_number}",
            ),
        )

    for skill_id in required:
        if not _skill_id_in_context_pack(content, skill_id):
            issues.append(f"context-pack.md missing required skill: {skill_id}")

    if issues:
        return RequiredSkillsValidation(status="fail", skills=required, issues=tuple(issues))

    return RequiredSkillsValidation(status="pass", skills=required)


def _metadata_skills_format_issues(run_dir: Path) -> tuple[str, ...]:
    path = metadata_path(run_dir)
    if not path.is_file():
        return ()
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return ("metadata is invalid",)

    skills_payload = payload.get("skills")
    if skills_payload is None:
        return ()
    if not isinstance(skills_payload, dict):
        return ("invalid [skills] section in metadata",)

    raw_required = skills_payload.get("required")
    if raw_required is None:
        return ()
    if not isinstance(raw_required, list):
        return ("invalid [skills].required in metadata",)

    issues: list[str] = []
    for item in raw_required:
        if not isinstance(item, str):
            issues.append("invalid required skill entry in metadata")
        elif not item.strip():
            issues.append("empty required skill entry in metadata")
    return tuple(issues)


def _skill_id_in_context_pack(content: str, skill_id: str) -> bool:
    if re.search(rf"\|\s*{re.escape(skill_id)}\s*\|", content):
        return True
    if f"#### {skill_id}" in content:
        return True
    canonical = canonical_skill_id(skill_id)
    return canonical != skill_id and _skill_id_in_context_pack(content, canonical)


def _has_required_skills_section(content: str) -> bool:
    return any(line.strip() == REQUIRED_SKILLS_HEADING for line in content.splitlines())
