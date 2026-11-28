from pathlib import Path

import pytest

from devxkit.agent.workspace_devxkit import (
    detect_workspace_devxkit_state,
    format_workspace_devxkit_notice,
    recommended_uv_run_command,
    workspace_devxkit_doctor_message,
)


def test_detect_skips_without_tools_devxkit(tmp_path: Path) -> None:
    state = detect_workspace_devxkit_state(
        tmp_path,
        git_porcelain=lambda _root: (),
        warning_suppressed=False,
    )

    assert state.status == "skip"


def test_detect_ok_when_tools_devxkit_clean(tmp_path: Path) -> None:
    (tmp_path / "tools/devxkit").mkdir(parents=True)
    (tmp_path / "tools/devxkit/pyproject.toml").write_text(
        "[project]\nname='devxkit'\n", encoding="utf-8"
    )

    state = detect_workspace_devxkit_state(
        tmp_path,
        git_porcelain=lambda _root: (),
        warning_suppressed=False,
    )

    assert state.status == "ok"
    assert state.has_local_changes is False


def test_detect_warns_when_dirty_and_installed(tmp_path: Path) -> None:
    (tmp_path / "tools/devxkit").mkdir(parents=True)
    (tmp_path / "tools/devxkit/pyproject.toml").write_text(
        "[project]\nname='devxkit'\n", encoding="utf-8"
    )
    module_file = tmp_path / "tools/devxkit/src/devxkit/__init__.py"
    module_file.parent.mkdir(parents=True)
    module_file.write_text("", encoding="utf-8")

    state = detect_workspace_devxkit_state(
        tmp_path,
        devxkit_module_file=Path("/usr/bin/devxkit-installed.py"),
        git_porcelain=lambda _root: ("tools/devxkit/src/devxkit/agent/cli.py",),
        warning_suppressed=False,
    )

    assert state.status == "warn"
    assert state.has_local_changes is True
    assert state.running_from_workspace is False


def test_detect_ok_when_dirty_but_running_from_workspace(tmp_path: Path) -> None:
    (tmp_path / "tools/devxkit").mkdir(parents=True)
    (tmp_path / "tools/devxkit/pyproject.toml").write_text(
        "[project]\nname='devxkit'\n", encoding="utf-8"
    )
    module_file = tmp_path / "tools/devxkit/src/devxkit/__init__.py"
    module_file.parent.mkdir(parents=True)
    module_file.write_text("", encoding="utf-8")

    state = detect_workspace_devxkit_state(
        tmp_path,
        devxkit_module_file=module_file,
        git_porcelain=lambda _root: ("tools/devxkit/src/devxkit/agent/cli.py",),
        warning_suppressed=False,
    )

    assert state.status == "ok"
    assert state.has_local_changes is True
    assert state.running_from_workspace is True


def test_detect_suppressed_with_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "tools/devxkit").mkdir(parents=True)
    (tmp_path / "tools/devxkit/pyproject.toml").write_text(
        "[project]\nname='devxkit'\n", encoding="utf-8"
    )
    monkeypatch.setenv("DEVXKIT_WORKSPACE_DOGFOOD", "1")

    state = detect_workspace_devxkit_state(
        tmp_path,
        devxkit_module_file=Path("/usr/bin/devxkit-installed.py"),
        git_porcelain=lambda _root: ("tools/devxkit/README.md",),
    )

    assert state.status == "ok"


def test_format_notice_includes_uv_run_command(tmp_path: Path) -> None:
    (tmp_path / "tools/devxkit/pyproject.toml").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "tools/devxkit/pyproject.toml").write_text(
        "[project]\nname='devxkit'\n", encoding="utf-8"
    )

    state = detect_workspace_devxkit_state(
        tmp_path,
        devxkit_module_file=Path("/installed/devxkit/__init__.py"),
        git_porcelain=lambda _root: ("tools/devxkit/x.py",),
        warning_suppressed=False,
    )

    notice = format_workspace_devxkit_notice(state, agent_command="validate 125")

    assert notice
    assert "uv run --project tools/devxkit devxkit agent validate 125" in notice[2]


def test_recommended_uv_run_command() -> None:
    assert (
        recommended_uv_run_command("validate 125")
        == "uv run --project tools/devxkit devxkit agent validate 125"
    )


def test_doctor_message_warn(tmp_path: Path) -> None:
    (tmp_path / "tools/devxkit/pyproject.toml").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "tools/devxkit/pyproject.toml").write_text(
        "[project]\nname='devxkit'\n", encoding="utf-8"
    )
    state = detect_workspace_devxkit_state(
        tmp_path,
        devxkit_module_file=Path("/installed/devxkit/__init__.py"),
        git_porcelain=lambda _root: ("tools/devxkit/x.py",),
        warning_suppressed=False,
    )

    message = workspace_devxkit_doctor_message(state)

    assert "tools/devxkit has local changes" in message
    assert "uv run --project tools/devxkit devxkit agent doctor" in message
