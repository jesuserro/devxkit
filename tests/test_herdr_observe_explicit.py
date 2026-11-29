"""Explicit director launch-evidence observer (synthetic native fixtures only)."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.herdr.cli import app
from devxkit.herdr.observe import (
    ExplicitEvidenceError,
    ExplicitObservation,
    sync_observers,
    verify_explicit_session,
)
from tests.test_agent_observability import (
    CSID,
    OSID,
    SECRET,
    SID_A,
    Fx,
    _claude,
    _opencode,
    msg,
)
from tests.test_herdr_observe import FakeHerdr

PREFIX = ("devxkit",)


@pytest.fixture()
def fx(tmp_path: Path) -> Fx:
    return Fx(tmp_path)


def _verify(_fx: Fx, agent: str, sid: str, cwd: Path, **kw) -> ExplicitObservation:
    return verify_explicit_session(agent, sid, str(cwd), **kw)


def test_codex_explicit_exact_session_and_cwd(fx: Fx) -> None:
    repo = fx.repo("example-api")
    fx.session(SID_A, repo, [msg("hello")])
    obs = _verify(fx, "codex", SID_A, repo, codex_home=str(fx.home))
    assert obs.mode == "log-only" and obs.project == "example-api"
    assert ".jsonl" not in json.dumps(obs.__dict__ if hasattr(obs, "__dict__") else str(obs))


def test_codex_wrong_cwd_prefix_missing_and_bad_id_fail_closed(fx: Fx) -> None:
    a, b = fx.repo("a"), fx.repo("b")
    fx.session(SID_A, a, [msg("x")])
    home = str(fx.home)
    with pytest.raises(ExplicitEvidenceError, match="cwd does not match"):
        _verify(fx, "codex", SID_A, b, codex_home=home)
    with pytest.raises(ExplicitEvidenceError, match="full Codex session UUID"):
        _verify(fx, "codex", SID_A[:12], a, codex_home=home)
    with pytest.raises(ExplicitEvidenceError, match="no native Codex rollout"):
        _verify(fx, "codex", "0199ffff-1111-7222-8333-444455556666", a, codex_home=home)
    with pytest.raises(ExplicitEvidenceError, match="existing directory"):
        _verify(fx, "codex", SID_A, fx.tmp / "missing", codex_home=home)


def test_codex_partial_native_evidence_fails_closed(fx: Fx) -> None:
    a = fx.repo("a")
    path = fx.session(SID_A, a, [msg("x")])
    path.write_text('{"type": "session_meta", "payload": {"id": ')  # truncated metadata
    with pytest.raises(ExplicitEvidenceError, match="no native Codex rollout"):
        _verify(fx, "codex", SID_A, a, codex_home=str(fx.home))


def test_claude_explicit_and_failures(fx: Fx) -> None:
    a, b = fx.repo("a"), fx.repo("b")
    home = _claude(fx.tmp, a)
    obs = _verify(fx, "claude", CSID, a, claude_home=str(home))
    assert obs.agent == "claude" and obs.mode == "log-only"
    with pytest.raises(ExplicitEvidenceError, match="project directory"):
        _verify(fx, "claude", CSID, b, claude_home=str(home))
    with pytest.raises(ExplicitEvidenceError, match="full lowercase Claude UUID"):
        _verify(fx, "claude", CSID[:12], a, claude_home=str(home))
    other = "99999999-2222-3333-4444-555555555555"
    with pytest.raises(ExplicitEvidenceError, match="no native Claude session file"):
        _verify(fx, "claude", other, a, claude_home=str(home))
    # file present but its header names another session: partial/foreign evidence
    pdir = next((home / "projects").iterdir())
    (pdir / f"{other}.jsonl").write_text(
        json.dumps({"cwd": str(a), "sessionId": CSID, "type": "user"}) + "\n"
    )
    with pytest.raises(ExplicitEvidenceError, match="do not match exactly"):
        _verify(fx, "claude", other, a, claude_home=str(home))


def test_opencode_explicit_and_failures(fx: Fx) -> None:
    a, b = fx.repo("a"), fx.repo("b")
    db = _opencode(fx.tmp, a)
    obs = _verify(fx, "opencode", OSID, a, opencode_db=str(db))
    assert obs.agent == "opencode"
    with pytest.raises(ExplicitEvidenceError, match="missing_session"):
        _verify(fx, "opencode", OSID, b, opencode_db=str(db))
    with pytest.raises(ExplicitEvidenceError, match="ses_"):
        _verify(fx, "opencode", "ses_short", a, opencode_db=str(db))
    with pytest.raises(ExplicitEvidenceError, match=r"unreadable|db_error"):
        _verify(fx, "opencode", OSID, a, opencode_db=str(fx.tmp / "none.db"))


def test_cursor_and_unknown_agents_are_explicitly_unsupported(fx: Fx) -> None:
    a = fx.repo("a")
    with pytest.raises(ExplicitEvidenceError, match="Cursor is unsupported"):
        _verify(fx, "cursor", "anything", a)
    with pytest.raises(ExplicitEvidenceError, match="unsupported agent"):
        _verify(fx, "gemini", "anything", a)


def _sync(_fx: Fx, fake: FakeHerdr, items, homes=None, **kw):
    return sync_observers(
        [], [], explicit=items, explicit_homes=homes, deps=fake.deps(), command_prefix=PREFIX, **kw
    )


def test_sync_commands_are_log_only_quoted_and_per_provider(fx: Fx) -> None:
    space = fx.tmp / "dir with 'quote"
    space.mkdir()
    (space / ".git").mkdir()
    sid = "0199aaaa-1111-7222-8333-444455556666"
    path = fx.session(sid, space, [msg("x")])
    assert path.exists()
    items = [
        _verify(fx, "codex", sid, space, codex_home=str(fx.home)),
        _verify(fx, "claude", CSID, fx.repo("c"), claude_home=str(_claude(fx.tmp, fx.tmp / "c"))),
        _verify(
            fx, "opencode", OSID, fx.repo("o"), opencode_db=str(_opencode(fx.tmp, fx.tmp / "o"))
        ),
    ]
    fake = FakeHerdr()
    homes = {"codex": str(fx.home), "claude": str(fx.tmp / "ch"), "opencode": str(fx.tmp / "oc.db")}
    result = _sync(fx, fake, items, homes, lines=7, timeout=33)
    assert [o["action"] for o in result["observers"]] == ["created"] * 3
    assert all(
        o["external_identity"] is None and o["mode"] == "log-only" for o in result["observers"]
    )
    runs = [call[-1] for call in fake.calls if "run" in call]
    by_agent = {shlex.split(r)[3]: shlex.split(r) for r in runs}
    codex, claude, opencode = (by_agent[name] for name in ("codex", "claude", "opencode"))
    assert "--exact-cwd" in codex and "--follow-log" in codex and "--pid" not in codex
    assert codex[codex.index("--cwd") + 1] == str(space)  # quoting survives shlex round-trip
    assert "--follow-log" in claude and "--session" in claude and CSID in claude
    assert "--watch" in opencode and "--latest" not in opencode
    for argv in (codex, claude, opencode):
        assert argv[argv.index("--timeout") + 1] == "33"
        assert argv[argv.index("--lines") + 1] == "7"
        assert "--latest" not in argv and "--pid" not in argv
    # One native family space per directory, one labelled tab per session.
    assert len(fake.workspaces) == 3 and len(fake.tabs) == 3
    assert all(w["label"].startswith("DXK dir ") for w in fake.workspaces)
    assert sorted(t["label"].split()[0] for t in fake.tabs) == ["claude", "codex", "opencode"]
    assert all(re.match(r"^[a-z]+( #[0-9]+)? [0-9a-f]{6}$", t["label"]) for t in fake.tabs)
    assert "pid" not in json.dumps(result["observers"]).lower()
    assert ".jsonl" not in json.dumps(result).lower()


def test_repeat_sync_is_idempotent_and_busy_pane_is_not_overwritten(fx: Fx) -> None:
    a = fx.repo("a")
    fx.session(SID_A, a, [msg("x")])
    item = _verify(fx, "codex", SID_A, a, codex_home=str(fx.home))
    fake = FakeHerdr()
    first = _sync(fx, fake, [item])
    second = _sync(fx, fake, [item])
    assert first["observers"][0]["action"] == "created"
    assert second["observers"][0]["action"] == "reused"
    assert "not verified" in second["observers"][0]["note"]
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 1
    assert len([c for c in fake.calls if "run" in c]) == 1
    fake.active.clear()  # observer finished: next explicit sync reuses the workspace
    third = _sync(fx, fake, [item])
    assert third["observers"][0]["action"] == "synced" and len(fake.workspaces) == 1
    assert len(fake.tabs) == 1


def test_stable_key_and_two_sessions_do_not_collide(fx: Fx) -> None:
    a = fx.repo("a")
    other = "0199bbbb-1111-7222-8333-444455556666"
    fx.session(SID_A, a, [msg("x")])
    fx.session(other, a, [msg("y")], stamp="19-00-01")
    one = _verify(fx, "codex", SID_A, a, codex_home=str(fx.home))
    again = _verify(fx, "codex", SID_A, a, codex_home=str(fx.home))
    two = _verify(fx, "codex", other, a, codex_home=str(fx.home))
    assert one.observer_key == again.observer_key != two.observer_key


def test_server_absent_gives_next_step_and_never_mutates(fx: Fx) -> None:
    a = fx.repo("a")
    fx.session(SID_A, a, [msg("x")])
    item = _verify(fx, "codex", SID_A, a, codex_home=str(fx.home))
    fake = FakeHerdr(running=False)
    result = _sync(fx, fake, [item])
    assert result["server"] == "not_running" and "never starts it" in result["next_step"]
    assert fake.calls == [["/usr/bin/herdr", "workspace", "list"]]


def _cli_env(fx: Fx) -> dict[str, str]:
    return {**os.environ, "HOME": str(fx.tmp), "XDG_CONFIG_HOME": str(fx.tmp / "cfg")}


def test_cli_validates_pairing_and_refuses_before_any_herdr_call(fx: Fx) -> None:
    runner = CliRunner()
    a = fx.repo("a")
    base = ["cockpit", "observe"]
    r = runner.invoke(app, [*base, "--agent", "codex"])
    assert r.exit_code == 1 and "together" in r.output
    r = runner.invoke(app, [*base, "--agent", "codex", "--agent-session", SID_A])
    assert r.exit_code == 1 and "explicit --cwd" in r.output
    r = runner.invoke(
        app, [*base, "--agent", "codex", "--agent-session", SID_A, "--cwd", str(a), "--all"]
    )
    assert r.exit_code == 1 and "--all" in r.output
    r = runner.invoke(
        app,
        [
            *base,
            "--agent",
            "codex",
            "--agent-session",
            SID_A,
            "--cwd",
            str(a),
            "--codex-home",
            str(fx.home),
        ],
    )
    assert r.exit_code == 3 and "UNRESOLVED" in r.output  # no rollout: fail closed, no herdr needed
    r = runner.invoke(app, [*base, "--agent", "cursor", "--agent-session", "x", "--cwd", str(a)])
    assert r.exit_code == 3 and "Cursor is unsupported" in r.output
    r = runner.invoke(app, [*base, "--codex-home", str(fx.home)])
    assert r.exit_code == 1 and "need --agent" in r.output
    r = runner.invoke(
        app,
        [*base, "--agent", "codex", "--agent-session", SID_A, "--cwd", str(a), "--issue", "26-x"],
    )
    assert r.exit_code == 1 and "plain issue number" in r.output


def test_redaction_end_to_end_for_explicit_tail(fx: Fx) -> None:
    a = fx.repo("a")
    fx.session(SID_A, a, [msg(f"token {SECRET} end")])
    _verify(fx, "codex", SID_A, a, codex_home=str(fx.home))
    done = subprocess.run(
        [
            sys.executable, "-B", "-m", "devxkit.main", "agent", "tail", "codex",
            "--session", SID_A, "--cwd", str(a), "--exact-cwd", "--no-follow",
            "--codex-home", str(fx.home),
        ],
        check=False, capture_output=True, text=True, timeout=20, env=_cli_env(fx),
    )  # fmt: skip
    assert done.returncode == 0 and SECRET not in done.stdout + done.stderr
