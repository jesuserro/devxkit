"""Read-only delivery readiness report: exact HEAD, validation and release.

Network contact is opt-in via the ``ci`` flag. The report never invents a
PASS: missing validation commands, release notes, or a non-main/dirty HEAD are
reported as blockers. Static validation config alone is never treated as
executed local tests; unverified evidence yields ``unknown``, not ``ready``.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from devxkit.agent.config import AgentConfig, AgentConfigError, load_agent_config
from devxkit.agent.github import GitHubCliError, git_root, read_github_api
from devxkit.agent.validation_targets import assess_validation_commands
from devxkit.delivery.gate import read_required_evidence, read_sentinel_evidence
from devxkit.manifest_version import ManifestStatus, ManifestVersion, discover_manifest_version
from devxkit.release.core import ReleaseError, ReleaseState, build_release_plan, parse_version

DELIVERY_STATUS_SCHEMA_VERSION = 1
DELIVERY_STATUS_GENERATOR = "devxkit delivery status"

Readiness = Literal["ready", "not_ready", "unknown"]


def _run(
    argv: list[str], cwd: Path, *, allow_failure: bool = False
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        argv,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )
    if not allow_failure and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        message = f"command failed: {' '.join(argv)}"
        if detail:
            message = f"{message}: {detail}"
        raise GitHubCliError(message)
    return result


@dataclass(frozen=True, slots=True)
class ValidationReadiness:
    commands: tuple[str, ...]
    count: int
    static_status: str
    static_detail: str


@dataclass(frozen=True, slots=True)
class ReleaseReadiness:
    version: str | None
    version_source: str | None
    version_status: ManifestStatus
    version_detail: str | None
    notes_path: str | None
    notes_present: bool
    branch_ok: bool
    clean: bool
    main_synchronized: bool | None
    blockers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeliveryStatusReport:
    root: Path
    head: str
    branch: str | None
    dirty: bool
    validation: ValidationReadiness
    release: ReleaseReadiness
    ci: dict[str, Any] | None
    readiness: Readiness
    blockers: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    unverified: tuple[str, ...] = field(default_factory=tuple)


def _git_head(root: Path) -> str:
    return _run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()


def _current_branch(root: Path) -> str | None:
    result = _run(
        ["git", "symbolic-ref", "--short", "-q", "HEAD"],
        cwd=root,
        allow_failure=True,
    )
    branch = result.stdout.strip() if result.returncode == 0 else None
    return branch or None


def _is_dirty(root: Path) -> bool:
    result = _run(["git", "status", "--porcelain"], cwd=root, allow_failure=True)
    return bool(result.stdout.strip())


def _origin_main(root: Path) -> str | None:
    result = _run(
        ["git", "rev-parse", "--verify", "refs/remotes/origin/main"],
        cwd=root,
        allow_failure=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _build_validation_readiness(config: AgentConfig, root: Path) -> ValidationReadiness:
    commands = config.validation_commands
    report = assess_validation_commands(root, commands)
    status, detail = _format_validation_message(commands, report)
    return ValidationReadiness(
        commands=commands,
        count=len(commands),
        static_status=status,
        static_detail=detail,
    )


def _format_validation_message(
    commands: tuple[str, ...],
    report: Any,
) -> tuple[str, str]:
    from devxkit.agent.validation_targets import format_validation_commands_doctor_message

    return format_validation_commands_doctor_message(commands, report)


def _build_release_readiness(
    root: Path,
    branch: str | None,
    dirty: bool,
) -> ReleaseReadiness:
    declared = discover_manifest_version(root)
    version = declared.version
    notes_path: str | None = None
    notes_present = False
    if version is not None:
        try:
            notes_path = parse_version(version).notes_path.as_posix()
        except ReleaseError:
            pass  # An observational version need not be a publishable stable version.
        else:
            notes_present = (root / notes_path).is_file()
    branch_ok = branch == "main"
    origin_main = _origin_main(root)
    head = _git_head(root)
    main_synchronized = origin_main == head if origin_main else None

    blockers: list[str] = []
    if declared.status == "absent":
        blockers.append("no declared release version")
    elif declared.status == "unknown":
        blockers.append(f"declared release version is unknown: {declared.detail}")
    if version is not None and notes_path is None:
        blockers.append("declared version is outside the stable release contract")
    elif notes_path is not None and not notes_present:
        blockers.append(f"release notes missing: {notes_path}")
    if not branch_ok:
        blockers.append(f"current branch must be main (found {branch})")
    if dirty:
        blockers.append("working tree must be clean")
    if main_synchronized is False:
        blockers.append("HEAD must equal origin/main")

    return ReleaseReadiness(
        version=version,
        version_source=declared.file,
        version_status=declared.status,
        version_detail=declared.detail,
        notes_path=notes_path,
        notes_present=notes_present,
        branch_ok=branch_ok,
        clean=not dirty,
        main_synchronized=main_synchronized,
        blockers=tuple(blockers),
    )


def _build_ci_section(
    root: Path,
    declared: ManifestVersion,
) -> dict[str, Any] | None:
    if declared.status == "absent":
        return {
            "queried": True,
            "status": "not_applicable",
            "detail": declared.detail,
            "can_create": False,
        }
    if declared.status == "unknown" or declared.version is None:
        return {
            "queried": True,
            "status": "unknown",
            "detail": declared.detail or "declared version is unavailable",
            "can_create": False,
        }
    try:
        parse_version(declared.version)
    except ReleaseError:
        return {
            "queried": True,
            "status": "unknown",
            "detail": "declared version is outside the stable release contract",
            "can_create": False,
        }
    try:
        plan = build_release_plan(root, declared.version)
    except ReleaseError as error:
        return {
            "queried": True,
            "status": "error",
            "error": str(error),
            "can_create": False,
        }
    if plan.github_release_status == "exists":
        status = "published"
    elif plan.github_release_status == "missing":
        status = "missing"
    else:
        remote_errors = [
            blocker
            for blocker in plan.blockers
            if blocker.startswith(
                (
                    "unable to inspect remote tag",
                    "gh executable is missing",
                    "gh authentication is not ready",
                    "gh release view returned invalid JSON",
                    "unable to inspect GitHub Release state",
                )
            )
        ]
        return {
            "queried": True,
            "status": "error",
            "error": "; ".join(remote_errors) or "remote release state could not be established",
            "version": plan.version.value,
            "tag": plan.version.tag,
            "state": plan.state.value,
            "can_create": False,
            "blockers": list(plan.blockers),
            "warnings": list(plan.warnings),
        }
    return {
        "queried": True,
        "status": status,
        "version": plan.version.value,
        "tag": plan.version.tag,
        "state": plan.state.value,
        "can_create": plan.can_create,
        "already_published": plan.state is ReleaseState.ALREADY_RELEASED,
        "blockers": list(plan.blockers),
        "warnings": list(plan.warnings),
    }


def _build_hosted_section(root: Path, head: str) -> dict[str, Any]:
    """Report GitHub main policy and canary evidence for this exact checkout SHA."""
    endpoint = "repos/{owner}/{repo}/branches/main"
    branch = read_github_api(root, endpoint)
    required = read_required_evidence(root, "main")
    section: dict[str, Any] = {
        "base_branch": "main",
        "checkout_head": head,
        "required_checks": asdict(required),
        "branch_evidence": branch.state,
        "remote_main": None,
        "sentinel": None,
        "verdict": "hold",
    }
    if branch.state != "ok":
        return section
    commit = branch.payload.get("commit") if isinstance(branch.payload, dict) else None
    remote = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(remote, str) or re.fullmatch(r"[0-9a-f]{40}", remote) is None:
        section["branch_evidence"] = "malformed"
        return section
    section["remote_main"] = remote
    if remote != head:
        section["branch_evidence"] = "ambiguous"
        return section
    sentinel = read_sentinel_evidence(root, head)
    section["sentinel"] = asdict(sentinel)
    fresh = read_github_api(root, endpoint)
    if fresh.state != "ok":
        section["branch_evidence"] = fresh.state
    elif not isinstance(fresh.payload, dict) or fresh.payload.get("commit") != commit:
        section["branch_evidence"] = "ambiguous"
    elif required.authority == "authoritative" and required.contexts and sentinel.verdict == "pass":
        section["verdict"] = "pass"
    return section


def build_delivery_status_report(
    cwd: Path,
    *,
    query_ci: bool = False,
    loader: Callable[[Path], AgentConfig] = load_agent_config,
) -> DeliveryStatusReport:
    """Build a read-only delivery readiness report without mutating anything.

    Network contact (GitHub release/CI inspection) happens only when
    ``query_ci`` is True. Static validation assessment never implies that local
    tests were executed.
    """
    root = git_root(cwd)
    head = _git_head(root)
    branch = _current_branch(root)
    dirty = _is_dirty(root)

    try:
        config = loader(root)
    except AgentConfigError:
        config = AgentConfig()

    validation = _build_validation_readiness(config, root)
    release = _build_release_readiness(root, branch, dirty)

    blockers: list[str] = []
    warnings: list[str] = []
    unverified: list[str] = []

    if validation.count == 0:
        blockers.append("no validation commands configured")
    elif validation.static_status == "ERROR":
        blockers.append(f"validation commands: {validation.static_detail}")
    elif validation.static_status == "WARN":
        warnings.append(f"validation commands: {validation.static_detail}")

    # Static config assessment is never proof that the gate was run.
    if validation.count > 0:
        warnings.append("validation assessment is static-only; local tests were not executed")

    blockers.extend(release.blockers)

    if release.main_synchronized is None:
        unverified.append("origin/main not available to verify HEAD synchronization")

    ci: dict[str, Any] | None = None
    if query_ci:
        declared = ManifestVersion(
            status=release.version_status,
            version=release.version,
            file=release.version_source,
            detail=release.version_detail,
        )
        ci = _build_ci_section(root, declared)
        if ci is not None:
            ci["hosted"] = _build_hosted_section(root, head)
        ci_status = ci.get("status") if ci else None
        if ci is None:
            unverified.append("CI query returned no evidence")
        elif ci_status == "error":
            unverified.append(f"CI query error: {ci.get('error')}")
        elif ci_status == "unknown":
            unverified.append(f"CI evidence unknown: {ci.get('detail')}")
        elif ci_status in {"missing", "published"}:
            for item in ci.get("blockers") or []:
                if item not in blockers:
                    blockers.append(item)
            for item in ci.get("warnings") or []:
                if item not in warnings:
                    warnings.append(item)
        else:
            for item in ci.get("warnings") or []:
                if item not in warnings:
                    warnings.append(item)
    else:
        unverified.append("CI/GitHub release state not queried (pass --ci)")

    readiness: Readiness
    if blockers or dirty or branch != "main":
        readiness = "not_ready"
    elif unverified:
        readiness = "unknown"
    else:
        readiness = "ready"

    return DeliveryStatusReport(
        root=root,
        head=head,
        branch=branch,
        dirty=dirty,
        validation=validation,
        release=release,
        ci=ci,
        readiness=readiness,
        blockers=tuple(blockers),
        warnings=tuple(warnings),
        unverified=tuple(unverified),
    )


def build_delivery_status_json(report: DeliveryStatusReport) -> dict[str, Any]:
    return {
        "schema_version": DELIVERY_STATUS_SCHEMA_VERSION,
        "generator": DELIVERY_STATUS_GENERATOR,
        "root": str(report.root),
        "head": report.head,
        "branch": report.branch,
        "dirty": report.dirty,
        "readiness": report.readiness,
        "blockers": list(report.blockers),
        "warnings": list(report.warnings),
        "unverified": list(report.unverified),
        "validation": {
            "command_count": report.validation.count,
            "commands": list(report.validation.commands),
            "static_status": report.validation.static_status,
            "static_detail": report.validation.static_detail,
            "executed": False,
        },
        "release": {
            "version": report.release.version,
            "version_source": report.release.version_source,
            "version_status": report.release.version_status,
            "version_detail": report.release.version_detail,
            "notes_path": report.release.notes_path,
            "notes_present": report.release.notes_present,
            "branch_ok": report.release.branch_ok,
            "clean": report.release.clean,
            "main_synchronized": report.release.main_synchronized,
        },
        "ci": report.ci,
    }


def render_delivery_status(report: DeliveryStatusReport) -> str:
    lines = [
        "devxkit delivery status (read-only)",
        f"Root: {report.root}",
        f"HEAD: {report.head}",
        f"Branch: {report.branch or '(detached)'}",
        f"Dirty: {'yes' if report.dirty else 'no'}",
        f"Readiness: {report.readiness}",
        "",
        "Validation",
        f"  commands: {report.validation.count}",
        f"  static status: {report.validation.static_status} ({report.validation.static_detail})",
        "  executed: no (static assessment only)",
        "",
        "Release",
        f"  version: {report.release.version or 'unknown'}",
        f"  version source: {report.release.version_source or '-'} "
        f"({report.release.version_status})",
        f"  notes: {report.release.notes_path or '-'} "
        f"({'present' if report.release.notes_present else 'missing'})",
        f"  branch ok: {'yes' if report.release.branch_ok else 'no'}",
        f"  clean: {'yes' if report.release.clean else 'no'}",
    ]
    if report.release.main_synchronized is None:
        lines.append("  origin/main synchronized: unknown (ref absent)")
    else:
        lines.append(
            f"  origin/main synchronized: {'yes' if report.release.main_synchronized else 'no'}"
        )
    if report.ci is not None:
        lines.append("")
        lines.append("CI / GitHub release")
        lines.append(f"  queried: {report.ci.get('queried')}")
        lines.append(f"  status: {report.ci.get('status', 'unknown')}")
        if (hosted := report.ci.get("hosted")) is not None:
            lines.append(
                f"  hosted main evidence: {hosted['verdict']} "
                f"(branch={hosted['branch_evidence']}, "
                f"policy={hosted['required_checks']['authority']})"
            )
        if report.ci.get("error"):
            lines.append(f"  error: {report.ci['error']}")
        else:
            if report.ci.get("detail"):
                lines.append(f"  detail: {report.ci['detail']}")
            lines.append(f"  state: {report.ci.get('state')}")
            lines.append(f"  can_create: {'yes' if report.ci.get('can_create') else 'no'}")
    if report.blockers:
        lines.append("")
        lines.append("Blockers:")
        for blocker in report.blockers:
            lines.append(f"  - {blocker}")
    if report.unverified:
        lines.append("")
        lines.append("Unverified:")
        for item in report.unverified:
            lines.append(f"  - {item}")
    if report.warnings:
        lines.append("")
        lines.append("Warnings:")
        for warning in report.warnings:
            lines.append(f"  - {warning}")
    lines.append("")
    return "\n".join(lines)
