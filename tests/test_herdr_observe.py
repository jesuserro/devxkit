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
    """In-memory Herdr 0.9.5 socket: workspaces, tabs, panes, tokens, no I/O.

    Only `herdr` commands are faked; repository-family resolution runs the
    real `git` binary through its own default runner.
    """

    def __init__(self, *, running: bool = True) -> None:
        self.running = running
        self.calls: list[list[str]] = []
        self.workspaces: list[dict] = []
        self.tabs: list[dict] = []
        self.panes: list[dict] = []
        self.active: set[str] = set()
        self.fail: dict[tuple[str, str], str] = {}
        self.sessions: list[dict] = []
        self.session_payload: dict | None = None
        self.session_error = False
        self.closed_tabs: list[str] = []

    def deps(self) -> HerdrDeps:
        return HerdrDeps(
            which=lambda name: "/usr/bin/herdr" if name == "herdr" else None, run=self.run
        )

    def _fail(self, group: str, sub: str, error_json: str) -> None:
        self.fail[(group, sub)] = error_json

    @staticmethod
    def _flag(argv: list[str], name: str) -> str:
        return argv[argv.index(name) + 1]

    def _route(self, argv: list[str]) -> tuple[str, str, int]:
        for i in range(1, len(argv) - 1):
            if argv[i] in ("workspace", "tab", "pane", "session") and argv[i + 1] in (
                "list",
                "create",
                "rename",
                "close",
                "report-metadata",
                "process-info",
                "run",
            ):
                return argv[i], argv[i + 1], i
        raise AssertionError(argv)

    def _ok(self, argv: list[str], body: dict) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"result": body}), stderr="")

    def _err(self, argv: list[str], error: dict) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr=json.dumps(error))

    def _workspace(self, workspace_id: str) -> dict:
        return next(item for item in self.workspaces if item["workspace_id"] == workspace_id)

    def run(self, argv, **_kwargs):
        argv = list(argv)
        self.calls.append(argv)
        if not self.running:
            return self._err(argv, {"error": {"code": "server_not_running"}})
        group, sub, i = self._route(argv)
        if (group, sub) in self.fail:
            return self._err(argv, {"error": {"code": self.fail[(group, sub)]}})
        handler = getattr(self, f"_{group}_{sub.replace('-', '_')}")
        return handler(argv, i)

    def _session_list(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        if self.session_error:
            return self._err(argv, {"error": {"code": "internal"}})
        # Actual native Herdr 0.9.5 emits the list at the top level (no envelope).
        body = (
            self.session_payload
            if self.session_payload is not None
            else {"sessions": self.sessions}
        )
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")

    def _workspace_list(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        return self._ok(
            argv, {"workspaces": [dict(w) for w in self.workspaces], "type": "workspace_list"}
        )

    def _workspace_create(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        n = len(self.workspaces) + 1
        wid = f"w{n}"
        cwd = self._flag(argv, "--cwd")
        tab_id, pane_id = f"{wid}:t1", f"{wid}:p1"
        self.workspaces.append(
            {"workspace_id": wid, "label": self._flag(argv, "--label"), "cwd": cwd}
        )
        self.tabs.append({"tab_id": tab_id, "workspace_id": wid, "label": str(n)})
        self.panes.append({"pane_id": pane_id, "workspace_id": wid, "tab_id": tab_id, "cwd": cwd})
        return self._ok(
            argv,
            {
                "type": "workspace_created",
                "workspace": {"workspace_id": wid},
                "tab": {"tab_id": tab_id},
                "root_pane": {"pane_id": pane_id, "cwd": cwd},
            },
        )

    def _workspace_rename(self, argv: list[str], i: int) -> subprocess.CompletedProcess:
        workspace = self._workspace(argv[i + 2])
        workspace["label"] = " ".join(argv[i + 3 :])
        return self._ok(argv, {"type": "workspace_info", "workspace": dict(workspace)})

    def _workspace_report_metadata(self, argv: list[str], i: int) -> subprocess.CompletedProcess:
        workspace = self._workspace(argv[i + 2])
        name, value = self._flag(argv, "--token").split("=", 1)
        workspace.setdefault("tokens", {})[name] = value
        return self._ok(argv, {"type": "ok"})

    def _tab_list(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        wid = argv[-1]
        tabs = [dict(t) for t in self.tabs if t["workspace_id"] == wid]
        return self._ok(argv, {"tabs": tabs, "type": "tab_list"})

    def _tab_create(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        wid = self._flag(argv, "--workspace")
        n = len([t for t in self.tabs if t["workspace_id"] == wid]) + 1
        tab_id, pane_id = f"{wid}:t{n}", f"{wid}:p{n}"
        cwd = self._flag(argv, "--cwd")
        self.tabs.append(
            {"tab_id": tab_id, "workspace_id": wid, "label": self._flag(argv, "--label")}
        )
        self.panes.append({"pane_id": pane_id, "workspace_id": wid, "tab_id": tab_id, "cwd": cwd})
        return self._ok(
            argv,
            {
                "type": "tab_created",
                "tab": {"tab_id": tab_id},
                "root_pane": {"pane_id": pane_id, "cwd": cwd},
            },
        )

    def _tab_rename(self, argv: list[str], i: int) -> subprocess.CompletedProcess:
        tab = next(t for t in self.tabs if t["tab_id"] == argv[i + 2])
        tab["label"] = argv[i + 3]
        return self._ok(argv, {"type": "tab_info", "tab": dict(tab)})

    def _tab_close(self, argv: list[str], i: int) -> subprocess.CompletedProcess:
        tab_id = argv[i + 2]
        if not any(t["tab_id"] == tab_id for t in self.tabs):
            return self._err(argv, {"error": {"code": "tab_not_found"}})
        self.closed_tabs.append(tab_id)
        self.tabs = [t for t in self.tabs if t["tab_id"] != tab_id]
        self.panes = [p for p in self.panes if p["tab_id"] != tab_id]
        return self._ok(argv, {"type": "ok"})

    def _pane_list(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        if "--workspace" in argv:
            wid = self._flag(argv, "--workspace")
            panes = [dict(p) for p in self.panes if p["workspace_id"] == wid]
        else:
            panes = [dict(p) for p in self.panes]
        return self._ok(argv, {"panes": panes, "type": "pane_list"})

    def _pane_report_metadata(self, argv: list[str], i: int) -> subprocess.CompletedProcess:
        pane = next(p for p in self.panes if p["pane_id"] == argv[i + 2])
        name, value = self._flag(argv, "--token").split("=", 1)
        pane.setdefault("tokens", {})[name] = value
        return self._ok(argv, {"type": "ok"})

    def _pane_process_info(self, argv: list[str], _i: int) -> subprocess.CompletedProcess:
        pane = self._flag(argv, "--pane")
        shell_pid = 500
        pid = 900 if pane in self.active else shell_pid
        return self._ok(
            argv,
            {
                "type": "pane_process_info",
                "process_info": {
                    "shell_pid": shell_pid,
                    "foreground_processes": [{"pid": pid, "argv": ["must", "not", "be", "used"]}],
                },
            },
        )

    def _pane_run(self, argv: list[str], i: int) -> subprocess.CompletedProcess:
        self.active.add(argv[i + 2])
        return self._ok(argv, {"type": "ok"})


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
    assert all(item["layout"] == "family-tab" for item in result["observers"])
    assert len(fake.workspaces) == 2 and len(fake.tabs) == 2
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
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 1
    assert len([call for call in fake.calls if "run" in call]) == 1


def test_finished_observer_syncs_again_in_same_workspace(tmp_path: Path) -> None:
    fake = FakeHerdr()
    observation = _observation(tmp_path)
    sync_observers([observation], [], deps=fake.deps(), command_prefix=("devxkit",))
    fake.active.clear()
    result = sync_observers([observation], [], deps=fake.deps(), command_prefix=("devxkit",))
    assert result["observers"][0]["action"] == "synced"
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 1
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
    sources = {
        name: Path(f"src/devxkit/herdr/{name}.py").read_text(encoding="utf-8")
        for name in ("observe", "layout")
    }
    for forbidden in (
        "os.kill",
        "subprocess",
        '"pane", "close"',
        '"workspace", "close"',
        '"tab", "close"',
        '"agent", "start"',
        '"pane", "split"',
        '"pane", "move"',
        '"pane", "swap"',
        '"workspace", "rename"',
        '"tab", "focus"',
        '"workspace", "focus"',
        "send-",
    ):
        for name, source in sources.items():
            assert forbidden not in source, (name, forbidden)


def test_default_observer_lifetime_is_one_hour(tmp_path: Path) -> None:
    fake = FakeHerdr()
    sync_observers([_observation(tmp_path)], [], deps=fake.deps(), command_prefix=("devxkit",))
    runs = [call for call in fake.calls if "run" in call]
    assert len(runs) == 1
    assert "--timeout 3600" in runs[0][-1]
