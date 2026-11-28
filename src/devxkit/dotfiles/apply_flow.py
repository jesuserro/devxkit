"""Protected mutative dotfiles update backends and scoped scripts apply."""

import os
import re
import shutil
import subprocess
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from ..paths import resolve_dotfiles_root
from .wrappers import (
    DEFAULT_TAIL_LINES,
    BackendExecutionError,
    run_make_target,
    sanitized_script_environment,
)

CANONICAL_GITHUB_REPO = "jesuserro/workstationkit"
RETIRED_GITHUB_REPOS = frozenset({"jesuserro/dotfiles"})
DEFAULT_BRANCH = "main"
CANONICAL_UPDATE_BACKEND = Path("bin/dotfiles-update")


@dataclass(frozen=True)
class PullTarget:
    remote: str
    branch: str


class UpdatePullTargetError(RuntimeError):
    """Raised when Git remotes cannot be resolved to a safe pull target."""

    def __init__(
        self,
        message: str,
        *,
        origin: str | None,
        upstream: str | None,
    ) -> None:
        super().__init__(message)
        self.origin = origin
        self.upstream = upstream


def _normalize_github_repo(url: str) -> str | None:
    normalized = url.strip()
    if not normalized:
        return None

    https_match = re.match(
        r"https://github\.com/([^/]+)/([^/.]+)(?:\.git)?/?$",
        normalized,
        re.IGNORECASE,
    )
    if https_match:
        owner, repo = https_match.groups()
        return f"{owner.lower()}/{repo.lower()}"

    scp_match = re.match(
        r"git@github\.com:([^/]+)/([^/.]+)(?:\.git)?$",
        normalized,
        re.IGNORECASE,
    )
    if scp_match:
        owner, repo = scp_match.groups()
        return f"{owner.lower()}/{repo.lower()}"

    ssh_match = re.match(
        r"ssh://git@github\.com/([^/]+)/([^/.]+)(?:\.git)?/?$",
        normalized,
        re.IGNORECASE,
    )
    if ssh_match:
        owner, repo = ssh_match.groups()
        return f"{owner.lower()}/{repo.lower()}"

    return None


def _get_remote_url(repo_root: Path, remote: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "remote", "get-url", remote],
            cwd=repo_root,
            capture_output=True,
            check=False,
            shell=False,
            text=True,
            env=sanitized_script_environment(),
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def resolve_update_pull_target(repo_root: Path) -> PullTarget:
    """Resolve the safe Git remote and branch for scoped scripts apply."""
    origin_url = _get_remote_url(repo_root, "origin")
    upstream_url = _get_remote_url(repo_root, "upstream")
    canonical = CANONICAL_GITHUB_REPO.lower()

    upstream_repo = _normalize_github_repo(upstream_url) if upstream_url else None
    origin_repo = _normalize_github_repo(origin_url) if origin_url else None
    if origin_repo in RETIRED_GITHUB_REPOS or upstream_repo in RETIRED_GITHUB_REPOS:
        raise UpdatePullTargetError(
            "Could not resolve safe Git pull target: retired remote configured",
            origin=origin_url,
            upstream=upstream_url,
        )
    if upstream_repo == canonical:
        return PullTarget("upstream", DEFAULT_BRANCH)

    if origin_repo == canonical:
        return PullTarget("origin", DEFAULT_BRANCH)

    raise UpdatePullTargetError(
        "Could not resolve safe Git pull target",
        origin=origin_url,
        upstream=upstream_url,
    )


def _print_pull_target_failure(error: UpdatePullTargetError) -> None:
    print("FAIL  Could not resolve safe Git pull target", file=sys.stderr)
    origin = error.origin if error.origin is not None else "<unset>"
    upstream = error.upstream if error.upstream is not None else "<unset>"
    print(f"      origin: {origin}", file=sys.stderr)
    print(f"      upstream: {upstream}", file=sys.stderr)
    print("      expected:", file=sys.stderr)
    print("        - canonical: origin -> jesuserro/workstationkit", file=sys.stderr)
    print("        - fork: upstream -> jesuserro/workstationkit", file=sys.stderr)
    print("      next:", file=sys.stderr)
    print(
        "        git remote add upstream https://github.com/jesuserro/workstationkit.git",
        file=sys.stderr,
    )


def _run_command(
    argv: list[str],
    *,
    cwd: Path,
    full_output: bool,
    step_label: str,
    environment: dict[str, str] | None = None,
    tail_lines: int = DEFAULT_TAIL_LINES,
) -> int:
    runtime_env = sanitized_script_environment(environment)
    try:
        if full_output:
            completed = subprocess.run(
                argv,
                cwd=cwd,
                env=runtime_env,
                check=False,
                shell=False,
            )
            return completed.returncode

        tail: deque[str] = deque(maxlen=tail_lines)
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=runtime_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            shell=False,
            bufsize=1,
        )
    except OSError as error:
        raise BackendExecutionError(f"{step_label}: command could not be executed") from error

    assert process.stdout is not None
    for line in process.stdout:
        tail.append(line.rstrip("\n"))

    returncode = process.wait()
    if returncode:
        print(f"FAIL  {step_label} (exit {returncode})", file=sys.stderr)
        print(f"      command: {' '.join(argv)}", file=sys.stderr)
        print(f"      Last {tail_lines} output lines:", file=sys.stderr)
        for line in tail:
            print(f"      {line}", file=sys.stderr)
    return returncode


def _run_launcher_command(
    argv: list[str],
    *,
    cwd: Path,
    step_label: str,
    environment: dict[str, str] | None = None,
) -> int:
    """Run an interactive launcher backend with inherited terminal stdio."""
    runtime_env = sanitized_script_environment(environment)
    try:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            env=runtime_env,
            check=False,
            shell=False,
            stdin=None,
            stdout=None,
            stderr=None,
        )
    except OSError as error:
        raise BackendExecutionError(f"{step_label}: command could not be executed") from error
    return completed.returncode


def run_update_apply(*, full_output: bool = False) -> int:
    """Run the explicitly retained legacy update backend after preflight."""
    root = resolve_dotfiles_root()

    preflight = run_make_target(
        "update-check",
        full_output=full_output,
        summary_label="Preflight",
        on_failure_note="dotfiles-update backend not executed",
    )
    if preflight:
        return preflight

    backend = root / CANONICAL_UPDATE_BACKEND
    if not backend.is_file() or not os.access(backend, os.X_OK):
        print(
            f"ERROR: canonical update backend not found or not executable: {backend}",
            file=sys.stderr,
        )
        return 2

    if not full_output:
        print("STEP  launching dotfiles-update (bin/dotfiles-update -> make update)")
        print("      interactive launcher; output streams below")

    environment = sanitized_script_environment()
    environment["DOTFILES_DIR"] = str(root.resolve())
    exit_code = _run_launcher_command(
        [str(backend.resolve())],
        cwd=root,
        step_label="dotfiles-update",
        environment=environment,
    )
    if exit_code:
        print(f"FAIL  dotfiles-update (exit {exit_code})", file=sys.stderr)
    elif not full_output:
        print("OK    dotfiles-update completed")
    return exit_code


def run_scoped_scripts_apply(*, full_output: bool = False) -> int:
    """Run scoped git sync, Chezmoi scripts apply, and post-checks."""
    root = resolve_dotfiles_root()

    preflight = run_make_target(
        "update-check",
        full_output=full_output,
        summary_label="Preflight",
        on_failure_note="scoped scripts apply not executed",
    )
    if preflight:
        return preflight

    try:
        pull_target = resolve_update_pull_target(root)
    except UpdatePullTargetError as error:
        _print_pull_target_failure(error)
        return 2

    print(f"INFO  Git pull target: {pull_target.remote} {pull_target.branch}")

    git_steps: list[tuple[str, list[str]]] = [
        ("git status", ["git", "status", "--short"]),
        ("git fetch", ["git", "fetch", "--all", "--prune"]),
        ("git checkout main", ["git", "checkout", "main"]),
        (
            "git pull",
            ["git", "pull", "--ff-only", pull_target.remote, pull_target.branch],
        ),
    ]
    for label, argv in git_steps:
        if not full_output:
            print(f"STEP  {label}")
        exit_code = _run_command(
            argv,
            cwd=root,
            full_output=full_output,
            step_label=label,
        )
        if exit_code:
            return exit_code
        if not full_output:
            print(f"OK    {label}")

    chezmoi_path = shutil.which("chezmoi")
    if chezmoi_path is None:
        print("ERROR: chezmoi not found in PATH", file=sys.stderr)
        return 127

    source_root = str(root.resolve())
    chezmoi_argv = [
        chezmoi_path,
        "--source",
        source_root,
        "apply",
        "--include",
        "scripts",
        "--force",
        "--verbose",
    ]
    label = "chezmoi apply scripts"
    if not full_output:
        print(f"STEP  {label} (--source {source_root})")
    exit_code = _run_command(
        chezmoi_argv,
        cwd=root,
        full_output=full_output,
        step_label=label,
    )
    if exit_code:
        return exit_code
    if not full_output:
        print(f"OK    {label}")

    post_checks: list[tuple[str, bool | None]] = [
        ("secrets-check", None),
        ("secrets-check", True),
        ("devxkit-check", None),
    ]
    for target, strict in post_checks:
        exit_code = run_make_target(
            target,
            strict=strict,
            full_output=full_output,
        )
        if exit_code:
            return exit_code
    return 0
