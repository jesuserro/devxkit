"""Playwright doctor: collect/evaluate once, then format human or JSON."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ..output import render_json
from .env import ToolingStatus, inspect_tooling
from .extra_args import merge_playwright_extra_args, split_extra_args
from .probe import ProbeResult, Reachability, probe_docker_http
from .resolve import ResolveReport, format_resolve_report, resolve_target

DoctorStatus = Literal["OK", "WARN", "FAIL"]
BinaryStatus = Literal["OK", "FAIL"]
ProbeStatus = Literal["OK", "FAIL", "SKIPPED"]


@dataclass(frozen=True)
class ToolBinaryReport:
    status: BinaryStatus
    path: str | None

    def to_dict(self) -> dict[str, object]:
        return {"status": self.status, "path": self.path}


@dataclass(frozen=True)
class DockerProbeReport:
    requested: bool
    executed: bool
    status: ProbeStatus
    detail: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "requested": self.requested,
            "executed": self.executed,
            "status": self.status,
            "detail": self.detail,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class DoctorReport:
    status: DoctorStatus
    exit_code: int
    strict: bool
    tooling: dict[str, ToolBinaryReport]
    environment: dict[str, object]
    target: dict[str, object] | None
    docker_probe: DockerProbeReport
    warnings: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    resolve_report: ResolveReport | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "exit_code": self.exit_code,
            "strict": self.strict,
            "tooling": {name: report.to_dict() for name, report in self.tooling.items()},
            "environment": dict(self.environment),
            "target": self.target,
            "docker_probe": self.docker_probe.to_dict(),
            "warnings": list(self.warnings),
            "failures": list(self.failures),
        }


def compute_exit_code(status: DoctorStatus, *, strict: bool) -> int:
    if status == "FAIL":
        return 1
    if status == "WARN" and strict:
        return 1
    return 0


def compute_status(*, failures: list[str], warnings: list[str]) -> DoctorStatus:
    if failures:
        return "FAIL"
    if warnings:
        return "WARN"
    return "OK"


def build_doctor_report(
    *,
    url: str | None = None,
    probe_docker: bool = False,
    strict: bool = False,
    tooling: ToolingStatus | None = None,
    existing_extra_args: str | None = None,
    probe_docker_http_fn: Callable[..., ProbeResult] | None = None,
    resolve_target_fn: Callable[..., ResolveReport] | None = None,
) -> DoctorReport:
    """Collect tooling, optional URL resolve, and docker probe into one report."""
    status = tooling if tooling is not None else inspect_tooling()
    extra_raw = (
        existing_extra_args
        if existing_extra_args is not None
        else os.environ.get("PLAYWRIGHT_DOCKER_EXTRA_ARGS")
    )
    extra_args = split_extra_args(extra_raw)
    resolve_fn = resolve_target_fn or resolve_target
    probe_fn = probe_docker_http_fn or probe_docker_http

    failures: list[str] = []
    warnings: list[str] = []
    infos: list[str] = []

    docker_report = ToolBinaryReport(
        status="OK" if status.docker_ok else "FAIL",
        path=status.docker_path,
    )
    playwright_report = ToolBinaryReport(
        status="OK" if status.playwright_docker_ok else "FAIL",
        path=status.playwright_docker_path,
    )
    if docker_report.status == "FAIL":
        failures.append("docker: not found on PATH")
    if playwright_report.status == "FAIL":
        failures.append("playwright-docker: not found on PATH")

    if status.is_wsl:
        infos.append("environment: WSL detected")
    else:
        infos.append("environment: non-WSL host")
    if extra_args:
        infos.append(f"PLAYWRIGHT_DOCKER_EXTRA_ARGS: {' '.join(extra_args)}")

    resolve_report: ResolveReport | None = None
    target_dict: dict[str, object] | None = None
    docker_probe = DockerProbeReport(
        requested=False,
        executed=False,
        status="SKIPPED",
        reason="not_requested",
    )

    if url:
        resolve_report = resolve_fn(
            url,
            tooling=status,
            probe_host=True,
            existing_extra_args=extra_raw,
        )
        target_dict = resolve_report.to_dict()
        if resolve_report.host_reachability == Reachability.FAIL.value:
            failures.append(
                f"host reachability: {resolve_report.host_reachability}"
                + (f" ({resolve_report.possible_cause})" if resolve_report.possible_cause else "")
            )
        if resolve_report.bridge_required:
            infos.append(
                "loopback bridge is owned by `devxkit playwright run` "
                "(resolve never publishes an ephemeral port)"
            )

        if probe_docker and resolve_report.bridge_required:
            docker_probe = DockerProbeReport(
                requested=True,
                executed=False,
                status="SKIPPED",
                reason="loopback_bridge_owned_by_run",
            )
            warnings.append(
                "--probe-docker skipped for loopback targets; "
                "use `devxkit playwright run` which owns the temporary bridge"
            )
        elif (
            probe_docker
            and status.docker_ok
            and not resolve_report.bridge_required
            and resolve_report.docker_url_preview
        ):
            preview = resolve_report.docker_url_preview
            extra = merge_playwright_extra_args(
                None,
                base_url=preview,
                host_mapping_arg=resolve_report.host_gateway_arg,
            )
            probe_args = [
                token for token in split_extra_args(extra) if token.startswith("--add-host=")
            ]
            result = probe_fn(
                docker_bin=status.docker_path or "docker",
                url=preview,
                extra_docker_args=probe_args,
            )
            if result.status is Reachability.OK:
                docker_probe = DockerProbeReport(
                    requested=True,
                    executed=True,
                    status="OK",
                    detail=result.detail or None,
                    reason=None,
                )
            else:
                docker_probe = DockerProbeReport(
                    requested=True,
                    executed=True,
                    status="FAIL",
                    detail=result.detail or None,
                    reason=None,
                )
                message = f"docker reachability: {result.detail or 'failed'}"
                failures.append(message)
                if resolve_report.is_loopback:
                    infos.append("Possible cause: service is bound only to 127.0.0.1")
        elif probe_docker:
            docker_probe = DockerProbeReport(
                requested=True,
                executed=False,
                status="SKIPPED",
                reason="probe_preconditions_unmet",
            )
    elif probe_docker:
        docker_probe = DockerProbeReport(
            requested=True,
            executed=False,
            status="SKIPPED",
            reason="no_url",
        )

    overall = compute_status(failures=failures, warnings=warnings)
    exit_code = compute_exit_code(overall, strict=strict)
    return DoctorReport(
        status=overall,
        exit_code=exit_code,
        strict=strict,
        tooling={
            "docker": docker_report,
            "playwright_docker": playwright_report,
        },
        environment={
            "wsl": status.is_wsl,
            "extra_args": list(extra_args),
        },
        target=target_dict,
        docker_probe=docker_probe,
        warnings=warnings,
        failures=failures,
        infos=infos,
        resolve_report=resolve_report,
    )


def format_doctor_json(report: DoctorReport) -> str:
    return render_json(report.to_dict(), sort_keys=True)


def format_doctor_human(report: DoctorReport) -> tuple[list[str], list[str]]:
    """Return (stdout_lines, stderr_lines) preserving FAIL-on-stderr UX."""
    stdout: list[str] = []
    stderr: list[str] = []

    docker = report.tooling["docker"]
    if docker.status == "OK":
        stdout.append(f"OK    docker: {docker.path}")
    else:
        stderr.append("FAIL  docker: not found on PATH")

    playwright = report.tooling["playwright_docker"]
    if playwright.status == "OK":
        stdout.append(f"OK    playwright-docker: {playwright.path}")
    else:
        stderr.append("FAIL  playwright-docker: not found on PATH")

    wsl = bool(report.environment.get("wsl"))
    if wsl:
        stdout.append("OK    environment: WSL detected")
    else:
        stdout.append("INFO  environment: non-WSL host")

    extra_args = report.environment.get("extra_args")
    if isinstance(extra_args, list) and extra_args:
        stdout.append(f"INFO  PLAYWRIGHT_DOCKER_EXTRA_ARGS: {' '.join(str(a) for a in extra_args)}")

    if report.resolve_report is not None:
        stdout.append(format_resolve_report(report.resolve_report))
        if report.resolve_report.bridge_required:
            stdout.append(
                "INFO  loopback bridge is owned by `devxkit playwright run` "
                "(resolve never publishes an ephemeral port)"
            )
        if report.resolve_report.host_reachability == Reachability.FAIL.value:
            # Already counted as failure; human resolve report shows reachability.
            pass

    probe = report.docker_probe
    if probe.executed and probe.status == "OK":
        stdout.append(f"OK    docker reachability: {probe.detail}")
    elif probe.executed and probe.status == "FAIL":
        stderr.append(f"FAIL  docker reachability: {probe.detail}")
        if report.resolve_report is not None and report.resolve_report.is_loopback:
            stderr.append("      Possible cause: service is bound only to 127.0.0.1")
    elif probe.reason == "loopback_bridge_owned_by_run":
        stdout.append(
            "WARN  --probe-docker skipped for loopback targets; "
            "use `devxkit playwright run` which owns the temporary bridge"
        )

    return stdout, stderr
