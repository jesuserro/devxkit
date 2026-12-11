"""Deterministic contracts for ``devxkit agent status`` / ``devxkit agent tail``.

Ported from Dotfiles v1.0.73 ``tests/python/test_agent_observability.py``
(blob ``7f0104f0f8``): synthetic /proc and logs. CLI cases run through
``python -m devxkit.main agent ...`` so the passthrough is what is tested.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from devxkit.agent import observability as obs

MODULE_PATH = Path(str(obs.__file__))

BTIME = 1_000_000
TCK = 100
SID_A = "0199aaaa-1111-7222-8333-444455556666"
SID_B = "0199bbbb-1111-7222-8333-444455556666"
SID_C = "0199cccc-1111-7222-8333-444455556666"
SECRET = "sk-" + "A" * 30


class Fx:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.proc = tmp / "proc"
        self.proc.mkdir()
        (self.proc / "stat").write_text(f"cpu 0\nbtime {BTIME}\n")
        self.home = tmp / "codex"
        self.root = self.home / "sessions"
        self.root.mkdir(parents=True)

    def repo(self, name: str, worktree: bool = False) -> Path:
        d = self.tmp / name
        d.mkdir()
        if worktree:
            real = self.tmp / (name + ".gitdir")
            real.mkdir()
            (d / ".git").write_text(f"gitdir: {real}\n")
        else:
            (d / ".git").mkdir()
            (d / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        return d

    def process(self, pid, exe, cwd, start=500, state="S", argv=(), fds=()) -> None:
        p = self.proc / str(pid)
        p.mkdir()
        (p / "stat").write_text(f"{pid} (x y) {state} " + " ".join(["0"] * 18) + f" {start} 0\n")
        os.symlink(exe, p / "exe")
        os.symlink(str(cwd), p / "cwd")
        (p / "cmdline").write_bytes(b"\0".join(a.encode() for a in (exe, *argv)) + b"\0")
        (p / "fd").mkdir()
        for i, target in enumerate(fds):
            os.symlink(str(target), p / "fd" / str(3 + i))

    def session(
        self,
        sid,
        cwd,
        records,
        day="2026/11/27",
        stamp="19-00-00",
        partial: bytes = b"",
    ) -> Path:
        d = self.root / day
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"rollout-2026-11-27T{stamp}-{sid}.jsonl"
        meta = {
            "type": "session_meta",
            "payload": {
                "id": sid,
                "cwd": str(cwd),
                "timestamp": "2026-11-27T19:00:00Z",
            },
        }
        lines = [meta, *records]
        path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in lines) + partial)
        return path


def msg(text, role="assistant", phase="final_answer"):
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": role,
            "phase": phase,
            "content": [{"type": "output_text", "text": text}],
        },
    }


@pytest.fixture()
def fx(tmp_path):
    return Fx(tmp_path)


def run_cli(fx: Fx, *argv, cwd=None):
    env = {k: v for k, v in os.environ.items() if k not in ("CODEX_HOME",)}
    return subprocess.run(
        [sys.executable, "-B", "-m", "devxkit.main", "agent", *argv],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        cwd=cwd or fx.tmp,
        env=env,
        timeout=20,
    )


def tail(fx, *extra, cwd):
    return run_cli(
        fx,
        "tail",
        "codex",
        "--proc-root",
        str(fx.proc),
        "--codex-home",
        str(fx.home),
        "--cwd",
        str(cwd),
        *extra,
    )


# ---------------------------------------------------------------- status


def test_status_discovers_agents_without_wrapper_false_positives(fx):
    repo = fx.repo("proj")
    fx.process(100, "/nix/store/x/bin/codex", repo, argv=("app-server",))
    fx.process(101, "/nix/store/x/bin/.claude-wrapped", repo, argv=("-p", "SECRETPROMPT"))
    fx.process(102, "/home/u/.local/bin/cursor-agent", repo)
    fx.process(103, "/nix/store/x/bin/opencode", repo)
    fx.process(110, "/usr/bin/zsh", repo, argv=("-c", "codex exec claude opencode"))
    fx.process(111, "/usr/bin/timeout", repo, argv=("5", "claude"))
    fx.process(112, "/usr/bin/node", repo, argv=("/x/cursor-agent/versions/1/index.js",))
    fx.process(113, "/usr/bin/node", repo, argv=("/x/other.js", "codex"))
    fx.process(114, "/nix/store/x/bin/codex", repo, state="Z")
    data = obs.build_status(obs.ProcFS(str(fx.proc)), now=BTIME + 5 + 3600)
    got = {a["pid"]: a for a in data["agents"]}
    assert set(got) == {100, 101, 102, 103, 112}
    assert got[100]["agent"] == "codex" and got[100]["mode"] == "app-server"
    assert got[101]["agent"] == "claude" and got[101]["mode"] == "print"
    assert got[112]["agent"] == "cursor-agent"
    assert got[100]["identity"] == "100:500" and got[100]["state"] == "RUNNING"
    assert got[100]["duration_seconds"] == 3600.0
    assert got[100]["project"] == "proj" and got[100]["worktree"] is False
    blob = json.dumps(data)
    assert "SECRETPROMPT" not in blob and "codex exec" not in blob


def test_status_state_never_infers_waiting_and_unknown_for_stopped(fx):
    repo = fx.repo("proj")
    fx.process(1, "/bin/codex", repo, state="T")
    fx.process(2, "/bin/codex", repo, state="D")
    states = {a["pid"]: a["state"] for a in obs.build_status(obs.ProcFS(str(fx.proc)), 0)["agents"]}
    assert states == {1: "UNKNOWN", 2: "RUNNING"}


def test_status_only_current_user(fx):
    repo = fx.repo("proj")
    fx.process(5, "/bin/codex", repo)
    assert obs.discover(obs.ProcFS(str(fx.proc), uid=os.getuid() + 1)) == []


def test_status_malformed_stat_race_and_worktree(fx):
    wt = fx.repo("wt", worktree=True)
    fx.process(7, "/bin/claude", wt)
    fx.process(8, "/bin/claude", wt)
    (fx.proc / "8" / "stat").write_text("garbage")  # raced / malformed -> skipped, no crash
    fx.process(9, "/bin/claude", fx.tmp / "gone")  # cwd vanished
    data = obs.build_status(obs.ProcFS(str(fx.proc)), 0)
    by = {a["pid"]: a for a in data["agents"]}
    assert set(by) == {7, 9}
    assert by[7]["worktree"] is True and by[9]["project"] is None


def test_status_pid_reuse_gives_distinct_identity(fx):
    repo = fx.repo("proj")
    fx.process(50, "/bin/codex", repo, start=100)
    a = obs.discover(obs.ProcFS(str(fx.proc)))[0].identity
    import shutil

    shutil.rmtree(fx.proc / "50")
    fx.process(50, "/bin/codex", repo, start=900)
    b = obs.discover(obs.ProcFS(str(fx.proc)))[0].identity
    assert a != b


def test_status_cli_json_and_text_noninteractive(fx):
    repo = fx.repo("proj")
    fx.process(100, "/bin/codex", repo)
    r = run_cli(fx, "status", "--json", "--proc-root", str(fx.proc), "--now", str(BTIME + 10))
    assert r.returncode == 0
    assert json.loads(r.stdout)["agents"][0]["identity"] == "100:500"
    r = run_cli(fx, "status", "--proc-root", str(fx.proc))
    assert r.returncode == 0 and "RUNNING" in r.stdout and "no exit codes are inferred" in r.stdout
    (fx.tmp / "empty").mkdir()
    assert run_cli(fx, "status", "--proc-root", str(fx.tmp / "empty")).stdout.startswith("No agent")


def test_status_without_process_table_is_explicitly_unavailable(fx):
    # DevXKit deviation: a missing /proc (non-Linux) is not reported as "no agents".
    missing = str(fx.tmp / "no-proc")
    text = run_cli(fx, "status", "--proc-root", missing)
    assert text.returncode == obs.EXIT_UNRESOLVED
    assert text.stdout == ""
    assert "process inspection unavailable" in text.stderr
    data = run_cli(fx, "status", "--json", "--proc-root", missing)
    assert data.returncode == obs.EXIT_UNRESOLVED
    assert json.loads(data.stdout)["process_inspection"] == "unavailable"
    assert (
        json.loads(run_cli(fx, "status", "--json", "--proc-root", str(fx.proc)).stdout)[
            "process_inspection"
        ]
        == "available"
    )


def test_status_json_includes_provenance_contract(fx):
    repo = fx.repo("proj")
    fx.process(100, "/bin/codex", repo)
    r = run_cli(fx, "status", "--json", "--proc-root", str(fx.proc), "--now", str(BTIME + 10))
    assert r.returncode == 0
    data = json.loads(r.stdout)
    assert data["provenance"]["source"] == str(fx.proc)
    assert "pid+starttime_ticks" in data["provenance"]["identity_method"]
    assert "no env/secret inspection" in data["provenance"]["classification"]


def test_status_diagnose_actionable_when_no_agents(fx):
    (fx.tmp / "empty").mkdir()
    r = run_cli(fx, "status", "--proc-root", str(fx.tmp / "empty"), "--diagnose")
    assert r.returncode == 0
    assert "No agent processes found" in r.stdout
    assert "process table is readable but no" in r.stdout
    assert "--latest --follow-log" not in r.stdout


def test_status_diagnose_actionable_when_proc_unavailable(fx):
    missing = str(fx.tmp / "no-proc")
    r = run_cli(fx, "status", "--proc-root", missing, "--diagnose")
    assert r.returncode == obs.EXIT_UNRESOLVED
    assert "process inspection unavailable" in r.stderr
    assert "Diagnosis:" in r.stderr


# ---------------------------------------------------------------- tail


def test_latest_historical_project_scoped_no_follow_and_exclusions(fx):
    a, b = fx.fx_a, fx.fx_b = fx.repo("a"), fx.repo("b")
    records = [
        msg("hello from assistant"),
        msg("DEVELOPER SECRET PROMPT", role="developer"),
        msg("USER PROMPT TEXT", role="user"),
        {
            "type": "response_item",
            "payload": {"type": "reasoning", "summary": "REASONING"},
        },
        {
            "type": "response_item",
            "payload": {"type": "custom_tool_call", "input": "TOOLINPUT"},
        },
        {"type": "event_msg", "payload": {"type": "token_count", "info": "CREDS"}},
        msg(f"token {SECRET} end\x1b[31mred\x1b[0m"),
        {
            "type": "event_msg",
            "payload": {"type": "task_complete", "last_agent_message": "LASTMSG"},
        },
    ]
    p = fx.session(SID_A, a, records)
    os.utime(p, ns=(2_000_000_000, 2_000_000_000))
    fx.session(SID_B, b, [msg("other project")], stamp="20-00-00")
    r = tail(fx, "--latest", cwd=a)
    assert r.returncode == 0, r.stderr
    assert "hello from assistant" in r.stdout and "endred" in r.stdout
    for bad in (
        "SECRET PROMPT",
        "USER PROMPT",
        "REASONING",
        "TOOLINPUT",
        "CREDS",
        "LASTMSG",
        SECRET,
        "other project",
        "\x1b",
    ):
        assert bad not in r.stdout
    assert "[REDACTED]" in r.stdout
    assert "historical" in r.stderr and "not following" in r.stderr
    assert "explicit task_complete" in r.stderr
    assert "exit code" not in r.stdout.lower()


def test_latest_matches_subdir_and_fails_closed_on_other_project(fx):
    a = fx.repo("a")
    sub = a / "sub"
    sub.mkdir()
    fx.session(SID_A, a, [msg("in a")])
    assert "in a" in tail(fx, "--latest", "--no-follow", cwd=sub).stdout
    other = fx.repo("c")
    r = tail(fx, "--latest", cwd=other)
    assert r.returncode == obs.EXIT_UNRESOLVED and r.stdout == ""


def test_latest_ambiguous_identical_timestamps_fails_closed(fx):
    a = fx.repo("a")
    p1 = fx.session(SID_A, a, [msg("one")], stamp="19-00-00")
    p2 = fx.session(SID_B, a, [msg("two")], stamp="19-00-01")
    for p in (p1, p2):
        os.utime(p, ns=(5_000_000_000, 5_000_000_000))
    r = tail(fx, "--latest", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "ambiguous" in r.stderr and r.stdout == ""


def test_default_requires_unique_live_bound_session(fx):
    a = fx.repo("a")
    s1 = fx.session(SID_A, a, [msg("one")])
    s2 = fx.session(SID_B, a, [msg("two")], stamp="19-00-01")
    r = tail(fx, "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "no live Codex session" in r.stderr
    fx.process(10, "/bin/codex", a, fds=[s1])
    r = tail(fx, "--no-follow", cwd=a)
    assert r.returncode == 0 and "one" in r.stdout and "live 10:500" in r.stderr
    fx.process(11, "/bin/codex", a, fds=[s2])
    r = tail(fx, "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "multiple active" in r.stderr and r.stdout == ""


def test_pid_without_fd_evidence_is_refused(fx):
    a = fx.repo("a")
    fx.session(SID_A, a, [msg("secret-session")])
    fx.process(10, "/bin/codex", a)  # same cwd but no proof of binding
    r = tail(fx, "--pid", "10", "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "cannot prove" in r.stderr and r.stdout == ""
    r = tail(fx, "--pid", "999", "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "not a live Codex" in r.stderr


def test_pid_start_ticks_refuses_recycled_identity(fx):
    repo = fx.repo("recycled")
    path = fx.session(SID_A, repo, [msg("private session text")])
    fx.process(123, "/usr/bin/codex", repo, start=500, fds=[path])
    r = tail(fx, "--pid", "123", "--start-ticks", "501", cwd=repo)
    assert r.returncode == obs.EXIT_UNRESOLVED and r.stdout == ""
    assert "123:501 is not a live Codex process" in r.stderr


def test_pid_with_two_open_sessions_is_ambiguous(fx):
    a = fx.repo("a")
    s1 = fx.session(SID_A, a, [msg("one")])
    s2 = fx.session(SID_B, a, [msg("two")], stamp="19-00-01")
    fx.process(10, "/bin/codex", a, fds=[s1, s2])
    r = tail(fx, "--pid", "10", "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "ambiguous" in r.stderr


def test_pid_with_exact_fd_evidence_wins_over_other_projects_cwd(fx):
    a, b = fx.repo("a"), fx.repo("b")
    s = fx.session(SID_A, a, [msg("bound")])
    fx.session(SID_B, b, [msg("wrong")], stamp="19-00-01")
    fx.process(10, "/bin/codex", b, fds=[s])
    r = tail(fx, "--pid", "10", "--no-follow", cwd=b)
    assert r.returncode == 0 and "bound" in r.stdout and "wrong" not in r.stdout


def test_session_id_exact_prefix_and_ambiguity(fx):
    a = fx.repo("a")
    fx.session(SID_A, a, [msg("one")])
    fx.session("0199aaaa-9999-7222-8333-444455556666", a, [msg("two")], stamp="19-00-01")
    assert "one" in tail(fx, "--session", SID_A, "--no-follow", cwd=a).stdout
    r = tail(fx, "--session", "0199aaaa", "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "ambiguous" in r.stderr
    assert tail(fx, "--session", "nope", "--no-follow", cwd=a).returncode == obs.EXIT_UNRESOLVED


def test_malformed_partial_oversized_and_mismatched_files(fx):
    a = fx.repo("a")
    big = {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "x" * (obs.MAX_LINE + 10)}],
        },
    }
    path = fx.session(
        SID_A,
        a,
        [msg("good1"), big, msg("good2")],
        partial=b'{"type":"response_item","payload":{"type":"mess',
    )
    path.write_bytes(path.read_bytes().replace(b"\n", b"\nnot json at all\n", 1))
    # filename/metadata mismatch is ignored entirely
    bad = fx.root / "2026/11/27" / f"rollout-2026-11-27T10-00-00-{SID_C}.jsonl"
    bad.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": SID_B, "cwd": str(a)}}) + "\n"
    )
    r = tail(fx, "--latest", "--no-follow", cwd=a)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["good1", "good2"]
    assert SID_C not in r.stderr


def test_lines_limit_and_validation(fx):
    a = fx.repo("a")
    fx.session(SID_A, a, [msg("\n".join(f"l{i}" for i in range(50)))])
    r = tail(fx, "--latest", "--no-follow", "--lines", "3", cwd=a)
    assert r.stdout.splitlines() == ["l47", "l48", "l49"]
    assert tail(fx, "--latest", "--lines", "0", cwd=a).returncode == obs.EXIT_USAGE
    assert tail(fx, "--latest", "--pid", "1", cwd=a).returncode == obs.EXIT_USAGE
    assert run_cli(fx, "tail", "cursor", "--latest").returncode == obs.EXIT_USAGE


def test_symlinks_outside_root_never_read(fx):
    a = fx.repo("a")
    outside = fx.tmp / "outside.jsonl"
    outside.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": SID_A, "cwd": str(a)}})
        + "\n"
        + json.dumps(msg("LEAK"))
        + "\n"
    )
    day = fx.root / "2026/11/27"
    day.mkdir(parents=True)
    os.symlink(outside, day / f"rollout-2026-11-27T19-00-00-{SID_A}.jsonl")
    ext = fx.tmp / "extdir"
    (ext / "11" / "27").mkdir(parents=True)
    (ext / "11" / "27" / f"rollout-x-{SID_B}.jsonl").write_text("{}\n")
    os.symlink(ext, fx.root / "2027")
    r = tail(fx, "--latest", "--no-follow", cwd=a)
    assert r.returncode == obs.EXIT_UNRESOLVED and "LEAK" not in r.stdout + r.stderr


def test_follow_reads_partial_lines_and_stops_on_process_exit(fx):
    a = fx.repo("a")
    s = fx.session(SID_A, a, [msg("history")])
    fx.process(10, "/bin/codex", a, fds=[s])
    args = obs.build_parser().parse_args(["tail", "codex", "--timeout", "30"])
    sess = obs.scan_sessions(fx.root)[0]
    procfs = obs.ProcFS(str(fx.proc))
    live = obs.discover(procfs)[0]
    fd = obs.safe_open(os.path.realpath(fx.root), str(s))
    ino, offset = os.fstat(fd).st_ino, os.fstat(fd).st_size
    steps = iter(range(10))

    def sleep(_):
        i = next(steps)
        if i == 0:  # partial line, completed on a later poll
            with open(s, "ab") as fh:
                fh.write(json.dumps(msg("later one")).encode()[:20])
        elif i == 1:
            with open(s, "ab") as fh:
                fh.write(json.dumps(msg("later one")).encode()[20:] + b"\n")
                fh.write(json.dumps(msg("tool", role="developer")).encode() + b"\n")
                fh.write(
                    json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}).encode()
                    + b"\n"
                )
        elif i == 2:  # PID reused by another process: same pid, new starttime
            import shutil

            shutil.rmtree(fx.proc / "10")
            fx.process(10, "/bin/codex", a, start=999)

    import io
    from contextlib import redirect_stderr, redirect_stdout

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = obs.follow(fd, sess, live, ino, offset, procfs, args, sleep=sleep)
    assert rc == 0
    assert out.getvalue().splitlines() == ["later one"]
    assert "explicit task_complete" in err.getvalue()
    assert "no longer present" in err.getvalue() and "unknown" in err.getvalue()


def test_follow_timeout_and_rotation(fx):
    a = fx.repo("a")
    s = fx.session(SID_A, a, [msg("history")])
    fx.process(10, "/bin/codex", a, fds=[s])
    args = obs.build_parser().parse_args(["tail", "codex", "--timeout", "1"])
    sess = obs.scan_sessions(fx.root)[0]
    procfs = obs.ProcFS(str(fx.proc))
    live = obs.discover(procfs)[0]
    fd = obs.safe_open(os.path.realpath(fx.root), str(s))
    ino, offset = os.fstat(fd).st_ino, os.fstat(fd).st_size
    t = [0.0]

    def sleep(_d):
        t[0] += 0.6

    assert (
        obs.follow(fd, sess, live, ino, offset, procfs, args, sleep=sleep, clock=lambda: t[0])
        == obs.EXIT_TIMEOUT
    )
    # rotation: replaced file (new inode) stops without re-binding
    os.replace(fx.session(SID_B, a, [msg("new")], stamp="19-00-09"), s)
    assert (
        obs.follow(fd, sess, live, ino, offset, procfs, args, sleep=sleep, clock=lambda: 0.0)
        == obs.EXIT_UNRESOLVED
    )


def test_noninteractive_and_no_signal_primitives():
    src = MODULE_PATH.read_text()
    for forbidden in (
        "os.kill",
        "signal.",
        "subprocess",
        "input(",
        "sys.stdin",
        "/environ",
    ):
        assert forbidden not in src, forbidden
    assert "CODEX_HOME" in src  # only the documented native selector


# ------------------------------------------------------------ --follow-log

SID_REAL = "019a1c2e-7b3f-7d4a-9e21-5c8f0a6b2d34"
COMPLETE = json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}).encode()


def _follow_setup(fx, records=(), timeout="30", extra=()):
    a = fx.repo("a")
    s = fx.session(SID_REAL, a, [msg("history"), *records])
    args = obs.build_parser().parse_args(
        [
            "tail",
            "codex",
            "--session",
            SID_REAL,
            "--follow-log",
            "--timeout",
            timeout,
            *extra,
        ]
    )
    sess = obs.scan_sessions(fx.root)[0]
    fd = obs.safe_open(os.path.realpath(fx.root), str(s))
    st = os.fstat(fd)
    return s, args, sess, fd, st.st_ino, st.st_size


def _run_follow(
    fx,
    s,  # noqa: ARG001 - mirrors the _follow_setup tuple
    args,
    sess,
    fd,
    ino,
    off,
    sleep,
    clock=None,
):
    import io
    from contextlib import redirect_stderr, redirect_stdout

    out, err = io.StringIO(), io.StringIO()
    kw = {"clock": clock} if clock else {}
    with redirect_stdout(out), redirect_stderr(err):
        rc = obs.follow(
            fd,
            sess,
            None,
            ino,
            off,
            obs.ProcFS(str(fx.proc)),
            args,
            sleep=sleep,
            stop_on_complete=True,
            **kw,
        )
    return rc, out.getvalue(), err.getvalue()


def test_follow_log_validation(fx):
    a = fx.repo("a")
    fx.session(SID_REAL, a, [msg("h")])
    for extra in (
        ["--pid", "1"],
        [],
        ["--latest", "--no-follow"],
        ["--latest", "--timeout", "0"],
        ["--latest", "--timeout", "99999"],
    ):
        r = tail(fx, "--follow-log", *extra, cwd=a)
        assert r.returncode == obs.EXIT_USAGE, extra


def test_follow_log_appends_until_new_task_complete_ignoring_history(fx):
    # history already ends with task_complete: must not stop the follow
    s, args, sess, fd, ino, off = _follow_setup(
        fx, [{"type": "event_msg", "payload": {"type": "task_complete"}}]
    )
    steps = iter(range(10))

    def sleep(_):
        i = next(steps)
        if i == 1:
            with open(s, "ab") as fh:
                fh.write(json.dumps(msg("live one")).encode() + b"\n" + COMPLETE + b"\n")

    rc, out, err = _run_follow(fx, s, args, sess, fd, ino, off, sleep)
    assert rc == 0 and out.splitlines() == ["live one"]
    assert "no process" not in err and "not a success claim" in err
    assert next(steps) >= 2  # waited for the append, did not stop on history


def test_follow_log_timeout_bounded_under_continuous_writes(fx):
    s, args, sess, fd, ino, off = _follow_setup(fx, timeout="1")
    t = [0.0]

    def sleep(_):
        t[0] += 0.4
        with open(s, "ab") as fh:
            fh.write(json.dumps(msg(f"x{t[0]}")).encode() + b"\n")

    rc, _out, _ = _run_follow(fx, s, args, sess, fd, ino, off, sleep, clock=lambda: t[0])
    assert rc == obs.EXIT_TIMEOUT


def test_follow_log_rotation_truncation_and_oversized_tail(fx):
    s, args, sess, fd, ino, off = _follow_setup(fx)
    os.replace(fx.session(SID_B, fx.repo("b"), [msg("new")], stamp="19-00-09"), s)
    rc, *_ = _run_follow(fx, s, args, sess, fd, ino, off, lambda _: None)
    assert rc == obs.EXIT_UNRESOLVED

    fx2 = Fx(fx.tmp / "second") if (fx.tmp / "second").mkdir() is None else None
    s, args, sess, fd, ino, off = _follow_setup(fx2)
    s.write_bytes(b"")  # same inode, shorter
    rc, *_ = _run_follow(fx2, s, args, sess, fd, ino, off, lambda _: None)
    assert rc == obs.EXIT_UNRESOLVED

    fx3 = Fx(fx.tmp / "third") if (fx.tmp / "third").mkdir() is None else None
    s, args, sess, fd, ino, off = _follow_setup(fx3)
    big_tail = json.dumps(msg("SMUGGLED")).encode()
    # oversized record whose later chunk contains a valid-looking assistant JSON
    oversized = b'{"pad":"' + b"A" * (obs.MAX_LINE + 10) + b'",' + big_tail[1:]
    steps = iter(range(10))

    def sleep(_):
        i = next(steps)
        if i == 0:
            with open(s, "ab") as fh:
                fh.write(oversized[: obs.MAX_LINE + 20])  # no newline yet
        elif i == 1:
            with open(s, "ab") as fh:
                fh.write(
                    oversized[obs.MAX_LINE + 20 :]
                    + b"\n"
                    + json.dumps(msg("after")).encode()
                    + b"\n"
                    + COMPLETE
                    + b"\n"
                )

    rc, out, _err = _run_follow(fx3, s, args, sess, fd, ino, off, sleep)
    assert rc == 0 and out.splitlines() == ["after"] and "SMUGGLED" not in out


def test_follow_log_end_to_end_cli_and_latest_semantics_unchanged(fx):
    import select

    a = fx.repo("a")
    s = fx.session(SID_REAL, a, [msg("history")])
    r = tail(fx, "--latest", cwd=a)
    assert r.returncode == 0 and "history" in r.stdout and "not following" in r.stderr

    # Synchronize on the actual flushed history, not a sleep that races startup.
    command = [
        sys.executable,
        "-B",
        "-m",
        "devxkit.main",
        "agent",
        "tail",
        "codex",
        "--proc-root",
        str(fx.proc),
        "--codex-home",
        str(fx.home),
        "--cwd",
        str(a),
        "--session",
        SID_REAL,
        "--follow-log",
        "--timeout",
        "10",
    ]
    env = {k: v for k, v in os.environ.items() if k != "CODEX_HOME"}
    with subprocess.Popen(
        command,
        cwd=a,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            assert proc.stdout is not None
            assert select.select([proc.stdout], [], [], 15)[0], "initial history not emitted"
            assert proc.stdout.readline().rstrip() == "history"
            with s.open("ab") as fh:
                fh.write(json.dumps(msg("appended")).encode() + b"\n" + COMPLETE + b"\n")
            out, err = proc.communicate(timeout=15)
            assert proc.returncode == 0 and out.splitlines() == ["appended"]
            assert "pid" not in err.lower().replace("process identity", "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


def test_binding_requires_same_inode_and_dev(fx):
    a = fx.repo("a")
    s = fx.session(SID_REAL, a, [msg("h")])
    other = fx.tmp / "other.jsonl"
    other.write_text("x")
    fx.process(10, "/bin/codex", a, fds=[s])
    sess = obs.scan_sessions(fx.root)
    procfs = obs.ProcFS(str(fx.proc))
    obs.attach_live(sess, procfs, os.path.realpath(fx.root))
    assert len(sess[0].live) == 1
    sess[0].ino += 1  # path matches but inode differs: no binding
    sess[0].live.clear()
    obs.attach_live(sess, procfs, os.path.realpath(fx.root))
    assert sess[0].live == []


# ---------------------------------------------------------------- claude

CSID = "11111111-2222-3333-4444-555555555555"


def _claude(tmp_path, cwd, sid=CSID, records=None):
    import re as _re

    d = tmp_path / "ch" / "projects" / _re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    d.mkdir(parents=True, exist_ok=True)
    recs = records or [
        {
            "type": "user",
            "isSidechain": False,
            "cwd": str(cwd),
            "sessionId": sid,
            "message": {"role": "user", "content": "SECRET-USER"},
        },
        {
            "type": "assistant",
            "isSidechain": False,
            "cwd": str(cwd),
            "sessionId": sid,
            "message": {
                "role": "assistant",
                "model": "m",
                "content": [
                    {"type": "thinking", "thinking": "THINK"},
                    {"type": "text", "text": "hello\nworld"},
                    {"type": "tool_use", "input": {"x": "TOOLDATA"}},
                ],
            },
        },
        {
            "type": "assistant",
            "isSidechain": True,
            "cwd": str(cwd),
            "sessionId": sid,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "SIDE"}],
            },
        },
    ]
    (d / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    return tmp_path / "ch"


def _ctail(fx, home, cwd, *extra):
    return run_cli(fx, "tail", "claude", "--claude-home", str(home), "--cwd", str(cwd), *extra)


def test_claude_historical_visible_text_only(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    home = _claude(fx.tmp, cwd)
    r = _ctail(fx, home, cwd, "--latest")
    assert r.returncode == 0 and r.stdout.splitlines() == ["hello", "world"]
    for bad in ("SECRET-USER", "THINK", "TOOLDATA", "SIDE"):
        assert bad not in r.stdout + r.stderr
    assert _ctail(fx, home, cwd, "--session", CSID).stdout.splitlines() == [
        "hello",
        "world",
    ]


def test_claude_fails_closed(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    other = fx.tmp / "other"
    other.mkdir()
    home = _claude(fx.tmp, cwd)
    assert _ctail(fx, home, other, "--latest").returncode == obs.EXIT_UNRESOLVED
    assert _ctail(fx, home, cwd, "--latest", "--follow-log").returncode == obs.EXIT_USAGE
    assert _ctail(fx, home, cwd, "--latest", "--pid", "1").returncode == obs.EXIT_USAGE
    assert _ctail(fx, home, cwd).returncode == obs.EXIT_USAGE
    assert _ctail(fx, home, cwd, "--session", CSID[:8]).returncode == obs.EXIT_USAGE
    # recorded cwd/sessionId disagreeing with path -> ignored
    bad = _claude(
        fx.tmp,
        cwd,
        records=[
            {
                "type": "assistant",
                "isSidechain": False,
                "cwd": "/elsewhere",
                "sessionId": CSID,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "X"}],
                },
            }
        ],
    )
    r = _ctail(fx, bad, cwd, "--latest")
    assert r.returncode == obs.EXIT_UNRESOLVED and "X" not in r.stdout


def test_claude_record_level_filter_and_explicit_session(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    recs = [
        {
            "type": "assistant",
            "isSidechain": False,
            "cwd": str(cwd),
            "sessionId": CSID,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "OK"}],
            },
        },
        {
            "type": "assistant",
            "isSidechain": False,
            "cwd": "/other",
            "sessionId": CSID,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "WRONGCWD"}],
            },
        },
        {
            "type": "assistant",
            "isSidechain": False,
            "cwd": str(cwd),
            "sessionId": "x",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "WRONGSID"}],
            },
        },
    ]
    home = _claude(fx.tmp, cwd, records=recs)
    r = _ctail(fx, home, cwd, "--session", CSID)
    assert r.stdout.splitlines() == ["OK"]


def test_claude_scan_bound_fails_closed(fx, monkeypatch):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    home = _claude(fx.tmp, cwd)
    monkeypatch.setattr(obs, "MAX_SESSION_FILES", 0)
    import argparse

    a = argparse.Namespace(
        pid=None,
        follow_log=False,
        latest=True,
        session=None,
        lines=5,
        cwd=str(cwd),
        claude_home=str(home),
    )
    assert obs.cmd_tail_claude(a) == obs.EXIT_UNRESOLVED


# ------------------------------------------------- claude --follow-log


def _crec(cwd, text, sid=CSID, side=False, kind="assistant"):
    return {
        "type": kind,
        "isSidechain": side,
        "cwd": str(cwd),
        "sessionId": sid,
        "message": {"role": kind, "content": [{"type": "text", "text": text}]},
    }


def _cline(rec):
    return json.dumps(rec).encode() + b"\n"


def _cfollow_setup(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir(exist_ok=True)
    home = _claude(fx.tmp, cwd, records=[_crec(cwd, "history")])
    path = home / "projects" / obs.re.sub(r"[^A-Za-z0-9]", "-", str(cwd)) / f"{CSID}.jsonl"
    return cwd, home, path


def _crun(cwd, home, path, sleep, timeout="30", clock=None, extra=()):  # noqa: ARG001
    import argparse
    import io
    from contextlib import redirect_stderr, redirect_stdout

    args = obs.build_parser().parse_args(
        [
            "tail",
            "claude",
            "--session",
            CSID,
            "--follow-log",
            "--timeout",
            timeout,
            "--cwd",
            str(cwd),
            "--claude-home",
            str(home),
            *extra,
        ]
    )
    assert isinstance(args, argparse.Namespace)
    real_follow = obs.follow
    kw = {"sleep": sleep}
    if clock:
        kw["clock"] = clock

    def patched(*a, **k):
        return real_follow(*a, **{**k, **kw})

    out, err = io.StringIO(), io.StringIO()
    orig = obs.follow
    obs.follow = patched
    try:
        with redirect_stdout(out), redirect_stderr(err):
            rc = obs.cmd_tail_claude(args)
    finally:
        obs.follow = orig
    return rc, out.getvalue(), err.getvalue()


def test_claude_follow_complete_partial_and_filtered_appends(fx):
    cwd, home, path = _cfollow_setup(fx)
    steps = iter(range(20))
    whole = _cline(_crec(cwd, "second"))

    def sleep(_):
        i = next(steps)
        with open(path, "ab") as fh:
            if i == 0:  # complete record + hostile records + half of a record
                fh.write(_cline(_crec(cwd, "first")))
                fh.write(_cline(_crec(cwd, "SIDE", side=True)))
                fh.write(_cline(_crec(cwd, "USERTEXT", kind="user")))
                fh.write(_cline(_crec(cwd, "WRONGSID", sid="x")))
                fh.write(_cline(_crec("/other", "WRONGCWD")))
                fh.write(whole[:15])
            elif i == 1:
                fh.write(whole[15:])
            elif i == 2:
                fh.write(b'{"type":"assistant","message":')  # unterminated, never completes

    t = [0.0]

    def clock():
        return t[0]

    def tick(x):
        t[0] += 1.0
        sleep(x)

    rc, out, err = _crun(cwd, home, path, tick, timeout="6", clock=clock)
    assert rc == obs.EXIT_TIMEOUT
    assert out.splitlines() == ["history", "first", "second"]
    for bad in ("SIDE", "USERTEXT", "WRONGSID", "WRONGCWD"):
        assert bad not in out + err
    assert "no process identity claimed" in err
    assert "success" not in err and "complete" not in err


def test_claude_follow_partial_tail_in_history_is_resumed(fx):
    cwd, home, path = _cfollow_setup(fx)
    whole = _cline(_crec(cwd, "late"))
    with open(path, "ab") as fh:
        fh.write(whole[:20])  # partial line present when follow starts
    t = [0.0]
    steps = iter(range(5))

    def sleep(_):
        t[0] += 1.0
        if next(steps) == 0:
            with open(path, "ab") as fh:
                fh.write(whole[20:])

    rc, out, _ = _crun(cwd, home, path, sleep, timeout="4", clock=lambda: t[0])
    assert rc == obs.EXIT_TIMEOUT and out.splitlines() == ["history", "late"]


def test_claude_follow_redacts_and_never_prints_tools_or_thinking(fx):
    cwd, home, path = _cfollow_setup(fx)
    t = [0.0]
    steps = iter(range(5))
    rec = _crec(cwd, "key ghp_" + "a" * 36 + "\npassword=hunter2x")
    rec["message"]["content"] += [
        {"type": "thinking", "thinking": "THINK"},
        {"type": "tool_use", "input": {"x": "TOOLDATA"}},
        {"type": "tool_result", "content": "TOOLRES"},
    ]

    def sleep(_):
        t[0] += 1.0
        if next(steps) == 0:
            with open(path, "ab") as fh:
                fh.write(_cline(rec))

    rc, out, err = _crun(cwd, home, path, sleep, timeout="3", clock=lambda: t[0])
    assert rc == obs.EXIT_TIMEOUT
    for bad in ("ghp_", "hunter2x", "THINK", "TOOLDATA", "TOOLRES"):
        assert bad not in out + err
    assert "[REDACTED]" in out


def test_claude_follow_timeout_bounded_under_continuous_writes(fx):
    cwd, home, path = _cfollow_setup(fx)
    t = [0.0]

    def sleep(_):
        t[0] += 0.4
        with open(path, "ab") as fh:
            fh.write(_cline(_crec(cwd, f"x{t[0]}")))

    rc, _out, err = _crun(cwd, home, path, sleep, timeout="1", clock=lambda: t[0])
    assert rc == obs.EXIT_TIMEOUT and "timeout" in err


def test_claude_follow_rotation_and_truncation_stop(fx):
    cwd, home, path = _cfollow_setup(fx)

    def rotate(_):
        other = path.with_name("moved")
        other.write_bytes(_cline(_crec(cwd, "NEWFILE")))
        os.replace(other, path)

    rc, out, err = _crun(cwd, home, path, rotate)
    assert rc == obs.EXIT_UNRESOLVED and "NEWFILE" not in out and "rotated" in err

    cwd, home, path = _cfollow_setup(fx)
    rc, out, err = _crun(cwd, home, path, lambda _: path.write_bytes(b""))
    assert rc == obs.EXIT_UNRESOLVED and "truncated" in err


def test_claude_follow_oversized_record_skipped_without_leak(fx):
    cwd, home, path = _cfollow_setup(fx)
    smuggled = _cline(_crec(cwd, "SMUGGLED"))
    oversized = b'{"pad":"' + b"A" * (obs.MAX_LINE + 10) + b'",' + smuggled[1:]
    t = [0.0]
    steps = iter(range(10))

    def sleep(_):
        t[0] += 1.0
        i = next(steps)
        with open(path, "ab") as fh:
            if i == 0:
                fh.write(oversized[: obs.MAX_LINE + 20])
            elif i == 1:
                fh.write(oversized[obs.MAX_LINE + 20 :] + _cline(_crec(cwd, "after")))

    rc, out, _ = _crun(cwd, home, path, sleep, timeout="5", clock=lambda: t[0])
    assert rc == obs.EXIT_TIMEOUT and out.splitlines() == ["history", "after"]


def test_claude_follow_argument_and_identity_validation(fx):
    cwd, home, _path = _cfollow_setup(fx)
    base = ("--claude-home", str(home), "--cwd", str(cwd), "--follow-log")

    def go(*extra):
        return run_cli(fx, "tail", "claude", *base, *extra).returncode

    assert go("--latest", "--timeout", "1") == obs.EXIT_USAGE  # explicit session only
    assert go("--timeout", "1") == obs.EXIT_USAGE  # no selector
    assert go("--session", CSID[:8], "--timeout", "1") == obs.EXIT_USAGE  # prefix
    assert (
        go("--session", "ABCDEF01-2222-3333-4444-555555555555", "--timeout", "1") == obs.EXIT_USAGE
    )
    assert go("--session", CSID, "--pid", "1", "--timeout", "1") == obs.EXIT_USAGE
    assert go("--session", CSID, "--no-follow") == obs.EXIT_USAGE
    assert go("--session", CSID, "--timeout", "0") == obs.EXIT_USAGE
    assert go("--session", CSID, "--timeout", "99999") == obs.EXIT_USAGE
    assert go("--session", CSID, "--timeout", "-1") == obs.EXIT_USAGE
    assert go("--session", CSID, "--lines", "0", "--timeout", "1") == obs.EXIT_USAGE
    # exact cwd: a different directory has no project dir -> unresolved, not following
    other = fx.tmp / "other"
    other.mkdir()
    r = run_cli(
        fx,
        "tail",
        "claude",
        "--claude-home",
        str(home),
        "--cwd",
        str(other),
        "--follow-log",
        "--session",
        CSID,
        "--timeout",
        "1",
    )
    assert r.returncode == obs.EXIT_UNRESOLVED and "history" not in r.stdout
    # unknown (valid-format) session -> unresolved
    assert (
        go("--session", "99999999-2222-3333-4444-555555555555", "--timeout", "1")
        == obs.EXIT_UNRESOLVED
    )


def test_claude_follow_refuses_symlink_and_foreign_header(fx):
    cwd, home, path = _cfollow_setup(fx)
    real = path.with_name("real")
    path.rename(real)
    path.symlink_to(real)
    r = run_cli(
        fx, "tail", "claude", "--claude-home", str(home), "--cwd", str(cwd),
        "--follow-log", "--session", CSID, "--timeout", "1",
    )  # fmt: skip
    assert r.returncode == obs.EXIT_UNRESOLVED and "history" not in r.stdout


def test_claude_follow_end_to_end_cli_and_historical_unchanged(fx):
    import select

    cwd, home, path = _cfollow_setup(fx)
    hist = _ctail(fx, home, cwd, "--session", CSID)
    assert hist.returncode == 0 and hist.stdout.splitlines() == ["history"]
    assert "historical" in hist.stderr
    command = [
        sys.executable, "-B", "-m", "devxkit.main", "agent", "tail", "claude",
        "--claude-home", str(home), "--cwd", str(cwd),
        "--session", CSID, "--follow-log", "--timeout", "3",
    ]  # fmt: skip
    with subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            assert proc.stdout is not None
            assert select.select([proc.stdout], [], [], 15)[0], "history not emitted"
            assert proc.stdout.readline().rstrip() == "history"
            with path.open("ab") as fh:
                fh.write(_cline(_crec(cwd, "appended")))
            out, err = proc.communicate(timeout=15)
            assert proc.returncode == obs.EXIT_TIMEOUT and out.splitlines() == ["appended"]
            assert "pid" not in err.lower().replace("process identity", "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


OSID = "ses_abcdefghij1234567890"


def _opencode(tmp_path, cwd, parent=None, sid=OSID):
    import sqlite3

    db = tmp_path / "oc.db"
    c = sqlite3.connect(db)
    c.executescript(
        "CREATE TABLE session(id TEXT, directory TEXT, parent_id TEXT, time_updated INT);"
        "CREATE TABLE message(id TEXT, session_id TEXT, time_created INT, data TEXT);"
        "CREATE TABLE part(id TEXT, message_id TEXT, session_id TEXT, time_created INT, data TEXT);"
    )
    c.execute("INSERT INTO session VALUES(?,?,?,1)", (sid, str(cwd), parent))
    c.execute(
        "INSERT INTO message VALUES('m1',?,1,?)",
        (sid, json.dumps({"role": "assistant"})),
    )
    c.execute("INSERT INTO message VALUES('m2',?,2,?)", (sid, json.dumps({"role": "user"})))
    c.execute(
        "INSERT INTO message VALUES('m3','ses_other00000000',3,?)",
        (json.dumps({"role": "assistant"}),),
    )
    ins = "INSERT INTO part VALUES(?,?,?,?,?)"
    c.execute(ins, ("p1", "m1", sid, 1, json.dumps({"type": "text", "text": "hi\nthere"})))
    c.execute(ins, ("p2", "m1", sid, 2, json.dumps({"type": "tool", "text": "TOOLRESULT"})))
    c.execute(ins, ("p3", "m2", sid, 3, json.dumps({"type": "text", "text": "USERTEXT"})))
    c.execute(ins, ("p4", "m3", sid, 4, json.dumps({"type": "text", "text": "CROSS"})))
    c.commit()
    c.close()
    return db


def _otail(fx, db, cwd, *extra):
    return run_cli(fx, "tail", "opencode", "--opencode-db", str(db), "--cwd", str(cwd), *extra)


def test_opencode_historical_text_only(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode(fx.tmp, cwd)
    for extra in (("--latest",), ("--session", OSID)):
        r = _otail(fx, db, cwd, *extra)
        assert r.returncode == 0 and r.stdout.splitlines() == ["hi", "there"], r.stderr
    for bad in ("TOOLRESULT", "USERTEXT", "CROSS"):
        assert bad not in r.stdout + r.stderr


def test_opencode_fails_closed(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    other = fx.tmp / "other"
    other.mkdir()
    db = _opencode(fx.tmp, cwd)
    assert _otail(fx, db, other, "--latest").returncode == obs.EXIT_UNRESOLVED
    assert _otail(fx, db, cwd, "--latest", "--follow-log").returncode == obs.EXIT_USAGE
    assert _otail(fx, db, cwd, "--latest", "--pid", "1").returncode == obs.EXIT_USAGE
    assert _otail(fx, db, cwd).returncode == obs.EXIT_USAGE
    assert _otail(fx, db, cwd, "--session", "ses_x").returncode == obs.EXIT_USAGE
    assert _otail(fx, fx.tmp / "missing.db", cwd, "--latest").returncode == obs.EXIT_UNRESOLVED


def test_opencode_child_session_excluded(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode(fx.tmp, cwd, parent="ses_parent0000000")
    assert _otail(fx, db, cwd, "--latest").returncode == obs.EXIT_UNRESOLVED
    assert _otail(fx, db, cwd, "--session", OSID).returncode == obs.EXIT_UNRESOLVED


def test_cursor_unsupported(fx):
    assert run_cli(fx, "tail", "cursor", "--latest").returncode == obs.EXIT_USAGE


def test_opencode_latest_distinct_and_tied_timestamps(fx):
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode(fx.tmp, cwd)
    second = "ses_1234567890abcdefghij"
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO session VALUES(?,?,NULL,2)", (second, str(cwd)))
        c.execute(
            "INSERT INTO message VALUES('m4',?,2,?)",
            (second, json.dumps({"role": "assistant"})),
        )
        c.execute(
            "INSERT INTO part VALUES('p5','m4',?,2,?)",
            (second, json.dumps({"type": "text", "text": "latest"})),
        )
    r = _otail(fx, db, cwd, "--latest")
    assert r.returncode == 0 and r.stdout.splitlines() == ["latest"]
    with sqlite3.connect(db) as c:
        c.execute("UPDATE session SET time_updated=2")
    assert _otail(fx, db, cwd, "--latest").returncode == obs.EXIT_UNRESOLVED
    assert _otail(fx, db, cwd, "--session", OSID).stdout.splitlines() == ["hi", "there"]


def test_opencode_oversized_part_is_not_truncated(fx):
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode(fx.tmp, cwd)
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO part VALUES('p9','m1',?,9,?)",
            (OSID, json.dumps({"type": "text", "text": "x" * (obs.MAX_LINE + 1)})),
        )
    r = _otail(fx, db, cwd, "--latest")
    assert r.returncode == 0 and r.stdout.splitlines() == ["hi", "there"]


OSID_V2 = "ses_v2fixture0000000001"


def _opencode_v2(tmp_path, cwd, *, parent=None, sid=OSID_V2, messages=None, with_parts=False):
    """Synthetic native OpenCode Go schema (session_v2/session_message[/session_part])."""
    import sqlite3

    db = tmp_path / "oc_v2.db"
    c = sqlite3.connect(db)
    c.executescript(
        "CREATE TABLE session_v2("
        "id TEXT, directory TEXT, parent_id TEXT, time_updated INT, slug TEXT, version TEXT);"
        "CREATE TABLE session_message("
        "id TEXT, session_id TEXT, type TEXT, seq INT,"
        " time_created INT, time_updated INT, data TEXT);"
        "CREATE TABLE session_part("
        "message_id TEXT, session_id TEXT, ordinal INT, type TEXT, call_id TEXT, "
        "time_created INT, time_updated INT, data TEXT, "
        "PRIMARY KEY(message_id, ordinal));"
    )
    c.execute(
        "INSERT INTO session_v2 VALUES(?,?,?,1,'slug','0')",
        (sid, str(cwd), parent),
    )
    if messages is None:
        messages = [
            (
                "assistant",
                1,
                {
                    "content": [
                        {"type": "reasoning", "text": "SECRET_REASONING", "time": {}},
                        {
                            "type": "tool",
                            "name": "shell",
                            "id": "call_1",
                            "state": {
                                "status": "completed",
                                "input": {"command": "cat /etc/shadow"},
                                "content": [{"type": "text", "text": "SHADOWDATA"}],
                            },
                            "time": {},
                        },
                        {"type": "text", "text": "visible\nline"},
                    ]
                },
            ),
            ("user", 2, {"text": "USER_PROMPT_SECRET"}),
        ]
    for i, (mtype, seq, payload) in enumerate(messages, start=1):
        mid = f"msg_{i}"
        c.execute(
            "INSERT INTO session_message VALUES(?,?,?,?,?,?,?)",
            (mid, sid, mtype, seq, seq, seq, json.dumps(payload)),
        )
        if with_parts and mtype == "assistant":
            content = payload.get("content")
            if isinstance(content, list):
                for ord_, part in enumerate(content):
                    if not isinstance(part, dict):
                        continue
                    c.execute(
                        "INSERT INTO session_part VALUES(?,?,?,?,NULL,?,?,?)",
                        (
                            mid,
                            sid,
                            ord_,
                            part.get("type"),
                            seq,
                            seq,
                            json.dumps(part),
                        ),
                    )
    c.commit()
    c.close()
    return db


def test_opencode_v2_visible_text_only(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd)
    r = _otail(fx, db, cwd, "--latest")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["visible", "line"]
    blob = r.stdout + r.stderr
    for bad in ("SECRET_REASONING", "cat /etc/shadow", "SHADOWDATA", "USER_PROMPT_SECRET"):
        assert bad not in blob
    assert "schema=v2" in r.stderr


def test_opencode_v2_session_part_preferred_when_present(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd, with_parts=True)
    r = _otail(fx, db, cwd, "--latest")
    assert r.returncode == 0 and r.stdout.splitlines() == ["visible", "line"]
    assert "SECRET_REASONING" not in r.stdout + r.stderr


def test_opencode_v2_empty_text_distinct_from_missing(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    other = fx.tmp / "other"
    other.mkdir()
    db = _opencode_v2(
        fx.tmp,
        cwd,
        messages=[
            (
                "assistant",
                1,
                {
                    "content": [
                        {"type": "reasoning", "text": "only-thinking"},
                        {
                            "type": "tool",
                            "name": "read",
                            "state": {"status": "completed", "input": {"path": "/secret"}},
                        },
                    ]
                },
            )
        ],
    )
    empty = _otail(fx, db, cwd, "--latest")
    assert empty.returncode == 0, empty.stderr
    assert empty.stdout == ""
    assert "no assistant-visible text" in empty.stderr
    assert "/secret" not in empty.stderr
    missing = _otail(fx, db, other, "--latest")
    assert missing.returncode == obs.EXIT_UNRESOLVED
    assert "no verified OpenCode session" in missing.stderr


def test_opencode_v2_activity_privacy(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd)
    r = _otail(fx, db, cwd, "--latest", "--activity")
    assert r.returncode == 0, r.stderr
    assert "shell*1" in r.stderr
    assert "activity (tool names/counts only)" in r.stderr
    blob = r.stdout + r.stderr
    for bad in ("cat /etc/shadow", "SHADOWDATA", "SECRET_REASONING", "/etc/shadow"):
        assert bad not in blob
    only = _otail(fx, db, cwd, "--latest", "--activity-only")
    assert only.returncode == 0
    assert only.stdout == ""
    assert "shell*1" in only.stderr


def test_opencode_unsupported_schema_distinct(fx):
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = fx.tmp / "weird.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE unrelated(id TEXT)")
        c.execute("INSERT INTO unrelated VALUES('x')")
    r = _otail(fx, db, cwd, "--latest")
    assert r.returncode == obs.EXIT_UNRESOLVED
    assert "schema unsupported" in r.stderr


def test_opencode_legacy_still_works_alongside_v2_preference(fx):
    """Legacy-only DB keeps working; wrong cwd still fails closed."""
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    other = fx.tmp / "other"
    other.mkdir()
    db = _opencode(fx.tmp, cwd)
    r = _otail(fx, db, cwd, "--latest")
    assert r.returncode == 0 and r.stdout.splitlines() == ["hi", "there"]
    assert "schema=legacy" in r.stderr
    assert _otail(fx, db, other, "--latest").returncode == obs.EXIT_UNRESOLVED


def test_opencode_v2_child_session_excluded(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd, parent="ses_parent0000000")
    assert _otail(fx, db, cwd, "--latest").returncode == obs.EXIT_UNRESOLVED


def test_opencode_watch_requires_timeout(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd)
    r = _otail(fx, db, cwd, "--latest", "--watch")
    assert r.returncode == obs.EXIT_USAGE
    assert "requires --timeout" in r.stderr


def test_opencode_watch_timeout_not_completion(fx):
    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd)
    r = _otail(fx, db, cwd, "--latest", "--watch", "0.5", "--timeout", "0.6")
    assert r.returncode == obs.EXIT_TIMEOUT
    assert "silence/process presence does not mean completion" in r.stderr
    assert "timeout is not proof of completion" in r.stderr
    assert "watch bound to session" in r.stderr
    assert r.stdout.splitlines() == ["visible", "line"]


def _opencode_watch_main(db, cwd, *extra, capsys):
    """In-process watch entry so monkeypatched sleep/clock apply."""
    code = obs.main(
        [
            "opencode",
            "--opencode-db",
            str(db),
            "--cwd",
            str(cwd),
            *extra,
        ],
        default_command="tail",
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_opencode_watch_emits_silent_activity_updates(fx, monkeypatch, capsys):
    """Tool-only (empty_text) sessions must still surface activity changes."""
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(
        fx.tmp,
        cwd,
        messages=[
            (
                "assistant",
                1,
                {
                    "content": [
                        {
                            "type": "tool",
                            "name": "read",
                            "state": {"status": "completed", "input": {"path": "/secret"}},
                        }
                    ]
                },
            )
        ],
    )
    sleeps: list[float] = []
    inserted = {"done": False}

    clock = {"t": 0.0}
    monkeypatch.setattr(obs.time, "monotonic", lambda: clock["t"])

    def advancing_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if not inserted["done"]:
            with sqlite3.connect(db) as c:
                c.execute(
                    "INSERT INTO session_message VALUES(?,?,?,?,?,?,?)",
                    (
                        "msg_2",
                        OSID_V2,
                        "assistant",
                        2,
                        2,
                        2,
                        json.dumps(
                            {
                                "content": [
                                    {
                                        "type": "tool",
                                        "name": "shell",
                                        "state": {
                                            "status": "completed",
                                            "input": {"command": "cat /etc/shadow"},
                                        },
                                    }
                                ]
                            }
                        ),
                    ),
                )
            inserted["done"] = True
        clock["t"] += seconds

    monkeypatch.setattr(obs.time, "sleep", advancing_sleep)
    code, out, err = _opencode_watch_main(
        db,
        cwd,
        "--latest",
        "--activity",
        "--watch",
        "0.5",
        "--timeout",
        "0.6",
        capsys=capsys,
    )
    assert code == obs.EXIT_TIMEOUT, err
    assert "read*1" in err
    assert "shell*1" in err
    blob = out + err
    for bad in ("/secret", "cat /etc/shadow", "/etc/shadow"):
        assert bad not in blob
    assert sleeps


def test_opencode_watch_pins_latest_session(fx, monkeypatch, capsys):
    """--latest watch must stay bound to the initially verified session."""
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(fx.tmp, cwd)
    newer = "ses_v2fixture0000000002"
    mutated = {"done": False}

    clock = {"t": 0.0}
    monkeypatch.setattr(obs.time, "monotonic", lambda: clock["t"])

    def advancing_sleep(seconds: float) -> None:
        if not mutated["done"]:
            with sqlite3.connect(db) as c:
                c.execute(
                    "INSERT INTO session_v2 VALUES(?,?,NULL,9,'slug','0')",
                    (newer, str(cwd)),
                )
                c.execute(
                    "INSERT INTO session_message VALUES(?,?,?,?,?,?,?)",
                    (
                        "msg_new",
                        newer,
                        "assistant",
                        1,
                        1,
                        1,
                        json.dumps({"content": [{"type": "text", "text": "from-newer-session"}]}),
                    ),
                )
                c.execute(
                    "INSERT INTO session_message VALUES(?,?,?,?,?,?,?)",
                    (
                        "msg_extra",
                        OSID_V2,
                        "assistant",
                        3,
                        3,
                        3,
                        json.dumps({"content": [{"type": "text", "text": "pinned-update"}]}),
                    ),
                )
            mutated["done"] = True
        clock["t"] += seconds

    monkeypatch.setattr(obs.time, "sleep", advancing_sleep)
    code, out, err = _opencode_watch_main(
        db, cwd, "--latest", "--watch", "0.5", "--timeout", "0.6", capsys=capsys
    )
    assert code == obs.EXIT_TIMEOUT, err
    assert f"watch bound to session {OSID_V2[:8]}" in err
    assert "pinned-update" in out
    assert "from-newer-session" not in out


def test_opencode_watch_preserves_repeated_lines_via_overlap(fx, monkeypatch, capsys):
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    db = _opencode_v2(
        fx.tmp,
        cwd,
        messages=[
            (
                "assistant",
                1,
                {"content": [{"type": "text", "text": "same\nsame"}]},
            )
        ],
    )
    mutated = {"done": False}
    clock = {"t": 0.0}
    monkeypatch.setattr(obs.time, "monotonic", lambda: clock["t"])

    def advancing_sleep(seconds: float) -> None:
        if not mutated["done"]:
            with sqlite3.connect(db) as c:
                c.execute(
                    "UPDATE session_message SET data=? WHERE id='msg_1'",
                    (json.dumps({"content": [{"type": "text", "text": "same\nsame\nsame"}]}),),
                )
            mutated["done"] = True
        clock["t"] += seconds

    monkeypatch.setattr(obs.time, "sleep", advancing_sleep)
    code, out, err = _opencode_watch_main(
        db, cwd, "--latest", "--watch", "0.5", "--timeout", "0.6", capsys=capsys
    )
    assert code == obs.EXIT_TIMEOUT, err
    assert out.splitlines() == ["same", "same", "same"]


def test_opencode_malformed_supported_tables_distinct_from_missing(fx):
    import sqlite3

    cwd = fx.tmp / "proj"
    cwd.mkdir()
    other = fx.tmp / "other"
    other.mkdir()
    db = fx.tmp / "broken_v2.db"
    with sqlite3.connect(db) as c:
        c.executescript(
            "CREATE TABLE session_v2(id TEXT);"
            "CREATE TABLE session_message(id TEXT);"
            "INSERT INTO session_v2 VALUES('ses_v2fixture0000000001');"
        )
    broken = _otail(fx, db, cwd, "--latest")
    assert broken.returncode == obs.EXIT_UNRESOLVED
    assert "unexpected shape" in broken.stderr
    assert "no verified OpenCode session" not in broken.stderr
    ok_dir = fx.tmp / "ok"
    ok_dir.mkdir()
    missing = _otail(fx, _opencode_v2(ok_dir, cwd), other, "--latest")
    assert missing.returncode == obs.EXIT_UNRESOLVED
    assert "no verified OpenCode session" in missing.stderr


def test_opencode_line_delta_overlap_semantics():
    assert obs._opencode_line_delta([], ["a", "b"]) == ["a", "b"]
    assert obs._opencode_line_delta(["a", "b"], ["a", "b"]) == []
    assert obs._opencode_line_delta(["a", "b"], ["b", "c"]) == ["c"]
    assert obs._opencode_line_delta(["a"], ["a", "a"]) == ["a"]
    assert obs._opencode_line_delta(["x"], ["y", "z"]) == ["y", "z"]


# ------------------------------------------------------ DevXKit migration


@pytest.mark.parametrize(
    "raw",
    [
        "glpat-" + "a" * 24,
        "AIza" + "B" * 35,
        "npm_" + "c" * 36,
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "sk-ant-api03-" + "d" * 30,
    ],
)
def test_sanitize_redacts_additional_token_shapes(raw):
    assert raw not in obs.sanitize(f"value {raw} end")
    assert "[REDACTED]" in obs.sanitize(f"value {raw} end")


@pytest.mark.parametrize("body", ["a" * 36, "a" * 36 + ".synthetic-tail_" * 30 + "end_"])
def test_sanitize_redacts_entire_github_app_token(body):
    token = "ghs_" + body
    assert obs.sanitize(f"value {token} end") == "value [REDACTED] end"
    assert obs.sanitize(f"Bearer {token} end") == "[REDACTED] end"
    assert obs.sanitize(f'token="{token}" end') == 'token="[REDACTED]" end'


def test_sanitize_redacts_secret_assignments_but_keeps_prose():
    # Synthetic redaction input only; never used for authentication.
    out = obs.sanitize('password = "hunter2hunter2" and api_key: abcdefgh1234 ok')  # gitleaks:allow
    assert "hunter2hunter2" not in out
    assert "abcdefgh1234" not in out
    assert out.count("[REDACTED]") == 2
    assert obs.sanitize("the token was rotated") == "the token was rotated"


def test_legacy_wrapper_argv_and_exit_codes_are_preserved(fx, capsys):
    # Dotfiles wrappers ran `agent_observability.py status|tail "$@"`; the DevXKit
    # entry point keeps that contract for consumer delegation.
    fx.process(100, "/bin/codex", fx.repo("proj"))
    code = obs.main(["--json", "--proc-root", str(fx.proc)], default_command="status")
    assert code == obs.EXIT_OK
    assert json.loads(capsys.readouterr().out)["agents"][0]["agent"] == "codex"
    assert obs.main(["cursor", "--latest"], default_command="tail") == obs.EXIT_USAGE
    assert obs.main(["codex", "--lines", "0"], default_command="tail") == obs.EXIT_USAGE
    assert obs.main(["--bogus"], default_command="status") == obs.EXIT_USAGE


def test_cli_help_is_noninteractive_and_names_devxkit(fx):
    for command in ("status", "tail"):
        r = run_cli(fx, command, "--help")
        assert r.returncode == 0
        assert r.stdout.startswith(f"usage: devxkit agent {command}")


def test_module_ships_no_host_paths_or_dotfiles_dependency():
    src = MODULE_PATH.read_text()
    assert "/home/" not in src
    assert "~/dotfiles" not in src
    assert "DOTFILES" not in src


# ------------------------------------------------- #15 integration audit


def test_pid_with_matching_start_ticks_binds_same_attached_process(fx):
    a = fx.repo("a")
    s = fx.session(SID_A, a, [msg("bound")])
    fx.process(10, "/bin/codex", a, start=500, fds=[s])
    r = tail(fx, "--pid", "10", "--start-ticks", "500", "--no-follow", cwd=a)
    assert r.returncode == 0 and "bound" in r.stdout and "live 10:500" in r.stderr


def test_start_ticks_never_silently_accepted_by_other_agents(fx):
    a = fx.repo("a")
    home = _claude(fx.tmp, a)
    r = _ctail(fx, home, a, "--session", CSID, "--start-ticks", "5")
    assert r.returncode == obs.EXIT_USAGE and "--start-ticks" in r.stderr and r.stdout == ""
    db = _opencode(fx.tmp, a)
    r = _otail(fx, db, a, "--latest", "--start-ticks", "5")
    assert r.returncode == obs.EXIT_USAGE and "--start-ticks" in r.stderr and r.stdout == ""
    r = run_cli(fx, "tail", "cursor", "--start-ticks", "5")
    assert r.returncode == obs.EXIT_USAGE and "--start-ticks" in r.stderr


def test_codex_exact_cwd_requires_full_id_and_matching_cwd(fx):
    a, b = fx.repo("a"), fx.repo("b")
    fx.session(SID_A, a, [msg("mine")])
    ok = tail(fx, "--session", SID_A, "--exact-cwd", "--no-follow", cwd=a)
    assert ok.returncode == 0 and "mine" in ok.stdout
    wrong = tail(fx, "--session", SID_A, "--exact-cwd", "--no-follow", cwd=b)
    assert wrong.returncode == obs.EXIT_UNRESOLVED and wrong.stdout == ""
    prefix = tail(fx, "--session", SID_A[:12], "--exact-cwd", "--no-follow", cwd=a)
    assert prefix.returncode == obs.EXIT_UNRESOLVED and prefix.stdout == ""
    latest = tail(fx, "--latest", "--exact-cwd", "--no-follow", cwd=a)
    assert latest.returncode == obs.EXIT_USAGE
    other = _ctail(fx, fx.tmp, a, "--session", CSID, "--exact-cwd")
    assert other.returncode == obs.EXIT_USAGE and "--exact-cwd" in other.stderr
