"""Static hygiene checks for [devxkit.agent.validation].commands."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from devxkit.context.command_detection import filter_simple_make_targets
from devxkit.context.inspect_make import collect_make_targets_from_root

AssessmentStatus = Literal["ok", "warn", "unverifiable"]


@dataclass(frozen=True, slots=True)
class ValidationCommandAssessment:
    command: str
    status: AssessmentStatus
    detail: str


@dataclass(frozen=True, slots=True)
class ValidationCommandsReport:
    assessments: tuple[ValidationCommandAssessment, ...]

    @property
    def warnings(self) -> tuple[ValidationCommandAssessment, ...]:
        return tuple(item for item in self.assessments if item.status == "warn")

    @property
    def unverifiable(self) -> tuple[ValidationCommandAssessment, ...]:
        return tuple(item for item in self.assessments if item.status == "unverifiable")

    @property
    def verified(self) -> tuple[ValidationCommandAssessment, ...]:
        return tuple(item for item in self.assessments if item.status == "ok")


def assess_validation_commands(
    root: Path,
    commands: tuple[str, ...],
) -> ValidationCommandsReport:
    """Assess configured validation commands without executing them."""
    makefile = root / "Makefile"
    make_targets = frozenset(collect_make_targets_from_root(root)) if makefile.is_file() else None

    assessments = tuple(
        assess_validation_command(command, make_targets=make_targets) for command in commands
    )
    return ValidationCommandsReport(assessments=assessments)


def assess_validation_command(
    command: str,
    *,
    make_targets: frozenset[str] | None,
) -> ValidationCommandAssessment:
    """Classify one validation command as ok, warn, or not statically verifiable."""
    stripped = command.strip()
    if not stripped:
        return ValidationCommandAssessment(
            command=command,
            status="warn",
            detail="empty validation command",
        )

    make_target = _simple_make_target(stripped)
    if make_target is None:
        return ValidationCommandAssessment(
            command=stripped,
            status="unverifiable",
            detail="not statically verifiable",
        )

    if make_targets is None:
        return ValidationCommandAssessment(
            command=stripped,
            status="unverifiable",
            detail="Make target not statically verifiable (no Makefile)",
        )

    if make_target in make_targets:
        return ValidationCommandAssessment(
            command=stripped,
            status="ok",
            detail=f"Make target exists: {make_target}",
        )

    return ValidationCommandAssessment(
        command=stripped,
        status="warn",
        detail=f"unknown Make target: {make_target}",
    )


def format_validation_commands_doctor_message(
    commands: tuple[str, ...],
    report: ValidationCommandsReport,
) -> tuple[Literal["OK", "WARN"], str]:
    """Return doctor status and compact message for validation commands."""
    if not commands:
        return "WARN", "none configured in [devxkit.agent.validation]"

    warnings = report.warnings
    if warnings:
        details = ", ".join(item.command for item in warnings)
        return (
            "WARN",
            f"validation command references unknown Make target(s): {details}",
        )

    verified = len(report.verified)
    unverifiable = len(report.unverifiable)
    total = len(commands)
    if unverifiable and verified:
        return (
            "OK",
            f"{total} configured ({verified} Make target(s) verified, "
            f"{unverifiable} not statically verifiable)",
        )
    if unverifiable and not verified:
        return (
            "OK",
            f"{total} configured (not statically verifiable)",
        )
    return "OK", f"{total} configured in [devxkit.agent.validation]"


def _simple_make_target(command: str) -> str | None:
    """Return the Make target when command is exactly `make <simple-target>`."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    if len(tokens) != 2 or tokens[0] != "make":
        return None
    target = tokens[1]
    simple = filter_simple_make_targets((target,))
    if not simple or simple[0] != target:
        return None
    return target
