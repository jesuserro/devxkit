"""Parse and validate compact agent handoffs."""

from __future__ import annotations

import re
from dataclasses import dataclass

REQUIRED_MARKERS = (
    "[TECHNICAL BRIEF]",
    "[DIRECTOR CONTRACT]",
    "[IMPLEMENTER HANDOFF]",
    "[ACCEPTANCE CRITERIA]",
    "[STOP CONDITIONS]",
)


def _normalize_section_key(value: str) -> str:
    """Casefold and collapse internal whitespace for exact section-title matching."""
    return " ".join(value.strip().split()).casefold()


# Canonical section titles (without brackets). Identity for the rest of devxkit.
_SECTION_TITLES: tuple[str, ...] = tuple(marker[1:-1] for marker in REQUIRED_MARKERS)

_CANONICAL_BY_KEY: dict[str, str] = {
    _normalize_section_key(title): f"[{title}]" for title in _SECTION_TITLES
}

_BRACKET_LINE = re.compile(r"^\[([^\]]+)\]\s*$")
_HEADING_LINE = re.compile(r"^(#{2,6})\s+(.+?)\s*$")


class HandoffError(ValueError):
    """Raised when a handoff is incomplete or ambiguous."""


@dataclass(frozen=True)
class ParsedHandoff:
    title: str
    body: str
    technical_brief: str
    director_contract: str
    implementer_handoff: str
    acceptance_criteria: str
    stop_conditions: str
    required_skills: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _DelimiterHit:
    canonical: str
    content_start: int
    raw: str
    kind: str


def infer_title(body: str) -> str | None:
    """Infer a useful issue title from a handoff body."""
    title_match = re.search(r"(?im)^Title:\s*(?P<title>.+?)\s*$", body)
    if title_match:
        return _clean_title(title_match.group("title"))

    for pattern in (r"(?m)^#\s+(?P<title>.+?)\s*$", r"(?m)^##\s+(?P<title>.+?)\s*$"):
        for heading_match in re.finditer(pattern, body):
            candidate = heading_match.group("title")
            # Do not treat accepted section headings as the issue title.
            if _normalize_section_key(candidate) in _CANONICAL_BY_KEY:
                continue
            return _clean_title(candidate)

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "[", "-", "*", "`")):
            continue
        if 8 <= len(line) <= 80 and len(line.split()) <= 12:
            return _clean_title(line)
    return None


def parse_handoff(body: str, *, title: str | None = None) -> ParsedHandoff:
    """Return a validated handoff split into its core sections."""
    normalized = body.replace("\r\n", "\n").strip()
    if not normalized:
        raise HandoffError("handoff body is empty")

    effective_title = _clean_title(title) if title else infer_title(normalized)
    if not effective_title:
        raise HandoffError("unable to infer issue title; pass --title")

    sections = _split_sections(normalized)
    return ParsedHandoff(
        title=effective_title,
        body=normalized,
        technical_brief=_require_content(sections, "[TECHNICAL BRIEF]"),
        director_contract=_require_content(sections, "[DIRECTOR CONTRACT]"),
        implementer_handoff=_require_content(sections, "[IMPLEMENTER HANDOFF]"),
        acceptance_criteria=_require_content(sections, "[ACCEPTANCE CRITERIA]"),
        stop_conditions=_require_content(sections, "[STOP CONDITIONS]"),
        required_skills=_parse_required_skills(normalized),
    )


def _clean_title(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().strip("#").strip()
    return cleaned or None


def _split_sections(body: str) -> dict[str, str]:
    hits = _find_delimiter_hits(body)
    _reject_duplicate_delimiters(hits)
    present = {hit.canonical for hit in hits}
    missing = [marker for marker in REQUIRED_MARKERS if marker not in present]
    if missing:
        raise HandoffError(_missing_sections_message(missing))

    sections: dict[str, str] = {}
    for index, hit in enumerate(hits):
        if index + 1 < len(hits):
            next_line_start = _delimiter_line_start(hits[index + 1], body)
        else:
            next_line_start = len(body)
        sections[hit.canonical] = body[hit.content_start : next_line_start].strip()
    return sections


def _delimiter_line_start(hit: _DelimiterHit, body: str) -> int:
    """Return the absolute start index of the delimiter line for this hit."""
    pos = hit.content_start
    if pos > 0 and body[pos - 1] == "\n":
        pos -= 1
    while pos > 0 and body[pos - 1] != "\n":
        pos -= 1
    return pos


def _find_delimiter_hits(body: str) -> list[_DelimiterHit]:
    hits: list[_DelimiterHit] = []
    offset = 0
    for line in body.splitlines(keepends=True):
        line_without_newline = line.rstrip("\r\n")
        newline_len = len(line) - len(line_without_newline)
        canonical, kind = _match_delimiter_line(line_without_newline)
        if canonical is not None and kind is not None:
            content_start = offset + len(line_without_newline) + newline_len
            hits.append(
                _DelimiterHit(
                    canonical=canonical,
                    content_start=content_start,
                    raw=line_without_newline,
                    kind=kind,
                )
            )
        offset += len(line)
    return hits


def _match_delimiter_line(line: str) -> tuple[str | None, str | None]:
    bracket = _BRACKET_LINE.fullmatch(line)
    if bracket:
        key = _normalize_section_key(bracket.group(1))
        canonical = _CANONICAL_BY_KEY.get(key)
        if canonical is not None:
            return canonical, "bracket"
        return None, None

    heading = _HEADING_LINE.fullmatch(line)
    if heading:
        key = _normalize_section_key(heading.group(2))
        canonical = _CANONICAL_BY_KEY.get(key)
        if canonical is not None:
            return canonical, "heading"
        return None, None

    return None, None


def _reject_duplicate_delimiters(hits: list[_DelimiterHit]) -> None:
    by_canonical: dict[str, list[_DelimiterHit]] = {}
    for hit in hits:
        by_canonical.setdefault(hit.canonical, []).append(hit)
    for canonical, group in by_canonical.items():
        if len(group) > 1:
            raise HandoffError(_ambiguous_section_message(canonical, group))


def _require_content(sections: dict[str, str], marker: str) -> str:
    content = sections.get(marker, "").strip()
    if not content:
        raise HandoffError(
            f"handoff section is empty: {marker}\n"
            f"  Canonical form: {marker}\n"
            f"  Also accepted: {_accepted_forms_for(marker)}"
        )
    return content


def _missing_sections_message(missing: list[str]) -> str:
    return "\n".join(
        [
            f"handoff is missing required section(s): {', '.join(missing)}",
            f"  Canonical form example: {missing[0]}",
            f"  Also accepted: {_accepted_forms_for(missing[0])}",
        ]
    )


def _ambiguous_section_message(canonical: str, hits: list[_DelimiterHit]) -> str:
    lines = [
        f"handoff section is ambiguous: {canonical}",
        "  Found multiple delimiters:",
    ]
    for hit in hits:
        lines.append(f"  - {hit.raw}")
    lines.extend(
        [
            "  Use exactly one delimiter per section.",
            f"  Canonical form: {canonical}",
        ]
    )
    return "\n".join(lines)


def _accepted_forms_for(canonical: str) -> str:
    title = canonical[1:-1]
    return f"[{title.casefold()}], ## {title}, ### {title.casefold()}"


def _parse_required_skills(body: str) -> tuple[str, ...]:
    from .slice_skills import parse_required_skills_from_body

    return parse_required_skills_from_body(body)
