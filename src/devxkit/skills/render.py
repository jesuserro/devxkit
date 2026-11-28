"""Human-readable rendering for skills CLI output."""

from __future__ import annotations

from typing import Any

from ..output import render_json
from .discovery import display_path
from .distribution import DistributionResult
from .models import DoctorReport, SkillRecord, SkillsIndex, SkillsPathsInfo


def render_distribution(result: DistributionResult) -> str:
    lines = [f"Source: {result.source}", f"Target: {result.target}"]
    if result.dry_run:
        lines.append("Mode: dry-run")
    elif result.has_conflicts:
        lines.append("Mode: blocked (no changes applied)")
    lines.extend(
        f"{action.status.upper()} {action.skill_id}: {action.message or action.destination}"
        for action in result.actions
    )
    counts = {
        status: sum(action.status == status for action in result.actions)
        for status in ("created", "updated", "unchanged", "removed", "conflict")
    }
    lines.append("Summary: " + ", ".join(f"{key}={value}" for key, value in counts.items()))
    return "\n".join(lines) + "\n"


def render_distribution_json(result: DistributionResult) -> str:
    return render_json(
        {
            "source": str(result.source),
            "target": str(result.target),
            "dry_run": result.dry_run,
            "applied": result.applied,
            "has_conflicts": result.has_conflicts,
            "actions": [
                {
                    "skill_id": action.skill_id,
                    "status": action.status,
                    "destination": str(action.destination),
                    "message": action.message or None,
                }
                for action in result.actions
            ],
        }
    )


def render_skills_table(records: tuple[SkillRecord, ...], index: SkillsIndex) -> str:
    if not records:
        return "No skills found.\n"

    headers = ("Skill", "Source", "Category", "Path")
    rows: list[tuple[str, str, str, str]] = []
    for record in records:
        category = record.category or "-"
        rows.append(
            (
                record.id,
                record.source,
                category,
                display_path(
                    record.path,
                    project_root=index.paths.project_root,
                    dotfiles_root=index.paths.dotfiles_root,
                ),
            )
        )

    widths = [
        max(len(headers[idx]), *(len(row[idx]) for row in rows)) for idx in range(len(headers))
    ]
    lines = [
        "  ".join(header.ljust(widths[idx]) for idx, header in enumerate(headers)),
    ]
    for row in rows:
        lines.append("  ".join(value.ljust(widths[idx]) for idx, value in enumerate(row)))
    return "\n".join(lines) + "\n"


def render_skills_list_json(records: tuple[SkillRecord, ...], index: SkillsIndex) -> str:
    payload = {
        "skills": [
            {
                "id": record.id,
                "title": record.title,
                "description": record.description,
                "source": record.source,
                "category": record.category,
                "path": display_path(
                    record.path,
                    project_root=index.paths.project_root,
                    dotfiles_root=index.paths.dotfiles_root,
                ),
                "effective": record.effective,
            }
            for record in records
        ]
    }
    return render_json(payload)


def render_show_json(record: SkillRecord, index: SkillsIndex, content: str) -> str:
    payload = {
        "skill": {
            "id": record.id,
            "title": record.title,
            "description": record.description,
            "source": record.source,
            "category": record.category,
            "path": display_path(
                record.path,
                project_root=index.paths.project_root,
                dotfiles_root=index.paths.dotfiles_root,
            ),
            "content": content,
        }
    }
    return render_json(payload)


def render_paths(index: SkillsIndex) -> str:
    paths = index.paths
    lines = [
        f"Project root: {paths.project_root}",
        f"Legacy Dotfiles skills root: {paths.dotfiles_root or 'unresolved'}",
        f"Global skills: {paths.global_skills or 'missing'}",
        "Local skills: .agents/skills",
        "Legacy local: .agent/skills",
    ]
    if paths.configured_paths:
        configured = ", ".join(str(path) for path in paths.configured_paths)
        lines.append(f"Configured paths: {configured}")
    else:
        lines.append("Configured paths: none")
    if paths.external_agents_skills is not None:
        lines.append("External ~/.agents/skills: ignored")
    else:
        lines.append("External ~/.agents/skills: absent")
    return "\n".join(lines) + "\n"


def render_paths_json(paths: SkillsPathsInfo) -> str:
    payload: dict[str, Any] = {
        "project_root": str(paths.project_root),
        "dotfiles_root": str(paths.dotfiles_root) if paths.dotfiles_root else None,
        "global_skills": str(paths.global_skills) if paths.global_skills else None,
        "local_skills": ".agents/skills",
        "legacy_local_skills": ".agent/skills",
        "configured_paths": [str(path) for path in paths.configured_paths],
        "external_agents_skills": "ignored"
        if paths.external_agents_skills is not None
        else "absent",
    }
    return render_json(payload)


def render_doctor(report: DoctorReport) -> str:
    lines = [f"{check.state:<5} {check.name}: {check.message}" for check in report.checks]
    if report.invalid_skills:
        lines.append("")
        lines.append("Invalid skills:")
        for record in report.invalid_skills:
            lines.append(f"  - {record.id}: {record.invalid_reason}")
    return "\n".join(lines) + "\n"


def render_doctor_json(report: DoctorReport) -> str:
    payload = {
        "checks": [
            {"name": check.name, "state": check.state, "message": check.message}
            for check in report.checks
        ],
        "duplicate_ids": list(report.duplicate_ids),
        "invalid_skills": [
            {"id": record.id, "path": str(record.path), "reason": record.invalid_reason}
            for record in report.invalid_skills
        ],
    }
    return render_json(payload)
