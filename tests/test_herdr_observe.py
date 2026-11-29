"""Non-owning external observer adapter (synthetic evidence only)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from devxkit.agent.observability import Proc, ProcFS
from devxkit.herdr.distribution import HerdrDeps
from devxkit.herdr.observe import (
    Observation,
    UnresolvedAgent,
    discover_observations,
    sync_observers,
)


def _observation(
    tmp_path: Path,
    *,
    pid: int = 101,
    starttime_ticks: int | None = None,
    key: str = "a" * 16,
) -> Observation:
    repo = tmp_path / f"project-{pid}"
    repo.mkdir()
    ticks = starttime_ticks if starttime_ticks is not None else pid * 10
    return Observation(
        agent="codex",
        pid=pid,
        starttime_ticks=ticks,
        identity=f"{pid}:{ticks}",
        state="RUNNING",
        cwd=str(repo),
        repo_root=str(repo),
        worktree=True,
        session_ref=f"0198a1b2-c3d4-7e5f-8a9b-{pid:012d}",
        evidence="pid+starttime and exact open rollout inode/device",
        observer_key=key,
    )


class FakeHerdr:
    def __init__(self, *, running: bool = True) -> None:
        self.running = running
        self.calls: list[list[str]] = []
        self.workspaces: list[dict] = []
        self.active: set[str] = set()

    def run(self, argv, **_kwargs):
        argv = list(argv)
        self.calls.append(argv)
        if not self.running:
            error = json.dumps({"error": {"code": "server_not_running"}})
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=error)
        if argv[-2:] == ["workspace", "list"]:
            body = {"result": {"workspaces": self.workspaces}}
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")
        if "create" in argv:
            wid = f"w{len(self.workspaces) + 1}"
            label = argv[argv.index("--label") + 1]
            cwd = argv[argv.index("--cwd") + 1]
            self.workspaces.append({"workspace_id": wid, "label": label, "cwd": cwd})
            body = {"result": {"workspace": {"workspace_id": wid}}}
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")
        if argv[-4:-2] == ["pane", "list"]:
            wid = argv[-1]
            workspace = next(item for item in self.workspaces if item["workspace_id"] == wid)
            body = {"result": {"panes": [{"pane_id": f"{wid}:p1", "cwd": workspace["cwd"]}]}}
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")
        if "process-info" in argv:
            pane = argv[-1]
            shell_pid = 500
            pid = 900 if pane in self.active else shell_pid
            body = {
                "result": {
                    "process_info": {
                        "shell_pid": shell_pid,
                        "foreground_processes": [
                            {"pid": pid, "argv": ["must", "not", "be", "used"]}
                        ],
                    }
                }
            }
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")
        if "run" in argv:
            self.active.add(argv[-2])
            return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")
        raise AssertionError(argv)

    def deps(self) -> HerdrDeps:
        return HerdrDeps(which=lambda _name: "/usr/bin/herdr", run=self.run)


def test_two_projects_create_bounded_safely_quoted_observers(tmp_path: Path) -> None:
    fake = FakeHerdr()
    observations = [
        _observation(tmp_path, pid=101, key="a" * 16),
        _observation(tmp_path, pid=202, key="b" * 16),
    ]
    result = sync_observers(
        observations,
        [],
        lines=25,
        timeout=90,
        deps=fake.deps(),
        command_prefix=("/opt/dev x/bin/python", "-m", "devxkit.main"),
    )
    assert [item["action"] for item in result["observers"]] == ["created", "created"]
    runs = [call for call in fake.calls if "run" in call]
    assert len(runs) == 2
    assert "'/opt/dev x/bin/python'" in runs[0][-1]
    assert "--pid 101 --start-ticks 1010" in runs[0][-1]
    assert "--timeout 90" in runs[0][-1]
    assert all("close" not in call and "agent" not in call[:3] for call in fake.calls)
    assert ".jsonl" not in json.dumps(result).lower()
    assert result["completion_semantics"].startswith("exit, silence")


def test_second_sync_reuses_active_observer_without_duplicate(tmp_path: Path) -> None:
    fake = FakeHerdr()
    observation = _observation(tmp_path)
    first = sync_observers([observation], [], deps=fake.deps(), command_prefix=("devxkit",))
    second = sync_observers([observation], [], deps=fake.deps(), command_prefix=("devxkit",))
    assert first["observers"][0]["action"] == "created"
    assert second["observers"][0]["action"] == "reused"
    assert len(fake.workspaces) == 1
    assert len([call for call in fake.calls if "run" in call]) == 1


def test_finished_observer_syncs_again_in_same_workspace(tmp_path: Path) -> None:
    fake = FakeHerdr()
    observation = _observation(tmp_path)
    sync_observers([observation], [], deps=fake.deps(), command_prefix=("devxkit",))
    fake.active.clear()
    result = sync_observers([observation], [], deps=fake.deps(), command_prefix=("devxkit",))
    assert result["observers"][0]["action"] == "synced"
    assert len(fake.workspaces) == 1
    assert len([call for call in fake.calls if "run" in call]) == 2


def test_server_down_never_creates_or_starts_any_session(tmp_path: Path) -> None:
    fake = FakeHerdr(running=False)
    result = sync_observers([_observation(tmp_path)], [], deps=fake.deps())
    assert result["server"] == "not_running" and result["observers"] == []
    assert fake.calls == [["/usr/bin/herdr", "workspace", "list"]]


def test_unsupported_agents_remain_explicit_and_do_not_create_panes() -> None:
    fake = FakeHerdr()
    unresolved = [
        UnresolvedAgent("claude", "12:34", "RUNNING", "/synthetic/project-a", "no live binding"),
        UnresolvedAgent("opencode", "56:78", "RUNNING", "/synthetic/project-b", "no live binding"),
        UnresolvedAgent("cursor", "90:12", "RUNNING", "/synthetic/project-c", "unsupported"),
    ]
    result = sync_observers([], unresolved, deps=fake.deps())
    assert [item["agent"] for item in result["unresolved"]] == [
        "claude",
        "opencode",
        "cursor",
    ]
    assert not any("create" in call or "run" in call for call in fake.calls)


def test_observation_shape_uses_exact_process_identity_only(tmp_path: Path) -> None:
    process = Proc("codex", 7, 1234, "RUNNING", str(tmp_path), "exec", None)
    observation = _observation(tmp_path, pid=7, starttime_ticks=1234)
    assert process.identity == observation.identity == "7:1234"


def test_discovery_requires_exact_open_inode_and_cwd(tmp_path: Path) -> None:
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    (proc_root / "stat").write_text("cpu 0\nbtime 1000000\n", encoding="utf-8")
    repo = tmp_path / "project"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    codex_home = tmp_path / "codex-home"
    sessions = codex_home / "sessions" / "2026" / "11" / "29"
    sessions.mkdir(parents=True)
    sid = "0198a1b2-c3d4-7e5f-8a9b-000000000777"
    rollout = sessions / f"rollout-2026-11-29T12-00-00-{sid}.jsonl"
    meta = {"type": "session_meta", "payload": {"id": sid, "cwd": str(repo)}}
    rollout.write_text(json.dumps(meta) + "\n", encoding="utf-8")

    process = proc_root / "777"
    process.mkdir()
    (process / "stat").write_text(
        "777 (codex) S " + " ".join(["0"] * 18) + " 4567 0\n",
        encoding="utf-8",
    )
    (process / "exe").symlink_to("/usr/bin/codex")
    (process / "cwd").symlink_to(repo)
    (process / "cmdline").write_bytes(b"/usr/bin/codex\0exec\0")
    (process / "fd").mkdir()
    (process / "fd" / "3").symlink_to(rollout)

    found, unresolved = discover_observations(
        cwd=str(repo),
        procfs=ProcFS(str(proc_root), clk_tck=100),
        codex_home=str(codex_home),
    )
    assert unresolved == [] and len(found) == 1
    assert found[0].identity == "777:4567" and found[0].session_ref == sid
    assert found[0].evidence == "pid+starttime and exact open rollout inode/device"

    (process / "fd" / "3").unlink()
    found, unresolved = discover_observations(
        cwd=str(repo),
        procfs=ProcFS(str(proc_root), clk_tck=100),
        codex_home=str(codex_home),
    )
    assert found == [] and unresolved[0].reason.startswith("no exact open-rollout binding")


def test_observer_has_no_worker_control_primitives() -> None:
    source = Path("src/devxkit/herdr/observe.py").read_text(encoding="utf-8")
    for forbidden in ("os.kill", "subprocess", '"pane", "close"', '"agent", "start"', "send-"):
        assert forbidden not in source
