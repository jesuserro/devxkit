"""Provider-neutral native Herdr App launch contract (``tab.new``).

Plans or applies an explicit App ``tab.new`` with space, folder and argv.
Default mode is dry-run. ``--apply`` mutates only through the App command
surface; there is no silent CLI/IDE fallback and no fabricated agent state.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .native import NativeEvidenceError, _git_identity, _identifier, _object, _rows, _text, read_app
from .osc7501 import osc7501_contract

_TIMEOUT = 5
_MAX_REPLY = 1024 * 1024
_MACHINE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,127}")
_TAB_NAME = re.compile(r"[^\x00-\x1f]{1,80}")
_PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
_FORBIDDEN_IDE = frozenset(
    {
        "cursor",
        "cursor.exe",
        "code",
        "code.exe",
        "code-insiders",
        "code-insiders.exe",
    }
)
_KNOWN_PROVIDERS = frozenset(
    {
        "agent",
        "claude",
        "codex",
        "cursor-agent",
        "opencode",
        "pi",
    }
)


class NativeLaunchError(ValueError):
    """The native launch request is invalid or would violate the contract."""


def _absolute_dir(path: Path, *, label: str) -> Path:
    if not path.is_absolute():
        raise NativeLaunchError(f"{label} must be an absolute path")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise NativeLaunchError(f"{label} is missing or unreadable") from exc
    if not resolved.is_dir():
        raise NativeLaunchError(f"{label} must be an existing directory")
    return resolved


def _parse_argv(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise NativeLaunchError("argv must be a JSON array of strings") from exc
    if (
        not isinstance(parsed, list)
        or not parsed
        or not all(isinstance(item, str) and item for item in parsed)
    ):
        raise NativeLaunchError("argv must be a non-empty JSON array of non-empty strings")
    if any("\x00" in item or len(item) > 4096 for item in parsed):
        raise NativeLaunchError("argv entries are invalid")
    return parsed


def _provider_basename(argv: list[str]) -> str:
    name = Path(argv[0]).name
    if not _PROVIDER.fullmatch(name):
        raise NativeLaunchError("argv[0] is not a portable provider basename")
    lowered = name.lower()
    if lowered in _FORBIDDEN_IDE:
        raise NativeLaunchError("Cursor IDE / editor GUI launch is outside this contract")
    return name


def _redact_path(path: str | None, home: Path) -> str | None:
    if path is None:
        return None
    try:
        resolved = Path(path)
    except (TypeError, ValueError):
        return "<unreadable>"
    text = str(resolved)
    home_text = str(home)
    if text == home_text or text.startswith(home_text + "/"):
        return "$HOME" + text[len(home_text) :]
    return text


def _repo_identity(folder: Path) -> dict[str, Any]:
    identity = _git_identity(str(folder))
    if identity is None:
        raise NativeLaunchError("folder is not inside a readable Git worktree")
    return identity


def read_app_status(executable: Path) -> dict[str, Any]:
    """Read the running App window status (layout/focus), not a new window."""
    if not executable.is_absolute() or executable.name.lower() != "herdr-app.exe":
        raise NativeEvidenceError("select herdr-app.exe by absolute path")
    try:
        process = subprocess.run(
            [str(executable), "status"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT,
            check=True,
        )
        if len(process.stdout) > _MAX_REPLY:
            raise NativeEvidenceError("App status exceeded its size limit")
        return _object(json.loads(process.stdout))
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError) as exc:
        raise NativeEvidenceError("App status unavailable or malformed") from exc


def _find_space(spaces: list[dict[str, Any]], *, machine: str, space_id: str) -> dict[str, Any]:
    matches = [
        space for space in spaces if space.get("machine") == machine and space.get("id") == space_id
    ]
    if len(matches) != 1:
        raise NativeLaunchError("selected space is missing or ambiguous on the machine")
    return matches[0]


def _tab_index(spaces: list[dict[str, Any]], space_id: str) -> dict[str, dict[str, Any]]:
    for space in spaces:
        if space.get("id") != space_id:
            continue
        return {_identifier(tab.get("id")): tab for tab in _rows(space.get("tabs"))}
    return {}


def _core_cwd_collision(endpoint: Path | None, folder: Path) -> list[str]:
    if endpoint is None:
        return []
    from .native import read_core

    collisions: list[str] = []
    try:
        terminals = read_core(endpoint)
    except NativeEvidenceError:
        raise NativeLaunchError(
            "Core listing unavailable while checking for duplicate writers"
        ) from None
    target = str(folder)
    for address, row in terminals.items():
        cwd = _text(row.get("cwd"))
        if cwd is None:
            continue
        try:
            if Path(cwd).resolve() == folder:
                collisions.append(address)
        except OSError:
            if cwd == target:
                collisions.append(address)
    return sorted(collisions)


def _run_tab_new(executable: Path, args: dict[str, Any]) -> dict[str, Any]:
    argv = [str(executable), "do", "tab.new", json.dumps(args)]
    try:
        process = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise NativeLaunchError("App tab.new could not be executed") from exc
    stdout = process.stdout.decode("utf-8", "replace") if process.stdout else ""
    stderr = process.stderr.decode("utf-8", "replace") if process.stderr else ""
    if len(stdout) > _MAX_REPLY or len(stderr) > _MAX_REPLY:
        raise NativeLaunchError("App tab.new reply exceeded its size limit")
    payload: dict[str, Any] | None = None
    for blob in (stdout, stderr):
        text = blob.strip()
        if not text:
            continue
        try:
            payload = _object(json.loads(text))
            break
        except (NativeEvidenceError, ValueError):
            continue
    if process.returncode != 0:
        raise NativeLaunchError("App tab.new failed; inspect native placement before retrying")
    return payload or {}


def _placement_from_diff(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    created = [tab_id for tab_id in after if tab_id not in before]
    if len(created) != 1:
        return None
    tab = after[created[0]]
    terminals = _rows(tab.get("terminals"))
    if len(terminals) != 1:
        return None
    pane = terminals[0]
    state = pane.get("status")
    return {
        "tab": {"id": created[0], "name": _text(tab.get("name"))},
        "pane_id": _identifier(pane.get("pane")),
        "terminal": _identifier(pane.get("terminal")),
        "reported_agent": _text(pane.get("app")),
        "reported_state": (
            state if state in ("idle", "working", "blocked", "done", "error") else "unknown"
        ),
        "agent_process": None,
        "task_result": "unknown",
    }


def _evidence(
    *,
    mode: str,
    machine: str,
    space: dict[str, Any],
    folder: Path,
    repo: dict[str, Any],
    tab_name: str,
    argv: list[str],
    focus: bool,
    expect_layout: str,
    app_status: dict[str, Any],
    collisions: list[str],
    placement: dict[str, Any] | None,
    hold: str | None,
    home: Path,
    include_local: bool,
) -> dict[str, Any]:
    provider = _provider_basename(argv)
    redacted_folder = _redact_path(str(folder), home)
    redacted_repo = {
        "worktree": _redact_path(repo.get("worktree"), home),
        "common_dir": _redact_path(repo.get("common_dir"), home),
        "linked_worktree": repo.get("linked_worktree"),
        "head": repo.get("head"),
        "branch": repo.get("branch"),
        "source": repo.get("source"),
    }
    launch_args = {
        "name": tab_name,
        "space": _identifier(space.get("id")),
        "folder": redacted_folder,
        "argv": [provider, *(f"<{i}>" for i in range(1, len(argv)))],
        "focus": focus,
    }
    payload: dict[str, Any] = {
        "schema_version": 1,
        "mode": mode,
        "policy": "native_app_opt_in",
        "command": "tab.new",
        "machine": machine,
        "expect_layout": expect_layout,
        "observed_layout": _text(app_status.get("layout")),
        "space": {
            "id": _identifier(space.get("id")),
            "name": _text(space.get("name")),
            "folder": _redact_path(_text(space.get("folder")), home),
        },
        "identity": {
            "folder": redacted_folder,
            "repo": redacted_repo,
            "provider": provider,
            "provider_known": provider in _KNOWN_PROVIDERS or provider.lower() in _KNOWN_PROVIDERS,
        },
        "launch": {"command": "tab.new", "args": launch_args},
        "duplicate_writers": {"core_terminals_with_folder_cwd": collisions},
        "placement": placement,
        "layers": {
            "native_reported": {
                "agent": None if placement is None else placement.get("reported_agent"),
                "state": "unknown" if placement is None else placement.get("reported_state"),
                "note": "App labels only; null/unknown is honest when OSC 7501 was not observed",
            },
            "process": None,
            "task_result": "unknown",
            "note": (
                "process requires independent pid:starttime evidence; "
                "task_result requires exit + Git + native validation"
            ),
        },
        "reporting": {
            "official_protocol": osc7501_contract(),
            "host_handoff": "docs/runbooks/native-agent-visibility-host-handoff.md",
        },
        "hold": hold,
    }
    if include_local:
        payload["local"] = {
            "folder": str(folder),
            "space_folder": _text(space.get("folder")),
            "argv": argv,
            "repo": repo,
        }
    return payload


def plan_or_launch_native(
    *,
    executable: Path,
    machine: str,
    space_id: str,
    folder: Path,
    argv_json: str,
    tab_name: str,
    focus: bool,
    expect_layout: str,
    core_socket: Path | None,
    apply: bool,
    include_local: bool,
    home: Path | None = None,
) -> dict[str, Any]:
    """Plan (default) or apply one native App ``tab.new`` launch."""
    if not _MACHINE.fullmatch(machine):
        raise NativeLaunchError("invalid machine selector")
    if not _SPACE.fullmatch(space_id):
        raise NativeLaunchError("invalid space id")
    if not _TAB_NAME.fullmatch(tab_name) or tab_name != tab_name.strip():
        raise NativeLaunchError("invalid tab name")
    if expect_layout != "capacity":
        raise NativeLaunchError("only the approved Capacity layout is supported")

    home_path = home or Path.home()
    target = _absolute_dir(folder, label="folder")
    argv = _parse_argv(argv_json)
    _provider_basename(argv)
    repo = _repo_identity(target)
    if repo.get("worktree") != str(target) or not repo.get("linked_worktree"):
        raise NativeLaunchError("folder must be the exact root of an isolated linked Git worktree")

    try:
        spaces = read_app(executable)
        app_status = read_app_status(executable)
    except NativeEvidenceError as exc:
        raise NativeLaunchError(str(exc)) from exc

    space = _find_space(spaces, machine=machine, space_id=space_id)
    space_repo = _git_identity(_text(space.get("folder")))
    if space_repo is None or space_repo.get("common_dir") != repo.get("common_dir"):
        raise NativeLaunchError("selected App space is not the assigned Git repository family")
    observed_layout = _text(app_status.get("layout"))
    hold: str | None = None
    if observed_layout != expect_layout:
        hold = f"App layout is {observed_layout!r}, expected {expect_layout!r}"

    if apply and core_socket is None:
        raise NativeLaunchError(
            "--apply requires the explicit Core socket for the selected machine"
        )
    collisions = _core_cwd_collision(core_socket, target)
    if collisions and hold is None:
        hold = (
            f"duplicate writer risk: Core terminals already at folder cwd: {', '.join(collisions)}"
        )

    before_tabs = _tab_index(spaces, space_id)
    for tab in before_tabs.values():
        if _text(tab.get("name")) == tab_name and hold is None:
            hold = f"tab name already present in space: {tab_name}"

    placement = None
    mode = "dry-run"
    if hold is None and apply:
        mode = "applied"
        reply = _run_tab_new(
            executable,
            {
                "name": tab_name,
                "space": space_id,
                "folder": str(target),
                "argv": argv,
                "focus": focus,
            },
        )
        try:
            after_spaces = read_app(executable)
        except NativeEvidenceError as exc:
            raise NativeLaunchError(f"launch ran but App re-list failed: {exc}") from exc
        placement = _placement_from_diff(before_tabs, _tab_index(after_spaces, space_id))
        if (
            placement is None
            or placement["tab"]["name"] != tab_name
            or reply.get("space") != space_id
            or reply.get("tab") != placement["tab"]["id"]
            or reply.get("terminal") != placement["terminal"]
            or not placement["terminal"].startswith(f"{machine}/")
        ):
            hold = "tab.new result and App placement could not be uniquely reconciled"
        else:
            from .native import read_core

            assert core_socket is not None
            try:
                row = read_core(core_socket).get(placement["terminal"].split("/", 1)[1])
                cwd = _text(row.get("cwd")) if row else None
                if (
                    row is None
                    or row.get("state") != "live"
                    or cwd is None
                    or Path(cwd).resolve() != target
                ):
                    hold = "new App terminal could not be verified at the exact Core worktree"
            except (NativeEvidenceError, OSError):
                hold = "Core evidence unavailable after launch; inspect the tab before retrying"

    elif hold is None and not apply:
        mode = "dry-run"
    else:
        mode = "hold"

    result = _evidence(
        mode=mode,
        machine=machine,
        space=space,
        folder=target,
        repo=repo,
        tab_name=tab_name,
        argv=argv,
        focus=focus,
        expect_layout=expect_layout,
        app_status=app_status,
        collisions=collisions,
        placement=placement,
        hold=hold,
        home=home_path,
        include_local=include_local,
    )
    result["duplicate_writers"]["core_checked"] = core_socket is not None
    if hold is not None:
        result["mode"] = "hold"
    return result


# Imported by tests for provider constants without opening App.
KNOWN_PROVIDERS = _KNOWN_PROVIDERS
FORBIDDEN_IDE = _FORBIDDEN_IDE
