"""Parse and render GitNexus analyze output for devxkit."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SUCCESS_RE = re.compile(r"Repository indexed successfully \(([\d.]+)s\)")
ALREADY_UP_TO_DATE_RE = re.compile(r"Already up to date")
STATS_RE = re.compile(r"^\s*([\d,]+) nodes \| ([\d,]+) edges \| (\d+) clusters \| (\d+) flows\s*$")
SKIPPED_RE = re.compile(r"Skipped (\d+) large files")
SKIPPED_PATH_RE = re.compile(r"^\s*-\s+(.+)$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
INFORMATIVE_PREFIXES = ("Warning:", "Note:", "Tip:")


@dataclass
class GitNexusAnalyzeSummary:
    parsed: bool = False
    already_up_to_date: bool = False
    duration_s: str | None = None
    nodes: str | None = None
    edges: str | None = None
    clusters: str | None = None
    flows: str | None = None
    path: str | None = None
    skipped_large_count: int | None = None
    skipped_paths: list[str] = field(default_factory=list)
    informative_lines: list[str] = field(default_factory=list)


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _append_informative(summary: GitNexusAnalyzeSummary, line: str) -> None:
    stripped = line.strip()
    if not stripped:
        return
    if stripped in summary.informative_lines:
        return
    if any(stripped.startswith(prefix) for prefix in INFORMATIVE_PREFIXES):
        summary.informative_lines.append(stripped)
        return
    if "GITNEXUS_VERBOSE=1" in stripped or "GITNEXUS_MAX_FILE_SIZE" in stripped:
        summary.informative_lines.append(stripped)


def parse_gitnexus_output(text: str) -> GitNexusAnalyzeSummary:
    summary = GitNexusAnalyzeSummary()
    if not text:
        return summary

    lines = [_strip_ansi(line) for line in text.splitlines()]

    for index, line in enumerate(lines):
        success_match = SUCCESS_RE.search(line)
        if not success_match:
            continue

        summary.duration_s = success_match.group(1)
        for stats_index in range(index + 1, min(index + 6, len(lines))):
            stats_match = STATS_RE.match(lines[stats_index])
            if not stats_match:
                continue
            summary.nodes = stats_match.group(1)
            summary.edges = stats_match.group(2)
            summary.clusters = stats_match.group(3)
            summary.flows = stats_match.group(4)
            if stats_index + 1 < len(lines):
                path_line = lines[stats_index + 1].strip()
                if path_line and not path_line.startswith("Warning"):
                    summary.path = path_line
            break

        summary.parsed = summary.duration_s is not None and summary.nodes is not None
        break

    if not summary.parsed:
        for line in lines:
            if ALREADY_UP_TO_DATE_RE.search(line):
                summary.already_up_to_date = True
                summary.parsed = True
                break

    for line in lines:
        skipped_match = SKIPPED_RE.search(line)
        if skipped_match:
            summary.skipped_large_count = int(skipped_match.group(1))
            continue

        path_match = SKIPPED_PATH_RE.match(line)
        if path_match and summary.skipped_large_count:
            summary.skipped_paths.append(path_match.group(1))
            continue

        _append_informative(summary, line)

    return summary


def render_default(summary: GitNexusAnalyzeSummary) -> list[str]:
    lines = ["STEP  analyzing repository with GitNexus"]
    if summary.already_up_to_date:
        lines.append("OK    repository already up to date")
        for informative in summary.informative_lines:
            if informative.startswith("Warning:"):
                lines.append(f"WARN  {informative}")
        return lines

    lines.append("OK    repository indexed")
    if summary.nodes is not None:
        lines.append(f"      nodes: {summary.nodes}")
    if summary.edges is not None:
        lines.append(f"      edges: {summary.edges}")
    if summary.clusters is not None:
        lines.append(f"      clusters: {summary.clusters}")
    if summary.flows is not None:
        lines.append(f"      flows: {summary.flows}")
    if summary.path:
        lines.append(f"      path: {summary.path}")
    if summary.duration_s is not None:
        lines.append(f"      duration: {summary.duration_s}s")

    if summary.skipped_large_count:
        lines.append(
            f"WARN  skipped large files: {summary.skipped_large_count} (use --verbose to list)"
        )

    for informative in summary.informative_lines:
        if informative.startswith("Warning:"):
            lines.append(f"WARN  {informative}")

    return lines


def render_verbose(summary: GitNexusAnalyzeSummary) -> list[str]:
    lines = render_default(summary)
    if summary.already_up_to_date:
        lines.append("      info: GitNexus reported no index changes")
        return lines

    for path in summary.skipped_paths:
        lines.append(f"      skipped: {path}")
    for informative in summary.informative_lines:
        if informative.startswith("Warning:"):
            continue
        lines.append(f"      info: {informative}")
    return lines
