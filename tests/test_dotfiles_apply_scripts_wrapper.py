from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.dotfiles.apply_flow import (
    PullTarget,
    UpdatePullTargetError,
    resolve_update_pull_target,
)
from devxkit.main import app

runner = CliRunner()


def _valid_dotfiles_root(tmp_path: Path) -> Path:
    root = tmp_path / "dotfiles"
    (root / "scripts").mkdir(parents=True)
    profile_script = root / "scripts" / "profile-current.sh"
    profile_script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    profile_script.chmod(0o700)
    (root / "Makefile").touch()
    return root


def _invoke(root: Path, *args: str):
    return runner.invoke(
        app, ["dotfiles", "apply-scripts", *args], env={"DEVXKIT_DOTFILES_ROOT": str(root)}
    )


def _mock_git_remotes(
    monkeypatch,
    *,
    origin: str | None = "https://github.com/jesuserro/workstationkit",
    upstream: str | None = None,
) -> None:
    def fake_get_remote_url(_repo_root: Path, remote: str) -> str | None:
        if remote == "origin":
            return origin
        if remote == "upstream":
            return upstream
        return None

    monkeypatch.setattr("devxkit.dotfiles.apply_flow._get_remote_url", fake_get_remote_url)


def _mock_scoped_apply_flow(
    monkeypatch,
    *,
    make_returncodes: list[int] | None = None,
    make_returncode: int = 0,
    git_returncode: int = 0,
    chezmoi_path: str = "/usr/bin/chezmoi",
) -> tuple[list[tuple[list[str], dict]], list[tuple[list[str], dict]]]:
    make_calls: list[tuple[list[str], dict]] = []
    apply_calls: list[tuple[list[str], dict]] = []
    make_index = {"value": 0}

    def resolve_make_returncode() -> int:
        if make_returncodes is None:
            return make_returncode
        index = min(make_index["value"], len(make_returncodes) - 1)
        return make_returncodes[index]

    def advance_make_sequence() -> None:
        if make_returncodes is not None:
            make_index["value"] += 1

    class UnifiedPopen:
        def __init__(self, argv, **kwargs):
            argv_list = list(argv)
            kwargs_copy = dict(kwargs)
            if argv_list[:1] == ["make"]:
                make_calls.append((argv_list, kwargs_copy))
                self._returncode = resolve_make_returncode()
                advance_make_sequence()
            else:
                apply_calls.append((argv_list, kwargs_copy))
                if argv_list[:2] == ["git", "pull"]:
                    self._returncode = git_returncode
                else:
                    self._returncode = 0
            self.args = argv_list
            self.stdout = iter([])

        def wait(self) -> int:
            return self._returncode

    def fake_run(argv, **kwargs):
        argv_list = list(argv)
        kwargs_copy = dict(kwargs)
        if argv_list[:1] == ["make"]:
            make_calls.append((argv_list, kwargs_copy))
            rc = resolve_make_returncode()
            advance_make_sequence()
        else:
            apply_calls.append((argv_list, kwargs_copy))
            rc = 0
        return type("Completed", (), {"returncode": rc})()

    def fake_which(name: str):
        if name == "chezmoi":
            return chezmoi_path
        return None

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.Popen", UnifiedPopen)
    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", fake_run)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.Popen", UnifiedPopen)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.run", fake_run)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.shutil.which", fake_which)
    return make_calls, apply_calls


def test_apply_scripts_without_yes_refuses(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)

    def unexpected_run(*_args, **_kwargs):
        raise AssertionError("--yes is required for apply-scripts")

    monkeypatch.setattr("devxkit.dotfiles.wrappers.subprocess.run", unexpected_run)
    monkeypatch.setattr("devxkit.dotfiles.apply_flow.subprocess.run", unexpected_run)

    result = _invoke(root)

    assert result.exit_code == 2
    assert "Refusing to run scoped scripts apply without --yes." in result.stderr


def test_apply_scripts_yes_runs_scoped_flow(monkeypatch, tmp_path: Path) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_git_remotes(monkeypatch)
    make_calls, apply_calls = _mock_scoped_apply_flow(
        monkeypatch,
        make_returncodes=[0, 0, 0, 0],
    )

    result = _invoke(root, "--yes")

    assert result.exit_code == 0
    assert "INFO  Git pull target: origin main" in result.stdout
    assert [call[0] for call in make_calls] == [
        ["make", "update-check"],
        ["make", "secrets-check"],
        ["make", "secrets-check"],
        ["make", "devxkit-check"],
    ]
    git_commands = [call[0] for call in apply_calls if call[0][0] == "git"]
    assert git_commands == [
        ["git", "status", "--short"],
        ["git", "fetch", "--all", "--prune"],
        ["git", "checkout", "main"],
        ["git", "pull", "--ff-only", "origin", "main"],
    ]
    chezmoi_calls = [
        call
        for call in apply_calls
        if Path(call[0][0]).name == "chezmoi" or call[0][0].endswith("chezmoi")
    ]
    assert len(chezmoi_calls) == 1
    assert chezmoi_calls[0][0][1:4] == ["--source", str(root.resolve()), "apply"]


@pytest.mark.parametrize(
    ("origin", "upstream", "expected"),
    [
        (
            "https://github.com/jesuserro/workstationkit",
            None,
            PullTarget("origin", "main"),
        ),
        (
            "git@github.com:IXATU/workstationkit.git",
            "ssh://git@github.com/jesuserro/workstationkit.git",
            PullTarget("upstream", "main"),
        ),
    ],
    ids=["https-origin", "ssh-fork-upstream"],
)
def test_resolve_update_pull_target_selects_expected_remote(
    monkeypatch,
    tmp_path: Path,
    origin: str | None,
    upstream: str | None,
    expected: PullTarget,
) -> None:
    _mock_git_remotes(monkeypatch, origin=origin, upstream=upstream)
    assert resolve_update_pull_target(tmp_path) == expected


def test_apply_scripts_yes_fails_before_git_when_pull_target_ambiguous(
    monkeypatch, tmp_path: Path
) -> None:
    root = _valid_dotfiles_root(tmp_path)
    _mock_git_remotes(
        monkeypatch,
        origin="https://github.com/IXATU/workstationkit",
        upstream=None,
    )
    make_calls, apply_calls = _mock_scoped_apply_flow(monkeypatch)

    result = _invoke(root, "--yes")

    assert result.exit_code == 2
    assert "FAIL  Could not resolve safe Git pull target" in result.stderr
    assert len(make_calls) == 1
    assert make_calls[0][0] == ["make", "update-check"]
    assert not any(call[0][:2] == ["git", "pull"] for call in apply_calls)


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/jesuserro/dotfiles.git",
        "git@github.com:jesuserro/dotfiles.git",
        "https://github.com/example/workstationkit.git",
        "http://github.com/jesuserro/workstationkit.git",
        "https://git.example.test/jesuserro/workstationkit.git",
    ],
    ids=["retired-https", "retired-ssh", "unrelated-owner", "insecure-http", "other-host"],
)
def test_resolve_update_pull_target_rejects_retired_or_unrelated_origin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    origin: str,
) -> None:
    _mock_git_remotes(monkeypatch, origin=origin, upstream=None)

    with pytest.raises(UpdatePullTargetError, match="safe Git pull target"):
        resolve_update_pull_target(tmp_path)


def test_resolve_update_pull_target_rejects_retired_origin_even_with_canonical_upstream(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _mock_git_remotes(
        monkeypatch,
        origin="https://github.com/jesuserro/dotfiles.git",
        upstream="https://github.com/jesuserro/workstationkit.git",
    )

    with pytest.raises(UpdatePullTargetError, match="retired remote"):
        resolve_update_pull_target(tmp_path)
