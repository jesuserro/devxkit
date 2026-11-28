"""Read-only project adoption readiness inspection."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer

from devxkit.context.inspect_make import ADOPTION_TARGETS, collect_make_targets_from_root
from devxkit.context.models import DEFAULT_CONTEXT_OUTPUT_DIR
from devxkit.db.config import ConfigError, load_project_db_config
from devxkit.env_hygiene import apply_npm_env_hygiene_to_project_report
from devxkit.gitnexus.inventory import InventoryError, RepoInventory, load_inventory
from devxkit.nested_python import discover_nested_python_projects
from devxkit.output import JSON_OUTPUT_OPTION, echo_json
from devxkit.project_capabilities import CapabilityResult, detect_capabilities
from devxkit.serena_reload import serena_reload_warning
from devxkit.serena_trackability import SERENA_CONTRACT_PATH, serena_contract_ignore_source

app = typer.Typer(help="Inspect project-level development signals.", no_args_is_help=True)

STATUS_OK = "OK"
STATUS_INFO = "INFO"
STATUS_WARN = "WARN"
STATUS_ERROR = "ERROR"

PROJECT_DOCTOR_SCHEMA_VERSION = 1


@dataclass
class DoctorReport:
    ok_lines: list[str] = field(default_factory=list)
    info_lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    capability_results: list[CapabilityResult] = field(default_factory=list)

    def ok(self, message: str) -> None:
        self.ok_lines.append(message)

    def info(self, message: str) -> None:
        self.info_lines.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def add_capability(self, result: CapabilityResult) -> None:
        self.capability_results.append(result)


def _emit_status(level: str, message: str) -> None:
    typer.echo(f"{level}: {message}")


def configured_context_output_dir(root: Path) -> str:
    """Return `[context].output_dir` from `.project.toml` or the devxkit default."""
    config_path = root / ".project.toml"
    if not config_path.is_file():
        return DEFAULT_CONTEXT_OUTPUT_DIR
    try:
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return DEFAULT_CONTEXT_OUTPUT_DIR
    context = payload.get("context")
    if not isinstance(context, dict):
        return DEFAULT_CONTEXT_OUTPUT_DIR
    output_dir = context.get("output_dir", DEFAULT_CONTEXT_OUTPUT_DIR)
    if isinstance(output_dir, str) and output_dir.strip():
        return output_dir.strip().rstrip("/")
    return DEFAULT_CONTEXT_OUTPUT_DIR


def _gitignore_pattern_for_context_path(relative_path: str) -> re.Pattern[str]:
    normalized = relative_path.strip().lstrip("/").rstrip("/")
    escaped = re.escape(normalized)
    return re.compile(rf"^(?:\*/)?{escaped}/?$|/{escaped}/?$|^\*\.{escaped}/?$")


def context_gitignored(root: Path, *, context_dir: str | None = None) -> bool | None:
    """Return whether the configured context output path appears ignored."""
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return None
    try:
        content = gitignore.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    target = (context_dir or configured_context_output_dir(root)).rstrip("/")
    pattern = _gitignore_pattern_for_context_path(target)
    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if pattern.search(line.rstrip("/")):
            return True
        if line.rstrip("/") in {target, f"{target}/"}:
            return True
    return False


def agent_context_gitignored(root: Path) -> bool | None:
    """Backward-compatible alias for the configured context output gitignore check."""
    return context_gitignored(root)


def inspect_project_config(root: Path, report: DoctorReport) -> None:
    config_path = root / ".project.toml"
    if not config_path.is_file():
        report.warn(".project.toml: missing")
        report.ok("devxkit context build: available (defaults apply)")
        report.warn("db snapshot: not configured")
        return

    report.ok(".project.toml: present")
    try:
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except tomllib.TOMLDecodeError:
        report.error(".project.toml: invalid TOML")
        return
    except OSError:
        report.error(".project.toml: unreadable")
        return

    project = payload.get("project")
    if isinstance(project, dict):
        report.ok("[project]: present")
        name = project.get("name")
        if isinstance(name, str) and name.strip():
            report.ok("[project].name: present")
        else:
            report.warn("[project].name: missing")
    else:
        report.warn("[project]: missing")

    report.ok("devxkit context build: available")

    db_section = payload.get("db")
    if db_section is None:
        report.warn("[db]: missing (DB snapshot not configured)")
        return
    if not isinstance(db_section, dict):
        report.warn("[db]: invalid table")
        return

    report.ok("[db]: present")
    try:
        db_config = load_project_db_config(config_path)
    except ConfigError as error:
        report.warn(f"[db] configuration: {error}")
        return

    report.ok("[db].engine: postgresql")
    report.ok(f"[db].url_env: {db_config.url_env}")
    env_value = os.environ.get(db_config.url_env, "")
    if env_value.strip():
        report.ok(f"{db_config.url_env}: set (value not shown)")
        report.ok("db snapshot: ready (connection not tested)")
    else:
        report.warn(f"{db_config.url_env}: missing or empty")
        report.warn("db snapshot: not ready until env var is set")


def inspect_make_targets(root: Path, report: DoctorReport) -> None:
    makefile = root / "Makefile"
    if not makefile.is_file():
        report.info("Makefile: not present (optional)")
        return

    report.ok("Makefile: present")
    targets = collect_make_targets_from_root(root)
    missing = [target for target in ADOPTION_TARGETS if target not in targets]
    for target in ADOPTION_TARGETS:
        if target in targets:
            report.ok(f"Make target {target}: present")
    if missing:
        report.info("Make devxkit targets: not configured (optional)")


def inspect_context_gitignore(root: Path, report: DoctorReport) -> None:
    context_dir = configured_context_output_dir(root)
    ignored = context_gitignored(root, context_dir=context_dir)
    if ignored is True:
        report.ok(f"{context_dir} gitignore: present")
    elif ignored is False:
        report.warn(f"{context_dir} gitignore: missing (generated context may be committed)")
    else:
        report.warn(f"{context_dir} gitignore: unknown (.gitignore missing or unreadable)")


def inspect_capabilities(root: Path, report: DoctorReport) -> None:
    for result in detect_capabilities(root):
        report.add_capability(result)


def inspect_serena_trackability(root: Path, report: DoctorReport) -> None:
    source = serena_contract_ignore_source(root)
    if source is None:
        return
    report.warn(
        f"Serena Git trackability: {SERENA_CONTRACT_PATH} is untracked and ignored by "
        f"{source}; remove or negate this Git ignore rule to make the project contract versionable "
        "(no files changed)"
    )


def inspect_serena_reload(root: Path, report: DoctorReport) -> None:
    warning = serena_reload_warning(root)
    if warning is not None:
        report.warn(warning)


def render_report(report: DoctorReport) -> int:
    for message in report.ok_lines:
        _emit_status(STATUS_OK, message)
    for message in report.info_lines:
        _emit_status(STATUS_INFO, message)
    for message in report.warnings:
        _emit_status(STATUS_WARN, message)
    for message in report.errors:
        _emit_status(STATUS_ERROR, message)

    if report.capability_results:
        typer.echo("")
        typer.echo("Capabilities (read-only detection)")
        for result in report.capability_results:
            _emit_status(result.status, result.message)

    if report.errors:
        typer.echo("Result: FAIL")
        return 1
    typer.echo("Result: PASS")
    return 0


def build_doctor_json_payload(root: Path, report: DoctorReport) -> dict[str, Any]:
    """Build ADR 0013 JSON payload for ``devxkit project doctor --json``."""
    result = "FAIL" if report.errors else "PASS"
    return {
        "schema_version": PROJECT_DOCTOR_SCHEMA_VERSION,
        "root": str(root),
        "result": result,
        "ok": list(report.ok_lines),
        "info": list(report.info_lines),
        "warnings": list(report.warnings),
        "errors": list(report.errors),
        "capabilities": [
            {
                "status": item.status,
                "label": item.label,
                "detail": item.detail,
            }
            for item in report.capability_results
        ],
        "nested_python_uv_projects": [
            project.to_dict() for project in discover_nested_python_projects(root)
        ],
    }


def run_project_doctor(root: Path) -> DoctorReport:
    report = DoctorReport()
    inspect_project_config(root, report)
    inspect_context_gitignore(root, report)
    inspect_make_targets(root, report)
    inspect_serena_trackability(root, report)
    inspect_serena_reload(root, report)
    inspect_capabilities(root, report)
    apply_npm_env_hygiene_to_project_report(report, os.environ)
    return report


@dataclass(frozen=True, slots=True)
class ProjectSummaryResult:
    name: str
    path: Path
    project_toml: str
    result: str
    ok: int
    info: int
    warnings: int
    errors: int
    error: str | None = None


PROJECT_SUMMARY_SCHEMA_VERSION = 1


def build_project_summary(
    inventory: RepoInventory,
) -> tuple[list[ProjectSummaryResult], dict[str, Any]]:
    """Read-only cross-project health summary from an explicit repo inventory."""
    results: list[ProjectSummaryResult] = []
    for entry in inventory.repos:
        if not entry.path.is_dir():
            results.append(
                ProjectSummaryResult(
                    name=entry.name,
                    path=entry.path,
                    project_toml="missing",
                    result="FAIL",
                    ok=0,
                    info=0,
                    warnings=0,
                    errors=1,
                    error="repository path is not a directory",
                )
            )
            continue
        try:
            report = run_project_doctor(entry.path)
        except OSError as exc:
            results.append(
                ProjectSummaryResult(
                    name=entry.name,
                    path=entry.path,
                    project_toml="unknown",
                    result="FAIL",
                    ok=0,
                    info=0,
                    warnings=0,
                    errors=1,
                    error=f"unable to inspect repository: {exc}",
                )
            )
            continue
        project_toml = entry.path / ".project.toml"
        results.append(
            ProjectSummaryResult(
                name=entry.name,
                path=entry.path,
                project_toml="present" if project_toml.is_file() else "missing",
                result="PASS" if not report.errors else "FAIL",
                ok=len(report.ok_lines),
                info=len(report.info_lines),
                warnings=len(report.warnings),
                errors=len(report.errors),
                error="; ".join(report.errors) if report.errors else None,
            )
        )
    aggregate = {
        "total": len(results),
        "pass": sum(1 for r in results if r.result == "PASS"),
        "fail": sum(1 for r in results if r.result == "FAIL"),
        "warnings": sum(r.warnings for r in results),
        "errors": sum(r.errors for r in results),
    }
    return results, aggregate


def build_project_summary_json_payload(
    inventory: RepoInventory,
    results: list[ProjectSummaryResult],
    aggregate: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": PROJECT_SUMMARY_SCHEMA_VERSION,
        "inventory_source": str(inventory.source),
        "generator": "devxkit project summary",
        "aggregate": aggregate,
        "repos": [
            {
                "name": result.name,
                "path": str(result.path),
                "project_toml": result.project_toml,
                "result": result.result,
                "counts": {
                    "ok": result.ok,
                    "info": result.info,
                    "warnings": result.warnings,
                    "errors": result.errors,
                },
                "error": result.error,
            }
            for result in results
        ],
    }


def render_project_summary(
    inventory: RepoInventory,
    results: list[ProjectSummaryResult],
    aggregate: dict[str, Any],
) -> str:
    lines = [
        "devxkit project summary (read-only)",
        f"Inventory: {inventory.source}",
        f"Repos: {aggregate['total']}  PASS={aggregate['pass']}  FAIL={aggregate['fail']}",
        "",
    ]
    for result in results:
        status = "PASS" if result.result == "PASS" else "FAIL"
        lines.append(
            f"{status:<4} {result.name:<20} {result.path!s:<45} "
            f".project.toml={result.project_toml:<7} "
            f"ok={result.ok} info={result.info} warn={result.warnings} err={result.errors}"
        )
        if result.error:
            lines.append(f"     ERROR: {result.error}")
    if aggregate["fail"]:
        lines.append("")
        lines.append("At least one repository reported errors; review per-repo diagnostics above.")
    lines.append("")
    return "\n".join(lines)


@app.command()
def doctor(
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Report adoption readiness without reading secrets or connecting to services."""
    root = Path.cwd()
    report = run_project_doctor(root)

    if as_json:
        echo_json(build_doctor_json_payload(root, report), sort_keys=True)
        if report.errors:
            raise typer.Exit(code=1)
        return

    typer.echo("Project doctor (read-only, adoption readiness)")
    typer.echo(f"Root: {root}")

    exit_code = render_report(report)
    if exit_code:
        raise typer.Exit(code=exit_code)


@app.command("summary")
def summary_command(
    inventory: Annotated[
        Path | None,
        typer.Option(
            "--inventory",
            help=(
                "Path to repo inventory TOML "
                "(default: discover via DEVXKIT_REPOS_FILE or XDG config)."
            ),
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
        ),
    ] = None,
    as_json: JSON_OUTPUT_OPTION = False,
) -> None:
    """Read-only cross-project health summary from an explicit repo inventory.

    Repositories are never discovered implicitly. Provide an inventory file or
    set DEVXKIT_REPOS_FILE. Each listed repo is inspected with the same
    read-only checks as ``devxkit project doctor``.
    """
    try:
        repo_inventory = load_inventory(inventory)
    except InventoryError as error:
        typer.echo(f"ERROR: {error}", err=True)
        raise typer.Exit(code=2) from None

    results, aggregate = build_project_summary(repo_inventory)
    if as_json:
        echo_json(
            build_project_summary_json_payload(repo_inventory, results, aggregate),
            sort_keys=True,
        )
        if aggregate["fail"]:
            raise typer.Exit(code=1)
        return

    typer.echo(render_project_summary(repo_inventory, results, aggregate), nl=False)
    if aggregate["fail"]:
        raise typer.Exit(code=1)
