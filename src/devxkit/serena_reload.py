"""Read-only detection of Serena MCP sessions with a stale project contract."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import yaml

from devxkit.serena_readiness import load_serena_language_servers

RELOAD_WARNING = (
    "Serena project contract changed after the active Serena MCP started. "
    "Restart/reconnect Serena MCP to reload language servers."
)

_CONTRACT_PATHS = (".serena/project.yml", ".serena/project.local.yml")
_GIT_TIMEOUT_SECONDS = 5
_MAX_HISTORY_COMMITS = 200
_AUTO_TIMESTAMP = object()


@dataclass(frozen=True, slots=True)
class SerenaProcessSnapshot:
    """Process metadata needed for high-confidence workspace association."""

    pid: int
    started_at: float | None
    cwd: Path | None
    command: tuple[str, ...]


ContractSignature = tuple[str, tuple[str, ...]]
RevisionTexts = tuple[str | None, str | None]


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _mapping_from_text(content: str) -> dict[object, object]:
    payload = yaml.safe_load(content)
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValueError("top level must be a mapping")
    return payload


def _signature_from_texts(project: str | None, local: str | None) -> ContractSignature:
    if project is None:
        return ("missing", ())
    try:
        payload = _mapping_from_text(project)
        if local is not None:
            payload.update(_mapping_from_text(local))
        raw_servers = payload.get("language_servers")
        if not isinstance(raw_servers, list) or not all(
            isinstance(item, str) and item.strip() for item in raw_servers
        ):
            raise ValueError("language_servers must be a list of names")
    except (ValueError, yaml.YAMLError):
        return ("invalid", ())
    return ("present", tuple(item.strip() for item in raw_servers))


def _worktree_signature(root: Path) -> ContractSignature:
    servers, status, _error = load_serena_language_servers(root)
    return (status, servers)


def _revision_texts(root: Path, revision: str) -> RevisionTexts | None:
    tree = _run_git(root, "ls-tree", "-z", revision, "--", *_CONTRACT_PATHS)
    if tree is None or tree.returncode != 0:
        return None
    present = {entry.split("\t", 1)[1] for entry in tree.stdout.split("\0") if "\t" in entry}
    contents: list[str | None] = []
    for relative_path in _CONTRACT_PATHS:
        if relative_path not in present:
            contents.append(None)
            continue
        result = _run_git(root, "show", f"{revision}:{relative_path}")
        if result is None or result.returncode != 0:
            return None
        contents.append(result.stdout)
    return (contents[0], contents[1])


def _revision_signature(root: Path, revision: str) -> ContractSignature | None:
    texts = _revision_texts(root, revision)
    return _signature_from_texts(*texts) if texts is not None else None


def _worktree_semantic_change_time(root: Path, head_texts: RevisionTexts) -> float | None:
    current_texts: list[str | None] = []
    mtimes: list[float | None] = []
    for relative_path in _CONTRACT_PATHS:
        path = root / relative_path
        try:
            current_texts.append(path.read_text(encoding="utf-8"))
            mtimes.append(path.stat().st_mtime)
        except OSError:
            current_texts.append(None)
            mtimes.append(None)

    current = _signature_from_texts(*current_texts)
    if current == _signature_from_texts(*head_texts):
        return None

    relevant_mtimes: list[float] = []
    for index, (worktree_text, head_text, mtime) in enumerate(
        zip(current_texts, head_texts, mtimes, strict=True)
    ):
        if worktree_text == head_text or mtime is None:
            continue
        with_one_file_reverted = current_texts.copy()
        with_one_file_reverted[index] = head_text
        if _signature_from_texts(*with_one_file_reverted) != current:
            relevant_mtimes.append(mtime)
    return max(relevant_mtimes, default=None)


def _first_parent(root: Path, revision: str) -> str | None:
    result = _run_git(root, "rev-list", "--parents", "-n", "1", revision)
    if result is None or result.returncode != 0:
        return None
    fields = result.stdout.split()
    return fields[1] if len(fields) > 1 else None


def _committed_semantic_change_time(root: Path) -> float | None:
    history = _run_git(
        root,
        "log",
        f"--max-count={_MAX_HISTORY_COMMITS}",
        "--format=%H%x09%ct",
        "--",
        *_CONTRACT_PATHS,
    )
    if history is None or history.returncode != 0:
        return None

    for line in history.stdout.splitlines():
        try:
            revision, timestamp = line.split("\t", 1)
            changed_at = float(timestamp)
        except ValueError:
            return None
        parent = _first_parent(root, revision)
        before = _revision_signature(root, parent) if parent else ("missing", ())
        after = _revision_signature(root, revision)
        if before is None or after is None:
            return None
        if after != before:
            return changed_at
    return None


def contract_language_servers_changed_at(root: Path) -> float | None:
    """Return a high-confidence effective-contract change time, if available."""
    inside = _run_git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        return None
    head_exists = _run_git(root, "rev-parse", "--verify", "HEAD")
    if head_exists is None or head_exists.returncode != 0:
        return None

    head_texts = _revision_texts(root, "HEAD")
    if head_texts is None:
        return None
    head = _signature_from_texts(*head_texts)
    worktree = _worktree_signature(root)
    worktree_change = _worktree_semantic_change_time(root, head_texts)
    if worktree != head:
        return worktree_change
    return _committed_semantic_change_time(root)


def _linux_boot_time() -> float | None:
    try:
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _process_start_time(stat_content: str, boot_time: float, ticks_per_second: int) -> float:
    fields_after_name = stat_content.rsplit(")", 1)[1].split()
    start_ticks = int(fields_after_name[19])
    return boot_time + (start_ticks / ticks_per_second)


def _is_serena_server_command(command: tuple[str, ...]) -> bool:
    if "start-mcp-server" not in command or not command:
        return False
    executable = Path(command[0]).name
    if executable == "serena":
        return True
    return (
        executable.startswith("python") and len(command) > 1 and Path(command[1]).name == "serena"
    )


def discover_serena_processes() -> tuple[SerenaProcessSnapshot, ...] | None:
    """Read Linux procfs without mutating or signalling any process."""
    if not sys.platform.startswith("linux"):
        return None
    boot_time = _linux_boot_time()
    try:
        ticks_per_second = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        ticks_per_second = None

    snapshots: list[SerenaProcessSnapshot] = []
    try:
        process_dirs = tuple(Path("/proc").glob("[0-9]*"))
    except OSError:
        return None
    for process_dir in process_dirs:
        try:
            command = tuple(
                item.decode(errors="replace")
                for item in (process_dir / "cmdline").read_bytes().split(b"\0")
                if item
            )
            if not _is_serena_server_command(command):
                continue
        except (OSError, ValueError, IndexError):
            continue

        try:
            cwd = (process_dir / "cwd").resolve(strict=True)
        except OSError:
            cwd = None

        started_at = None
        if boot_time is not None and isinstance(ticks_per_second, int):
            with suppress(OSError, ValueError, IndexError):
                started_at = _process_start_time(
                    (process_dir / "stat").read_text(encoding="utf-8"),
                    boot_time,
                    ticks_per_second,
                )

        snapshots.append(
            SerenaProcessSnapshot(
                pid=int(process_dir.name),
                started_at=started_at,
                cwd=cwd,
                command=command,
            )
        )
    return tuple(sorted(snapshots, key=lambda process: process.pid))


def _process_workspace(process: SerenaProcessSnapshot) -> Path | None:
    if not _is_serena_server_command(process.command):
        return None
    for index, item in enumerate(process.command):
        if item == "--project" and index + 1 < len(process.command):
            project = Path(process.command[index + 1])
            if not project.is_absolute():
                if process.cwd is None:
                    return None
                project = process.cwd / project
            return project.resolve()
        if item.startswith("--project="):
            project = Path(item.partition("=")[2])
            if not project.is_absolute():
                if process.cwd is None:
                    return None
                project = process.cwd / project
            return project.resolve()
    if "--project-from-cwd" in process.command and process.cwd is not None:
        return process.cwd.resolve()
    return None


def serena_process_workspace(process: SerenaProcessSnapshot) -> Path | None:
    """Return a command-derived workspace only when association is unambiguous."""
    return _process_workspace(process)


def serena_process_context(process: SerenaProcessSnapshot) -> str | None:
    """Return Serena's context from either supported command-line flag form."""
    if not _is_serena_server_command(process.command):
        return None
    for index, item in enumerate(process.command):
        if item == "--context" and index + 1 < len(process.command):
            context = process.command[index + 1].strip()
            return context or None
        if item.startswith("--context="):
            context = item.partition("=")[2].strip()
            return context or None
    return None


def is_serena_server_process(process: SerenaProcessSnapshot) -> bool:
    """Return whether a snapshot is an actual server rather than a uv/uvx wrapper."""
    return _is_serena_server_command(process.command)


def serena_reload_warning(
    root: Path,
    *,
    processes: Iterable[SerenaProcessSnapshot] | None = None,
    contract_changed_at: float | object | None = _AUTO_TIMESTAMP,
) -> str | None:
    """Return an actionable warning only when process, workspace, and timing are known."""
    snapshots = discover_serena_processes() if processes is None else tuple(processes)
    if snapshots is None:
        return None
    if contract_changed_at is _AUTO_TIMESTAMP:
        changed_at = contract_language_servers_changed_at(root)
    else:
        changed_at = contract_changed_at
    if not isinstance(changed_at, (int, float)):
        return None

    workspace = root.resolve()
    for process in snapshots:
        if process.started_at is None or _process_workspace(process) != workspace:
            continue
        if changed_at > process.started_at:
            return RELOAD_WARNING
    return None
