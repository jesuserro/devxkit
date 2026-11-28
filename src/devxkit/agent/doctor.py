"""Read-only readiness checks for the devxkit agent workflow."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..compat import product_config
from . import github
from .config import AgentConfig, AgentConfigError, load_agent_config
from .herdr_readiness import collect_herdr_readiness_checks
from .prepare import _agent_runs_gitignored
from .templates import (
    TemplateError,
    resolve_builder_prompt_template_path,
    resolve_ops_prompt_template_path,
    resolve_pr_body_template_path,
)
from .validation_targets import (
    assess_validation_commands,
    format_validation_commands_doctor_message,
)
from .workspace_devxkit import detect_workspace_devxkit_state, workspace_devxkit_doctor_message

CheckStatus = Literal["OK", "WARN", "ERROR"]


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    message: str


@dataclass(frozen=True, slots=True)
class DoctorReport:
    checks: tuple[DoctorCheck, ...]

    @property
    def exit_code(self) -> int:
        return 1 if any(check.status == "ERROR" for check in self.checks) else 0


@dataclass(frozen=True, slots=True)
class DoctorDeps:
    resolve_git_root: Callable[[Path], Path | None]
    get_origin_url: Callable[[Path], str | None]
    gh_authenticated: Callable[[Path], bool | None]
    list_local_branches: Callable[[Path], frozenset[str]]
    list_remote_branches: Callable[[Path], frozenset[str]]
    load_config: Callable[[Path], AgentConfig]
    project_toml_path: Callable[[Path], Path | None]
    runs_dir_gitignored: Callable[[Path, str], bool]


def default_deps() -> DoctorDeps:
    return DoctorDeps(
        resolve_git_root=_resolve_git_root,
        get_origin_url=_get_origin_url,
        gh_authenticated=_gh_authenticated,
        list_local_branches=_list_local_branches,
        list_remote_branches=_list_remote_branches,
        load_config=load_agent_config,
        project_toml_path=_find_project_toml,
        runs_dir_gitignored=_agent_runs_gitignored,
    )


def build_doctor_report(root: Path, *, deps: DoctorDeps | None = None) -> DoctorReport:
    """Build a read-only agent readiness report without mutating the repo."""
    effective = deps or default_deps()
    resolved_root = effective.resolve_git_root(root)
    checks: list[DoctorCheck] = []

    if resolved_root is None:
        checks.append(DoctorCheck("Git repo", "ERROR", "not inside a Git repository"))
        return DoctorReport(checks=tuple(checks))

    checks.append(DoctorCheck("Git repo", "OK", str(resolved_root)))
    checks.append(_check_github_remote(resolved_root, effective))
    checks.append(_check_gh_auth(resolved_root, effective))

    config_path = effective.project_toml_path(resolved_root)
    try:
        config = effective.load_config(resolved_root)
    except AgentConfigError as error:
        checks.append(DoctorCheck("Agent config", "ERROR", f"unable to load config: {error}"))
        return DoctorReport(checks=tuple(checks))

    checks.append(_check_agent_config(resolved_root, config_path, config))
    checks.append(_check_base_branch(resolved_root, config, effective))
    checks.append(_check_runs_dir_ignored(resolved_root, config, effective))
    checks.append(_check_templates(resolved_root, config))
    checks.append(_check_validation_commands(resolved_root, config))
    checks.append(_check_workspace_devxkit(resolved_root))
    for ready in collect_herdr_readiness_checks(resolved_root):
        checks.append(DoctorCheck(ready.name, ready.status, ready.message))
    return DoctorReport(checks=tuple(checks))


def render_doctor_report(report: DoctorReport) -> str:
    """Render the doctor report for CLI output."""
    lines = ["devxkit agent doctor", ""]
    for check in report.checks:
        lines.append(f"{check.status:<5} {check.name}: {check.message}")
    return "\n".join(lines) + "\n"


def _check_github_remote(root: Path, deps: DoctorDeps) -> DoctorCheck:
    url = deps.get_origin_url(root)
    if url is None:
        return DoctorCheck("GitHub remote", "ERROR", "no origin remote configured")
    repo = _parse_github_repo(url)
    if repo is not None:
        return DoctorCheck("GitHub remote", "OK", repo)
    return DoctorCheck(
        "GitHub remote",
        "WARN",
        f"origin does not appear to be GitHub ({_sanitize_remote_url(url)})",
    )


def _check_gh_auth(root: Path, deps: DoctorDeps) -> DoctorCheck:
    status = deps.gh_authenticated(root)
    if status is True:
        return DoctorCheck("gh auth", "OK", "authenticated")
    if status is False:
        return DoctorCheck("gh auth", "WARN", "not authenticated (run gh auth login)")
    return DoctorCheck("gh auth", "WARN", "unable to verify authentication (gh unavailable)")


def _check_agent_config(root: Path, config_path: Path | None, _config: AgentConfig) -> DoctorCheck:
    if config_path is None:
        return DoctorCheck(
            "Agent config",
            "WARN",
            "no .project.toml; using embedded defaults",
        )
    if _has_devxkit_agent_section(config_path):
        return DoctorCheck(
            "Agent config",
            "OK",
            f"loaded from {config_path.relative_to(root)}",
        )
    return DoctorCheck(
        "Agent config",
        "OK",
        f"defaults apply ({config_path.relative_to(root)} has no [devxkit.agent])",
    )


def _check_base_branch(root: Path, config: AgentConfig, deps: DoctorDeps) -> DoctorCheck:
    branch = config.base_branch
    local = branch in deps.list_local_branches(root)
    remote = branch in deps.list_remote_branches(root)
    if local and remote:
        return DoctorCheck(
            "Base branch",
            "OK",
            f"{branch} exists locally and on origin",
        )
    if local:
        return DoctorCheck("Base branch", "OK", f"{branch} exists locally")
    if remote:
        return DoctorCheck(
            "Base branch",
            "OK",
            f"{branch} exists on origin only (slice start can create a tracking branch)",
        )
    return DoctorCheck("Base branch", "ERROR", f"{branch} not found locally or on origin")


def _check_runs_dir_ignored(root: Path, config: AgentConfig, deps: DoctorDeps) -> DoctorCheck:
    runs_dir = config.runs_dir
    if deps.runs_dir_gitignored(root, runs_dir):
        return DoctorCheck("Runs dir ignored", "OK", f"{runs_dir}/")
    return DoctorCheck(
        "Runs dir ignored",
        "WARN",
        f"{runs_dir}/ is not listed in .gitignore",
    )


def _check_templates(root: Path, config: AgentConfig) -> DoctorCheck:
    missing: list[str] = []
    for label, resolver, configured in (
        ("pr_body", resolve_pr_body_template_path, config.pr_body_template),
        ("builder_prompt", resolve_builder_prompt_template_path, config.builder_prompt_template),
        ("ops_prompt", resolve_ops_prompt_template_path, config.ops_prompt_template),
    ):
        try:
            path = resolver(root, config)
        except TemplateError as error:
            missing.append(f"{label}: {error}")
            continue
        if configured is None and not path.is_file():
            missing.append(f"{label}: embedded default missing ({path})")

    if missing:
        return DoctorCheck("Templates", "ERROR", "; ".join(missing))

    if any(
        value is not None
        for value in (
            config.pr_body_template,
            config.builder_prompt_template,
            config.ops_prompt_template,
        )
    ):
        return DoctorCheck("Templates", "OK", "configured overrides resolve")
    return DoctorCheck("Templates", "OK", "embedded defaults available")


def _check_validation_commands(root: Path, config: AgentConfig) -> DoctorCheck:
    report = assess_validation_commands(root, config.validation_commands)
    status, message = format_validation_commands_doctor_message(
        config.validation_commands,
        report,
    )
    return DoctorCheck("Validation commands", status, message)


def _check_workspace_devxkit(root: Path) -> DoctorCheck:
    state = detect_workspace_devxkit_state(root)
    if state.status == "warn":
        return DoctorCheck("Workspace devxkit", "WARN", workspace_devxkit_doctor_message(state))
    return DoctorCheck("Workspace devxkit", "OK", workspace_devxkit_doctor_message(state))


def _resolve_git_root(start: Path) -> Path | None:
    try:
        return github.git_root(start)
    except github.GitHubCliError:
        return None


def _get_origin_url(root: Path) -> str | None:
    completed = github._run(
        ["git", "remote", "get-url", "origin"],
        cwd=root,
        allow_failure=True,
    )
    if completed.returncode != 0:
        return None
    url = completed.stdout.strip()
    return url or None


def _gh_authenticated(root: Path) -> bool | None:
    completed = github._run(["gh", "auth", "status"], cwd=root, allow_failure=True)
    if completed.returncode == 0:
        return True
    combined = f"{completed.stdout}\n{completed.stderr}".lower()
    if "not logged" in combined or "not authenticated" in combined:
        return False
    if completed.returncode != 0 and "gh:" in combined:
        return False
    if completed.returncode != 0:
        return None
    return False


def _list_local_branches(root: Path) -> frozenset[str]:
    completed = github._run(["git", "branch", "--format=%(refname:short)"], cwd=root)
    return frozenset(_branch_names(completed.stdout))


def _list_remote_branches(root: Path) -> frozenset[str]:
    completed = github._run(
        ["git", "branch", "-r", "--format=%(refname:short)"], cwd=root, allow_failure=True
    )
    if completed.returncode != 0:
        return frozenset()
    return frozenset(_branch_names(completed.stdout, remote=True))


def _branch_names(output: str, *, remote: bool = False) -> set[str]:
    names: set[str] = set()
    for raw_line in output.splitlines():
        name = raw_line.strip()
        if not name:
            continue
        if remote:
            if name.startswith("origin/"):
                name = name.removeprefix("origin/")
            if name == "HEAD" or "->" in name:
                continue
        names.add(name)
    return names


def _find_project_toml(start: Path) -> Path | None:
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    while True:
        candidate = current / ".project.toml"
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def _has_devxkit_agent_section(config_path: Path) -> bool:
    try:
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    devxkit = product_config(payload)
    if not isinstance(devxkit, dict):
        return False
    agent = devxkit.get("agent")
    return isinstance(agent, dict)


def _parse_github_repo(url: str) -> str | None:
    ssh_match = re.match(r"git@github\.com:(?P<repo>[^/]+/[^/.]+)", url)
    if ssh_match:
        return ssh_match.group("repo")
    https_match = re.match(
        r"https?://github\.com/(?P<repo>[^/]+/[^/.]+)",
        url,
    )
    if https_match:
        return https_match.group("repo")
    return None


def _sanitize_remote_url(url: str) -> str:
    return re.sub(r"(x-access-token:|oauth2:|://)[^@/]+@", r"\1***@", url)
