"""Read-only Serena MCP server process diagnostics."""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import typer

from devxkit.serena_reload import (
    SerenaProcessSnapshot,
    discover_serena_processes,
    is_serena_server_process,
    serena_process_context,
    serena_process_workspace,
)

app = typer.Typer(help="Inspect live Serena MCP servers (read-only).", no_args_is_help=True)

# Authoritative Dotfiles recipe contexts → consumer surface + published config.
# See docs/SERENA_OWNERSHIP.md. Unknown contexts stay explicit rather than guessed.
_CONTEXT_OWNERSHIP: dict[str, tuple[str, str]] = {
    "ide": ("cursor", "~/.cursor/mcp.json"),
    "codex": ("codex", "~/.codex/config.toml"),
    "agent": ("opencode", "~/.config/opencode/opencode.json"),
}

_IXATU_MIN_SERVERS = 3
_TCP_LISTEN_STATE = "0A"
_CLIENT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"cursor-agent|/cursor-server/|\.cursor-server/", re.I), "cursor"),
    (re.compile(r"\bcodex\b", re.I), "codex"),
    (re.compile(r"\bopencode\b", re.I), "opencode"),
)


@dataclass(frozen=True, slots=True)
class SerenaServerProcess:
    """Public, derived metadata for one confirmed Serena server process."""

    pid: int
    workspace: Path | None
    context: str | None
    started_at: float | None
    command: tuple[str, ...]
    consumer: str | None = None
    config_source: str | None = None
    client_runtime: str | None = None
    dashboard_port: int | None = None


@dataclass(frozen=True, slots=True)
class SerenaStatusReport:
    """Read-only status result with conservative duplicate classification."""

    available: bool
    processes: tuple[SerenaServerProcess, ...]
    duplicate_workspaces: tuple[Path, ...]
    ixatu_workspaces: tuple[Path, ...] = ()
    unavailable_reason: str | None = None


def ownership_for_context(context: str | None) -> tuple[str | None, str | None]:
    """Map Serena `--context` to Dotfiles consumer + published config path."""
    if context is None:
        return (None, None)
    return _CONTEXT_OWNERSHIP.get(context, (None, None))


def infer_client_runtime(ancestor_commands: Iterable[str]) -> str | None:
    """Infer MCP client runtime from ancestor command lines (read-only)."""
    for command in ancestor_commands:
        for pattern, label in _CLIENT_PATTERNS:
            if pattern.search(command):
                return label
    return None


def _read_process_cmdline(pid: int) -> str | None:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    text = raw.replace(b"\0", b" ").decode("utf-8", errors="replace").strip()
    return text or None


def _read_parent_pid(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("PPid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def discover_client_runtime(pid: int, *, max_depth: int = 6) -> str | None:
    """Walk procfs parents and match known Cursor/Codex/OpenCode launchers."""
    ancestors: list[str] = []
    current = _read_parent_pid(pid)
    seen: set[int] = set()
    for _ in range(max_depth):
        if current is None or current <= 1 or current in seen:
            break
        seen.add(current)
        command = _read_process_cmdline(current)
        if command:
            ancestors.append(command)
        current = _read_parent_pid(current)
    return infer_client_runtime(ancestors)


def _parse_proc_net_listeners(content: str) -> dict[str, int]:
    """Map socket inode → local TCP port for LISTEN rows in /proc/net/tcp{,6}."""
    mapping: dict[str, int] = {}
    for line in content.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10:
            continue
        if fields[3] != _TCP_LISTEN_STATE:
            continue
        local_address = fields[1]
        inode = fields[9]
        try:
            port_hex = local_address.rsplit(":", 1)[1]
            port = int(port_hex, 16)
        except (IndexError, ValueError):
            continue
        if port > 0:
            mapping[inode] = port
    return mapping


def _socket_inodes_for_pid(pid: int) -> set[str]:
    inodes: set[str] = set()
    fd_dir = Path(f"/proc/{pid}/fd")
    try:
        entries = tuple(fd_dir.iterdir())
    except OSError:
        return inodes
    for entry in entries:
        try:
            target = entry.readlink()
        except OSError:
            continue
        text = str(target)
        if text.startswith("socket:["):
            inodes.add(text[8:-1])
    return inodes


def discover_dashboard_port(pid: int) -> int | None:
    """Return Serena web dashboard listen port when observable via procfs."""
    try:
        listeners = _parse_proc_net_listeners(
            Path("/proc/net/tcp").read_text(encoding="utf-8", errors="replace")
        )
        listeners.update(
            _parse_proc_net_listeners(
                Path("/proc/net/tcp6").read_text(encoding="utf-8", errors="replace")
            )
        )
    except OSError:
        return None
    ports = sorted(
        port for inode, port in listeners.items() if inode in _socket_inodes_for_pid(pid)
    )
    # Serena defaults to 24282+; prefer that band when several sockets exist.
    preferred = [port for port in ports if 24282 <= port <= 24300]
    if preferred:
        return preferred[0]
    return ports[0] if ports else None


def build_serena_status(
    *,
    processes: Iterable[SerenaProcessSnapshot] | None,
    dashboard_ports: Mapping[int, int | None] | None = None,
    client_runtimes: Mapping[int, str | None] | None = None,
    discover_dashboard: Callable[[int], int | None] | None = None,
    discover_client: Callable[[int], str | None] | None = None,
) -> SerenaStatusReport:
    """Classify actual Serena servers from an injected process-discovery result."""
    if processes is None:
        return SerenaStatusReport(
            available=False,
            processes=(),
            duplicate_workspaces=(),
            ixatu_workspaces=(),
            unavailable_reason=(
                "process metadata unavailable on this platform or procfs is inaccessible"
            ),
        )

    resolve_dashboard = discover_dashboard
    resolve_client = discover_client
    servers: list[SerenaServerProcess] = []
    for process in processes:
        if not is_serena_server_process(process):
            continue
        context = serena_process_context(process)
        consumer, config_source = ownership_for_context(context)
        if dashboard_ports is not None:
            dashboard_port = dashboard_ports.get(process.pid)
        elif resolve_dashboard is not None:
            dashboard_port = resolve_dashboard(process.pid)
        else:
            dashboard_port = None
        if client_runtimes is not None:
            client_runtime = client_runtimes.get(process.pid)
        elif resolve_client is not None:
            client_runtime = resolve_client(process.pid)
        else:
            client_runtime = None
        servers.append(
            SerenaServerProcess(
                pid=process.pid,
                workspace=serena_process_workspace(process),
                context=context,
                started_at=process.started_at,
                command=process.command,
                consumer=consumer,
                config_source=config_source,
                client_runtime=client_runtime,
                dashboard_port=dashboard_port,
            )
        )

    workspace_counts = Counter(
        process.workspace for process in servers if process.workspace is not None
    )
    duplicates = tuple(
        sorted(workspace for workspace, count in workspace_counts.items() if count > 1)
    )
    ixatu = tuple(
        sorted(
            workspace
            for workspace, count in workspace_counts.items()
            if count >= _IXATU_MIN_SERVERS
        )
    )
    return SerenaStatusReport(
        available=True,
        processes=tuple(sorted(servers, key=lambda process: process.pid)),
        duplicate_workspaces=duplicates,
        ixatu_workspaces=ixatu,
    )


def _format_age(started_at: float | None, now: float) -> str:
    if started_at is None or started_at > now:
        return "unknown"
    age_seconds = int(now - started_at)
    if age_seconds < 60:
        return f"{age_seconds}s"
    if age_seconds < 3600:
        return f"{age_seconds // 60}m"
    if age_seconds < 86400:
        return f"{age_seconds // 3600}h"
    return f"{age_seconds // 86400}d"


def _launch_evidence(command: tuple[str, ...]) -> str:
    executable = Path(command[0]).name
    if executable.startswith("python") and len(command) > 1:
        return f"{executable} {Path(command[1]).name} start-mcp-server"
    return f"{executable} start-mcp-server"


def _context_tally(processes: Iterable[SerenaServerProcess]) -> str:
    counts = Counter(process.context or "unknown" for process in processes)
    return ", ".join(f"{context}x{count}" for context, count in sorted(counts.items()))


def render_serena_status(report: SerenaStatusReport, *, now: float | None = None) -> str:
    """Render status with ownership metadata; never implies mutation."""
    lines = ["Serena MCP server status (read-only)"]
    if not report.available:
        lines.append(f"UNAVAILABLE: {report.unavailable_reason or 'process metadata unavailable'}")
        return "\n".join(lines) + "\n"

    lines.append(f"Actual servers: {len(report.processes)}")
    observed_at = time.time() if now is None else now
    duplicate_workspaces = set(report.duplicate_workspaces)
    for process in report.processes:
        workspace = str(process.workspace) if process.workspace is not None else "unknown"
        context = process.context or "unknown"
        duplicate = " duplicate=yes" if process.workspace in duplicate_workspaces else ""
        consumer = process.consumer or "unknown"
        config_source = process.config_source or "unknown"
        client = process.client_runtime or "unknown"
        dashboard = str(process.dashboard_port) if process.dashboard_port is not None else "unknown"
        lines.append(
            f"PID {process.pid} workspace={workspace} context={context} "
            f"consumer={consumer} source={config_source} client={client} "
            f"dashboard={dashboard} age={_format_age(process.started_at, observed_at)}"
            f"{duplicate}"
        )
        lines.append(f"  launch: {_launch_evidence(process.command)}")

    for workspace in report.duplicate_workspaces:
        matching = [process for process in report.processes if process.workspace == workspace]
        count = len(matching)
        lines.append(
            f"WARN: {count} Serena servers share workspace {workspace} "
            f"({_context_tally(matching)}); diagnosis only, no process was changed"
        )
    for workspace in report.ixatu_workspaces:
        matching = [process for process in report.processes if process.workspace == workspace]
        lines.append(
            f"WARN: IXATU-style multiplicity: {len(matching)} servers on {workspace} "
            f"({_context_tally(matching)}); check redundant ownership paths or orphaned "
            "client sessions — no process was killed or restarted"
        )
    if not report.processes:
        lines.append("INFO: no actual Serena start-mcp-server processes found")
    lines.append(
        "INFO: config ownership=Dotfiles MANIFEST+recipes; "
        "process multiplicity per stdio client is expected — see docs/SERENA_OWNERSHIP.md"
    )
    return "\n".join(lines) + "\n"


@app.command("status")
def status_command() -> None:
    """List actual Serena MCP servers and same-workspace duplicates."""
    typer.echo(
        render_serena_status(
            build_serena_status(
                processes=discover_serena_processes(),
                discover_dashboard=discover_dashboard_port,
                discover_client=discover_client_runtime,
            )
        ),
        nl=False,
    )
