"""Metadata persistence for prepared agent slices."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


class MetadataError(RuntimeError):
    """Raised when prepared slice metadata is missing or invalid."""


@dataclass(frozen=True)
class SliceMetadata:
    issue_number: int
    issue_title: str
    issue_url: str
    base_branch: str
    target_branch: str
    status: str
    created_by: str
    required_skills: tuple[str, ...] = ()


def metadata_path(run_dir: Path) -> Path:
    return run_dir / "metadata.toml"


def write_metadata(run_dir: Path, metadata: SliceMetadata) -> None:
    metadata_path(run_dir).write_text(_render_toml(metadata), encoding="utf-8")


def read_metadata(run_dir: Path) -> SliceMetadata:
    path = metadata_path(run_dir)
    if not path.is_file():
        raise MetadataError(f"metadata not found: {path}")
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise MetadataError(f"metadata is invalid: {path}") from error

    required = (
        "issue_number",
        "issue_title",
        "issue_url",
        "base_branch",
        "target_branch",
        "status",
        "created_by",
    )
    missing = [key for key in required if key not in payload]
    if missing:
        raise MetadataError(f"metadata is missing required field(s): {', '.join(missing)}")
    skills_payload = payload.get("skills")
    required_skills: tuple[str, ...] = ()
    if isinstance(skills_payload, dict):
        raw_required = skills_payload.get("required")
        if isinstance(raw_required, list):
            required_skills = tuple(
                str(item).strip()
                for item in raw_required
                if isinstance(item, str) and str(item).strip()
            )
    return SliceMetadata(
        issue_number=int(payload["issue_number"]),
        issue_title=str(payload["issue_title"]),
        issue_url=str(payload["issue_url"]),
        base_branch=str(payload["base_branch"]),
        target_branch=str(payload["target_branch"]),
        status=str(payload["status"]),
        created_by=str(payload["created_by"]),
        required_skills=required_skills,
    )


def _render_toml(metadata: SliceMetadata) -> str:
    lines = [
        f"issue_number = {metadata.issue_number}",
        f'issue_title = "{_escape(metadata.issue_title)}"',
        f'issue_url = "{_escape(metadata.issue_url)}"',
        f'base_branch = "{_escape(metadata.base_branch)}"',
        f'target_branch = "{_escape(metadata.target_branch)}"',
        f'status = "{_escape(metadata.status)}"',
        f'created_by = "{_escape(metadata.created_by)}"',
    ]
    if metadata.required_skills:
        lines.append("")
        lines.append("[skills]")
        rendered = ", ".join(f'"{_escape(skill_id)}"' for skill_id in metadata.required_skills)
        lines.append(f"required = [{rendered}]")
    lines.append("")
    return "\n".join(lines)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')
