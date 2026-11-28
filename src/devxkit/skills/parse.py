"""Minimal SKILL.md parsing without external YAML dependencies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

KEBAB_CASE_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


@dataclass(frozen=True, slots=True)
class ParsedSkill:
    skill_id: str
    title: str
    description: str | None
    content: str
    frontmatter_name: str | None
    frontmatter_name_invalid: bool
    missing_title: bool
    missing_sections: bool


def is_valid_kebab_case(value: str) -> bool:
    return bool(value and KEBAB_CASE_PATTERN.fullmatch(value))


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse a simple `---` frontmatter block when present."""
    if not text.startswith("---"):
        return {}, text

    newline = text.find("\n")
    if newline == -1:
        return {}, text

    closing = text.find("\n---\n", newline + 1)
    if closing == -1:
        closing = text.find("\n---\r\n", newline + 1)
        if closing == -1:
            return {}, text
        body_start = closing + len("\n---\r\n")
    else:
        body_start = closing + len("\n---\n")

    metadata: dict[str, str] = {}
    frontmatter = text[newline + 1 : closing]
    for raw_line in frontmatter.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        cleaned = value.strip().strip('"').strip("'")
        metadata[key.strip()] = cleaned

    return metadata, text[body_start:]


def extract_title(body: str) -> str | None:
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith("# "):
            title = line[2:].strip()
            return title or None
    return None


def extract_description(body: str, metadata: dict[str, str]) -> str | None:
    if metadata.get("description"):
        return metadata["description"]
    past_title = False
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if line.startswith("# "):
            past_title = True
            continue
        if not past_title:
            continue
        if not line or line.startswith("#"):
            continue
        return line
    return None


def has_section_heading(body: str) -> bool:
    return any(line.strip().startswith("## ") for line in body.splitlines())


def resolve_skill_id(metadata: dict[str, str], directory_name: str) -> tuple[str, str | None, bool]:
    """Return skill id, optional frontmatter name, and whether frontmatter name is invalid."""
    frontmatter_name = metadata.get("name")
    if frontmatter_name:
        if is_valid_kebab_case(frontmatter_name):
            return frontmatter_name, frontmatter_name, False
        return directory_name, frontmatter_name, True
    return directory_name, None, False


def parse_skill_file(path: Path) -> ParsedSkill:
    content = path.read_text(encoding="utf-8", errors="replace")
    metadata, body = parse_frontmatter(content)
    directory_name = path.parent.name
    skill_id, frontmatter_name, frontmatter_invalid = resolve_skill_id(metadata, directory_name)
    title = extract_title(body)
    description = extract_description(body, metadata)
    return ParsedSkill(
        skill_id=skill_id,
        title=title or skill_id,
        description=description,
        content=content,
        frontmatter_name=frontmatter_name,
        frontmatter_name_invalid=frontmatter_invalid,
        missing_title=title is None,
        missing_sections=not has_section_heading(body),
    )


def validation_reason(parsed: ParsedSkill) -> str | None:
    if parsed.missing_title:
        return "missing title heading (# ...)"
    if parsed.missing_sections:
        return "missing section heading (## ...)"
    if parsed.frontmatter_name_invalid:
        return f"invalid frontmatter name {parsed.frontmatter_name!r}; expected kebab-case"
    return None
