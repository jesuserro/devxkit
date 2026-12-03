import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.herdr import native
from devxkit.main import app

APP = Path("/opt/herdr-app.exe")
CORE = Path("/run/profile.sock")


@pytest.fixture
def app_listing(monkeypatch):
    payload = {
        "spaces": [
            {
                "machine": machine,
                "id": f"{machine}/sp1",
                "name": "Project",
                "folder": "/space-folder-is-not-terminal-cwd",
                "tabs": [
                    {
                        "id": f"{machine}/tb1",
                        "name": "Worker #45",
                        "terminals": [
                            {
                                "terminal": f"{machine}/t7",
                                "pane": f"{machine}/p1",
                                "app": "codex",
                                "status": "idle",
                                "argv": ["private command"],
                            }
                        ],
                    }
                ],
            }
            for machine in ("wsl", "another")
        ]
    }
    run = native.subprocess.run

    def fake_run(args, **kwargs):
        if args == [str(APP), "ls"]:
            return subprocess.CompletedProcess(args, 0, json.dumps(payload).encode())
        return run(args, **kwargs)

    monkeypatch.setattr(native.subprocess, "run", fake_run)
    return payload


@pytest.mark.parametrize("state", ["idle", "done"])
def test_native_app_cli_reports_labels_and_unknowns(app_listing, state):
    app_listing["spaces"][0]["tabs"][0]["terminals"][0]["status"] = state
    result = CliRunner().invoke(
        app, ["herdr", "native-observe", "--app-exe", str(APP), "--machine", "wsl"]
    )
    assert result.exit_code == 0, result.output
    snapshot = json.loads(result.output)
    (terminal,) = snapshot["terminals"]
    assert terminal["terminal"] == "wsl/t7"
    assert terminal["space"]["id"] == "wsl/sp1"
    assert terminal["tab"]["id"] == "wsl/tb1"
    assert terminal["reported_agent"] == "codex"
    assert terminal["reported_state"] == state
    assert terminal["agent_process"] is None
    assert terminal["task_result"] == "unknown"
    assert snapshot["quota"]["status"] == snapshot["core"]["status"] == "unknown"
    assert "private command" not in result.output


@pytest.mark.usefixtures("app_listing")
@pytest.mark.parametrize("core_reports_linked", [False, True])
def test_native_core_git_is_terminal_evidence(tmp_path, monkeypatch, core_reports_linked):
    repo = tmp_path / "repo"
    worktree = tmp_path / "worker"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-qm",
            "base",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-qb", "worker", str(worktree)], check=True
    )
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    terminal_cwd = worktree if core_reports_linked else repo
    branch = subprocess.check_output(
        ["git", "-C", str(terminal_cwd), "branch", "--show-current"], text=True
    ).strip()

    def read_core(endpoint):
        assert endpoint == CORE
        return {"t7": {"cwd": str(terminal_cwd), "pid": 42, "status": {"state": "done"}}}

    monkeypatch.setattr(native, "read_core", read_core)
    result = native.observe_native(APP, "wsl", CORE, "t7")
    (terminal,) = result["terminals"]
    assert result["core"]["cwd"] == str(terminal_cwd)
    assert terminal["agent_process"] is None
    assert terminal["task_result"] == "unknown"
    assert result["core"]["git"] == {
        "worktree": str(terminal_cwd),
        "common_dir": str(repo / ".git"),
        "linked_worktree": core_reports_linked,
        "head": head,
        "branch": branch,
        "source": "local git at Core-reported terminal cwd",
    }


def test_ambiguous_app_terminal_holds_before_core(app_listing):
    terminals = app_listing["spaces"][0]["tabs"][0]["terminals"]
    terminals.append(terminals[0])
    result = CliRunner().invoke(
        app,
        [
            "herdr",
            "native-observe",
            "--app-exe",
            str(APP),
            "--machine",
            "wsl",
            "--terminal",
            "t7",
            "--core-socket",
            str(CORE),
        ],
    )
    assert result.exit_code == 3
    assert "missing or ambiguous in App" in result.output


@pytest.mark.parametrize("reply", ["valid", "malformed", "duplicate", "offline"])
def test_core_observation_uses_only_public_list(monkeypatch, reply):
    local = {"address": "t7", "cwd": "/workspace"}
    terminals = [local, {"address": "remote/t7", "cwd": "/other"}]
    if reply == "duplicate":
        terminals.append(local)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def connect(self, address):
            assert address == str(CORE)
            if reply == "offline":
                raise ConnectionRefusedError("private diagnostic")

        def settimeout(self, seconds):
            assert seconds > 0

        def sendall(self, request):
            assert json.loads(request) == {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "terminal.list",
                "params": {},
            }

        def recv(self, _size):
            if reply == "malformed":
                return b"private malformed response\n"
            return (
                json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"terminals": terminals}}).encode()
                + b"\n"
            )

    monkeypatch.setattr(native.socket, "socket", lambda _family: Client())
    if reply == "valid":
        assert native.read_core(CORE) == {"t7": local}
    else:
        with pytest.raises(
            native.NativeEvidenceError, match="Core listing unavailable or malformed"
        ):
            native.read_core(CORE)
