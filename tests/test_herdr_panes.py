"""Read-only Herdr pane identity adapter (fake Herdr; synthetic data only)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.herdr.distribution import HerdrDeps, HerdrDistributionError
from devxkit.herdr.panes import collect_panes
from devxkit.main import app

SID = "0198a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
FAKE_TOKEN = "ghp_" + "A" * 24


def _git_worktree(tmp_path: Path, name: str) -> Path:
    gitdir = tmp_path / f"{name}.gitdir"
    gitdir.mkdir()
    tree = tmp_path / name
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    return tree


class FakeHerdr:
    def __init__(self, panes, *, reads=None, fail: str | None = None):
        self.panes, self.reads, self.fail, self.calls = panes, reads or {}, fail, []

    def run(self, argv, **_kw):
        self.calls.append(list(argv))
        if self.fail:
            err = {"error": {"code": self.fail, "message": "x"}}
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=json.dumps(err))
        if "list" in argv:
            body = {"result": {"type": "pane_list", "panes": self.panes}}
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")
        pane = argv[argv.index("read") + 1]
        return subprocess.CompletedProcess(argv, 0, stdout=self.reads.get(pane, ""), stderr="")

    def deps(self) -> HerdrDeps:
        return HerdrDeps(which=lambda _n: "/bin/herdr", run=self.run)


def test_two_panes_keep_distinct_exact_worktree_identity(tmp_path: Path) -> None:
    a, b = _git_worktree(tmp_path, "wtA"), _git_worktree(tmp_path, "wtB")
    fake = FakeHerdr(
        [
            {
                "pane_id": "w1:p1",
                "tab_id": "w1:t1",
                "cwd": str(a),
                "agent_status": "working",
                "agent": "claude",
                "agent_session": {"kind": "id", "value": SID, "agent": "claude", "source": "s"},
            },
            {"pane_id": "w2:p1", "tab_id": "w2:t1", "cwd": str(b), "agent_status": "unknown"},
        ]
    )
    snap = collect_panes(deps=fake.deps())
    one, two = snap["panes"]
    assert (one["repo_root"], one["worktree"], one["state"]) == (str(a), True, "working")
    assert (two["repo_root"], two["agent"], two["state"]) == (str(b), None, "unknown")
    assert one["tail_hint"] == f"devxkit agent tail claude --session {SID} --cwd '{a}'"
    assert two["tail_hint"] is None
    assert all(c[1:3] == ["pane", "list"] for c in fake.calls)  # no mutation, no read


def test_unrecognised_state_is_unknown_and_never_completion(tmp_path: Path) -> None:
    fake = FakeHerdr([{"pane_id": "w1:p1", "cwd": str(tmp_path), "agent_status": "finished!"}])
    pane = collect_panes(deps=fake.deps())["panes"][0]
    assert pane["state"] == "unknown"
    assert pane["repo_root"] is None and pane["worktree"] is None


def test_path_session_ref_never_exposes_path_or_hint(tmp_path: Path) -> None:
    ref = {"kind": "path", "value": "/home/x/private.jsonl", "agent": "codex", "source": "s"}
    fake = FakeHerdr(
        [{"pane_id": "w1:p1", "cwd": str(tmp_path), "agent": "codex", "agent_session": ref}]
    )
    pane = collect_panes(deps=fake.deps())["panes"][0]
    assert pane["session_ref"] == {"kind": "path"} and pane["tail_hint"] is None


def test_cursor_has_no_tail_hint(tmp_path: Path) -> None:
    ref = {"kind": "id", "value": SID, "agent": "cursor", "source": "s"}
    fake = FakeHerdr(
        [{"pane_id": "w1:p1", "cwd": str(tmp_path), "agent": "cursor", "agent_session": ref}]
    )
    assert collect_panes(deps=fake.deps())["panes"][0]["tail_hint"] is None


def test_read_is_redacted_bounded_and_sanitised(tmp_path: Path) -> None:
    raw = f"ok\x1b[31m red\x1b[0m token={FAKE_TOKEN}\npassword=hunter2hunter2\nlast\n"
    fake = FakeHerdr([{"pane_id": "w1:p1", "cwd": str(tmp_path)}], reads={"w1:p1": raw})
    out = collect_panes(read_lines=2, deps=fake.deps())["panes"][0]["output"]
    assert out == ["password=[REDACTED]", "last"]
    full = collect_panes(read_lines=5, deps=fake.deps())["panes"][0]["output"]
    assert FAKE_TOKEN not in json.dumps(full) and "\x1b" not in json.dumps(full)


@pytest.mark.parametrize("kwargs", [{"read_lines": 201}, {"read_lines": -1}, {"session": "a b"}])
def test_invalid_arguments_rejected(kwargs) -> None:
    with pytest.raises(HerdrDistributionError):
        collect_panes(deps=FakeHerdr([]).deps(), **kwargs)


def test_server_not_running_is_reported_not_started() -> None:
    fake = FakeHerdr([], fail="server_not_running")
    assert collect_panes(deps=fake.deps())["server"] == "not_running"
    assert len(fake.calls) == 1


def test_other_server_error_fails_closed() -> None:
    with pytest.raises(HerdrDistributionError):
        collect_panes(deps=FakeHerdr([], fail="internal").deps())


def test_cli_exit_3_when_server_down(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("DEVXKIT_HERDR_SESSION", raising=False)
    monkeypatch.delenv("DEVXKIT_HERDR_CONFIG", raising=False)
    fake = FakeHerdr([], fail="server_not_running")
    monkeypatch.setattr("devxkit.herdr.distribution.default_herdr_deps", fake.deps)
    monkeypatch.setattr("devxkit.herdr.panes.default_herdr_deps", fake.deps)
    result = CliRunner().invoke(
        app, ["herdr", "cockpit", "panes", "--session", "default", "--json"]
    )
    assert result.exit_code == 3
    assert json.loads(result.stdout)["server"] == "not_running"
