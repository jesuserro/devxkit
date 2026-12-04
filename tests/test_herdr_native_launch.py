"""Native App tab.new launch contract — synthetic App/Core fixtures only."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.herdr import native_launch
from devxkit.main import app

APP = Path("/opt/herdr-app.exe")
CORE = Path("/run/profile.sock")
SPACE = "wsl/sp1"


def _spaces(folder: str = "/space-folder") -> dict:
    return {
        "spaces": [
            {
                "machine": "wsl",
                "id": SPACE,
                "name": "DXK",
                "folder": folder,
                "tabs": [
                    {
                        "id": "wsl/tb-existing",
                        "name": "human",
                        "terminals": [
                            {
                                "terminal": "wsl/t1",
                                "pane": "wsl/p1",
                                "app": None,
                                "status": None,
                            }
                        ],
                    }
                ],
            }
        ]
    }


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    worker = tmp_path / "worker"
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
        ["git", "-C", str(repo), "worktree", "add", "-qb", "feature/60", str(worker)],
        check=True,
    )
    return worker


@pytest.fixture
def app_backend(monkeypatch, worktree: Path):
    listing = _spaces(str(worktree.parent / "repo"))
    status = {
        "layout": "capacity",
        "space": SPACE,
        "tab": "wsl/tb-existing",
        "focused_pane": "wsl/p1",
        "errors": [],
    }
    created: list[list[str]] = []

    def fake_tab_new(executable: Path, args: dict) -> dict:
        assert executable == APP
        created.append(
            [
                str(executable),
                "do",
                "tab.new",
                "--name",
                str(args["name"]),
                "--space",
                str(args["space"]),
                "--folder",
                str(args["folder"]),
                "--argv",
                json.dumps(args["argv"]),
                "--focus",
                "true" if args["focus"] else "false",
            ]
        )
        listing["spaces"][0]["tabs"].append(
            {
                "id": "wsl/tb-new",
                "name": str(args["name"]),
                "terminals": [
                    {
                        "terminal": "wsl/t9",
                        "pane": "wsl/p9",
                        "app": None,
                        "status": None,
                    }
                ],
            }
        )
        return {"space": SPACE, "tab": "wsl/tb-new", "terminal": "wsl/t9"}

    from devxkit.herdr import native

    monkeypatch.setattr(
        native,
        "read_core",
        lambda _endpoint: {"t9": {"cwd": str(worktree), "state": "live"}} if created else {},
    )
    monkeypatch.setattr(native_launch, "_run_tab_new", fake_tab_new)
    monkeypatch.setattr(native_launch, "read_app", lambda _exe: listing["spaces"])
    monkeypatch.setattr(native_launch, "read_app_status", lambda _exe: status)
    return {"listing": listing, "status": status, "created": created, "worktree": worktree}


def test_dry_run_plans_tab_new_without_mutation(app_backend, worktree: Path) -> None:
    payload = native_launch.plan_or_launch_native(
        executable=APP,
        machine="wsl",
        space_id=SPACE,
        folder=worktree,
        argv_json='["claude"]',
        tab_name="claude #60",
        focus=False,
        expect_layout="capacity",
        core_socket=None,
        apply=False,
        include_local=False,
        home=Path("/home/test"),
    )
    assert payload["mode"] == "dry-run"
    assert payload["hold"] is None
    assert payload["launch"]["args"]["argv"] == ["claude"]
    assert payload["layers"]["process"] is None
    assert payload["layers"]["task_result"] == "unknown"
    assert payload["placement"] is None
    assert app_backend["created"] == []
    assert "private" not in json.dumps(payload)


def test_apply_observes_new_tab_with_unknown_native_state(app_backend, worktree: Path) -> None:
    payload = native_launch.plan_or_launch_native(
        executable=APP,
        machine="wsl",
        space_id=SPACE,
        folder=worktree,
        argv_json='["claude"]',
        tab_name="claude #60",
        focus=False,
        expect_layout="capacity",
        core_socket=CORE,
        apply=True,
        include_local=True,
        home=Path("/home/test"),
    )
    assert payload["mode"] == "applied"
    assert payload["placement"]["terminal"] == "wsl/t9"
    assert payload["placement"]["reported_agent"] is None
    assert payload["placement"]["reported_state"] == "unknown"
    assert payload["placement"]["agent_process"] is None
    assert payload["local"]["argv"] == ["claude"]
    assert len(app_backend["created"]) == 1
    assert "--focus" in app_backend["created"][0]
    assert "false" in app_backend["created"][0]


def test_duplicate_core_cwd_holds(app_backend, worktree: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        native_launch,
        "_core_cwd_collision",
        lambda _endpoint, _folder: ["t8"],
    )
    payload = native_launch.plan_or_launch_native(
        executable=APP,
        machine="wsl",
        space_id=SPACE,
        folder=worktree,
        argv_json='["codex"]',
        tab_name="codex #60",
        focus=False,
        expect_layout="capacity",
        core_socket=CORE,
        apply=True,
        include_local=False,
        home=Path("/home/test"),
    )
    assert payload["mode"] == "hold"
    assert payload["hold"] and "duplicate writer" in payload["hold"]
    assert app_backend["created"] == []


@pytest.mark.usefixtures("app_backend")
def test_refuses_cursor_ide_argv(worktree: Path) -> None:
    with pytest.raises(native_launch.NativeLaunchError, match="IDE"):
        native_launch.plan_or_launch_native(
            executable=APP,
            machine="wsl",
            space_id=SPACE,
            folder=worktree,
            argv_json='["cursor"]',
            tab_name="bad",
            focus=False,
            expect_layout="capacity",
            core_socket=None,
            apply=False,
            include_local=False,
            home=Path("/home/test"),
        )


def test_wrong_layout_holds(app_backend, worktree: Path) -> None:
    app_backend["status"]["layout"] = "compact"
    payload = native_launch.plan_or_launch_native(
        executable=APP,
        machine="wsl",
        space_id=SPACE,
        folder=worktree,
        argv_json='["opencode"]',
        tab_name="opencode #60",
        focus=False,
        expect_layout="capacity",
        core_socket=None,
        apply=False,
        include_local=False,
        home=Path("/home/test"),
    )
    assert payload["mode"] == "hold"
    assert payload["hold"] and "layout" in payload["hold"]


@pytest.mark.usefixtures("app_backend")
def test_cli_dry_run(worktree: Path) -> None:
    result = CliRunner().invoke(
        app,
        [
            "herdr",
            "native-launch",
            "--app-exe",
            str(APP),
            "--machine",
            "wsl",
            "--space",
            SPACE,
            "--folder",
            str(worktree),
            "--argv",
            '["pi"]',
            "--name",
            "pi #60",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["mode"] == "dry-run"
    assert payload["identity"]["provider"] == "pi"
    assert payload["reporting"]["official_protocol"]["core_report"]["hc_report"] == "absent"


def test_apply_without_core_holds_before_launch(app_backend, worktree: Path) -> None:
    with pytest.raises(native_launch.NativeLaunchError, match="Core socket"):
        native_launch.plan_or_launch_native(
            executable=APP,
            machine="wsl",
            space_id=SPACE,
            folder=worktree,
            argv_json='["claude"]',
            tab_name="claude #60",
            focus=False,
            expect_layout="capacity",
            core_socket=None,
            apply=True,
            include_local=False,
        )
    assert app_backend["created"] == []


def test_wrong_git_family_refuses(app_backend, worktree: Path) -> None:
    app_backend["listing"]["spaces"][0]["folder"] = str(worktree.parent)
    with pytest.raises(native_launch.NativeLaunchError, match="repository family"):
        native_launch.plan_or_launch_native(
            executable=APP,
            machine="wsl",
            space_id=SPACE,
            folder=worktree,
            argv_json='["claude"]',
            tab_name="claude #60",
            focus=False,
            expect_layout="capacity",
            core_socket=CORE,
            apply=True,
            include_local=False,
        )
    assert app_backend["created"] == []


def test_post_launch_core_missing_is_hold(app_backend, worktree: Path, monkeypatch) -> None:
    from devxkit.herdr import native

    monkeypatch.setattr(native, "read_core", lambda _endpoint: {})
    result = native_launch.plan_or_launch_native(
        executable=APP,
        machine="wsl",
        space_id=SPACE,
        folder=worktree,
        argv_json='["claude"]',
        tab_name="claude #60",
        focus=False,
        expect_layout="capacity",
        core_socket=CORE,
        apply=True,
        include_local=False,
    )
    assert result["mode"] == "hold"
    assert result["hold"]
    assert len(app_backend["created"]) == 1
