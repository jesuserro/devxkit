"""Exact-revision local validation runner.

Runs the trusted, committed ``[devxkit.agent.validation].commands`` contract of
one clean, already-assigned worktree at an explicitly expected full HEAD SHA.
Local results are evidence about this checkout only; they are never a hosted
GitHub check result. This is deliberately not a workflow engine: commands come
only from the project contract and run sequentially by default.

Opt-in selective runs (``--selective --base <full-sha>``) execute only the
subset the *committed* impact contract selects for the base..head changed
paths. Selection is fail-closed: ambiguity, high-risk paths, config or
dependency changes, or anything unmatched falls back to the full gate with the
reasons recorded in the evidence, and a selective PASS is never reported as a
full-gate PASS.
"""

from __future__ import annotations

import contextlib
import fcntl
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
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, monotonic_ns
from typing import TYPE_CHECKING, Any

from devxkit.agent.config import AgentConfigError, load_agent_config

from . import telemetry

if TYPE_CHECKING:
    from .parallel import Graph
    from .selection import SelectionDecision

CI_SCHEMA_VERSION = 1
CI_GENERATOR = "devxkit ci"
CI_COMPOSITE_KIND = "local_ci_composite"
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
# Conservative, documented name rule for conventional credential-bearing
# connection strings (issue #40): DSNs and database URLs conventionally embed
# user:password@host, and so do the well-known provider connection variables
# listed here. This is defense-in-depth by *name only*: it is a heuristic, it
# claims no completeness, and it never inspects or prints values. Projects
# that legitimately need connection configuration inside a validation command
# keep the committed-contract authority to load a project-local dotenv file in
# the command itself; inherited-process sanitization is the only boundary.
_CONNECTION_NAME_EXACT = frozenset(
    {
        "DATABASE_URL",
        "REDIS_URL",
        "CELERY_BROKER_URL",
        "CELERY_RESULT_BACKEND",
        "AMQP_URL",
        "RABBITMQ_URL",
        "MONGODB_URI",
        "MONGO_URL",
        "SQLALCHEMY_DATABASE_URI",
        "SQLALCHEMY_DATABASE_URL",
        "ELASTICSEARCH_URL",
    }
)
_CONNECTION_NAME_SUFFIXES = (
    "_DSN",
    "_DB_URL",
    "_DATABASE_URL",
    "_CONNECTION_STRING",
)
_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def credential_bearing_env_name(name: str) -> bool:
    """True when an inherited environment *name* looks like a credential.

    The rule matches credential-token names (``*TOKEN*``, ``*SECRET*``,
    ``*PASSWORD*``, ``*API_KEY*``, ``*AUTH*``, …) or a conventional
    credential-bearing connection-string name (``DATABASE_URL``, any
    ``*_DSN``, ``*_DB_URL``, ``*_DATABASE_URL``, ``*_CONNECTION_STRING`` and
    the documented provider connection variables). Name-based only; no value
    is ever inspected, and no heuristic claims every secret is caught.
    """
    if _SECRET_NAME.search(name):
        return True
    upper = name.upper()
    if upper in _CONNECTION_NAME_EXACT:
        return True
    return any(upper.endswith(suffix) for suffix in _CONNECTION_NAME_SUFFIXES)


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
    graph: Graph | None = None


@dataclass(slots=True)
class StepResult:
    index: int
    command: str
    mode: str
    status: str  # running | pass | fail | timeout | drift | cancelled | not_run | skipped | reused
    exit_code: int | None = None
    duration_seconds: float | None = None
    reason: str | None = None
    log: dict[str, Any] | None = None
    proof: dict[str, Any] | None = None
    proof_reason: str | None = None
    provenance: dict[str, Any] | None = None
    observation: dict[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        payload = {
            "index": self.index,
            "command": self.command,
            "mode": self.mode,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_seconds": self.duration_seconds,
            "reason": self.reason,
            "log": self.log,
        }
        for key in ("proof", "proof_reason", "provenance", "observation"):
            if (value := getattr(self, key)) is not None:
                payload[key] = value
        return payload


@dataclass(slots=True)
class RunReport:
    run_id: str
    state: str  # running | complete
    result: str  # pass | fail | timeout | drift | incomplete | covered | cancelled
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
    mode: str = "full"  # full | selective | composite
    selection: dict[str, Any] | None = None
    proof_version: int | None = None
    tree_proof: dict[str, Any] | None = None
    recovery: dict[str, Any] | None = None
    recovery_capability: dict[str, Any] | None = None
    observation: dict[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        payload = {
            "schema_version": CI_SCHEMA_VERSION,
            "generator": CI_GENERATOR,
            "kind": CI_COMPOSITE_KIND if self.recovery is not None else "local_ci_run",
            "run_id": self.run_id,
            "state": self.state,
            "result": self.result,
            "mode": self.mode,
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
        if self.observation is not None:
            payload["observation"] = self.observation
        if self.selection is not None:
            payload["selection"] = self.selection
        if self.proof_version is not None:
            payload["proof_version"] = self.proof_version
        if self.tree_proof is not None:
            payload["tree_proof"] = self.tree_proof
        if self.recovery is not None:
            payload["recovery"] = self.recovery
            payload["coverage"] = "full_contract" if self.result == "covered" else "incomplete"
        if self.recovery_capability is not None:
            payload["recovery_capability"] = self.recovery_capability
        return payload


# --------------------------------------------------------------------- git


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"
    return env


def _git(root: Path, *args: str, timeout: float = 30) -> str:
    try:
        completed = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            check=False,
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise CiRefusal([f"git {args[0]} timed out"]) from error
    if completed.returncode != 0:
        raise CiRefusal([f"git {args[0]} failed"])
    return completed.stdout


def _git_ok(root: Path, *args: str) -> bool:
    """Read-only git query where a nonzero exit is an answer, not an error."""
    try:
        completed = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            check=False,
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return completed.returncode == 0


def _require_base(root: Path, base: str, head: str) -> None:
    """An explicit selective base must be a full SHA commit and an ancestor."""
    if not _FULL_SHA.fullmatch(base):
        raise CiRefusal(["invalid_base_head: a full lowercase 40-hex commit SHA is required"])
    try:
        _git(root, "rev-parse", "--verify", f"{base}^{{commit}}")
    except CiRefusal:
        raise CiRefusal(["invalid_base_head: unknown base revision"]) from None
    if not _git_ok(root, "merge-base", "--is-ancestor", base, head):
        raise CiRefusal(["invalid_base_head: base is not an ancestor of HEAD"])


def selective_decision(ws: Workspace, base: str | None) -> SelectionDecision:
    """Compute one opt-in selective decision for this workspace (read-only).

    Raises ``CiRefusal`` (nothing executed) when ``--selective`` is requested
    without an explicit base, without a usable committed contract, or with an
    invalid base; the decision itself may still be a fail-closed full fallback
    with reasons.
    """
    from .selection import SelectiveContractError, compute_decision, load_selective_contract

    if base is None:
        raise CiRefusal(["selective_requires_base: --selective needs an explicit --base full SHA"])
    _require_base(ws.root, base, ws.head)
    try:
        contract = load_selective_contract(ws.root, len(ws.steps))
    except SelectiveContractError as error:
        raise CiRefusal(
            [f"selective_contract_invalid: {reason}" for reason in error.reasons]
        ) from None
    if contract is None:
        raise CiRefusal(
            [
                "selective_contract_missing: [devxkit.agent.validation.selective] "
                "declares no impact rules; run the full gate without --selective"
            ]
        )
    return compute_decision(
        ws.root, base=base, head=ws.head, command_count=len(ws.steps), contract=contract
    )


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
    graph = None
    config_path = root / ".project.toml"
    if config_path.is_symlink():
        blockers.append("untrusted_config: .project.toml must not be a symlink")
    elif not config_path.is_file():
        blockers.append("missing_config: .project.toml not found at the worktree root")
    else:
        committed_blob = None
        try:
            committed_blob = _git(root, "rev-parse", f"{head}:.project.toml").strip()
        except CiRefusal:
            blockers.append("untrusted_config: .project.toml is not committed in this worktree")
        try:
            raw = config_path.read_bytes()
            config_sha = hashlib.sha256(raw).hexdigest()
            blob = hashlib.sha1 if len(head) == 40 else hashlib.sha256
            if (
                committed_blob is not None
                and blob(f"blob {len(raw)}\0".encode() + raw).hexdigest() != committed_blob
            ):
                blockers.append("untrusted_config: .project.toml differs from committed HEAD")
            document = tomllib.loads(raw.decode("utf-8"))
            project = document.get("project")
            if isinstance(project, dict) and isinstance(project.get("name"), str):
                name = project["name"].strip() or None
            commands = load_agent_config(root).validation_commands
            from .parallel import load

            try:
                graph = load(document, commands)
            except ValueError as error:
                blockers.append(f"invalid_parallel_config: {error}")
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
        graph=graph,
    )


def plan_json(
    ws: Workspace,
    expected_head: str | None,
    selection: dict[str, Any] | None = None,
    *,
    graph: Graph | None = None,
) -> dict[str, Any]:
    from . import recovery

    payload = {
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
        "mode": (selection or {}).get("mode", "full"),
        "steps": [
            {
                "index": s.index,
                "command": s.command,
                "mode": s.mode,
                "selected": _step_selected(selection, s.index),
            }
            for s in ws.steps
        ],
    }
    if selection is not None:
        payload["selection"] = selection
    payload["execution"] = "parallel" if graph is not None else "sequential"
    if graph is not None:
        payload["graph"] = graph.evidence()
    payload["recovery_capability"] = recovery.capability(
        ws, parallel=graph is not None, selective=selection is not None
    )
    return payload


def _step_selected(selection: dict[str, Any] | None, index: int) -> bool | None:
    """True/false for a computed selective decision; None when not selective."""
    if selection is None:
        return None
    if selection.get("mode") != "selective":
        return True
    return index in (selection.get("selected_commands") or [])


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
        if credential_bearing_env_name(key):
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


def _spawn_step(
    step: PlannedStep, root: Path, env: dict[str, str], stdout: int
) -> subprocess.Popen[bytes]:
    argv = ["/bin/sh", "-c", step.command] if step.mode == "shell" else shlex.split(step.command)
    return subprocess.Popen(
        argv,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


_CLEANUP_UNKNOWN = "process group cleanup is unverified (HOLD)"


def _run_step(
    step: PlannedStep,
    root: Path,
    log_path: Path,
    env: dict[str, str],
    timeout: float,
    *,
    proof_logging: bool = False,
    verify_cleanup: bool = False,
    on_launch: Callable[[int], None],
) -> tuple[str, int | None, float, str | None]:
    """Return (status, exit_code, monotonic_duration, reason) for one command."""
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    started = monotonic()
    try:
        try:
            process = _spawn_step(step, root, env, subprocess.DEVNULL if proof_logging else fd)
        except OSError as error:
            os.write(fd, f"devxkit ci: unable to start command: {error.strerror}\n".encode())
            return "fail", 127, monotonic() - started, "unable to start command"
        interrupted = None
        try:
            deadline = monotonic() + timeout
            on_launch(process.pid)
            code = process.wait(timeout=max(0.0, deadline - monotonic()))
        except subprocess.TimeoutExpired:
            _terminate(process)
            interrupted = ("timeout", f"exceeded {timeout:g}s step timeout")
        except KeyboardInterrupt:
            _terminate(process)
            interrupted = ("cancelled", None)
        except BaseException:
            _terminate(process)
            raise
        if verify_cleanup or (proof_logging and interrupted is None):
            from .parallel import _group_exists

            if process.returncode is None or _group_exists(process.pid):
                reason = (
                    _CLEANUP_UNKNOWN if verify_cleanup else "process group still active after step"
                )
                return "fail", process.returncode, monotonic() - started, reason
        if interrupted is not None:
            status, reason = interrupted
            return status, process.returncode, monotonic() - started, reason
        if proof_logging:
            os.write(
                fd,
                (
                    f"devxkit ci: command exited {code}; output discarded for recovery proof\n"
                ).encode(),
            )
        return ("pass" if code == 0 else "fail"), code, monotonic() - started, None
    finally:
        os.close(fd)


def _guard_directory() -> Path:
    return Path("/tmp") / f"devxkit-ci-locks-{os.getuid()}"


@contextlib.contextmanager
def _ci_guard(name: str, scope: str) -> Generator[int]:
    directory = _guard_directory()
    _private_mkdir(directory)
    path = directory / name
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise CiRefusal([f"unsafe local CI lock for {scope}: {path}"])
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise CiRefusal(
                [f"local CI already running in {scope}; retry after it exits: {path}"]
            ) from error
        if os.read(fd, 1):
            raise CiRefusal([f"local CI cleanup is unverified (HOLD): {path}"])
        yield fd
    finally:
        os.close(fd)


def _mark_guards(guards: tuple[int, ...], run_id: str, evidence: Path) -> None:
    for fd, marker in zip(guards, (run_id, str(evidence)), strict=False):
        os.write(fd, f"{marker}\n".encode())
        os.fsync(fd)


def _clear_guards(guards: tuple[int, ...]) -> None:
    for fd in guards:
        os.ftruncate(fd, 0)
        os.fsync(fd)


def parallel_graph(ws: Workspace, requested: bool, *, incompatible: bool = False) -> Graph | None:
    if not requested:
        return None
    if ws.blockers:
        raise CiRefusal(list(ws.blockers))
    if incompatible:
        raise CiRefusal(["parallel requires a fresh full run without selection or recovery"])
    if ws.graph is None:
        raise CiRefusal(["parallel requires a committed validation graph"])
    return ws.graph


def verify_parallel_pass(ws: Workspace, payload: dict[str, Any]) -> bool:
    """Sequential receipts keep their existing acceptance checks."""
    observation = payload.get("observation")
    if not isinstance(observation, dict) or (
        observation.get("version") != 2 and observation.get("execution") != "parallel"
    ):
        return True

    from .parallel import parse

    if (
        observation.get("version") != 2
        or observation.get("execution") != "parallel"
        or observation.get("cleanup") != "verified"
    ):
        return False
    steps = payload.get("steps")
    if not isinstance(steps, list) or len(steps) != len(ws.steps):
        return False
    try:
        if parse(observation.get("graph"), len(steps)) != ws.graph:
            return False
    except ValueError:
        return False
    return all(
        isinstance(entry, dict)
        and type(entry.get("index")) is int
        and entry["index"] == step.index
        and entry.get("command") == step.command
        and entry.get("mode") == step.mode
        and entry.get("status") == "pass"
        and type(entry.get("exit_code")) is int
        and entry["exit_code"] == 0
        for entry, step in zip(steps, ws.steps, strict=True)
    )


def verify_full_pass_steps(ws: Workspace, payload: dict[str, Any]) -> bool:
    """Verify every recorded successful step against the committed contract."""
    steps = payload.get("steps")
    return (
        isinstance(steps, list)
        and bool(steps)
        and len(steps) == len(ws.steps)
        and all(
            isinstance(recorded, dict)
            and type(recorded.get("index")) is int
            and recorded["index"] == planned.index
            and recorded.get("command") == planned.command
            and recorded.get("mode") == planned.mode
            and recorded.get("status") == "pass"
            and type(recorded.get("exit_code")) is int
            and recorded["exit_code"] == 0
            for recorded, planned in zip(steps, ws.steps, strict=True)
        )
        and verify_parallel_pass(ws, payload)
    )


def _run_parallel(
    ws: Workspace, graph: Graph, evidence_base: Path | None, timeout: float, guards: tuple[int, ...]
) -> RunReport:
    from . import parallel, recovery

    with parallel.cancellation() as token:
        if drift := checked_drift(ws):
            raise CiRefusal([drift])
        env, scrubbed = _child_env()
        run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{ws.head[:12]}-{uuid.uuid4().hex[:6]}"
        directory = prepare_evidence_dir(evidence_base or default_evidence_base(), ws.root, run_id)
        started = monotonic()
        report = RunReport(
            run_id,
            "running",
            "incomplete",
            ws,
            ws.head,
            timeout,
            directory,
            telemetry.utc_now(),
            steps=[StepResult(s.index, s.command, s.mode, "not_run") for s in ws.steps],
            scrubbed_env_count=scrubbed,
            recovery_capability=recovery.capability(ws, parallel=True),
            observation={
                "version": 2,
                "runner": telemetry.process_identity(os.getpid()),
                "started_ns": monotonic_ns(),
                "runtime_scope": telemetry.runtime_scope(ws.root),
                "log_kind": "child_output",
            },
        )
        _mark_guards(guards, run_id, directory)
        coordinator = parallel.Coordinator(report, graph, env, started)
        clean = coordinator.run(token)
        with contextlib.suppress(OSError, ValueError, CiRefusal):
            report.final_head, report.final_tree = _git(
                ws.root, "rev-parse", "HEAD", "HEAD^{tree}", timeout=2
            ).split()
        final_drift = checked_drift(ws)
        if report.result == "incomplete":
            if final_drift or (report.final_head, report.final_tree) != (ws.head, ws.tree):
                report.result = "drift"
            elif token.requested:
                report.result = "cancelled"
            elif all(step.status == "pass" and step.exit_code == 0 for step in report.steps):
                report.result = "pass"
            else:
                report.result = "fail"
        assert report.observation is not None
        if report.result == "pass":
            report.observation["dag_critical_path_seconds"] = coordinator.dag_seconds()
        report.state, report.finished_at = "complete", telemetry.utc_now()
        report.duration_seconds = round(monotonic() - started, 6)
        atomic_write_json(directory / "result.json", report.as_json())
        if clean:
            _clear_guards(guards)
        return report


def run_ci(
    start: Path,
    expected_head: str,
    *,
    evidence_base: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    base: str | None = None,
    selective: bool = False,
    recover_from: str | None = None,
    tree_equivalent: bool = False,
    parallel: bool = False,
    machine_slot: bool = False,
) -> RunReport:
    """Run the project contract at the exact expected HEAD. Raises CiRefusal before any run.

    With ``selective`` (and an explicit ``base``), only the commands chosen by
    the committed impact contract for the base..head changed paths execute;
    any ambiguity falls back to the full gate with recorded reasons. A
    selective PASS is never a full-gate PASS: ``mode`` records the difference.
    """
    if recover_from is not None and (selective or base is not None):
        raise CiRefusal(["recovery_requires_full_contract"])
    if tree_equivalent and recover_from is None:
        raise CiRefusal(["tree_equivalent_requires_source"])
    if not _FULL_SHA.fullmatch(expected_head):
        raise CiRefusal(["invalid_expected_head: a full lowercase 40-hex commit SHA is required"])
    if not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise CiRefusal([f"invalid_timeout: must be >0 and <={MAX_TIMEOUT_SECONDS:g} seconds"])
    if selective and base is None:
        raise CiRefusal(["selective_requires_base: --selective needs an explicit --base full SHA"])
    if not selective and base is not None:
        raise CiRefusal(["base_requires_selective: --base only applies to a --selective run"])
    ws = inspect_workspace(start, expected_head)
    if ws.blockers:
        raise CiRefusal(list(ws.blockers))

    graph = parallel_graph(
        ws, parallel, incompatible=selective or recover_from is not None or tree_equivalent
    )
    with contextlib.ExitStack() as stack:
        worktree = stack.enter_context(_ci_guard(f"{repo_key(ws.root)}.lock", "this worktree"))
        guards = (worktree,)
        if machine_slot:
            machine = stack.enter_context(_ci_guard("machine.lock", "the same-user host slot"))
            guards += (machine,)
        if graph is not None:
            return _run_parallel(ws, graph, evidence_base, timeout_seconds, guards)
        return _run_sequential(
            ws,
            expected_head,
            evidence_base,
            timeout_seconds,
            base,
            selective,
            recover_from,
            tree_equivalent,
            guards,
        )


def _run_sequential(
    ws: Workspace,
    expected_head: str,
    evidence_base: Path | None,
    timeout_seconds: float,
    base: str | None,
    selective: bool,
    recover_from: str | None,
    tree_equivalent: bool,
    guards: tuple[int, ...],
) -> RunReport:
    from . import recovery

    decision: SelectionDecision | None = None
    if selective:
        decision = selective_decision(ws, base)
    selection_evidence = decision.as_json() if decision is not None else None

    env, scrubbed = _child_env()
    recovery_plan = (
        recovery.plan(ws, evidence_base, recover_from, env, tree_equivalent=tree_equivalent)
        if recover_from is not None
        else None
    )
    contract = None
    contract_problem = None
    if not selective:
        try:
            contract = recovery.load_contract(ws)
            if contract is not None:
                recovery.check_index(ws)
        except (OSError, ValueError, CiRefusal):
            if recovery_plan is not None:
                raise CiRefusal(
                    ["recovery contract or worktree changed before execution"]
                ) from None
            contract = None
            contract_problem = "recovery contract or index could not be verified"

    tree_proof = None
    if (
        recovery_plan is None
        and contract is not None
        and any(step.metadata_independent for step in contract.steps.values())
    ):
        with contextlib.suppress(OSError, ValueError, CiRefusal):
            tree_proof = recovery.tree_context(ws)

    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{ws.head[:12]}-{uuid.uuid4().hex[:6]}"
    run_dir = prepare_evidence_dir(evidence_base or default_evidence_base(), ws.root, run_id)
    run_started = monotonic()
    report = RunReport(
        run_id=run_id,
        state="running",
        result="incomplete",
        workspace=ws,
        expected_head=expected_head,
        timeout_seconds=timeout_seconds,
        evidence_dir=run_dir,
        started_at=telemetry.utc_now(),
        observation={
            "version": 1,
            "runner": telemetry.process_identity(os.getpid()),
            "started_ns": monotonic_ns(),
            "runtime_scope": telemetry.runtime_scope(ws.root),
            "log_kind": "recovery_summary" if contract is not None else "child_output",
        },
        scrubbed_env_count=scrubbed,
        mode="composite" if recovery_plan else (decision.mode if decision else "full"),
        proof_version=recovery.PROOF_VERSION if contract is not None else None,
        recovery=recovery_plan.as_json(ws) if recovery_plan else None,
        recovery_capability=recovery.capability(ws, selective=selective),
        selection=selection_evidence,
        steps=[StepResult(s.index, s.command, s.mode, "not_run") for s in ws.steps],
    )
    if contract_problem:
        for entry in report.steps:
            entry.proof_reason = contract_problem
    selected = (
        set(decision.selected) if decision is not None and decision.mode == "selective" else None
    )
    if selected is not None:
        for position, step in enumerate(ws.steps):
            if step.index not in selected:
                entry = report.steps[position]
                entry.status = "skipped"
                entry.reason = "not_selected_by_impact_rule"
    result_path = run_dir / "result.json"
    _mark_guards(guards, run_id, run_dir)
    atomic_write_json(result_path, report.as_json())

    stop_reason: str | None = None
    verify_cleanup = len(guards) > 1
    clean = True
    for position, step in enumerate(ws.steps):
        entry = report.steps[position]
        if entry.status == "skipped":
            continue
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
        if recovery_plan is not None and position < len(recovery_plan.reused):
            original = recovery_plan.reused[position]
            entry.status, entry.exit_code = "reused", 0
            entry.proof = original["proof"]
            entry.observation = {"reused_seconds": original.get("duration_seconds")}
            entry.provenance = {
                "run_id": recovery_plan.source,
                "head": recovery_plan.source_head,
                "tree": ws.tree,
                "receipt_sha256": recovery_plan.receipt_sha256,
                "step": step.index,
                "log": original["log"],
            }
            atomic_write_json(result_path, report.as_json())
            continue
        declaration = contract.steps.get(step.index) if contract else None
        before = None
        if contract is not None and declaration is not None:
            try:
                before = contract.snapshot(ws, step, env)
            except (OSError, ValueError):
                entry.proof_reason = "step inputs or tools could not be fingerprinted"
        if recovery_plan is not None and position == len(recovery_plan.reused):
            try:
                checked = recovery.plan(
                    ws,
                    evidence_base,
                    recovery_plan.source,
                    env,
                    active_run=run_id,
                    tree_equivalent=tree_equivalent,
                )
                if checked != recovery_plan:
                    raise CiRefusal(["recovery plan changed before execution"])
            except CiRefusal:
                entry.status, entry.reason = "drift", "recovery plan changed before execution"
                report.result = "drift"
                stop_reason = f"not run: drift before step {step.index}"
                continue
        recovery_files = None
        if recovery_plan is not None and contract is not None:
            try:
                recovery_files = contract.files(ws.root)
            except (OSError, ValueError):
                entry.status, entry.reason = "drift", "unsafe declared path before execution"
                report.result = "drift"
                stop_reason = f"not run: drift before step {step.index}"
                continue
        log_path = run_dir / f"step-{step.index:02d}.log"
        step_observation: dict[str, Any] = {
            "started_at": telemetry.utc_now(),
            "started_ns": monotonic_ns(),
            "child": None,
            "phase": "launching",
        }
        entry.observation = step_observation
        entry.status = "running"
        atomic_write_json(result_path, report.as_json())

        def publish_child(pid: int, observation: dict = step_observation) -> None:
            observation["phase"] = "launched"
            observation["child"] = telemetry.process_identity(pid)
            atomic_write_json(result_path, report.as_json())

        status, code, duration, reason = _run_step(
            step,
            ws.root,
            log_path,
            env,
            timeout_seconds,
            proof_logging=contract is not None,
            verify_cleanup=verify_cleanup,
            on_launch=publish_child,
        )
        clean = clean and reason != _CLEANUP_UNKNOWN
        step_observation["finished_at"] = telemetry.utc_now()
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
        if (
            contract is not None
            and declaration is not None
            and before is not None
            and entry.status in ("pass", "fail")
            and code is not None
            and code >= 0
            and reason is None
        ):
            try:
                after = contract.snapshot(ws, step, env)
                entry.proof, entry.proof_reason = recovery.record_step(
                    declaration, before, after, entry.status == "pass"
                )
            except (OSError, ValueError):
                entry.proof_reason = "step outputs or tools could not be fingerprinted"
        if recovery_files is not None and entry.status == "pass" and contract is not None:
            try:
                after_files = contract.files(ws.root)
                outputs = declaration.outputs if declaration is not None else ()
                if any(after_files[path] is None for path in outputs) or any(
                    after_files[path] != previous
                    for path, previous in recovery_files.items()
                    if path not in outputs
                ):
                    raise recovery.ProofUnavailable("declared resources changed unexpectedly")
            except (OSError, ValueError):
                entry.status, entry.reason = (
                    "drift",
                    "declared outputs missing or resources changed",
                )
        if entry.status != "pass":
            report.result = (
                entry.status if entry.status in {"timeout", "drift", "cancelled"} else "fail"
            )
            stop_reason = f"not run: step {step.index} did not pass"
        atomic_write_json(result_path, report.as_json())

    try:
        report.final_head = _git(ws.root, "rev-parse", "HEAD").strip()
        report.final_tree = _git(ws.root, "rev-parse", "HEAD^{tree}").strip()
        final_drift = _drift(ws)
    except CiRefusal:
        final_drift = "unable to re-verify HEAD and tree"
    if final_drift and (contract is not None or report.result == "incomplete"):
        report.result = "drift"
    if report.result == "incomplete":
        report.result = "pass"
        if recovery_plan is not None:
            try:
                checked = recovery.plan(
                    ws,
                    evidence_base,
                    recovery_plan.source,
                    env,
                    active_run=run_id,
                    tree_equivalent=tree_equivalent,
                )
                if (
                    checked.receipt_sha256 != recovery_plan.receipt_sha256
                    or checked.reused[: len(recovery_plan.reused)] != recovery_plan.reused
                ):
                    raise CiRefusal(["recovery proof changed during execution"])
                report.result = "covered"
            except CiRefusal:
                report.result = "drift"
                assert report.recovery is not None
                report.recovery["verification"] = (
                    "source lineage or reusable proof changed during execution"
                )

    if tree_proof is not None and report.result == "pass":
        with contextlib.suppress(OSError, ValueError, CiRefusal):
            if recovery.tree_context(ws) == tree_proof:
                report.tree_proof = tree_proof

    report.duration_seconds = round(monotonic() - run_started, 3)
    report.finished_at = telemetry.utc_now()
    report.state = "complete"
    if verify_cleanup:
        assert report.observation is not None
        report.observation["cleanup"] = "verified" if clean else "unknown"
    atomic_write_json(result_path, report.as_json())
    if (
        contract is not None
        and recovery_plan is None
        and clean
        and (report.result == "fail" or report.tree_proof is not None)
        and result_path.stat().st_size <= recovery.MAX_RECEIPT
    ):
        receipt = recovery.read_file(result_path, private=True, limit=recovery.MAX_RECEIPT)[0]
        atomic_write_json(
            run_dir / "recovery-seal.json", {"sha256": hashlib.sha256(receipt).hexdigest()}
        )
    if clean:
        _clear_guards(guards)
    return report


def checked_drift(ws: Workspace) -> str | None:
    try:
        return _drift(ws, timeout=2)
    except (OSError, ValueError, CiRefusal):
        return "unable to re-verify HEAD and tree"


def _drift(ws: Workspace, *, timeout: float = 30) -> str | None:
    head, tree = _git(ws.root, "rev-parse", "HEAD", "HEAD^{tree}", timeout=timeout).split()

    if head != ws.head or tree != ws.tree:
        return "HEAD or tree moved during the run"
    config = ws.root / ".project.toml"
    if (
        config.is_symlink()
        or not config.is_file()
        or hashlib.sha256(config.read_bytes()).hexdigest() != ws.config_sha256
    ):
        return "validation contract changed during the run"
    if _git(ws.root, "status", "--porcelain=v1", "--untracked-files=all", timeout=timeout):
        return "worktree changed during the run"
    return None


def exit_code_for(report: RunReport) -> int:
    return {"pass": 0, "covered": 0, "timeout": EXIT_TIMEOUT, "cancelled": 130}.get(
        report.result, EXIT_FAIL
    )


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
    runs = {}
    try:
        for directory in repo_dir.iterdir():
            info = directory.lstat()
            if stat.S_ISDIR(info.st_mode):
                runs[directory.name] = (info.st_mtime_ns, directory.name)
    except OSError:
        return None, "unable to list local CI evidence"
    chosen = run_id or (max(runs, key=runs.__getitem__) if runs else None)
    if chosen is None or chosen not in runs:
        return None, "requested run not found" if run_id else "no local CI evidence"
    try:
        _require_private(repo_dir / chosen)
        payload = json.loads((repo_dir / chosen / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, CiRefusal):
        return None, "evidence is unreadable or not private"
    if not isinstance(payload, dict) or payload.get("run_id") != chosen:
        return None, "evidence is malformed or run identity mismatches"
    return payload, None
