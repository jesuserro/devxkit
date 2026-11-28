"""Serena MCP reload diagnostics."""

import os
import subprocess
from pathlib import Path

from devxkit.serena_reload import (
    RELOAD_WARNING,
    SerenaProcessSnapshot,
    contract_language_servers_changed_at,
    serena_reload_warning,
)


def _write_serena(root: Path, servers: list[str], *, local: bool = False) -> Path:
    serena = root / ".serena"
    serena.mkdir(exist_ok=True)
    target = serena / ("project.local.yml" if local else "project.yml")
    target.write_text(
        "language_servers:\n" + "".join(f"- {server}\n" for server in servers),
        encoding="utf-8",
    )
    return target


def _snapshot(
    root: Path | None,
    *,
    started_at: float | None = 100.0,
) -> SerenaProcessSnapshot:
    return SerenaProcessSnapshot(
        pid=42,
        started_at=started_at,
        cwd=root,
        command=("python", "/cache/bin/serena", "start-mcp-server", "--project-from-cwd"),
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_matching_serena_started_before_contract_change_warns(tmp_path: Path) -> None:
    _write_serena(tmp_path, ["python"])

    warning = serena_reload_warning(
        tmp_path,
        processes=(_snapshot(tmp_path, started_at=100.0),),
        contract_changed_at=200.0,
    )

    assert warning == RELOAD_WARNING


def test_unchanged_or_older_contract_does_not_warn(tmp_path: Path) -> None:
    _write_serena(tmp_path, ["python"])

    warning = serena_reload_warning(
        tmp_path,
        processes=(_snapshot(tmp_path, started_at=200.0),),
        contract_changed_at=100.0,
    )

    assert warning is None


def test_serena_for_another_workspace_does_not_warn(tmp_path: Path) -> None:
    _write_serena(tmp_path, ["python"])

    warning = serena_reload_warning(
        tmp_path,
        processes=(_snapshot(tmp_path / "other", started_at=100.0),),
        contract_changed_at=200.0,
    )

    assert warning is None


def test_no_serena_process_does_not_warn(tmp_path: Path) -> None:
    _write_serena(tmp_path, ["python"])

    warning = serena_reload_warning(tmp_path, processes=(), contract_changed_at=200.0)

    assert warning is None


def test_uvx_wrapper_is_not_mistaken_for_active_serena_server(tmp_path: Path) -> None:
    _write_serena(tmp_path, ["python"])
    wrapper = SerenaProcessSnapshot(
        pid=41,
        started_at=100.0,
        cwd=tmp_path,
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

    warning = serena_reload_warning(
        tmp_path,
        processes=(wrapper,),
        contract_changed_at=200.0,
    )

    assert warning is None


def test_unavailable_process_metadata_does_not_warn(tmp_path: Path) -> None:
    _write_serena(tmp_path, ["python"])

    warning = serena_reload_warning(
        tmp_path,
        processes=(_snapshot(None, started_at=None),),
        contract_changed_at=200.0,
    )

    assert warning is None


def test_project_local_effective_change_is_considered(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet")
    _write_serena(tmp_path, ["typescript"])
    _git(tmp_path, "add", ".serena/project.yml")
    _git(
        tmp_path,
        "-c",
        "user.name=Devxkit Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "baseline",
    )
    local = _write_serena(tmp_path, ["python"], local=True)
    os.utime(local, (200.0, 200.0))

    assert contract_language_servers_changed_at(tmp_path) == 200.0
    assert (
        serena_reload_warning(
            tmp_path,
            processes=(_snapshot(tmp_path, started_at=100.0),),
        )
        == RELOAD_WARNING
    )


def test_irrelevant_contract_mtime_does_not_move_effective_change_time(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet")
    project = _write_serena(tmp_path, ["typescript"])
    _git(tmp_path, "add", ".serena/project.yml")
    _git(
        tmp_path,
        "-c",
        "user.name=Devxkit Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "baseline",
    )
    local = _write_serena(tmp_path, ["python"], local=True)
    os.utime(local, (200.0, 200.0))
    project.write_text("# comment only\nlanguage_servers:\n- typescript\n", encoding="utf-8")
    os.utime(project, (300.0, 300.0))

    assert contract_language_servers_changed_at(tmp_path) == 200.0


def test_non_semantic_contract_touch_does_not_count_as_change(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet")
    contract = _write_serena(tmp_path, ["python"])
    _git(tmp_path, "add", ".serena/project.yml")
    _git(
        tmp_path,
        "-c",
        "user.name=Devxkit Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "baseline",
    )
    baseline_change = contract_language_servers_changed_at(tmp_path)
    contract.write_text("# comment only\nlanguage_servers:\n- python\n", encoding="utf-8")
    os.utime(contract, (200.0, 200.0))

    assert baseline_change is not None
    assert contract_language_servers_changed_at(tmp_path) == baseline_change
