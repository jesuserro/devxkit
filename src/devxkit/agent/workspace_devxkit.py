"""Detect when dogfood should use workspace devxkit instead of installed devxkit."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..compat import product_env
from . import github

WorkspaceDevxkitStatus = Literal["skip", "ok", "warn"]

DEVXKIT_PROJECT_REL = Path("tools/devxkit")
DEVXKIT_WORKSPACE_DOGFOOD_ENV = "DEVXKIT_WORKSPACE_DOGFOOD"


@dataclass(frozen=True, slots=True)
class WorkspaceDevxkitState:
    status: WorkspaceDevxkitStatus
    devxkit_project: Path | None = None
    has_local_changes: bool = False
    running_from_workspace: bool = False
    dirty_entries: tuple[str, ...] = ()


def detect_workspace_devxkit_state(
    repo_root: Path,
    *,
    devxkit_module_file: Path | None = None,
    git_porcelain: Callable[[Path], tuple[str, ...] | None] | None = None,
    warning_suppressed: bool | None = None,
) -> WorkspaceDevxkitState:
    """Return whether installed devxkit may lag behind workspace tools/devxkit."""
    devxkit_project = repo_root / DEVXKIT_PROJECT_REL
    if not (devxkit_project / "pyproject.toml").is_file():
        return WorkspaceDevxkitState(status="skip")

    module_file = devxkit_module_file if devxkit_module_file is not None else _devxkit_module_file()
    running_from_workspace = _running_from_workspace_devxkit(repo_root, module_file)
    porcelain = (git_porcelain or _git_tools_devxkit_porcelain)(repo_root)
    if porcelain is None:
        return WorkspaceDevxkitState(
            status="skip",
            devxkit_project=devxkit_project,
            running_from_workspace=running_from_workspace,
        )

    dirty_entries = tuple(line for line in porcelain if line.strip())
    has_local_changes = bool(dirty_entries)
    suppressed = _warning_suppressed() if warning_suppressed is None else warning_suppressed

    if not has_local_changes:
        return WorkspaceDevxkitState(
            status="ok",
            devxkit_project=devxkit_project,
            has_local_changes=False,
            running_from_workspace=running_from_workspace,
        )

    if suppressed or running_from_workspace:
        return WorkspaceDevxkitState(
            status="ok",
            devxkit_project=devxkit_project,
            has_local_changes=True,
            running_from_workspace=running_from_workspace,
            dirty_entries=dirty_entries,
        )

    return WorkspaceDevxkitState(
        status="warn",
        devxkit_project=devxkit_project,
        has_local_changes=True,
        running_from_workspace=False,
        dirty_entries=dirty_entries,
    )


def recommended_uv_run_command(agent_command: str) -> str:
    """Build the recommended uv-run launcher for an agent subcommand."""
    cleaned = agent_command.strip()
    if cleaned.startswith("agent "):
        cleaned = cleaned.removeprefix("agent ")
    return f"uv run --project tools/devxkit devxkit agent {cleaned}"


def format_workspace_devxkit_notice(
    state: WorkspaceDevxkitState,
    *,
    agent_command: str,
) -> tuple[str, ...]:
    """Return human-readable notice lines; empty when no warning is needed."""
    if state.status != "warn":
        return ()
    recommended = recommended_uv_run_command(agent_command)
    return (
        "WARN  workspace devxkit: tools/devxkit has local changes, "
        "but this command uses installed devxkit.",
        "For dogfood, rerun with:",
        f"  {recommended}",
    )


def workspace_devxkit_doctor_message(state: WorkspaceDevxkitState) -> str:
    """Render the doctor check message for workspace devxkit."""
    if state.status == "skip":
        return "not applicable"
    if state.status == "warn":
        return (
            "tools/devxkit has local changes; installed devxkit may lag. "
            f"For dogfood: {recommended_uv_run_command('doctor')}"
        )
    if state.has_local_changes and state.running_from_workspace:
        return "tools/devxkit has local changes; running from workspace devxkit"
    return "tools/devxkit unchanged"


def _warning_suppressed() -> bool:
    value = product_env(os.environ, DEVXKIT_WORKSPACE_DOGFOOD_ENV).strip().lower()
    return value in {"1", "true", "yes"}


def _devxkit_module_file() -> Path | None:
    devxkit_path = sys.modules.get("devxkit")
    if devxkit_path is None:
        return None
    module_file = getattr(devxkit_path, "__file__", None)
    if not module_file:
        return None
    return Path(module_file).resolve()


def _running_from_workspace_devxkit(repo_root: Path, module_file: Path | None) -> bool:
    if module_file is None:
        return False
    workspace_pkg = (repo_root / DEVXKIT_PROJECT_REL / "src/devxkit").resolve()
    module_path = module_file.resolve()
    return workspace_pkg in module_path.parents


def _git_tools_devxkit_porcelain(repo_root: Path) -> tuple[str, ...] | None:
    completed = github._run(
        ["git", "status", "--porcelain", "--", "tools/devxkit"],
        cwd=repo_root,
        allow_failure=True,
    )
    if completed.returncode != 0:
        return None
    entries: list[str] = []
    for raw_line in completed.stdout.splitlines():
        line = raw_line.rstrip("\n")
        if not line.strip():
            continue
        entries.append(line[3:].strip() if len(line) > 3 else line.strip())
    return tuple(entries)
