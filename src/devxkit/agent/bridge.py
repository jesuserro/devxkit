"""Herdr-owned singleton health and recovery for the resident DIL bridge."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from . import github

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - cockpit plugin is Linux-only
    _fcntl = None  # type: ignore[assignment]

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]

BRIDGE_PLUGIN_ID = "jesuserro.cockpit"
BRIDGE_ENTRYPOINT_ID = "dil-bridge"
BRIDGE_ROLE = "resident-v1"
BRIDGE_TITLE = "🌉 DIL"
BRIDGE_HEARTBEAT_TTL_MS = 15_000

_BRIDGE_TOKEN = "dil_bridge"
_REPO_TOKEN = "dil_repo"
_HEARTBEAT_TOKEN = "dil_heartbeat"
_METADATA_SOURCE = f"plugin:{BRIDGE_PLUGIN_ID}"


class BridgeError(RuntimeError):
    """Raised when bridge health cannot be established or recovery is unsafe."""


@dataclass(frozen=True)
class BridgeInstance:
    pane_id: str
    workspace_id: str
    tab_id: str
    process_pid: int | None
    process_argv: tuple[str, ...]
    process_cwd: str
    last_heartbeat: str
    tagged: bool

    def as_json(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["process_argv"] = list(self.process_argv)
        return payload


@dataclass(frozen=True)
class BridgeHealth:
    state: str
    workspace_id: str
    workspace: Path
    observed_at: str
    instances: tuple[BridgeInstance, ...]
    detail: str

    def as_json(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "workspace_id": self.workspace_id,
            "workspace": str(self.workspace),
            "observed_at": self.observed_at,
            "instances": [instance.as_json() for instance in self.instances],
            "detail": self.detail,
        }


@dataclass(frozen=True)
class BridgeEnsureResult:
    action: str
    before: BridgeHealth
    after: BridgeHealth
    opened_pane_id: str = ""

    def as_json(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "before": self.before.as_json(),
            "after": self.after.as_json(),
            "opened_pane_id": self.opened_pane_id or None,
        }


def repo_fingerprint(root: Path) -> str:
    """Return a bounded, non-secret identity for one exact repository path."""
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]


def intended_workspace_ids(
    cwd: Path,
    *,
    command_runner: CommandRunner | None = None,
) -> tuple[str, ...]:
    """Resolve restored Herdr workspaces whose panes belong to this repository."""
    root = github.git_root(cwd).resolve()
    runner = command_runner or subprocess.run
    panes = _list_panes(root, runner)
    workspace_ids = sorted(
        {
            str(pane.get("workspace_id", ""))
            for pane in panes
            if _pane_belongs_to_root(pane, root) and str(pane.get("workspace_id", "")).strip()
        }
    )
    if not workspace_ids:
        raise BridgeError(f"no restored Herdr workspace is rooted at {root}; refusing startup")
    return tuple(workspace_ids)


def inspect_resident_bridge(
    cwd: Path,
    *,
    workspace_id: str,
    command_runner: CommandRunner | None = None,
) -> BridgeHealth:
    """Read exact pane/process/heartbeat evidence for one intended workspace."""
    root = github.git_root(cwd).resolve()
    runner = command_runner or subprocess.run
    panes = _list_panes(root, runner, workspace_id=workspace_id)
    if not any(_pane_belongs_to_root(pane, root) for pane in panes):
        raise BridgeError(
            f"Herdr workspace {workspace_id} has no pane rooted at {root}; "
            "refusing bridge authority"
        )
    instances: list[BridgeInstance] = []
    fingerprint = repo_fingerprint(root)

    for pane in panes:
        if not _pane_belongs_to_root(pane, root):
            continue
        raw_tokens = pane.get("tokens")
        tokens: Mapping[str, Any] = raw_tokens if isinstance(raw_tokens, dict) else {}
        tagged = tokens.get(_BRIDGE_TOKEN) == BRIDGE_ROLE and tokens.get(_REPO_TOKEN) == fingerprint
        titled = pane.get("title") == BRIDGE_TITLE or pane.get("label") == BRIDGE_TITLE
        process = _find_bridge_process(root, _pane_processes(root, runner, pane))
        if not tagged and not titled and process is None:
            continue
        instances.append(
            BridgeInstance(
                pane_id=_required_string(pane, "pane_id"),
                workspace_id=_required_string(pane, "workspace_id"),
                tab_id=str(pane.get("tab_id", "")),
                process_pid=_process_pid(process),
                process_argv=_process_argv(process),
                process_cwd=str(process.get("cwd", "")) if process is not None else "",
                last_heartbeat=str(tokens.get(_HEARTBEAT_TOKEN, "")),
                tagged=tagged,
            )
        )

    live = [instance for instance in instances if instance.process_pid is not None]
    if len(instances) > 1:
        state = "ambiguous"
        detail = f"{len(instances)} bridge candidates found; refusing automatic mutation"
    elif len(live) == 1:
        state = "healthy"
        detail = "one exact resident bridge process is alive"
    elif len(instances) == 1 and instances[0].tagged:
        state = "dead"
        detail = "one exact tagged bridge pane has no resident bridge process"
    elif len(instances) == 1:
        state = "ambiguous"
        detail = "one untagged bridge-like pane is present; refusing automatic mutation"
    else:
        state = "missing"
        detail = "no resident bridge candidate found"
    return BridgeHealth(
        state=state,
        workspace_id=workspace_id,
        workspace=root,
        observed_at=_utc_now(),
        instances=tuple(instances),
        detail=detail,
    )


def ensure_resident_bridge(
    cwd: Path,
    *,
    workspace_id: str,
    env: Mapping[str, str] | None = None,
    command_runner: CommandRunner | None = None,
    readiness_attempts: int = 10,
    readiness_interval: float = 0.2,
    sleeper: Callable[[float], None] = time.sleep,
) -> BridgeEnsureResult:
    """Idempotently reuse, start, or narrowly recover one workspace bridge."""
    effective_env = env if env is not None else os.environ
    _require_herdr_env(effective_env)
    root = github.git_root(cwd).resolve()
    runner = command_runner or subprocess.run
    with _workspace_lock(root, workspace_id):
        health = inspect_resident_bridge(root, workspace_id=workspace_id, command_runner=runner)
        if health.state == "healthy":
            return BridgeEnsureResult(action="reused", before=health, after=health)
        if health.state == "ambiguous":
            return BridgeEnsureResult(action="diagnosed_duplicate", before=health, after=health)
        action = "started"
        if health.state == "dead":
            instance = health.instances[0]
            if not instance.tagged:
                raise BridgeError(
                    "dead bridge candidate lacks exact identity tag; refusing recovery"
                )
            _run_herdr_json(
                runner,
                ["herdr", "plugin", "pane", "close", instance.pane_id],
                cwd=root,
            )
            action = "recovered"
        opened = _run_herdr_json(
            runner,
            [
                "herdr",
                "plugin",
                "pane",
                "open",
                "--plugin",
                BRIDGE_PLUGIN_ID,
                "--entrypoint",
                BRIDGE_ENTRYPOINT_ID,
                "--workspace",
                workspace_id,
                "--cwd",
                str(root),
                "--no-focus",
            ],
            cwd=root,
        )
        opened_pane_id = _nested_string(opened, "result", "pane", "pane_id")
        after = health
        for attempt in range(max(readiness_attempts, 1)):
            after = inspect_resident_bridge(
                root,
                workspace_id=workspace_id,
                command_runner=runner,
            )
            if after.state == "healthy":
                break
            if attempt + 1 < max(readiness_attempts, 1):
                sleeper(readiness_interval)
        if after.state != "healthy":
            raise BridgeError(
                f"opened bridge pane {opened_pane_id or '(unknown)'} but it did not become "
                f"healthy (state={after.state}); run devxkit agent dispatch bridge-health "
                "inside the intended Herdr session and inspect herdr plugin logs"
            )
        return BridgeEnsureResult(
            action=action,
            before=health,
            after=after,
            opened_pane_id=opened_pane_id,
        )


def ensure_intended_bridges(
    cwd: Path,
    *,
    workspace_id: str | None = None,
    env: Mapping[str, str] | None = None,
    command_runner: CommandRunner | None = None,
) -> tuple[BridgeEnsureResult, ...]:
    """Ensure one bridge in each intended workspace, refusing external startup."""
    effective_env = env if env is not None else os.environ
    _require_herdr_env(effective_env)
    workspace_ids = (
        (workspace_id,)
        if workspace_id
        else intended_workspace_ids(
            cwd,
            command_runner=command_runner,
        )
    )
    return tuple(
        ensure_resident_bridge(
            cwd,
            workspace_id=item,
            env=effective_env,
            command_runner=command_runner,
        )
        for item in workspace_ids
    )


def register_bridge_identity(
    cwd: Path,
    *,
    env: Mapping[str, str] | None = None,
    command_runner: CommandRunner | None = None,
) -> None:
    """Attach persistent singleton identity to the current verified bridge pane."""
    root = github.git_root(cwd).resolve()
    effective_env = env if env is not None else os.environ
    pane_id = _require_bridge_caller(effective_env)["pane_id"]
    _report_metadata(
        root,
        pane_id,
        tokens={_BRIDGE_TOKEN: BRIDGE_ROLE, _REPO_TOKEN: repo_fingerprint(root)},
        command_runner=command_runner,
    )


def report_bridge_heartbeat(
    cwd: Path,
    *,
    env: Mapping[str, str] | None = None,
    command_runner: CommandRunner | None = None,
) -> str:
    """Publish a bounded-lifetime last-poll token for the current bridge pane."""
    root = github.git_root(cwd).resolve()
    effective_env = env if env is not None else os.environ
    pane_id = _require_bridge_caller(effective_env)["pane_id"]
    heartbeat = _utc_now()
    _report_metadata(
        root,
        pane_id,
        tokens={_HEARTBEAT_TOKEN: heartbeat},
        ttl_ms=BRIDGE_HEARTBEAT_TTL_MS,
        command_runner=command_runner,
    )
    return heartbeat


def _report_metadata(
    root: Path,
    pane_id: str,
    *,
    tokens: Mapping[str, str],
    ttl_ms: int | None = None,
    command_runner: CommandRunner | None = None,
) -> None:
    argv = [
        "herdr",
        "pane",
        "report-metadata",
        pane_id,
        "--source",
        _METADATA_SOURCE,
    ]
    for key, value in tokens.items():
        argv.extend(["--token", f"{key}={value}"])
    if ttl_ms is not None:
        argv.extend(["--ttl-ms", str(ttl_ms)])
    _run_herdr_success(command_runner or subprocess.run, argv, cwd=root)


def _list_panes(
    root: Path,
    runner: CommandRunner,
    *,
    workspace_id: str | None = None,
) -> list[dict[str, Any]]:
    argv = ["herdr", "pane", "list"]
    if workspace_id:
        argv.extend(["--workspace", workspace_id])
    payload = _run_herdr_json(runner, argv, cwd=root)
    result = payload.get("result")
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list) or not all(isinstance(item, dict) for item in panes):
        raise BridgeError("Herdr pane list returned an invalid payload")
    return panes


def _pane_processes(
    root: Path,
    runner: CommandRunner,
    pane: Mapping[str, Any],
) -> list[dict[str, Any]]:
    pane_id = _required_string(pane, "pane_id")
    payload = _run_herdr_json(
        runner,
        ["herdr", "pane", "process-info", "--pane", pane_id],
        cwd=root,
    )
    result = payload.get("result")
    info = result.get("process_info") if isinstance(result, dict) else None
    processes = info.get("foreground_processes", []) if isinstance(info, dict) else None
    if not isinstance(processes, list) or not all(isinstance(item, dict) for item in processes):
        raise BridgeError(f"Herdr process info for {pane_id} returned an invalid payload")
    return processes


def _find_bridge_process(
    root: Path, processes: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    for process in processes:
        argv = _argv_for_process(process)
        if not argv:
            continue
        process_cwd = str(process.get("cwd", ""))
        if not _same_path(process_cwd, root):
            continue
        for index, item in enumerate(argv):
            if Path(item).name != "devxkit":
                continue
            if argv[index + 1 : index + 4] == ["agent", "dispatch", "bridge"]:
                return process
    return None


def _pane_belongs_to_root(pane: Mapping[str, Any], root: Path) -> bool:
    return any(_same_path(str(pane.get(key, "")), root) for key in ("cwd", "foreground_cwd"))


def _same_path(value: str, root: Path) -> bool:
    if not value:
        return False
    try:
        return Path(value).resolve() == root
    except OSError:
        return False


def _process_pid(process: Mapping[str, Any] | None) -> int | None:
    if process is None:
        return None
    value = process.get("pid")
    return value if isinstance(value, int) and value > 0 else None


def _process_argv(process: Mapping[str, Any] | None) -> tuple[str, ...]:
    return tuple(_argv_for_process(process)) if process is not None else ()


def _argv_for_process(process: Mapping[str, Any]) -> list[str]:
    argv = process.get("argv")
    if isinstance(argv, list) and all(isinstance(item, str) for item in argv):
        return argv
    cmdline = process.get("cmdline")
    if isinstance(cmdline, str) and cmdline.strip():
        try:
            return shlex.split(cmdline)
        except ValueError:
            return []
    return []


def _require_herdr_env(env: Mapping[str, str]) -> None:
    if env.get("HERDR_ENV") != "1":
        raise BridgeError("bridge startup requires real HERDR_ENV=1; refusing to spoof")


def _require_bridge_caller(env: Mapping[str, str]) -> dict[str, str]:
    _require_herdr_env(env)
    values = {
        "workspace_id": env.get("HERDR_WORKSPACE_ID", "").strip(),
        "pane_id": env.get("HERDR_PANE_ID", "").strip(),
    }
    if not all(values.values()):
        raise BridgeError("bridge startup requires usable Herdr workspace and pane context")
    return values


def _run_herdr_json(
    runner: CommandRunner,
    argv: list[str],
    *,
    cwd: Path,
) -> dict[str, Any]:
    completed = _run_herdr_success(runner, argv, cwd=cwd)
    try:
        payload = json.loads(completed.stdout or "")
    except json.JSONDecodeError as error:
        raise BridgeError("Herdr command returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise BridgeError("Herdr command returned a non-object payload")
    return payload


def _run_herdr_success(
    runner: CommandRunner,
    argv: list[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    completed = runner(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "unknown Herdr failure").strip()
        raise BridgeError(f"Herdr command failed: {detail}")
    return completed


def _required_string(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BridgeError(f"Herdr payload lacks usable {key}")
    return value


def _nested_string(payload: Mapping[str, Any], *keys: str) -> str:
    current: Any = payload
    for key in keys:
        if not isinstance(current, dict):
            return ""
        current = current.get(key)
    return current if isinstance(current, str) else ""


@contextmanager
def _workspace_lock(root: Path, workspace_id: str):
    if _fcntl is None:
        raise BridgeError("resident bridge ensure is supported on Linux only")
    workspace_key = hashlib.sha256(workspace_id.encode()).hexdigest()[:12]
    lock_name = f"devxkit-dil-{os.getuid()}-{repo_fingerprint(root)}-{workspace_key}.lock"
    lock_path = Path(tempfile.gettempdir()) / lock_name
    with lock_path.open("a+", encoding="utf-8") as handle:
        _lock(handle)
        try:
            yield
        finally:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)


def _lock(handle: TextIO) -> None:
    if _fcntl is None:
        raise BridgeError("resident bridge ensure is supported on Linux only")
    _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
