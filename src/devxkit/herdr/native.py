"""Read-only inventory of native Herdr App and local Herdr Core evidence."""

from __future__ import annotations

import json
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from ..agent.usage_quota import _unknown
from ..ci.runner import _git_env

_TIMEOUT = 5
_MAX_REPLY = 1024 * 1024
_TERMINAL = re.compile(r"t[a-z0-9]+")
_MACHINE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_STATES = ("idle", "working", "blocked", "done", "error")


class NativeEvidenceError(ValueError):
    """The selected native source could not provide usable evidence."""


def _object(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise NativeEvidenceError("unexpected native response")
    return raw


def _rows(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise NativeEvidenceError("unexpected native inventory")
    return [_object(row) for row in raw]


def _text(raw: object) -> str | None:
    if isinstance(raw, str) and 0 < len(raw) <= 4096 and raw.isprintable():
        return raw
    return None


def _identifier(raw: object) -> str:
    value = _text(raw)
    if value is None:
        raise NativeEvidenceError("missing native identifier")
    return value


def read_app(executable: Path) -> list[dict[str, Any]]:
    """Read the selected running app's public layout inventory."""
    if not executable.is_absolute() or executable.name.lower() != "herdr-app.exe":
        raise NativeEvidenceError("select herdr-app.exe by absolute path")
    try:
        process = subprocess.run(
            [str(executable), "ls"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT,
            check=True,
        )
        if len(process.stdout) > _MAX_REPLY:
            raise NativeEvidenceError("App listing exceeded its size limit")
        return _rows(_object(json.loads(process.stdout)).get("spaces"))
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as exc:
        raise NativeEvidenceError("App listing unavailable or malformed") from exc


def read_core(endpoint: Path) -> dict[str, dict[str, Any]]:
    """Use Core's public socket protocol without hc's auto-start path."""
    if not endpoint.is_absolute():
        raise NativeEvidenceError("select the Core profile by absolute socket path")
    request = b'{"jsonrpc":"2.0","id":1,"method":"terminal.list","params":{}}\n'
    deadline = time.monotonic() + _TIMEOUT
    raw = bytearray()
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(_TIMEOUT)
            client.connect(str(endpoint))
            client.sendall(request)
            while b"\n" not in raw:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(raw) >= _MAX_REPLY:
                    raise NativeEvidenceError("Core response exceeded its time or size limit")
                client.settimeout(remaining)
                chunk = client.recv(min(65536, _MAX_REPLY - len(raw)))
                if not chunk:
                    raise NativeEvidenceError("incomplete Core response")
                raw.extend(chunk)
        reply = _object(json.loads(raw.split(b"\n", 1)[0]))
        if reply.get("jsonrpc") != "2.0" or type(reply.get("id")) is not int or reply["id"] != 1:
            raise NativeEvidenceError("unexpected Core response")
        rows = _rows(_object(reply.get("result")).get("terminals"))
        terminals = {}
        for row in rows:
            address = _identifier(row.get("address"))
            if not _TERMINAL.fullmatch(address):
                continue  # Core can also list remote terminals.
            if address in terminals:
                raise NativeEvidenceError("ambiguous Core terminal address")
            terminals[address] = row
        return terminals
    except (OSError, ValueError, RecursionError) as exc:
        raise NativeEvidenceError("Core listing unavailable or malformed") from exc


def _git_identity(cwd: str | None) -> dict[str, Any] | None:
    if not cwd or not Path(cwd).is_absolute():
        return None
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                cwd,
                "rev-parse",
                "--path-format=absolute",
                "--show-toplevel",
                "--absolute-git-dir",
                "--git-common-dir",
                "HEAD",
                "--symbolic-full-name",
                "HEAD",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=_TIMEOUT,
            env=_git_env(),
        )
        root, git_dir, common_dir, head, ref = result.stdout.splitlines()
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
            return None
        return {
            "worktree": str(Path(root).resolve(strict=True)),
            "common_dir": str(Path(common_dir).resolve(strict=True)),
            "linked_worktree": not Path(git_dir).samefile(common_dir),
            "head": head,
            "branch": ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else None,
            "source": "local git at Core-reported terminal cwd",
        }
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None


def observe_native(
    executable: Path, machine: str, endpoint: Path | None, terminal: str | None
) -> dict[str, Any]:
    if not _MACHINE.fullmatch(machine) or (terminal and not _TERMINAL.fullmatch(terminal)):
        raise NativeEvidenceError("invalid machine or terminal selector")
    if endpoint is not None and terminal is None:
        raise NativeEvidenceError("Core profile selection requires an exact terminal")
    spaces = read_app(executable)
    selected = [space for space in spaces if space.get("machine") == machine]
    if not selected:
        raise NativeEvidenceError("selected machine has no App spaces")
    records = []
    for space in selected:
        space_id = _identifier(space.get("id"))
        for tab in _rows(space.get("tabs")):
            tab_id = _identifier(tab.get("id"))
            for pane in _rows(tab.get("terminals")):
                address = _identifier(pane.get("terminal"))
                if terminal is not None and address != f"{machine}/{terminal}":
                    continue
                state = pane.get("status")
                records.append(
                    {
                        "space": {"id": space_id, "name": _text(space.get("name"))},
                        "tab": {"id": tab_id, "name": _text(tab.get("name"))},
                        "pane_id": _identifier(pane.get("pane")),
                        "terminal": address,
                        "reported_agent": _text(pane.get("app")),
                        "reported_state": state if state in _STATES else "unknown",
                        "agent_process": None,
                        "task_result": "unknown",
                    }
                )
    if terminal is not None and len(records) != 1:
        raise NativeEvidenceError("selected terminal is missing or ambiguous in App")
    core_evidence: dict[str, Any] = {"status": "unknown", "cwd": None, "git": None}
    if endpoint is not None and terminal is not None:
        core = read_core(endpoint).get(terminal)
        if core is None:
            raise NativeEvidenceError("selected terminal is absent from the local Core profile")
        cwd = _text(core.get("cwd"))
        core_evidence = {
            "status": "observed",
            "source": "Core terminal.list (operator-selected machine mapping)",
            "profile_socket": str(endpoint),
            "terminal": terminal,
            "cwd": cwd,
            "git": _git_identity(cwd),
        }
    return {
        "schema_version": 1,
        "app_source": "herdr-app.exe ls",
        "app_executable": str(executable),
        "machine": machine,
        "terminals": records,
        "core": core_evidence,
        "quota": _unknown("no native Herdr quota snapshot contract", source=None, windows=[]),
    }
