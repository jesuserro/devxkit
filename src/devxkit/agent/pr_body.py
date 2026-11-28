"""Analyze and validate PR body files for agent slices."""

import re
from dataclasses import dataclass
from pathlib import Path

from .templates import render_pr_body

_CLOSE_MARKER = re.compile(r"closes\s+#(?P<number>\d+)\.?", re.IGNORECASE)
_SUMMARY_SECTION = re.compile(r"(?is)##\s+summary\s*\n(.*?)(?=\n##|\Z)")
_EMPTY_BULLET = re.compile(r"(?m)^-\s*$")
_TEMPLATE_MARKERS = ("# commands run",)


@dataclass(frozen=True)
class PrBodyStatus:
    """Readiness report for a PR body file."""

    ready: bool
    has_close_marker: bool
    will_append_close_marker: bool
    issues: tuple[str, ...]


@dataclass(frozen=True)
class PrBodyWriteResult:
    """Outcome of writing or preserving a slice PR body file."""

    written: bool
    preserved: bool
    forced: bool
    message: str | None = None


def should_preserve_pr_body(existing_body: str, generated_template: str) -> bool:
    """Return True when an existing PR body should not be overwritten."""
    if not existing_body.strip():
        return False
    return _normalize_for_compare(existing_body) != _normalize_for_compare(generated_template)


def write_pr_body_file(
    path: Path,
    generated_template: str,
    *,
    force: bool = False,
) -> PrBodyWriteResult:
    """Write pr-body.md from template unless an edited body should be preserved."""
    if force:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(generated_template, encoding="utf-8")
        return PrBodyWriteResult(
            written=True,
            preserved=False,
            forced=True,
            message="Regenerated pr-body.md because --force-pr-body was set.",
        )

    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(generated_template, encoding="utf-8")
        return PrBodyWriteResult(written=True, preserved=False, forced=False)

    existing = path.read_text(encoding="utf-8")
    if should_preserve_pr_body(existing, generated_template):
        return PrBodyWriteResult(
            written=False,
            preserved=True,
            forced=False,
            message=(
                "pr-body.md already exists and appears edited; preserving it. "
                "Use --force-pr-body to regenerate it."
            ),
        )

    path.write_text(generated_template, encoding="utf-8")
    return PrBodyWriteResult(written=True, preserved=False, forced=False)


def analyze_pr_body(body: str, issue_number: int, *, root: Path) -> PrBodyStatus:
    """Return a factual readiness report without mutating the body file."""
    issues: list[str] = []
    has_close = _has_close_marker(body, issue_number)
    will_append = not has_close

    for marker in _TEMPLATE_MARKERS:
        if marker in body:
            issues.append(f"template marker still present: {marker}")

    if _EMPTY_BULLET.search(body):
        issues.append("unfilled bullet placeholder (-)")

    summary = _summary_text(body, issue_number)
    if not summary:
        issues.append("summary section is empty")

    if _looks_like_generated_template(body, issue_number, root):
        issues.append("body still matches the generated pr-body.md template")

    return PrBodyStatus(
        ready=not issues,
        has_close_marker=has_close,
        will_append_close_marker=will_append,
        issues=tuple(issues),
    )


def effective_pr_body(body: str, issue_number: int) -> str:
    """Return a PR body containing one close marker for the issue."""
    marker = f"Closes #{issue_number}"
    if marker.lower() in body.lower():
        return body
    return body.rstrip() + f"\n\n{marker}.\n"


def _has_close_marker(body: str, issue_number: int) -> bool:
    return any(int(match.group("number")) == issue_number for match in _CLOSE_MARKER.finditer(body))


def _summary_text(body: str, issue_number: int) -> str:
    match = _SUMMARY_SECTION.search(body)
    if match is None:
        return ""
    content = match.group(1).strip()
    content = _CLOSE_MARKER.sub("", content).strip()
    content = re.sub(rf"(?i)#{issue_number}\b", "", content).strip()
    return content


def _looks_like_generated_template(body: str, issue_number: int, root: Path) -> bool:
    template = render_pr_body(root, issue_number)
    normalized_body = _normalize_for_compare(body)
    normalized_template = _normalize_for_compare(template)
    return normalized_body == normalized_template


def _normalize_for_compare(body: str) -> str:
    lines = [line.rstrip() for line in body.replace("\r\n", "\n").strip().splitlines()]
    return "\n".join(lines)
