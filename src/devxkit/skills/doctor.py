"""Read-only diagnostics for skill discovery."""

from __future__ import annotations

from .discovery import build_skills_index
from .models import DoctorCheck, DoctorReport, SkillRecord, SkillsIndex


def build_doctor_report(start_path=None) -> DoctorReport:
    from pathlib import Path

    index = build_skills_index(start_path or Path.cwd())
    checks: list[DoctorCheck] = []

    if index.paths.dotfiles_root is not None:
        checks.append(
            DoctorCheck(
                name="Dotfiles skills override",
                state="INFO",
                message=str(index.paths.dotfiles_root),
            )
        )

    if index.paths.global_skills is None:
        checks.append(
            DoctorCheck(
                name="Global skills path",
                state="WARN",
                message="missing or unreadable packaged skills",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="Global skills path",
                state="OK",
                message=str(index.paths.global_skills),
            )
        )

    checks.append(
        DoctorCheck(
            name="Project root",
            state="OK",
            message=str(index.paths.project_root),
        )
    )

    if index.paths.local_skills.is_dir():
        checks.append(
            DoctorCheck(
                name="Project skills path",
                state="OK",
                message=str(index.paths.local_skills),
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="Project skills path",
                state="INFO",
                message="missing (.agents/skills/)",
            )
        )

    if index.legacy_local_present:
        checks.append(
            DoctorCheck(
                name="Legacy .agent/skills",
                state="WARN",
                message="present; migrate skills to .agents/skills/",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="Legacy .agent/skills",
                state="OK",
                message="absent",
            )
        )

    missing_configured = [path for path in index.paths.configured_paths if not path.is_dir()]
    if index.paths.configured_paths and missing_configured:
        checks.append(
            DoctorCheck(
                name="Configured paths",
                state="WARN",
                message=f"missing: {', '.join(str(path) for path in missing_configured)}",
            )
        )
    elif index.paths.configured_paths:
        checks.append(
            DoctorCheck(
                name="Configured paths",
                state="OK",
                message=f"{len(index.paths.configured_paths)} configured",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="Configured paths",
                state="OK",
                message="none",
            )
        )

    if index.duplicate_ids:
        checks.append(
            DoctorCheck(
                name="Duplicate skill IDs",
                state="WARN",
                message=", ".join(index.duplicate_ids),
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="Duplicate skill IDs",
                state="OK",
                message="none",
            )
        )

    invalid_skills = _invalid_skills(index)
    if invalid_skills:
        checks.append(
            DoctorCheck(
                name="Invalid SKILL.md",
                state="WARN",
                message=f"{len(invalid_skills)} file(s)",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="Invalid SKILL.md",
                state="OK",
                message="none",
            )
        )

    if index.paths.external_agents_skills is not None:
        checks.append(
            DoctorCheck(
                name="External ~/.agents/skills",
                state="INFO",
                message="ignored (external user-level catalog)",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="External ~/.agents/skills",
                state="INFO",
                message="absent",
            )
        )

    return DoctorReport(
        checks=tuple(checks),
        duplicate_ids=index.duplicate_ids,
        invalid_skills=tuple(invalid_skills),
    )


def doctor_exit_code(report: DoctorReport, *, strict: bool) -> int:
    if any(check.state == "FAIL" for check in report.checks):
        return 1
    if strict and any(check.state == "WARN" for check in report.checks):
        return 1
    return 0


def _invalid_skills(index: SkillsIndex) -> list[SkillRecord]:
    return [record for record in index.records if record.invalid_reason]
