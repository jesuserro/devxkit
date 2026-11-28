"""Read-only Serena MCP process status diagnostics."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from devxkit.main import app
from devxkit.serena import (
    build_serena_status,
    infer_client_runtime,
    ownership_for_context,
    render_serena_status,
)
from devxkit.serena_reload import SerenaProcessSnapshot

runner = CliRunner()


def _server(
    workspace: Path | None,
    *,
    pid: int,
    context: str | None = None,
    equals_flags: bool = False,
    started_at: float | None = 100.0,
) -> SerenaProcessSnapshot:
    command = ["python", "/cache/bin/serena", "start-mcp-server"]
    if workspace is None:
        command.append("--project-from-cwd")
    elif equals_flags:
        command.append(f"--project={workspace}")
    else:
        command.extend(("--project", str(workspace)))
    if context is not None:
        if equals_flags:
            command.append(f"--context={context}")
        else:
            command.extend(("--context", context))
    return SerenaProcessSnapshot(
        pid=pid,
        started_at=started_at,
        cwd=workspace,
        command=tuple(command),
    )


def _wrapper(workspace: Path, *, pid: int) -> SerenaProcessSnapshot:
    return SerenaProcessSnapshot(
        pid=pid,
        started_at=99.0,
        cwd=workspace,
        command=(
            "uv",
            "tool",
            "uvx",
            "--from",
            "serena-agent",
            "serena",
            "start-mcp-server",
            "--project-from-cwd",
        ),
    )


def test_one_actual_server_is_reported(tmp_path: Path) -> None:
    report = build_serena_status(processes=(_server(tmp_path, pid=42, context="ide"),))

    assert report.available is True
    assert [process.pid for process in report.processes] == [42]
    assert report.processes[0].workspace == tmp_path.resolve()
    assert report.processes[0].context == "ide"
    assert report.processes[0].consumer == "cursor"
    assert report.processes[0].config_source == "~/.cursor/mcp.json"
    assert report.duplicate_workspaces == ()
    assert report.ixatu_workspaces == ()


def test_uvx_wrapper_and_actual_child_are_counted_once(tmp_path: Path) -> None:
    report = build_serena_status(
        processes=(
            _wrapper(tmp_path, pid=41),
            _server(tmp_path, pid=42, context="ide"),
        )
    )

    assert [process.pid for process in report.processes] == [42]


def test_two_same_workspace_servers_warn_as_duplicates(tmp_path: Path) -> None:
    report = build_serena_status(
        processes=(
            _server(tmp_path, pid=42, context="ide"),
            _server(tmp_path, pid=43, context="codex", equals_flags=True),
        )
    )

    assert report.duplicate_workspaces == (tmp_path.resolve(),)
    assert report.ixatu_workspaces == ()
    rendered = render_serena_status(report, now=160.0)
    assert "WARN: 2 Serena servers share workspace" in rendered
    assert "context=ide" in rendered
    assert "context=codex" in rendered
    assert "consumer=cursor" in rendered
    assert "consumer=codex" in rendered
    assert "source=~/.cursor/mcp.json" in rendered
    assert "source=~/.codex/config.toml" in rendered
    assert "IXATU-style" not in rendered


def test_different_workspaces_are_not_duplicates(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"

    report = build_serena_status(
        processes=(
            _server(first, pid=42, context="ide"),
            _server(second, pid=43, context="codex"),
        )
    )

    assert report.duplicate_workspaces == ()
    assert report.ixatu_workspaces == ()
    rendered = render_serena_status(report, now=160.0)
    assert "WARN:" not in rendered
    assert "config ownership=Dotfiles" in rendered


def test_ixatu_style_triple_same_workspace_is_elevated(tmp_path: Path) -> None:
    """IXATU-style: three+ actual servers on one known root (ownership pileup)."""
    report = build_serena_status(
        processes=(
            _server(tmp_path, pid=42, context="ide"),
            _server(tmp_path, pid=43, context="codex"),
            _server(tmp_path, pid=44, context="agent"),
        ),
        dashboard_ports={42: 24282, 43: 24283, 44: 24284},
        client_runtimes={42: "cursor", 43: "codex", 44: "opencode"},
    )

    assert report.duplicate_workspaces == (tmp_path.resolve(),)
    assert report.ixatu_workspaces == (tmp_path.resolve(),)
    rendered = render_serena_status(report, now=160.0)
    assert "WARN: IXATU-style multiplicity: 3 servers" in rendered
    assert "agentx1, codexx1, idex1" in rendered
    assert "dashboard=24282" in rendered
    assert "client=cursor" in rendered
    assert "no process was killed or restarted" in rendered


def test_context_parses_split_and_equals_flag_forms(tmp_path: Path) -> None:
    report = build_serena_status(
        processes=(
            _server(tmp_path / "split", pid=42, context="ide"),
            _server(
                tmp_path / "equals",
                pid=43,
                context="codex",
                equals_flags=True,
            ),
        )
    )

    assert [process.context for process in report.processes] == ["ide", "codex"]


def test_ownership_mapping_is_deterministic() -> None:
    assert ownership_for_context("ide") == ("cursor", "~/.cursor/mcp.json")
    assert ownership_for_context("codex") == ("codex", "~/.codex/config.toml")
    assert ownership_for_context("agent") == ("opencode", "~/.config/opencode/opencode.json")
    assert ownership_for_context("unknown-mode") == (None, None)
    assert ownership_for_context(None) == (None, None)


def test_client_runtime_inference_from_ancestors() -> None:
    assert (
        infer_client_runtime(("/home/x/.local/bin/cursor-agent --use-system-ca /path/index.js",))
        == "cursor"
    )
    assert infer_client_runtime(("codex app-server --listen unix://",)) == "codex"
    assert infer_client_runtime(("opencode run",)) == "opencode"
    assert infer_client_runtime(("bash", "uv tool uvx")) is None


def test_unknown_and_inaccessible_metadata_is_explicit() -> None:
    unknown = _server(None, pid=42, started_at=None)

    report = build_serena_status(processes=(unknown,))

    rendered = render_serena_status(report, now=160.0)
    assert "workspace=unknown" in rendered
    assert "context=unknown" in rendered
    assert "consumer=unknown" in rendered
    assert "source=unknown" in rendered
    assert "client=unknown" in rendered
    assert "dashboard=unknown" in rendered
    assert "age=unknown" in rendered

    unavailable = build_serena_status(processes=None)
    assert unavailable.available is False
    assert "unavailable" in render_serena_status(unavailable, now=160.0).lower()


def test_launch_evidence_does_not_echo_unrelated_arguments(tmp_path: Path) -> None:
    process = SerenaProcessSnapshot(
        pid=42,
        started_at=100.0,
        cwd=tmp_path,
        command=(
            "python",
            "/cache/bin/serena",
            "start-mcp-server",
            "--project-from-cwd",
            "--future-sensitive-value",
            "do-not-print",
        ),
    )

    rendered = render_serena_status(
        build_serena_status(processes=(process,)),
        now=160.0,
    )

    assert "launch: python serena start-mcp-server" in rendered
    assert "do-not-print" not in rendered


def test_status_cli_is_read_only(monkeypatch, tmp_path: Path) -> None:
    process = _server(tmp_path, pid=42, context="ide")
    monkeypatch.setattr("devxkit.serena.discover_serena_processes", lambda: (process,))
    monkeypatch.setattr("devxkit.serena.discover_dashboard_port", lambda _pid: 24282)
    monkeypatch.setattr("devxkit.serena.discover_client_runtime", lambda _pid: "cursor")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("status must not mutate or signal processes")

    monkeypatch.setattr(os, "kill", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "call", forbidden)

    result = runner.invoke(app, ["serena", "status"])

    assert result.exit_code == 0
    assert "PID 42" in result.stdout
    assert "read-only" in result.stdout
    assert "dashboard=24282" in result.stdout
    assert "no process was killed" not in result.stdout or "diagnosis only" in result.stdout
