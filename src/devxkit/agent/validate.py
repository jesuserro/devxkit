"""Run configured validation commands for a prepared agent slice."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import github
from .config import load_agent_config
from .metadata import MetadataError, read_metadata
from .slice_skills import RequiredSkillsValidation, validate_required_skills_for_slice


class ValidationError(RuntimeError):
    """Raised when validation cannot start safely."""


CommandRunner = Callable[[Path, str], tuple[int, float]]


@dataclass(frozen=True, slots=True)
class GitMetadataWriteProbe:
    writable: bool
    paths: tuple[Path, ...]
    detail: str


@dataclass(frozen=True, slots=True)
class ValidationCommandResult:
    command: str
    exit_code: int
    duration_seconds: float


@dataclass(frozen=True, slots=True)
class ValidationPlan:
    issue_number: int
    root: Path
    target_branch: str
    current_branch: str
    commands: tuple[str, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidationReport:
    issue_number: int
    target_branch: str
    commands: tuple[ValidationCommandResult, ...]
    warnings: tuple[str, ...] = ()
    failed_command: str | None = None
    required_skills_check: RequiredSkillsValidation | None = None

    @property
    def passed(self) -> bool:
        if self.required_skills_check is not None and self.required_skills_check.status == "fail":
            return False
        return self.failed_command is None and bool(self.commands)


def probe_git_metadata_writability(cwd: Path) -> GitMetadataWriteProbe:
    """Probe the actual Git metadata directories needed by commit operations.

    Creating and removing an exclusive file catches sandbox policy and ACL failures
    that permission-bit or ``os.access`` checks cannot reliably detect. Linked
    worktrees require both their per-worktree Git directory and the common directory.
    """
    root = github.git_root(cwd)
    completed = (
        github._run(["git", "rev-parse", "--absolute-git-dir"], cwd=root),
        github._run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
        ),
    )
    paths = tuple(
        dict.fromkeys(
            Path(item.stdout.strip()).resolve() for item in completed if item.stdout.strip()
        )
    )
    if not paths:
        raise ValidationError("unable to resolve Git metadata directories")
    for path in paths:
        try:
            _probe_writable_directory(path)
        except OSError as error:
            detail = error.strerror or str(error) or error.__class__.__name__
            return GitMetadataWriteProbe(
                writable=False,
                paths=paths,
                detail=f"Git metadata write probe failed at {path}: {detail}",
            )
    return GitMetadataWriteProbe(
        writable=True,
        paths=paths,
        detail="Git metadata is writable",
    )


def _probe_writable_directory(path: Path) -> None:
    probe = path / f".devxkit-write-probe-{os.getpid()}-{uuid4().hex}"
    descriptor: int | None = None
    created = False
    try:
        descriptor = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if created:
            probe.unlink()


def build_validation_plan(root: Path, issue_number: int) -> ValidationPlan:
    """Build a validation plan without executing commands."""
    repo_root = github.git_root(root)
    config = load_agent_config(repo_root)
    run_dir = repo_root / config.runs_dir / str(issue_number)

    try:
        metadata = read_metadata(run_dir)
    except MetadataError as error:
        raise ValidationError(
            f"{error}; run devxkit agent slice start {issue_number} first"
        ) from error

    if metadata.issue_number != issue_number:
        raise ValidationError("metadata issue_number does not match requested issue")

    if not config.validation_commands:
        raise ValidationError(
            "no validation commands configured in [devxkit.agent.validation].commands"
        )

    current_branch = github.current_branch(repo_root)
    if current_branch != metadata.target_branch:
        raise ValidationError(
            f"current branch is {current_branch!r}; expected {metadata.target_branch!r}"
        )

    warnings: list[str] = []
    status = github._run(["git", "status", "--porcelain"], cwd=repo_root)
    if status.stdout.strip():
        warnings.append("working tree is not clean")

    return ValidationPlan(
        issue_number=issue_number,
        root=repo_root,
        target_branch=metadata.target_branch,
        current_branch=current_branch,
        commands=config.validation_commands,
        warnings=tuple(warnings),
    )


def run_validation_plan(
    plan: ValidationPlan,
    *,
    runner: CommandRunner | None = None,
) -> ValidationReport:
    """Execute validation commands in order, stopping on the first failure."""
    effective_runner = runner or _default_runner
    results: list[ValidationCommandResult] = []
    failed_command: str | None = None

    for command in plan.commands:
        exit_code, duration = effective_runner(plan.root, command)
        results.append(
            ValidationCommandResult(
                command=command,
                exit_code=exit_code,
                duration_seconds=duration,
            )
        )
        if exit_code != 0:
            failed_command = command
            break

    return ValidationReport(
        issue_number=plan.issue_number,
        target_branch=plan.target_branch,
        commands=tuple(results),
        warnings=plan.warnings,
        failed_command=failed_command,
    )


def validate_slice(
    root: Path,
    issue_number: int,
    *,
    runner: CommandRunner | None = None,
) -> ValidationReport:
    """Plan and run validation commands for a prepared slice."""
    plan = build_validation_plan(root, issue_number)
    config = load_agent_config(plan.root)
    run_dir = plan.root / config.runs_dir / str(issue_number)
    metadata = read_metadata(run_dir)
    skills_check = validate_required_skills_for_slice(run_dir, plan.root, metadata)
    if skills_check.status == "fail":
        return ValidationReport(
            issue_number=plan.issue_number,
            target_branch=plan.target_branch,
            commands=(),
            warnings=plan.warnings,
            required_skills_check=skills_check,
        )
    report = run_validation_plan(plan, runner=runner)
    return ValidationReport(
        issue_number=report.issue_number,
        target_branch=report.target_branch,
        commands=report.commands,
        warnings=report.warnings,
        failed_command=report.failed_command,
        required_skills_check=skills_check,
    )


def render_validation_report(report: ValidationReport) -> str:
    """Render a human-readable validation summary."""
    lines = [f"devxkit agent validate {report.issue_number}", ""]
    for warning in report.warnings:
        lines.append(f"WARN  {warning}")
    if report.warnings:
        lines.append("")

    if report.required_skills_check is not None:
        check = report.required_skills_check
        if check.status == "skip":
            lines.append("SKIP  required skills: none declared")
        elif check.status == "pass":
            lines.append(f"PASS  required skills: {check.summary}")
        else:
            lines.append(f"FAIL  required skills: {check.summary}")
            for extra in check.issues[1:]:
                lines.append(f"       {extra}")
        lines.append("")

    for result in report.commands:
        status = "PASS" if result.exit_code == 0 else "FAIL"
        lines.append(
            f"{status}  {result.command} (exit {result.exit_code}, {result.duration_seconds:.1f}s)"
        )

    lines.append("")
    if report.required_skills_check is not None and report.required_skills_check.status == "fail":
        lines.append("Validation failed: required skills")
    elif report.failed_command is not None:
        lines.append(f"Validation failed: {report.failed_command}")
    elif report.passed:
        command_count = len(report.commands)
        if (
            report.required_skills_check is not None
            and report.required_skills_check.status == "pass"
        ):
            lines.append(f"Validation passed ({command_count} commands, required skills)")
        else:
            lines.append(f"Validation passed ({command_count} commands)")
    return "\n".join(lines) + "\n"


def validation_exit_code(report: ValidationReport) -> int:
    """Return the process exit code for a validation report."""
    if report.required_skills_check is not None and report.required_skills_check.status == "fail":
        return 1
    if report.failed_command is None:
        return 0
    for result in report.commands:
        if result.command == report.failed_command:
            return result.exit_code if result.exit_code != 0 else 1
    return 1


def _default_runner(root: Path, command: str) -> tuple[int, float]:
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        cwd=root,
        shell=True,
        check=False,
        text=True,
    )
    duration = time.perf_counter() - started
    return completed.returncode, duration
