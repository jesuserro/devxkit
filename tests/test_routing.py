"""Route plan selection and worktree ownership (claim / handoff / status)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.agent.observability import ProcFS
from devxkit.main import app
from devxkit.routing import procs, reservation
from devxkit.routing.policy import PolicyError, parse_policy
from devxkit.routing.selection import judge_quota, select_route

cli = CliRunner()
SHA = "a" * 40

POLICY_TOML = """
[devxkit.routing]
schema_version = 1
subscription_only = true

[[devxkit.routing.candidates]]
provider = "codex"
model = "gpt-x"
billing = "subscription"
capabilities = ["implement", "review"]
max_complexity = "high"
priority = 10

[[devxkit.routing.candidates]]
provider = "claude"
model = "sonnet"
billing = "subscription"
capabilities = ["implement", "review"]
max_complexity = "high"
priority = 20
allow_unverified_quota = true

[[devxkit.routing.candidates]]
provider = "opencode"
model = "go-model"
billing = "subscription"
capabilities = ["implement"]
max_complexity = "medium"
priority = 30

[[devxkit.routing.candidates]]
provider = "cursor"
model = "auto"
billing = "subscription"
capabilities = ["implement"]
max_complexity = "medium"
priority = 5
"""


def policy(extra: str = "") -> Any:
    from tomllib import loads

    return parse_policy(loads(POLICY_TOML + extra))


def fresh(remaining: float = 50.0) -> dict[str, Any]:
    """A native-shaped snapshot window whose reset epoch is still in the future."""
    return {
        "status": "available",
        "ordinary_usage_allowed": None,
        "windows": [
            {
                "name": "primary",
                "percent_remaining": remaining,
                "freshness": "fresh",
                "resets_at": "2099-12-31T23:59:59Z",
                "resets_at_epoch": 4_102_444_799,
            }
        ],
    }


UNKNOWN = {"status": "unknown", "reason": "no source", "windows": []}
ALL_CLI = {p: {"installed": True} for p in ("codex", "claude", "opencode", "cursor")}


def route(quota: dict, *, cli_ev: dict | None = None, pol: Any = None, **kw: Any) -> dict:
    return select_route(
        pol or policy(),
        complexity=kw.get("complexity", "medium"),
        capabilities=frozenset(kw.get("capabilities", ["implement"])),
        cli=cli_ev or ALL_CLI,
        quota=quota,
    )


# ------------------------------------------------------------------ selection


def test_selection_is_deterministic_and_declaration_order_independent() -> None:
    quota = {"codex": fresh(40), "claude": UNKNOWN, "opencode": fresh(90), "cursor": UNKNOWN}
    first = route(quota)
    assert first == route(quota)
    reordered = policy()
    reversed_policy = type(reordered)(
        subscription_only=reordered.subscription_only,
        candidates=tuple(reversed(reordered.candidates)),
    )
    assert route(quota, pol=reversed_policy) == first
    assert [e["provider"] for e in first["ranked"]] == ["codex", "opencode", "claude"]


def test_verified_ranks_above_unverified_even_with_worse_priority() -> None:
    result = route({"codex": UNKNOWN, "claude": UNKNOWN, "opencode": fresh(10)})
    assert result["selected"]["provider"] == "opencode"
    assert result["selected"]["tier"] == "verified"
    tiers = [e["tier"] for e in result["ranked"]]
    assert tiers == sorted(tiers, key=lambda t: t != "verified")


@pytest.mark.parametrize(
    "quota",
    [
        UNKNOWN,
        {"status": "error", "reason": "boom", "windows": []},
        {"status": "available", "windows": [{"percent_remaining": 80, "freshness": "stale"}]},
        {"status": "available", "windows": [{"percent_remaining": 80, "freshness": "unknown"}]},
        None,
    ],
)
def test_unknown_stale_error_are_never_claimed_available(quota) -> None:
    assert judge_quota(quota)["state"] == "unverified"
    result = route({"codex": quota})
    codex = next(e for e in result["excluded"] if e["provider"] == "codex")
    assert codex["reasons"] == ["quota_unverified"]
    assert all(e["provider"] != "codex" for e in result["ranked"])


def test_unverified_needs_explicit_policy_allowance() -> None:
    result = route({"claude": UNKNOWN})
    claude = next(e for e in result["ranked"] if e["provider"] == "claude")
    assert claude["tier"] == "unverified"
    assert "quota_unverified_allowed_by_policy" in claude["reasons"]


def test_fresh_exhausted_window_and_ordinary_usage_false_exclude() -> None:
    exhausted = {
        "status": "available",
        "windows": [
            {"percent_remaining": 0, "freshness": "fresh"},
            {"percent_remaining": 70, "freshness": "fresh"},
        ],
    }
    blocked = {"status": "available", "ordinary_usage_allowed": False, "windows": []}
    result = route({"codex": exhausted, "claude": blocked, "opencode": fresh()})
    reasons = {e["provider"]: e["reasons"] for e in result["excluded"]}
    assert reasons["codex"] == ["quota_exhausted"]
    assert reasons["claude"] == ["quota_exhausted"]
    # A stale exhausted window is not proof of current exhaustion: it is only unverified.
    stale = {"status": "available", "windows": [{"percent_remaining": 0, "freshness": "stale"}]}
    assert judge_quota(stale)["state"] == "unverified"
    rejected = {"windows": [{"status": "rejected", "freshness": "unknown"}]}
    assert judge_quota(rejected)["state"] == "exhausted"


def test_cursor_costly_backend_is_excluded_by_default_and_never_paid() -> None:
    result = route({"cursor": fresh(), "codex": fresh()})
    cursor = next(e for e in result["excluded"] if e["provider"] == "cursor")
    assert "cost_policy_required" in cursor["reasons"]
    authorized = policy().candidates
    assert not any(c.cost_authorized for c in authorized)


def test_explicit_cost_authorization_includes_cursor_but_metered_needs_unsubscribed() -> None:
    pol = parse_policy(
        __import__("tomllib").loads(
            POLICY_TOML.replace(
                'model = "auto"\nbilling = "subscription"',
                'model = "auto"\nbilling = "subscription"\ncost_authorized = true',
            )
        )
    )
    result = route({"cursor": fresh(), "codex": fresh()}, pol=pol)
    assert "cursor" in [e["provider"] for e in result["ranked"]]
    metered = POLICY_TOML.replace(
        'model = "go-model"\nbilling = "subscription"', 'model = "go-model"\nbilling = "metered"'
    )
    sub_only = parse_policy(__import__("tomllib").loads(metered))
    excluded = {
        e["provider"]: e["reasons"] for e in route({"opencode": fresh()}, pol=sub_only)["excluded"]
    }
    assert excluded["opencode"] == ["paid_billing_not_allowed"]
    open_policy = parse_policy(
        __import__("tomllib").loads(
            metered.replace("subscription_only = true", "subscription_only = false")
        )
    )
    excluded = {
        e["provider"]: e["reasons"]
        for e in route({"opencode": fresh()}, pol=open_policy)["excluded"]
    }
    assert excluded["opencode"] == ["cost_policy_required"]


def test_complexity_capability_and_cli_filters_with_null_fallback() -> None:
    quota = {p: fresh() for p in ("codex", "claude", "opencode", "cursor")}
    hard = route(quota, complexity="high", capabilities=["review"])
    assert [e["provider"] for e in hard["ranked"]] == ["codex", "claude"]
    reasons = {e["provider"]: e["reasons"] for e in hard["excluded"]}
    assert reasons["opencode"] == ["complexity_above_ceiling", "capability_missing:review"]
    none = route(quota, cli_ev={p: {"installed": False} for p in ALL_CLI})
    assert none["selected"] is None and none["fallback"] is None and none["ranked"] == []
    assert all("cli_not_installed" in e["reasons"] for e in none["excluded"])


def test_policy_must_be_explicit_and_strict() -> None:
    base = "[devxkit.routing]\nschema_version = 1\n"
    cand = (
        '[[devxkit.routing.candidates]]\nprovider="claude"\nmodel="m"\n'
        'billing="subscription"\ncapabilities=["a"]\nmax_complexity="low"\n'
    )
    for text, needle in [
        ("", "missing"),
        (base + cand, "subscription_only"),
        (base + "subscription_only = true\n" + cand + "bogus = 1\n", "unknown"),
        (
            base + "subscription_only = true\n" + cand.replace('billing="subscription"', ""),
            "billing",
        ),
        (base + "subscription_only = true\n" + cand + cand, "duplicate"),
        (base + "subscription_only = 'yes'\n" + cand, "boolean"),
    ]:
        with pytest.raises(PolicyError, match=needle):
            from tomllib import loads

            parse_policy(loads(text))


def test_routing_package_never_reads_credentials_signals_or_uses_a_shell() -> None:
    import ast

    forbidden_attrs = {"kill", "killpg", "system", "getenv", "popen", "send_signal", "terminate"}
    for source in Path("src/devxkit/routing").glob("*.py"):
        tree = ast.parse(source.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden_attrs, (source.name, node.attr)
            if isinstance(node, ast.keyword) and node.arg == "shell":
                raise AssertionError(f"{source.name}: shell argument")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "API_KEY" not in node.value.upper(), (source.name, node.value)
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert "signal" not in names, source.name


# ------------------------------------------------------------------ ownership


def git(root: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return done.stdout.strip()


@pytest.fixture
def wt(tmp_path: Path) -> Path:
    root = tmp_path / "work tree"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "f.txt").write_text("one\n")
    git(root, "add", "f.txt")
    git(root, "commit", "-q", "-m", "init")
    return root.resolve()


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "state" / "routing"


class FakeProc:
    """A deterministic /proc tree; never touches real processes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "sys/kernel/random").mkdir(parents=True)
        (root / "sys/kernel/random/boot_id").write_text("boot-1\n")
        self.fs = ProcFS(str(root), uid=os.getuid(), clk_tck=100)

    def add(
        self,
        pid: int,
        *,
        agent: str = "claude",
        cwd: Path | str,
        start: int = 1000,
        state: str = "S",
        ppid: int = 1,
    ) -> None:
        entry = self.root / str(pid)
        entry.mkdir(exist_ok=True)
        fields = ["0"] * 20
        fields[0], fields[1], fields[19] = state, str(ppid), str(start)
        (entry / "stat").write_text(f"{pid} ({agent}) " + " ".join(fields) + "\n")
        (entry / "cmdline").write_bytes(f"/opt/{agent}\0".encode())
        for name, target in (("exe", f"/opt/bin/{agent}"), ("cwd", str(cwd))):
            link = entry / name
            if link.is_symlink():
                link.unlink()
            link.symlink_to(target)

    def remove(self, pid: int) -> None:
        shutil.rmtree(self.root / str(pid))


@pytest.fixture
def proc(tmp_path: Path) -> FakeProc:
    return FakeProc(tmp_path / "proc")


def claim_kw(wt: Path, **over: Any) -> dict[str, Any]:
    base = {
        "task": 22,
        "worker": "claude-1",
        "provider": "claude",
        "model": "sonnet",
        "pid": 500,
        "expected_head": git(wt, "rev-parse", "HEAD"),
        "confirm": True,
    }
    return base | over


def do_claim(wt, state, proc, **over):
    return reservation.claim(wt, state, policy(), proc.fs, **claim_kw(wt, **over))


def do_handoff(wt, state, proc, **over):
    kw = {
        "to_worker": "codex-1",
        "to_provider": "codex",
        "to_model": "gpt-x",
        "to_pid": 600,
        "expected_head": git(wt, "rev-parse", "HEAD"),
        "allow_dirty": False,
        "previous_receipt": None,
        "confirm": True,
    }
    return reservation.handoff(wt, state, policy(), proc.fs, **(kw | over))


def refusal_of(fn, *a, **k) -> reservation.Refusal:
    with pytest.raises(reservation.Refusal) as caught:
        fn(*a, **k)
    return caught.value


def test_dry_run_claim_writes_nothing_and_confirm_writes_private_record(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    dry = do_claim(wt, state, proc, confirm=False)
    assert dry["dry_run"] and not dry["wrote"] and "would_record" in dry
    assert not state.exists() and not state.parent.exists()
    done = do_claim(wt, state, proc)
    assert done["wrote"] and not done["dry_run"]
    key = reservation.worktree_identity(wt)["key"]
    directory = state / key
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "reservation.json").stat().st_mode) == 0o600
    record = json.loads((directory / "reservation.json").read_text())
    assert record["owner"]["process"]["pid"] == 500
    assert record["claimed_head"] == git(wt, "rev-parse", "HEAD")
    assert not list(directory.glob("*.tmp"))


def test_claim_replay_is_idempotent_and_second_writer_refused(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.add(501, cwd=wt, start=2000)
    before = (state / reservation.worktree_identity(wt)["key"] / "reservation.json").read_bytes()
    replay = do_claim(wt, state, proc)
    assert replay["replay"] and not replay["wrote"]
    other = refusal_of(do_claim, wt, state, proc, worker="claude-2", pid=501)
    assert other.reasons[0] == "worktree_already_reserved"
    after = (state / reservation.worktree_identity(wt)["key"] / "reservation.json").read_bytes()
    assert before == after


def test_concurrent_claims_have_exactly_one_winner(wt, state, tmp_path, monkeypatch) -> None:
    # Isolate the lock: every contender is otherwise a valid live claimant.
    monkeypatch.setattr("devxkit.routing.procs.agent_processes_in", lambda *_a, **_k: [])
    fake = FakeProc(tmp_path / "proc2")
    for n in range(8):
        fake.add(700 + n, cwd=wt, start=3000 + n)
    results: list[str] = []
    barrier = threading.Barrier(8)

    def attempt(n: int) -> None:
        barrier.wait()
        try:
            reservation.claim(
                wt, state, policy(), fake.fs, **claim_kw(wt, worker=f"w{n}", pid=700 + n)
            )
            results.append("won")
        except reservation.Refusal as refusal:
            results.append(refusal.reasons[0])

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("won") == 1
    assert set(results) - {"won"} == {"worktree_already_reserved"}
    record = reservation.read_reservation(state, reservation.worktree_identity(wt)["key"])
    assert record is not None and record["revision"] == 1


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"expected_head": "b" * 40}, "head_mismatch"),
        ({"expected_head": None}, "expected_head_must_be_full_sha"),
        ({"provider": "codex", "model": "gpt-x"}, "provider_mismatch"),
        ({"model": "not-declared"}, "provider_model_not_in_policy"),
        ({"pid": 999}, "process_missing"),
        ({"worker": "bad worker!"}, "invalid_worker_identity"),
    ],
)
def test_claim_requires_exact_identity(wt, state, proc, over, reason) -> None:
    proc.add(500, cwd=wt)
    assert reason in refusal_of(do_claim, wt, state, proc, **over).reasons
    assert not state.exists()


def test_claim_requires_exact_cwd_and_exact_worktree_root(wt, state, proc, tmp_path) -> None:
    proc.add(500, cwd=tmp_path)
    assert "cwd_mismatch" in refusal_of(do_claim, wt, state, proc).reasons
    sub = wt / "sub"
    sub.mkdir()
    proc.add(500, cwd=wt)
    assert refusal_of(do_claim, sub, state, proc).reasons == ["not_a_worktree_root"]


def test_claim_refuses_when_another_agent_process_is_in_the_worktree(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    proc.add(510, agent="codex", cwd=wt, start=1500)
    assert "other_agent_process_in_worktree" in refusal_of(do_claim, wt, state, proc).reasons
    proc.add(510, agent="claude", cwd=wt, start=1500, ppid=500)  # the claimant's own child
    assert do_claim(wt, state, proc, confirm=False)["outcome"] == "ok"


def test_state_dir_inside_worktree_is_refused(wt, proc) -> None:
    proc.add(500, cwd=wt)
    assert refusal_of(do_claim, wt, wt / ".state", proc).reasons == ["state_dir_inside_worktree"]


def test_unsafe_reservation_file_is_hold_not_overwritten(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    path = state / reservation.worktree_identity(wt)["key"] / "reservation.json"
    path.chmod(0o644)
    problem = refusal_of(do_claim, wt, state, proc, worker="x")
    assert problem.hold and problem.reasons == ["reservation_file_unsafe"]


def test_handoff_refused_while_previous_writer_is_live_even_with_receipt(
    wt, state, proc, tmp_path
) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    receipt = tmp_path / "receipt.json"
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "worker": "claude-1",
                "repo": "o/r",
                "task": 22,
                "head": SHA,
                "result": "pass",
                "completed_at": "2026-01-01T00:00:00Z",
                "run_id": "r1",
            }
        )
    )
    receipt.chmod(0o600)
    refused = refusal_of(do_handoff, wt, state, proc, previous_receipt=receipt)
    assert refused.reasons == ["previous_writer_present"]
    assert refused.detail["previous"]["verdict"] == "present"
    # Same pid+starttime but the process moved away: still present, still blocks.
    proc.add(500, cwd="/")
    assert refusal_of(do_handoff, wt, state, proc).detail["previous"]["kind"] == "divergent"


@pytest.mark.parametrize("how", ["missing", "reused", "zombie", "boot"])
def test_handoff_allowed_when_previous_process_is_proven_gone(wt, state, proc, how) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    if how == "missing":
        proc.remove(500)
    elif how == "reused":
        proc.add(500, agent="codex", cwd="/", start=9999)
    elif how == "zombie":
        proc.add(500, cwd=wt, state="Z")
    else:
        (proc.root / "sys/kernel/random/boot_id").write_text("boot-2\n")
        proc.remove(500)  # a reboot leaves no process behind
    proc.add(600, agent="codex", cwd=wt, start=4000)
    dry = do_handoff(wt, state, proc, confirm=False)
    assert dry["dry_run"] and not dry["wrote"]
    done = do_handoff(wt, state, proc)
    assert done["wrote"] and done["reservation"]["revision"] == 2
    assert done["reservation"]["worker"] == "codex-1"
    assert (
        done["previous"]["kind"]
        == {"missing": "missing", "reused": "reused", "zombie": "zombie", "boot": "boot_changed"}[
            how
        ]
    )


def test_pid_reuse_and_unreadable_are_distinct_and_unreadable_holds(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    (proc.root / "500" / "stat").chmod(0)
    try:
        if os.access(proc.root / "500" / "stat", os.R_OK):
            pytest.skip("permissions not enforced for this user")
        held = refusal_of(do_handoff, wt, state, proc)
        assert held.hold and held.reasons == ["previous_process_unknown"]
        assert held.detail["previous"]["kind"] == "unreadable"
    finally:
        (proc.root / "500" / "stat").chmod(0o600)
    proc.add(500, agent="codex", cwd="/", start=9999)
    assert do_handoff(wt, state, proc, confirm=False)["previous"]["kind"] == "reused"


def test_handoff_without_process_table_is_hold(wt, state, proc, tmp_path) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    gone = FakeProc(tmp_path / "other-proc")
    shutil.rmtree(gone.root)
    gone.fs = ProcFS(str(tmp_path / "missing-proc"), uid=os.getuid(), clk_tck=100)
    held = refusal_of(do_handoff, wt, state, gone)
    assert held.hold


def test_handoff_requires_exact_head_dirty_evidence_and_no_mutation(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.remove(500)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    assert (
        "head_mismatch" in refusal_of(do_handoff, wt, state, proc, expected_head="c" * 40).reasons
    )
    (wt / "f.txt").write_text("changed\n")
    (wt / "new.txt").write_text("x\n")
    status_before = git(wt, "status", "--porcelain")
    assert (
        "dirty_worktree_requires_explicit_allow" in refusal_of(do_handoff, wt, state, proc).reasons
    )
    done = do_handoff(wt, state, proc, allow_dirty=True)
    entry = done["handoff"]["worktree"]
    assert entry["dirty"] and entry["dirty_count"] == 2 and entry["status_digest"]
    assert git(wt, "status", "--porcelain") == status_before
    assert (wt / "f.txt").read_text() == "changed\n" and git(wt, "stash", "list") == ""


def test_handoff_replay_and_missing_reservation(wt, state, proc) -> None:
    assert refusal_of(do_handoff, wt, state / "none", proc).reasons == [
        "no_reservation_to_hand_off"
    ]
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.remove(500)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    do_handoff(wt, state, proc)
    # The new owner is live now: a replayed handoff must not transfer again.
    assert refusal_of(do_handoff, wt, state, proc).reasons == ["previous_writer_present"]


def test_receipt_is_recorded_as_evidence_with_no_authority(wt, state, proc, tmp_path) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.remove(500)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    good = tmp_path / "ok.json"
    good.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "worker": "claude-1",
                "repo": "o/r",
                "task": 22,
                "head": SHA,
                "result": "pass",
                "completed_at": "2026-01-01T00:00:00Z",
                "run_id": "r1",
            }
        )
    )
    good.chmod(0o600)
    done = do_handoff(wt, state, proc, previous_receipt=good)
    receipt = done["handoff"]["previous_receipt"]
    assert receipt["accepted"] and receipt["authority"].startswith("none")
    loose = tmp_path / "loose.json"
    loose.write_text("{}")
    loose.chmod(0o644)
    proc.remove(600)
    proc.add(700, agent="opencode", cwd=wt, start=5000)
    proc.remove(600) if (proc.root / "600").exists() else None
    done2 = reservation.handoff(
        wt,
        state,
        policy(),
        proc.fs,
        to_worker="oc",
        to_provider="opencode",
        to_model="go-model",
        to_pid=700,
        expected_head=git(wt, "rev-parse", "HEAD"),
        allow_dirty=False,
        previous_receipt=loose,
        confirm=True,
    )
    assert done2["handoff"]["previous_receipt"]["accepted"] is False


def test_status_shows_durable_reservation_and_process_evidence(wt, state, proc) -> None:
    empty = reservation.status(wt, state, proc.fs)
    assert empty["reservation"] is None and not state.exists()
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    live = reservation.status(wt, state, proc.fs)
    assert live["owner_process"]["verdict"] == "present"
    assert live["agent_processes_in_worktree"][0]["pid"] == 500
    git(wt, "commit", "-q", "--allow-empty", "-m", "move")
    assert reservation.status(wt, state, proc.fs)["head_drift"] is True
    proc.remove(500)
    assert reservation.status(wt, state, proc.fs)["owner_process"]["kind"] == "missing"


def test_cli_claim_dry_run_default_and_confirm(wt, state, proc, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: proc.fs)
    proc.add(500, cwd=wt)
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    head = git(wt, "rev-parse", "HEAD")
    args = [
        "route",
        "claim",
        "--task",
        "22",
        "--worker",
        "claude-1",
        "--provider",
        "claude",
        "--model",
        "sonnet",
        "--pid",
        "500",
        "--expected-head",
        head,
        "--worktree",
        str(wt),
        "--policy",
        str(pol),
        "--state-dir",
        str(state),
        "--json",
    ]
    dry = cli.invoke(app, args)
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["dry_run"] is True and not state.exists()
    live = cli.invoke(app, [*args, "--confirm"])
    assert live.exit_code == 0 and json.loads(live.stdout)["wrote"] is True
    clash = cli.invoke(app, [*args, "--confirm", "--worker", "other"])
    assert clash.exit_code == 1 and json.loads(clash.stdout)["reasons"] == [
        "worktree_already_reserved"
    ]
    status = cli.invoke(
        app, ["route", "status", "--worktree", str(wt), "--state-dir", str(state), "--json"]
    )
    assert json.loads(status.stdout)["owner_process"]["verdict"] == "present"


def test_cli_handoff_unknown_previous_exits_hold(wt, state, proc, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: proc.fs)
    proc.add(500, cwd=wt)
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    do_claim(wt, state, proc)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    (proc.root / "500" / "stat").chmod(0)
    try:
        if os.access(proc.root / "500" / "stat", os.R_OK):
            pytest.skip("permissions not enforced for this user")
        result = cli.invoke(
            app,
            [
                "route",
                "handoff",
                "--to-worker",
                "c",
                "--to-provider",
                "codex",
                "--to-model",
                "gpt-x",
                "--to-pid",
                "600",
                "--expected-head",
                git(wt, "rev-parse", "HEAD"),
                "--worktree",
                str(wt),
                "--policy",
                str(pol),
                "--state-dir",
                str(state),
                "--json",
            ],
        )
        assert result.exit_code == 3
        assert json.loads(result.stdout)["outcome"] == "hold"
    finally:
        (proc.root / "500" / "stat").chmod(0o600)


@pytest.fixture
def declared_provider_clis(monkeypatch: pytest.MonkeyPatch) -> None:
    # CI intentionally has no real AI provider executables. Stub only their
    # discovery, preserving real Git and other native tooling.
    original_which = shutil.which
    names = {"codex", "claude", "opencode", "cursor-agent"}
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *a, **kw: (
            "/fixture/bin/" + name if name in names else original_which(name, *a, **kw)
        ),
    )


@pytest.mark.usefixtures("declared_provider_clis")
def test_cli_plan_uses_saved_quota_and_reports_null_route(tmp_path, wt) -> None:
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "inv.json"
    from datetime import UTC, datetime

    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    inventory.write_text(
        json.dumps({"generated_at": stamp, "providers": [{"provider": "codex", "quota": fresh()}]})
    )
    result = cli.invoke(
        app,
        [
            "route",
            "plan",
            "--policy",
            str(pol),
            "--quota-file",
            str(inventory),
            "--worktree",
            str(wt),
            "--state-dir",
            str(tmp_path / "s"),
            "--capability",
            "implement",
            "--json",
        ],
    )
    data = json.loads(result.stdout)
    assert result.exit_code == 0 and data["selected"]["provider"] == "codex"
    launch = data["launch_plan"]
    assert launch["launched"] is False and launch["reservation_created"] is False
    assert launch["recommendation"] == "launch" and launch["reasons"] == []
    assert "claim" in launch["selection_vs_ownership"]
    assert not (tmp_path / "s").exists()
    old = tmp_path / "old.json"
    old.write_text(
        json.dumps(
            {
                "generated_at": "2020-01-01T00:00:00Z",
                "providers": [{"provider": "codex", "quota": fresh()}],
            }
        )
    )
    stale = cli.invoke(
        app,
        [
            "route",
            "plan",
            "--policy",
            str(pol),
            "--quota-file",
            str(old),
            "--worktree",
            str(wt),
            "--capability",
            "review",
            "--json",
        ],
    )
    stale_data = json.loads(stale.stdout)
    assert all(e["provider"] != "codex" for e in stale_data["ranked"])


def test_fixture_subprocess_in_scratch_worktree_claim_and_handoff(wt, state, tmp_path) -> None:
    """Fixture proof only: renamed Bash copies stand in for provider executables."""
    procs: list[subprocess.Popen] = []

    def spawn(name: str) -> subprocess.Popen:
        directory = tmp_path / f"bin-{name}"
        directory.mkdir()
        exe = directory / name
        # Unlike GNU coreutils multicall binaries, Bash permits a different
        # executable basename. The builtin read blocks without child processes.
        shutil.copy(shutil.which("bash") or "/bin/bash", exe)
        child = subprocess.Popen([str(exe), "-c", "read -r -t 60 _"], cwd=wt, stdin=subprocess.PIPE)
        procs.append(child)
        return child

    try:
        first = spawn("claude")
        real = ProcFS()
        reservation.claim(wt, state, policy(), real, **claim_kw(wt, pid=first.pid))
        second = spawn("codex")
        live = refusal_of(do_handoff_real, wt, state, real, second.pid)
        assert live.reasons == ["previous_writer_present"]
        first.kill()
        first.wait()
        done = do_handoff_real(wt, state, real, second.pid)
        assert done["wrote"] and done["previous"]["kind"] in {"missing", "reused"}
    finally:
        for child in procs:
            child.kill()
            child.wait()


def do_handoff_real(wt, state, real, pid):
    return reservation.handoff(
        wt,
        state,
        policy(),
        real,
        to_worker="codex-1",
        to_provider="codex",
        to_model="gpt-x",
        to_pid=pid,
        expected_head=git(wt, "rev-parse", "HEAD"),
        allow_dirty=False,
        previous_receipt=None,
        confirm=True,
    )


# --------------------------------------------- independent review corrections


def two_claude_models() -> Any:
    return policy(
        '\n[[devxkit.routing.candidates]]\nprovider = "claude"\nmodel = "sonnet-2"\n'
        'billing = "subscription"\ncapabilities = ["implement"]\nmax_complexity = "medium"\n'
        "priority = 40\n"
    )


def test_claim_and_handoff_enforce_the_same_cost_policy_as_the_plan(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    metered = parse_policy(
        __import__("tomllib").loads(
            POLICY_TOML.replace(
                'provider = "claude"\nmodel = "sonnet"\nbilling = "subscription"',
                'provider = "claude"\nmodel = "sonnet"\nbilling = "metered"',
            )
        )
    )
    refused = refusal_of(reservation.claim, wt, state, metered, proc.fs, **claim_kw(wt))
    assert refused.reasons == ["paid_billing_not_allowed"]
    open_billing = parse_policy(
        __import__("tomllib").loads(
            POLICY_TOML.replace(
                'provider = "claude"\nmodel = "sonnet"\nbilling = "subscription"',
                'provider = "claude"\nmodel = "sonnet"\nbilling = "metered"',
            ).replace("subscription_only = true", "subscription_only = false")
        )
    )
    assert refusal_of(
        reservation.claim, wt, state, open_billing, proc.fs, **claim_kw(wt)
    ).reasons == ["cost_policy_required"]
    # Cursor stays excluded as a costly/manual backend even with subscription billing.
    proc.remove(500)
    proc.add(502, agent="cursor-agent", cwd=wt, start=2200)
    cursor = refusal_of(do_claim, wt, state, proc, provider="cursor", model="auto", pid=502)
    assert cursor.reasons == ["cost_policy_required"]
    assert not state.exists()
    # Handoff is not a side door around the plan's cost policy either.
    proc.remove(502)
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.remove(500)
    proc.add(600, agent="cursor-agent", cwd=wt, start=4000)
    refused = refusal_of(
        do_handoff, wt, state, proc, to_provider="cursor", to_model="auto", to_pid=600
    )
    assert "cost_policy_required" in refused.reasons


def test_claim_replay_requires_the_same_model_and_expected_head(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    head = git(wt, "rev-parse", "HEAD")
    # Same worker/provider/pid but a different declared model is not a replay.
    refused = refusal_of(
        reservation.claim, wt, state, two_claude_models(), proc.fs, **claim_kw(wt, model="sonnet-2")
    )
    assert refused.reasons == ["worktree_already_reserved"]
    # Neither is the same identity at a different expected HEAD.
    assert refusal_of(do_claim, wt, state, proc, expected_head="d" * 40).reasons == [
        "worktree_already_reserved"
    ]
    # A HEAD move after the claim makes even the original parameters a non-replay.
    git(wt, "commit", "-q", "--allow-empty", "-m", "move")
    assert refusal_of(do_claim, wt, state, proc, expected_head=head).reasons == [
        "worktree_already_reserved"
    ]


def test_confirm_rechecks_the_claimant_under_the_lock(wt, state, proc, monkeypatch) -> None:
    proc.add(500, cwd=wt)
    real = procs.verify_claimant
    calls = {"n": 0}

    def dying(procfs, pid, worktree, provider):
        calls["n"] += 1
        if calls["n"] > 1:  # the claimant dies right before the confirmed write
            proc.remove(pid)
        return real(procfs, pid, worktree, provider)

    monkeypatch.setattr(procs, "verify_claimant", dying)
    refused = refusal_of(do_claim, wt, state, proc)
    assert refused.reasons == ["process_missing"]
    assert not (state / reservation.worktree_identity(wt)["key"] / "reservation.json").exists()


def test_confirm_rechecks_head_under_the_lock(wt, state, proc, monkeypatch) -> None:
    proc.add(500, cwd=wt)
    real = reservation.worktree_identity
    calls = {"n": 0}

    def drifting(worktree):
        calls["n"] += 1
        if calls["n"] > 1:  # HEAD moves between the checks and the confirmed write
            git(wt, "commit", "-q", "--allow-empty", "-m", "drift")
        return real(worktree)

    monkeypatch.setattr(reservation, "worktree_identity", drifting)
    refused = refusal_of(do_claim, wt, state, proc)
    assert refused.reasons == ["head_mismatch"]
    assert not (state / real(wt)["key"] / "reservation.json").exists()


def test_confirm_handoff_rechecks_previous_writer_under_the_lock(
    wt, state, proc, monkeypatch
) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.remove(500)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    record_path = state / reservation.worktree_identity(wt)["key"] / "reservation.json"
    before = record_path.read_bytes()
    real = procs.verify_recorded
    calls = {"n": 0}

    def reappearing(procfs, recorded, worktree):
        calls["n"] += 1
        if calls["n"] > 1:  # the previous writer returns before the confirmed write
            proc.add(500, cwd=wt)
        return real(procfs, recorded, worktree)

    monkeypatch.setattr(procs, "verify_recorded", reappearing)
    refused = refusal_of(do_handoff, wt, state, proc)
    assert refused.reasons == ["previous_writer_present"]
    assert record_path.read_bytes() == before


def test_confirm_handoff_refuses_a_record_changed_under_the_lock(
    wt, state, proc, monkeypatch
) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    proc.remove(500)
    proc.add(600, agent="codex", cwd=wt, start=4000)
    record_path = state / reservation.worktree_identity(wt)["key"] / "reservation.json"
    before = record_path.read_bytes()
    real = reservation.read_reservation
    calls = {"n": 0}

    def raced(base, key):
        record = real(base, key)
        calls["n"] += 1
        if calls["n"] == 2:  # the in-lock read sees a different record
            return {**record, "revision": record["revision"] + 5}
        return record

    monkeypatch.setattr(reservation, "read_reservation", raced)
    refused = refusal_of(do_handoff, wt, state, proc)
    assert refused.reasons == ["reservation_changed_during_handoff"]
    assert record_path.read_bytes() == before


def test_malformed_reservation_record_is_an_explicit_hold(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    directory = state / reservation.worktree_identity(wt)["key"]
    record = json.loads((directory / "reservation.json").read_text())
    damaged_records = [
        {**record, "owner": {**record["owner"], "process": {"pid": "500"}}},
        {**record, "history": []},
        {**record, "claimed_head": "zz"},
        {k: v for k, v in record.items() if k != "revision"},
    ]
    for damaged in damaged_records:
        (directory / "reservation.json").write_text(json.dumps(damaged))
        held = refusal_of(do_claim, wt, state, proc)
        assert held.hold and held.reasons == ["reservation_malformed"]
        snapshot = reservation.status(wt, state, proc.fs)
        assert snapshot["problem"] == ["reservation_malformed"]
        assert snapshot["reservation"] is None
    (directory / "reservation.json").write_text("[]")
    assert refusal_of(do_claim, wt, state, proc).reasons == ["reservation_malformed"]


def test_unsafe_lock_file_is_hold_and_is_never_written_through(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    # Owner-only state levels, created exactly as the writer would create them.
    state.parent.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    directory = state / reservation.worktree_identity(wt)["key"]
    directory.mkdir(mode=0o700)
    (directory / "lock").write_text("")
    (directory / "lock").chmod(0o666)
    held = refusal_of(do_claim, wt, state, proc)
    assert held.hold and held.reasons == ["lock_file_unsafe"]
    assert not (directory / "reservation.json").exists()


def test_claimant_unreadable_process_entry_is_hold(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    (proc.root / "500" / "stat").chmod(0)
    try:
        if os.access(proc.root / "500" / "stat", os.R_OK):
            pytest.skip("permissions not enforced for this user")
        held = refusal_of(do_claim, wt, state, proc)
        assert held.hold and held.reasons == ["process_unreadable"]
        assert not state.exists()
    finally:
        (proc.root / "500" / "stat").chmod(0o600)


def test_claim_refuses_a_process_owned_by_another_user(wt, state, proc) -> None:
    proc.add(500, cwd=wt)
    proc.fs.uid += 1  # the table now reports the claimant as foreign-owned
    refused = refusal_of(do_claim, wt, state, proc)
    assert "process_not_owned" in refused.reasons
    assert not state.exists()


@pytest.mark.parametrize(
    "bad",
    [float("nan"), float("inf"), -0.5, 100.5],
)
def test_nonfinite_or_out_of_range_percent_is_malformed_never_verified(bad) -> None:
    quota = {"status": "available", "windows": [{"percent_remaining": bad, "freshness": "fresh"}]}
    judged = judge_quota(quota)
    assert judged["state"] == "unverified" and judged["headroom"] is None
    assert "malformed" in judged["reason"]


def test_boolean_or_absent_percent_never_verifies() -> None:
    for bad in (True, "80", None):
        quota = {
            "status": "available",
            "windows": [{"percent_remaining": bad, "freshness": "fresh"}],
        }
        assert judge_quota(quota)["state"] == "unverified"


def test_one_malformed_window_disables_verified_for_the_whole_quota() -> None:
    quota = {
        "status": "available",
        "windows": [
            fresh()["windows"][0],
            {"percent_remaining": float("nan"), "freshness": "fresh"},
        ],
    }
    judged = judge_quota(quota)
    assert judged["state"] == "unverified" and "malformed" in judged["reason"]


def plan_args(pol: Path, worktree: Path, state: Path, quota: Path) -> list[str]:
    return [
        "route",
        "plan",
        "--policy",
        str(pol),
        "--worktree",
        str(worktree),
        "--state-dir",
        str(state),
        "--quota-file",
        str(quota),
        "--capability",
        "implement",
        "--json",
    ]


def saved_inventory(
    path: Path, quota: dict[str, Any] | None, *, generated_at: str | None = None
) -> None:
    from datetime import UTC, datetime

    stamp = generated_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    providers = [] if quota is None else [{"provider": "codex", "quota": quota}]
    path.write_text(json.dumps({"generated_at": stamp, "providers": providers}))


@pytest.mark.usefixtures("declared_provider_clis")
def test_saved_fresh_window_cannot_stay_fresh_after_its_reset_epoch(wt, tmp_path) -> None:
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    from datetime import UTC, datetime

    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    expired = fresh()
    expired["windows"][0]["resets_at_epoch"] = int(time.time()) - 3600
    inventory = tmp_path / "expired.json"
    saved_inventory(inventory, expired, generated_at=stamp)
    result = cli.invoke(app, plan_args(pol, wt, tmp_path / "s", inventory))
    data = json.loads(result.stdout)
    assert result.exit_code == 0
    codex = next(e for e in data["excluded"] if e["provider"] == "codex")
    assert codex["reasons"] == ["quota_unverified"]
    assert data["selected"]["provider"] == "claude"


def test_quota_file_with_future_timestamp_is_rejected(wt, tmp_path) -> None:
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    from datetime import UTC, datetime, timedelta

    stamp = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    inventory = tmp_path / "future.json"
    saved_inventory(inventory, fresh(), generated_at=stamp)
    result = cli.invoke(app, plan_args(pol, wt, tmp_path / "s", inventory))
    assert result.exit_code == 2
    assert "future" in result.output


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[]",
        '{"generated_at": "2020-01-01T00:00:00Z", "providers": {}}',
        '{"generated_at": "2020-01-01T00:00:00Z", "providers": [1]}',
        '{"generated_at": "2020-01-01T00:00:00Z", "providers": [{"provider": 5, "quota": {}}]}',
        '{"generated_at": "2020-01-01T00:00:00Z", "providers": '
        '[{"provider": "codex", "quota": []}]}',
        '{"generated_at": "2020-01-01T00:00:00Z", "providers": '
        '[{"provider": "codex", "quota": {"windows": "no"}}]}',
    ],
)
def test_malformed_quota_file_is_an_explicit_rejection(wt, tmp_path, body) -> None:
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "broken.json"
    inventory.write_text(body)
    result = cli.invoke(app, plan_args(pol, wt, tmp_path / "s", inventory))
    assert result.exit_code == 2


def test_missing_quota_file_is_an_explicit_rejection(wt, tmp_path) -> None:
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    result = cli.invoke(app, plan_args(pol, wt, tmp_path / "s", tmp_path / "nope.json"))
    assert result.exit_code == 2


def test_cli_plan_does_not_recommend_launching_when_reserved(
    wt, state, proc, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: proc.fs)
    proc.add(500, cwd=wt)
    do_claim(wt, state, proc)
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "inv.json"
    saved_inventory(inventory, fresh())
    result = cli.invoke(app, plan_args(pol, wt, state, inventory))
    data = json.loads(result.stdout)
    launch = data["launch_plan"]
    assert launch["recommendation"] == "do_not_launch"
    assert "worktree_already_reserved" in launch["reasons"]
    assert "worktree_already_reserved" in launch["next"]


def test_cli_plan_does_not_recommend_launching_when_another_agent_is_present(
    wt, state, proc, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: proc.fs)
    proc.add(500, cwd=wt)  # an unregistered agent already works in the worktree
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "inv.json"
    saved_inventory(inventory, fresh())
    result = cli.invoke(app, plan_args(pol, wt, state, inventory))
    data = json.loads(result.stdout)
    assert data["launch_plan"]["recommendation"] == "do_not_launch"
    assert "agent_process_present" in data["launch_plan"]["reasons"]


def test_cli_plan_does_not_recommend_launching_when_process_evidence_is_unknown(
    wt, tmp_path, monkeypatch
) -> None:
    gone = ProcFS(str(tmp_path / "missing-proc"), uid=os.getuid(), clk_tck=100)
    monkeypatch.setattr("devxkit.routing.cli._procfs", lambda: gone)
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "inv.json"
    saved_inventory(inventory, fresh())
    result = cli.invoke(app, plan_args(pol, wt, tmp_path / "s", inventory))
    data = json.loads(result.stdout)
    assert data["launch_plan"]["recommendation"] == "do_not_launch"
    assert "process_evidence_unknown" in data["launch_plan"]["reasons"]


def test_cli_plan_does_not_recommend_launching_when_ownership_state_is_unreadable(
    wt, state, tmp_path
) -> None:
    state.parent.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    directory = state / reservation.worktree_identity(wt)["key"]
    directory.mkdir(mode=0o700)
    (directory / "reservation.json").write_text("{}")
    (directory / "reservation.json").chmod(0o644)
    pol = tmp_path / "policy.toml"
    pol.write_text(POLICY_TOML)
    inventory = tmp_path / "inv.json"
    saved_inventory(inventory, fresh())
    result = cli.invoke(app, plan_args(pol, wt, state, inventory))
    data = json.loads(result.stdout)
    launch = data["launch_plan"]
    assert launch["recommendation"] == "do_not_launch"
    assert "ownership_unknown" in launch["reasons"]
    assert data["ownership"]["unavailable"] == ["reservation_file_unsafe"]
