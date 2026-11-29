"""Exact-revision local validation runner.

Runs the trusted, committed ``[devxkit.agent.validation].commands`` contract of
one clean, already-assigned worktree at an explicitly expected full HEAD SHA.
Local results are evidence about this checkout only; they are never a hosted
GitHub check result. This is deliberately not a workflow engine: commands come
only from the project contract, run sequentially and stop at the first failure.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tomllib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any

from devxkit.agent.config import AgentConfigError, load_agent_config

CI_SCHEMA_VERSION = 1
CI_GENERATOR = "devxkit ci"
CLAIM = "Local result for this exact worktree only; not a hosted GitHub check result."
DEFAULT_TIMEOUT_SECONDS = 1800.0
MAX_TIMEOUT_SECONDS = 14400.0
KILL_GRACE_SECONDS = 5.0
EXIT_FAIL = 1
EXIT_REFUSED = 2
EXIT_TIMEOUT = 124

_FULL_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SHELL_META = re.compile(r"[|&;<>()$`\\\"'*?\[\]{}~!#\n\r]")
_SECRET_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|AUTH", re.IGNORECASE
)
_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


class CiRefusal(RuntimeError):
    """Raised when a run must not start (nothing was executed)."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True, slots=True)
class PlannedStep:
    index: int
    command: str
    mode: str  # "argv" (no shell) or "shell" (contract command needs shell semantics)


@dataclass(frozen=True, slots=True)
class Workspace:
    root: Path
    head: str
    tree: str
    branch: str | None
    dirty: bool
    project_name: str | None
    config_sha256: str | None
    steps: tuple[PlannedStep, ...]
    blockers: tuple[str, ...]


@dataclass(slots=True)
class StepResult:
    index: int
    command: str
    mode: str
    status: str  # pass | fail | timeout | drift | not_run
    exit_code: int | None = None
    duration_seconds: float | None = None
    reason: str | None = None
    log: dict[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "command": self.command,
            "mode": self.mode,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_seconds": self.duration_seconds,
            "reason": self.reason,
            "log": self.log,
        }


@dataclass(slots=True)
class RunReport:
    run_id: str
    state: str  # running | complete
    result: str  # pass | fail | timeout | drift | incomplete
    workspace: Workspace
    expected_head: str
    timeout_seconds: float
    evidence_dir: Path
    started_at: str
    finished_at: str | None = None
    duration_seconds: float | None = None
    final_head: str | None = None
    final_tree: str | None = None
    steps: list[StepResult] = field(default_factory=list)
    scrubbed_env_count: int = 0

    def as_json(self) -> dict[str, Any]:
        return {
            "schema_version": CI_SCHEMA_VERSION,
            "generator": CI_GENERATOR,
            "kind": "local_ci_run",
            "run_id": self.run_id,
            "state": self.state,
            "result": self.result,
            "scope": "local",
            "hosted_checks": "not_evaluated",
            "claim": CLAIM,
            "project": self.workspace.project_name,
            "worktree": str(self.workspace.root),
            "expected_head": self.expected_head,
            "head": self.workspace.head,
            "tree": self.workspace.tree,
            "branch": self.workspace.branch,
            "final_head": self.final_head,
            "final_tree": self.final_tree,
            "config_sha256": self.workspace.config_sha256,
            "timeout_seconds_per_step": self.timeout_seconds,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "environment": {
                "python": sys.version.split()[0],
                "platform": sys.platform,
                "scrubbed_env_vars": self.scrubbed_env_count,
            },
            "evidence_dir": str(self.evidence_dir),
            "steps": [step.as_json() for step in self.steps],
        }


# --------------------------------------------------------------------- git


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"
    return env


def _git(root: Path, *args: str) -> str:
    try:
        completed = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            check=False,
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=30,
        )
    except subprocess.TimeoutExpired as error:
        raise CiRefusal([f"git {args[0]} timed out"]) from error
    if completed.returncode != 0:
        raise CiRefusal([f"git {args[0]} failed"])
    return completed.stdout


def classify_command(command: str) -> str:
    """Return ``argv`` for simple commands, ``shell`` when shell syntax is present."""
    if _SHELL_META.search(command):
        return "shell"
    first = command.split(maxsplit=1)[0] if command.split() else ""
    if "=" in first:
        return "shell"
    return "argv"


def inspect_workspace(start: Path, expected_head: str | None = None) -> Workspace:
    """Read-only inspection of a worktree; collects blockers instead of failing fast."""
    try:
        root = Path(_git(start, "rev-parse", "--show-toplevel").strip()).resolve()
    except (CiRefusal, OSError) as error:
        raise CiRefusal(["not inside a Git worktree"]) from error
    blockers: list[str] = []
    head = _git(root, "rev-parse", "HEAD").strip()
    if not _FULL_SHA.fullmatch(head):
        raise CiRefusal(["unable to resolve an exact HEAD"])
    tree = _git(root, "rev-parse", "HEAD^{tree}").strip()
    branch_out = _git(root, "branch", "--show-current").strip()
    dirty = bool(_git(root, "status", "--porcelain=v1", "--untracked-files=all"))
    if expected_head is not None and head != expected_head:
        blockers.append("head_mismatch: current HEAD differs from --expected-head")
    if dirty:
        blockers.append("dirty_worktree: uncommitted or untracked changes present")

    name: str | None = None
    config_sha: str | None = None
    commands: tuple[str, ...] = ()
    config_path = root / ".project.toml"
    if config_path.is_symlink():
        blockers.append("untrusted_config: .project.toml must not be a symlink")
    elif not config_path.is_file():
        blockers.append("missing_config: .project.toml not found at the worktree root")
    else:
        try:
            committed_blob = _git(root, "rev-parse", f"{head}:.project.toml").strip()
            actual_blob = _git(root, "hash-object", "--no-filters", "--", ".project.toml").strip()
            if committed_blob != actual_blob:
                blockers.append("untrusted_config: .project.toml differs from committed HEAD")
        except CiRefusal:
            blockers.append("untrusted_config: .project.toml is not committed in this worktree")
        try:
            raw = config_path.read_bytes()
            config_sha = hashlib.sha256(raw).hexdigest()
            project = tomllib.loads(raw.decode("utf-8")).get("project")
            if isinstance(project, dict) and isinstance(project.get("name"), str):
                name = project["name"].strip() or None
            commands = load_agent_config(root).validation_commands
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AgentConfigError):
            blockers.append("invalid_config: .project.toml cannot be parsed")
        if name is None and not any(b.startswith("invalid_config") for b in blockers):
            blockers.append("unknown_identity: [project].name is missing")
        if not commands and not any(b.startswith("invalid_config") for b in blockers):
            blockers.append("no_commands: [devxkit.agent.validation].commands is empty")
    steps: list[PlannedStep] = []
    for index, command in enumerate(commands, start=1):
        if not command.strip() or "\x00" in command:
            blockers.append(f"unknown_command: step {index} is empty or invalid")
            continue
        steps.append(PlannedStep(index, command, classify_command(command)))
    return Workspace(
        root=root,
        head=head,
        tree=tree,
        branch=branch_out or None,
        dirty=dirty,
        project_name=name,
        config_sha256=config_sha,
        steps=tuple(steps),
        blockers=tuple(blockers),
    )


def plan_json(ws: Workspace, expected_head: str | None) -> dict[str, Any]:
    return {
        "schema_version": CI_SCHEMA_VERSION,
        "generator": f"{CI_GENERATOR} plan",
        "kind": "local_ci_plan",
        "scope": "local",
        "hosted_checks": "not_evaluated",
        "claim": CLAIM,
        "ready": not ws.blockers,
        "blockers": list(ws.blockers),
        "project": ws.project_name,
        "worktree": str(ws.root),
        "head": ws.head,
        "tree": ws.tree,
        "branch": ws.branch,
        "dirty": ws.dirty,
        "expected_head": expected_head,
        "config_sha256": ws.config_sha256,
        "steps": [{"index": s.index, "command": s.command, "mode": s.mode} for s in ws.steps],
    }


# ---------------------------------------------------------------- evidence


def default_evidence_base() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local" / "state"
    return base / "devxkit" / "ci"


def repo_key(root: Path) -> str:
    return hashlib.sha256(str(root).encode()).hexdigest()[:16]


def _require_private(path: Path) -> None:
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise CiRefusal([f"evidence_dir_unsafe: {path.name} is not a real directory"])
    if info.st_uid != os.getuid():
        raise CiRefusal([f"evidence_dir_unsafe: {path.name} is not owned by the current user"])
    if info.st_mode & 0o077:
        raise CiRefusal([f"evidence_dir_unsafe: {path.name} is accessible to group/others"])


def _private_mkdir(path: Path) -> None:
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    _require_private(path)


def prepare_evidence_dir(base: Path, root: Path, run_id: str) -> Path:
    base = base.expanduser().absolute()
    resolved_base = base.resolve()
    if resolved_base == root or root in resolved_base.parents:
        raise CiRefusal(["evidence_dir_unsafe: evidence must live outside the worktree"])
    base.parent.mkdir(parents=True, exist_ok=True)
    chain = [base, base / repo_key(root)]
    for directory in chain:
        _private_mkdir(directory)
    run_dir = chain[-1] / run_id
    run_dir.mkdir(mode=0o700)
    _require_private(run_dir)
    return run_dir


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _log_summary(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
            size += len(chunk)
    return {"file": path.name, "bytes": size, "sha256": digest.hexdigest()}


# --------------------------------------------------------------- execution


def _child_env() -> tuple[dict[str, str], int]:
    env: dict[str, str] = {}
    scrubbed = 0
    for key, value in os.environ.items():
        if _SECRET_NAME.search(key):
            scrubbed += 1
            continue
        env[key] = value
    for key in _GIT_ENV_DROP:
        env.pop(key, None)
    return env, scrubbed


def _terminate(process: subprocess.Popen[bytes]) -> None:
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_SECONDS), (signal.SIGKILL, KILL_GRACE_SECONDS)):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, sig)
        try:
            process.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _run_step(
    step: PlannedStep, root: Path, log_path: Path, env: dict[str, str], timeout: float
) -> tuple[str, int | None, float, str | None]:
    """Return (status, exit_code, monotonic_duration, reason) for one command."""
    argv = ["/bin/sh", "-c", step.command] if step.mode == "shell" else shlex.split(step.command)
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    started = monotonic()
    try:
        try:
            process = subprocess.Popen(
                argv,
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=fd,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as error:
            os.write(fd, f"devxkit ci: unable to start command: {error.strerror}\n".encode())
            return "fail", 127, monotonic() - started, "unable to start command"
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _terminate(process)
            return (
                "timeout",
                process.returncode,
                monotonic() - started,
                f"exceeded {timeout:g}s step timeout",
            )
        return ("pass" if code == 0 else "fail"), code, monotonic() - started, None
    finally:
        os.close(fd)


def run_ci(
    start: Path,
    expected_head: str,
    *,
    evidence_base: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> RunReport:
    """Run the project contract at the exact expected HEAD. Raises CiRefusal before any run."""
    if not _FULL_SHA.fullmatch(expected_head):
        raise CiRefusal(["invalid_expected_head: a full lowercase 40-hex commit SHA is required"])
    if not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise CiRefusal([f"invalid_timeout: must be >0 and <={MAX_TIMEOUT_SECONDS:g} seconds"])
    ws = inspect_workspace(start, expected_head)
    if ws.blockers:
        raise CiRefusal(list(ws.blockers))

    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{ws.head[:12]}-{uuid.uuid4().hex[:6]}"
    run_dir = prepare_evidence_dir(evidence_base or default_evidence_base(), ws.root, run_id)
    env, scrubbed = _child_env()
    report = RunReport(
        run_id=run_id,
        state="running",
        result="incomplete",
        workspace=ws,
        expected_head=expected_head,
        timeout_seconds=timeout_seconds,
        evidence_dir=run_dir,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
        scrubbed_env_count=scrubbed,
        steps=[StepResult(s.index, s.command, s.mode, "not_run") for s in ws.steps],
    )
    result_path = run_dir / "result.json"
    atomic_write_json(result_path, report.as_json())

    run_started = monotonic()
    stop_reason: str | None = None
    for position, step in enumerate(ws.steps):
        entry = report.steps[position]
        if stop_reason is not None:
            entry.reason = stop_reason
            continue
        try:
            drift = _drift(ws)
        except CiRefusal:
            drift = "unable to re-verify HEAD and tree"
        if drift:
            entry.status, entry.reason = "drift", drift
            report.result = "drift"
            stop_reason = f"not run: drift before step {step.index}"
            atomic_write_json(result_path, report.as_json())
            continue
        log_path = run_dir / f"step-{step.index:02d}.log"
        status, code, duration, reason = _run_step(step, ws.root, log_path, env, timeout_seconds)
        entry.exit_code, entry.duration_seconds, entry.reason = code, round(duration, 3), reason
        entry.log = _log_summary(log_path)
        entry.status = status
        if status == "pass":
            try:
                drift = _drift(ws)
            except CiRefusal:
                drift = "unable to re-verify HEAD and tree"
            if drift:
                entry.status, entry.reason = "drift", drift
        if entry.status != "pass":
            report.result = (
                "timeout"
                if entry.status == "timeout"
                else ("drift" if entry.status == "drift" else "fail")
            )
            stop_reason = f"not run: step {step.index} did not pass"
        atomic_write_json(result_path, report.as_json())

    try:
        report.final_head = _git(ws.root, "rev-parse", "HEAD").strip()
        report.final_tree = _git(ws.root, "rev-parse", "HEAD^{tree}").strip()
        final_drift = _drift(ws)
    except CiRefusal:
        final_drift = "unable to re-verify HEAD and tree"
    if report.result == "incomplete":
        report.result = "drift" if final_drift else "pass"
    report.duration_seconds = round(monotonic() - run_started, 3)
    report.finished_at = datetime.now(UTC).isoformat(timespec="seconds")
    report.state = "complete"
    atomic_write_json(result_path, report.as_json())
    return report


def _drift(ws: Workspace) -> str | None:
    head = _git(ws.root, "rev-parse", "HEAD").strip()
    tree = _git(ws.root, "rev-parse", "HEAD^{tree}").strip()
    if head != ws.head or tree != ws.tree:
        return "HEAD or tree moved during the run"
    config = ws.root / ".project.toml"
    if (
        config.is_symlink()
        or not config.is_file()
        or hashlib.sha256(config.read_bytes()).hexdigest() != ws.config_sha256
    ):
        return "validation contract changed during the run"
    if _git(ws.root, "status", "--porcelain=v1", "--untracked-files=all"):
        return "worktree changed during the run"
    return None


def exit_code_for(report: RunReport) -> int:
    return {"pass": 0, "timeout": EXIT_TIMEOUT}.get(report.result, EXIT_FAIL)


# ------------------------------------------------------------------ status


def load_latest(
    root: Path, evidence_base: Path | None, run_id: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """Read-only: return (evidence json, problem)."""
    repo_dir = (evidence_base or default_evidence_base()).expanduser().absolute() / repo_key(root)
    if not repo_dir.is_dir():
        return None, "no local CI evidence for this worktree"
    try:
        _require_private(repo_dir)
    except CiRefusal as error:
        return None, error.reasons[0]
    runs = sorted(p.name for p in repo_dir.iterdir() if p.is_dir())
    chosen = run_id or (runs[-1] if runs else None)
    if chosen is None or chosen not in runs:
        return None, "requested run not found" if run_id else "no local CI evidence"
    try:
        _require_private(repo_dir / chosen)
        payload = json.loads((repo_dir / chosen / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, CiRefusal):
        return None, "evidence is unreadable or not private"
    if not isinstance(payload, dict):
        return None, "evidence is malformed"
    return payload, None
