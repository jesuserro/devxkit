"""Explicit inventory, ``status --all`` and ``refresh --repo/--all`` contracts."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.gitnexus import inventory as inv
from devxkit.gitnexus import multi
from devxkit.main import app

runner = CliRunner()
GIT_ID = ["-c", "user.name=t", "-c", "user.email=test@example.invalid"]


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *GIT_ID, *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(tmp: Path, name: str, *, indexed: str | None = "head") -> Path:
    root = tmp / name
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / ".gitignore").write_text(".gitnexus/\n", encoding="utf-8")
    git(root, "add", ".gitignore")
    git(root, "commit", "-q", "-m", "init")
    if indexed is not None:
        head = git(root, "rev-parse", "HEAD")
        write_meta(root, head if indexed == "head" else indexed, "main")
    return root


KEEP = object()


def write_meta(root: Path, commit: str, branch: str, repo_path: object = KEEP) -> None:
    (root / ".gitnexus").mkdir(exist_ok=True)
    (root / ".gitnexus" / "lbug").write_bytes(b"")
    meta: dict[str, object] = {
        "lastCommit": commit,
        "branch": branch,
        "indexedAt": "2026-11-28T00:00:00Z",
    }
    if repo_path is KEEP:
        meta["repoPath"] = str(root)
    elif repo_path is not None:
        meta["repoPath"] = repo_path
    (root / ".gitnexus" / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def advance(root: Path) -> None:
    git(root, "commit", "-q", "--allow-empty", "-m", "next")


def write_inventory(tmp: Path, *repos: tuple) -> Path:
    """Entries are (name, path[, branch[, upstream]]); None skips a key."""
    lines = ["schema_version = 1", ""]
    for repo in repos:
        lines += ["[[repos]]", f'name = "{repo[0]}"', f'path = "{repo[1]}"']
        if len(repo) >= 3 and repo[2] is not None:
            lines.append(f'branch = "{repo[2]}"')
        if len(repo) >= 4 and repo[3] is not None:
            lines.append(f'upstream = "{repo[3]}"')
        lines.append("")
    path = tmp / "repos.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


FREE = multi.IndexPreflight("ok", "free", (), ("no exact holder",))
BUSY = multi.IndexPreflight("busy", "busy", (), ("index holder pid=9",))
UP_TO_DATE = multi.NativeStatus("up-to-date", "native status up-to-date")
RUNNER_STALE = multi.NativeStatus("stale", "native status stale (analyzer identity drift)")
NATIVE_UNKNOWN = multi.NativeStatus("unknown", "native status unavailable (exit 1)")


def ok_run(output: str = "Repository indexed successfully") -> multi.BoundedRun:
    return multi.BoundedRun(0, output, pgid=4242, group_exited=True)


class Calls:
    def __init__(
        self,
        preflight: dict[str, multi.IndexPreflight] | None = None,
        native: dict[str, multi.NativeStatus] | None = None,
    ) -> None:
        self.preflight_calls: list[str] = []
        self.native_calls: list[str] = []
        self.analyze_calls: list[str] = []
        self.preflights = preflight or {}
        self.natives = native or {}

    def preflight(self, repo: Path) -> multi.IndexPreflight:
        self.preflight_calls.append(repo.name)
        return self.preflights.get(repo.name, FREE)

    def native(self, repo: Path) -> multi.NativeStatus:
        self.native_calls.append(repo.name)
        return self.natives.get(repo.name, UP_TO_DATE)

    def analyze_ok(self, repo: Path, _timeout: float) -> multi.BoundedRun:
        self.analyze_calls.append(repo.name)
        write_meta(repo, git(repo, "rev-parse", "HEAD"), git(repo, "branch", "--show-current"))
        return ok_run()


def refresh(tmp: Path, calls: Calls, *names: str, dry_run=False, analyze=None, inventory=None):
    source = inventory or tmp / "repos.toml"
    loaded = inv.load_inventory(source)
    return multi.build_refresh(
        loaded,
        loaded.select(list(names) or None),
        generator="test",
        dry_run=dry_run,
        timeout=5,
        preflight=calls.preflight,
        native_status=calls.native,
        analyze=analyze or calls.analyze_ok,
    )


def outcomes(payload: dict) -> dict[str, str]:
    return {repo["name"]: repo["outcome"] for repo in payload["repos"]}


# ---------------------------------------------------------------- inventory


def test_inventory_resolution_order(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(inv.INVENTORY_ENV, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert inv.default_inventory_path() == tmp_path / "xdg" / "devxkit" / "repos.toml"
    monkeypatch.setenv(inv.INVENTORY_ENV, str(tmp_path / "explicit.toml"))
    assert inv.default_inventory_path() == tmp_path / "explicit.toml"


def test_inventory_missing_is_explicit_error(tmp_path: Path) -> None:
    with pytest.raises(inv.InventoryError, match="never discovered"):
        inv.load_inventory(tmp_path / "absent.toml")


def test_inventory_relative_home_and_order(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    source = tmp_path / "cfg" / "repos.toml"
    source.parent.mkdir()
    source.write_text(
        'schema_version = 1\n[[repos]]\nname = "b"\npath = "../b"\n'
        '[[repos]]\nname = "a"\npath = "~/a"\nbranch = "main"\n',
        encoding="utf-8",
    )
    loaded = inv.load_inventory(source)
    assert [r.name for r in loaded.repos] == ["b", "a"]
    assert loaded.repos[0].path == (tmp_path / "b").resolve()
    assert loaded.repos[1].path == (tmp_path / "home" / "a").resolve()
    assert loaded.repos[1].branch == "main"
    assert [r.name for r in loaded.select(["a", "b", "a"])] == ["a", "b"]
    with pytest.raises(inv.InventoryError, match="not in inventory"):
        loaded.select(["zzz"])


@pytest.mark.parametrize(
    "body,message",
    [
        ('schema_version = 2\n[[repos]]\nname="a"\npath="/x"\n', "schema_version"),
        ("schema_version = 1\n", "at least one"),
        (
            'schema_version = 1\n[[repos]]\nname="a"\npath="/x"\n[[repos]]\nname="a"\npath="/y"\n',
            "duplicate name",
        ),
        (
            'schema_version = 1\n[[repos]]\nname="a"\npath="/x"\n[[repos]]\nname="b"\npath="/x/"\n',
            "duplicates repository",
        ),
        ('schema_version = 1\n[[repos]]\nname="a"\npath="/x"\nurl="u"\n', "unknown keys"),
        ('schema_version = 1\nscan = true\n[[repos]]\nname="a"\npath="/x"\n', "top-level"),
        ('schema_version = 1\n[[repos]]\nname="../a"\npath="/x"\n', "name must match"),
        ('schema_version = 1\n[[repos]]\nname="a"\npath=""\n', "path must be"),
        ("not toml = = =", "cannot read"),
    ],
)
def test_inventory_validation(tmp_path: Path, body: str, message: str) -> None:
    source = tmp_path / "repos.toml"
    source.write_text(body, encoding="utf-8")
    with pytest.raises(inv.InventoryError, match=message):
        inv.load_inventory(source)


def test_inventory_and_multi_ship_no_host_paths() -> None:
    for module in (inv, multi):
        text = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert "/home/" not in text
        assert "dotfiles" not in text.lower()


# ------------------------------------------------------------ refresh logic


def test_fresh_index_is_never_preflighted_or_refreshed(tmp_path: Path) -> None:
    write_inventory(tmp_path, ("a", make_repo(tmp_path, "a")))
    calls = Calls()

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "FRESH"}
    assert code == 0
    assert calls.native_calls == ["a"]
    assert calls.preflight_calls == []
    assert calls.analyze_calls == []
    assert payload["repos"][0]["native_status"]["state"] == "up-to-date"


def test_stale_free_index_is_refreshed_and_verified(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    write_inventory(tmp_path, ("a", repo))
    calls = Calls()

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "REFRESHED"}
    assert code == 0
    assert calls.analyze_calls == ["a"]
    assert payload["repos"][0]["indexed_head"] == git(repo, "rev-parse", "HEAD")
    assert payload["safety"] == multi.SAFETY_NOTE


def test_dry_run_reports_without_analyzing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    write_inventory(tmp_path, ("a", repo))
    calls = Calls()

    payload, code = refresh(tmp_path, calls, dry_run=True)

    assert outcomes(payload) == {"a": "WOULD_REFRESH"}
    assert code == 0
    assert calls.preflight_calls == ["a"]
    assert calls.analyze_calls == []


def test_independent_indexes_busy_one_does_not_block_other(tmp_path: Path) -> None:
    a, b = make_repo(tmp_path, "a"), make_repo(tmp_path, "b")
    advance(a)
    advance(b)
    write_inventory(tmp_path, ("a", a), ("b", b))
    calls = Calls({"a": BUSY})

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "BUSY", "b": "REFRESHED"}
    assert calls.analyze_calls == ["b"]
    assert code == 3
    assert payload["repos"][0]["index"]["reasons"] == ["index holder pid=9"]


@pytest.mark.parametrize(
    "preflight,expected",
    [
        (multi.IndexPreflight("sidecar", "free", ("lbug.lock",)), "STALE_LOCK"),
        (multi.IndexPreflight("unknown", "unknown"), "UNKNOWN"),
        (multi.IndexPreflight("bogus", "free"), "UNKNOWN"),
    ],
)
def test_blocking_preflight_states_fail_closed(tmp_path: Path, preflight, expected) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    write_inventory(tmp_path, ("a", repo))
    calls = Calls({"a": preflight})

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": expected}
    assert code == 3
    assert calls.analyze_calls == []


def test_refusals_are_deterministic(tmp_path: Path) -> None:
    dirty = make_repo(tmp_path, "dirty")
    advance(dirty)
    (dirty / "x.txt").write_text("x", encoding="utf-8")
    branch = make_repo(tmp_path, "branch")
    advance(branch)
    noindex = make_repo(tmp_path, "noindex", indexed=None)
    plain = tmp_path / "plain"
    plain.mkdir()
    primary = make_repo(tmp_path, "primary")
    git(primary, "worktree", "add", "-q", str(tmp_path / "wt"))
    write_meta(tmp_path / "wt", "0" * 40, "main")
    write_inventory(
        tmp_path,
        ("dirty", dirty),
        ("branch", branch, "release"),
        ("noindex", noindex),
        ("plain", plain),
        ("missing", tmp_path / "missing"),
        ("wt", tmp_path / "wt"),
    )
    calls = Calls()

    payload, code = refresh(tmp_path, calls)

    wt = next(repo for repo in payload["repos"] if repo["name"] == "wt")
    assert wt["linked_worktree"] is True
    assert wt["evidence_scope"] == "baseline_only"
    assert outcomes(payload) == {
        "dirty": "REFUSED_DIRTY",
        "branch": "REFUSED_BRANCH",
        "noindex": "NO_INDEX",
        "plain": "NOT_A_REPO",
        "missing": "MISSING_PATH",
        "wt": "REFUSED_WORKTREE",
    }
    assert code == 3
    assert calls.preflight_calls == []
    assert calls.analyze_calls == []


def test_failed_timeout_and_unverified_refresh(tmp_path: Path) -> None:
    names = ("fail", "slow", "wrong", "nobranch", "otherpath", "lingering")
    repos = {name: make_repo(tmp_path, name) for name in names}
    for repo in repos.values():
        advance(repo)
    write_inventory(tmp_path, *repos.items())
    calls = Calls()

    def analyze(repo: Path, _timeout: float) -> multi.BoundedRun:
        calls.analyze_calls.append(repo.name)
        head = git(repo, "rev-parse", "HEAD")
        if repo.name == "fail":
            return multi.BoundedRun(7, "Could not set lock", pgid=11, group_exited=True)
        if repo.name == "slow":
            return multi.BoundedRun(
                None,
                "",
                pgid=12,
                timed_out=True,
                signals=("SIGTERM", "SIGKILL"),
                group_exited=True,
            )
        if repo.name == "wrong":
            write_meta(repo, "0" * 40, "main")
        elif repo.name == "nobranch":
            write_meta(repo, head, "")
        elif repo.name == "otherpath":
            write_meta(repo, head, "main", repo_path=str(tmp_path / "elsewhere"))
        else:
            write_meta(repo, head, "main")
            return multi.BoundedRun(0, "ok", pgid=13, group_exited=False)
        return ok_run()

    payload, code = refresh(tmp_path, calls, analyze=analyze)
    by_name = {repo["name"]: repo for repo in payload["repos"]}

    assert outcomes(payload) == {
        "fail": "REFRESH_FAILED",
        "slow": "REFRESH_FAILED",
        "wrong": "REFRESH_UNVERIFIED",
        "nobranch": "REFRESH_UNVERIFIED",
        "otherpath": "REFRESH_UNVERIFIED",
        "lingering": "REFRESH_UNVERIFIED",
    }
    assert code == 1
    assert by_name["fail"]["output_tail"] == "Could not set lock"
    assert "own process group 12 only" in by_name["slow"]["detail"]
    assert "SIGTERM/SIGKILL" in by_name["slow"]["detail"]
    assert "indexed commit" in by_name["wrong"]["detail"]
    assert "indexed branch ''" in by_name["nobranch"]["detail"]
    assert "indexed repoPath" in by_name["otherpath"]["detail"]
    assert "not signalled" in by_name["lingering"]["detail"]
    assert "only the analyzer process group(s) started by this command" in payload["safety"]
    assert "(12)" in payload["safety"]


def test_commit_current_runner_drift_is_rebuilt_after_preflight(tmp_path: Path) -> None:
    write_inventory(tmp_path, ("a", make_repo(tmp_path, "a")))
    calls = Calls(native={"a": RUNNER_STALE})

    dry, dry_code = refresh(tmp_path, calls, dry_run=True)
    assert outcomes(dry) == {"a": "WOULD_REFRESH"}
    assert dry["repos"][0]["drift"] == "RUNNER_DRIFT"
    assert dry_code == 0
    assert calls.analyze_calls == []

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "REFRESHED"}
    assert code == 0
    assert calls.native_calls == ["a", "a"]
    assert calls.preflight_calls == ["a", "a"]
    assert calls.analyze_calls == ["a"]


def test_runner_drift_still_respects_busy_and_stale_lock(tmp_path: Path) -> None:
    a, b = make_repo(tmp_path, "a"), make_repo(tmp_path, "b")
    write_inventory(tmp_path, ("a", a), ("b", b))
    calls = Calls(
        preflight={"a": BUSY, "b": multi.IndexPreflight("sidecar", "free", ("lbug.wal",))},
        native={"a": RUNNER_STALE, "b": RUNNER_STALE},
    )

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "BUSY", "b": "STALE_LOCK"}
    assert code == 3
    assert calls.analyze_calls == []


def test_native_status_failure_fails_closed(tmp_path: Path) -> None:
    write_inventory(tmp_path, ("a", make_repo(tmp_path, "a")))
    calls = Calls(native={"a": NATIVE_UNKNOWN})

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "UNKNOWN"}
    assert "no refresh attempted" in payload["repos"][0]["detail"]
    assert code == 3
    assert calls.preflight_calls == []
    assert calls.analyze_calls == []


def test_commit_drift_does_not_need_native_status(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    write_inventory(tmp_path, ("a", repo))
    calls = Calls()

    payload, _ = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "REFRESHED"}
    assert calls.native_calls == []


@pytest.mark.parametrize(
    "output,state",
    [
        ("Repository: /x\nStatus: ✅ up-to-date\n", "up-to-date"),
        ("Status: ⚠️ stale (re-run gitnexus analyze)\n", "stale"),
        ("Status: stale\nStatus: ✅ up-to-date\n", "up-to-date"),
        ("Status: 🤷 something new\n", "unknown"),
        ("no status line\n", "unknown"),
    ],
)
def test_parse_native_status(output: str, state: str) -> None:
    assert multi.parse_native_status(output)[0] == state


def test_missing_or_wrong_repo_path_fails_closed_for_refresh_only(tmp_path: Path) -> None:
    missing, wrong = make_repo(tmp_path, "missing"), make_repo(tmp_path, "wrong")
    advance(missing)
    write_meta(missing, "0" * 40, "main", repo_path=None)
    write_meta(wrong, git(wrong, "rev-parse", "HEAD"), "main", repo_path=str(tmp_path / "copy"))
    source = write_inventory(tmp_path, ("missing", missing), ("wrong", wrong))
    calls = Calls()

    payload, code = refresh(tmp_path, calls)

    assert outcomes(payload) == {"missing": "REFUSED_REPO_PATH", "wrong": "REFUSED_REPO_PATH"}
    assert "no readable repoPath" in payload["repos"][0]["detail"]
    assert str(tmp_path / "copy") in payload["repos"][1]["detail"]
    assert code == 3
    assert calls.native_calls == calls.preflight_calls == calls.analyze_calls == []

    loaded = inv.load_inventory(source)
    status = multi.build_status_all(loaded, loaded.repos, generator="g", preflight=calls.preflight)
    assert [r["outcome"] for r in status["repos"]] == ["STALE_VS_HEAD", "CURRENT"]
    assert [r["evidence_scope"] for r in status["repos"]] == ["unverified", "unverified"]


def test_detached_head_is_refused(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    git(repo, "checkout", "-q", "--detach")
    write_inventory(tmp_path, ("a", repo))
    calls = Calls()

    payload, _ = refresh(tmp_path, calls)

    assert outcomes(payload) == {"a": "REFUSED_BRANCH"}
    assert "detached" in payload["repos"][0]["detail"]
    assert calls.analyze_calls == []


def test_upstream_policy_requires_local_ref_alignment(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    write_inventory(tmp_path, ("a", repo, "main", "origin/main"))
    calls = Calls()

    missing, _ = refresh(tmp_path, calls)
    assert outcomes(missing) == {"a": "REFUSED_UPSTREAM"}
    assert "not found (no fetch performed)" in missing["repos"][0]["detail"]

    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD~1")
    behind, _ = refresh(tmp_path, calls)
    assert outcomes(behind) == {"a": "REFUSED_UPSTREAM"}
    assert "synchronize first" in behind["repos"][0]["detail"]
    assert calls.preflight_calls == calls.analyze_calls == []

    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    aligned, code = refresh(tmp_path, calls)
    assert outcomes(aligned) == {"a": "REFRESHED"}
    assert aligned["repos"][0]["required_upstream"] == "origin/main"
    assert code == 0


def test_upstream_moving_during_refresh_is_unverified(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    write_inventory(tmp_path, ("a", repo, "main", "origin/main"))
    calls = Calls()

    def analyze(path: Path, timeout: float) -> multi.BoundedRun:
        run = calls.analyze_ok(path, timeout)
        git(path, "update-ref", "refs/remotes/origin/main", "HEAD~1")
        return run

    payload, code = refresh(tmp_path, calls, analyze=analyze)

    assert outcomes(payload) == {"a": "REFRESH_UNVERIFIED"}
    assert code == 1


@pytest.mark.parametrize("value", ["-main", "origin/main..x", "origin/", "a b", "x.lock", "@{u}"])
def test_inventory_rejects_unsafe_upstream(tmp_path: Path, value: str) -> None:
    source = tmp_path / "repos.toml"
    source.write_text(
        f'schema_version = 1\n[[repos]]\nname="a"\npath="/x"\nupstream="{value}"\n',
        encoding="utf-8",
    )
    with pytest.raises(inv.InventoryError, match="upstream"):
        inv.load_inventory(source)


# ----------------------------------------------------------- bounded runner


def _alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def test_bounded_run_timeout_kills_only_own_group_even_if_stdout_is_held(
    tmp_path: Path,
) -> None:
    bystander = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        started = time.monotonic()
        run = multi.run_bounded(
            ["bash", "-c", "trap '' TERM; sleep 60 & sleep 60 & wait"],
            cwd=tmp_path,
            timeout=0.5,
            grace=0.5,
        )
        assert time.monotonic() - started < 10
        assert run.timed_out
        assert run.code is None
        assert run.signals == ("SIGTERM", "SIGKILL")
        assert run.group_exited is True
        assert run.pgid is not None
        assert not _alive(run.pgid)
        assert bystander.poll() is None, "an unrelated process group must survive"
    finally:
        bystander.kill()
        bystander.wait()


def test_bounded_run_normal_exit_never_signals_lingering_members(tmp_path: Path) -> None:
    run = multi.run_bounded(
        ["bash", "-c", "sleep 30 & echo done"], cwd=tmp_path, timeout=10, grace=0.3
    )
    try:
        assert run.code == 0
        assert run.output.strip() == "done"
        assert run.signals == ()
        assert run.group_exited is False
        assert run.pgid is not None
        assert _alive(run.pgid)
    finally:
        if run.pgid is not None and _alive(run.pgid):
            os.killpg(run.pgid, 9)  # test cleanup of the fixture's own sleep


def test_bounded_run_start_failure(tmp_path: Path) -> None:
    run = multi.run_bounded([str(tmp_path / "missing")], cwd=tmp_path, timeout=1)
    assert run.code == 127
    assert run.signals == ()


def test_exit_code_precedence() -> None:
    entry = inv.RepoEntry("a", Path("/"), None)

    def result(outcome: str) -> multi.RepoResult:
        return multi.RepoResult(entry, outcome, "")

    assert multi.refresh_exit_code([result("FRESH"), result("REFRESHED")]) == 0
    assert multi.refresh_exit_code([result("FRESH"), result("BUSY")]) == 3
    assert multi.refresh_exit_code([result("BUSY"), result("REFRESH_FAILED")]) == 1


# --------------------------------------------------------------- status all


def test_status_all_is_read_only_and_reports_preflight(tmp_path: Path) -> None:
    a, b = make_repo(tmp_path, "a"), make_repo(tmp_path, "b", indexed=None)
    advance(a)
    source = write_inventory(tmp_path, ("a", a), ("b", b), ("m", tmp_path / "missing"))
    loaded = inv.load_inventory(source)
    calls = Calls({"a": BUSY})

    payload = multi.build_status_all(loaded, loaded.repos, generator="g", preflight=calls.preflight)

    assert [(r["name"], r["outcome"]) for r in payload["repos"]] == [
        ("a", "STALE_VS_HEAD"),
        ("b", "MISSING"),
        ("m", "MISSING_PATH"),
    ]
    assert payload["repos"][0]["index"]["preflight"] == "busy"
    assert payload["repos"][1]["index"] is None
    assert payload["read_only"] is True
    assert calls.preflight_calls == ["a"]
    assert calls.analyze_calls == []
    assert "STALE_VS_HEAD" in multi.render_status_all(payload)


# --------------------------------------------------------------------- CLI


def test_cli_scope_and_inventory_errors(tmp_path: Path) -> None:
    source = write_inventory(tmp_path, ("a", make_repo(tmp_path, "a")))

    no_scope = runner.invoke(app, ["gitnexus", "refresh", "--inventory", str(source)])
    both = runner.invoke(
        app, ["gitnexus", "refresh", "--all", "--repo", "a", "--inventory", str(source)]
    )
    missing = runner.invoke(
        app, ["gitnexus", "status", "--all", "--inventory", str(tmp_path / "nope.toml")]
    )
    bad_timeout = runner.invoke(
        app, ["gitnexus", "refresh", "--all", "--timeout", "0", "--inventory", str(source)]
    )

    assert no_scope.exit_code == 2
    assert "explicit scope" in no_scope.stderr
    assert both.exit_code == 2
    assert missing.exit_code == 2
    assert "never discovered" in missing.stderr
    assert bad_timeout.exit_code == 2


def test_cli_status_all_json_contract(tmp_path: Path) -> None:
    source = write_inventory(tmp_path, ("a", make_repo(tmp_path, "a")))
    env = {k: v for k, v in _e2e_env(tmp_path).items() if k.startswith(("GNX_", "HOME"))}

    result = runner.invoke(
        app, ["gitnexus", "status", "--all", "--json", "--inventory", str(source)], env=env
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    assert result.stdout.endswith("}\n")
    data = json.loads(result.stdout)
    assert data["generator"] == "devxkit gitnexus status --all"
    assert data["schema_version"] == 1
    assert data["repos"][0]["outcome"] == "CURRENT"
    assert data["repos"][0]["index"]["preflight"] == "ok"


def _fake_gitnexus(bin_dir: Path, body: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "gitnexus"
    script.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _simulated_gitnexus(log: Path) -> str:
    """Native status reports stale while .gitnexus/runner-stale exists; analyze clears it."""
    return f"""log="{log}"
case "$1" in
status)
\tprintf '%s status\\n' "${{PWD##*/}}" >> "$log"
\tif [[ -f .gitnexus/runner-stale ]]; then echo 'Status: stale'; else echo 'Status: up-to-date'; fi
\t;;
analyze)
\tprintf '%s %s\\n' "${{PWD##*/}}" "$*" >> "$log"
\trm -f .gitnexus/runner-stale
\tprintf '{{"repoPath":"%s","lastCommit":"%s","branch":"%s"}}' "$(pwd -P)" \\
\t\t"$(git rev-parse HEAD)" "$(git branch --show-current)" > .gitnexus/meta.json
\techo 'Repository indexed successfully'
\t;;
*) exit 9 ;;
esac"""


def _e2e_env(tmp: Path) -> dict[str, str]:
    (tmp / "proc").mkdir(exist_ok=True)
    lsof = tmp / "lsof"
    lsof.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    lsof.chmod(0o700)
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(tmp / "home"),
            "PATH": f"{tmp / 'bin'}{os.pathsep}{env['PATH']}",
            "GNX_PROC_ROOT": str(tmp / "proc"),
            "GNX_LSOF_BIN": str(lsof),
        }
    )
    env.pop("DEVXKIT_DOTFILES_ROOT", None)
    return env


def _devxkit(tmp: Path, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "devxkit.main", "gitnexus", *args],
        capture_output=True,
        text=True,
        env=_e2e_env(tmp),
        check=False,
        timeout=timeout,
    )


def test_cli_refresh_end_to_end_through_packaged_helpers(tmp_path: Path) -> None:
    stale, drift, fresh = (make_repo(tmp_path, n) for n in ("stale", "drift", "fresh"))
    advance(stale)
    (drift / ".gitnexus" / "runner-stale").write_text("", encoding="utf-8")
    source = write_inventory(tmp_path, ("stale", stale), ("drift", drift), ("fresh", fresh))
    log = tmp_path / "calls.log"
    _fake_gitnexus(tmp_path / "bin", _simulated_gitnexus(log))

    dry = _devxkit(tmp_path, "refresh", "--all", "--dry-run", "--json", "--inventory", str(source))
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert outcomes(json.loads(dry.stdout)) == {
        "stale": "WOULD_REFRESH",
        "drift": "WOULD_REFRESH",
        "fresh": "FRESH",
    }
    dry_calls = log.read_text(encoding="utf-8").splitlines()
    assert dry_calls == ["drift status", "fresh status"]

    completed = _devxkit(tmp_path, "refresh", "--all", "--json", "--inventory", str(source))

    assert completed.returncode == 0, completed.stdout + completed.stderr
    data = json.loads(completed.stdout)
    assert outcomes(data) == {"stale": "REFRESHED", "drift": "REFRESHED", "fresh": "FRESH"}
    assert [r.get("drift") for r in data["repos"]] == ["STALE_VS_HEAD", "RUNNER_DRIFT", None]
    calls = log.read_text(encoding="utf-8").splitlines()[len(dry_calls) :]
    assert calls == [
        "stale analyze . --force --skip-agents-md --skip-skills",
        "drift status",
        "drift analyze . --force --skip-agents-md --skip-skills",
        "fresh status",
    ]
    assert data["safety"] == multi.SAFETY_NOTE
    assert data["repos"][0]["analyzer"]["signals_sent_to_own_group"] == []


def test_cli_refresh_timeout_bounds_only_its_own_analyzer(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "a")
    advance(repo)
    source = write_inventory(tmp_path, ("a", repo))
    _fake_gitnexus(tmp_path / "bin", "trap '' TERM\nsleep 60 &\nwait")
    bystander = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        started = time.monotonic()
        completed = _devxkit(
            tmp_path,
            "refresh",
            "--repo",
            "a",
            "--timeout",
            "1",
            "--json",
            "--inventory",
            str(source),
            timeout=60,
        )
        elapsed = time.monotonic() - started
    finally:
        survived = bystander.poll() is None
        bystander.kill()
        bystander.wait()

    assert completed.returncode == 1, completed.stdout + completed.stderr
    data = json.loads(completed.stdout)
    analyzer = data["repos"][0]["analyzer"]
    assert data["repos"][0]["outcome"] == "REFRESH_FAILED"
    assert analyzer["timed_out"] is True
    assert analyzer["signals_sent_to_own_group"] == ["SIGTERM", "SIGKILL"]
    assert analyzer["group_exited"] is True
    assert "only the analyzer process group(s) started by this command" in data["safety"]
    assert survived
    assert elapsed < 40


def test_existing_status_without_scope_is_unchanged(tmp_path: Path, monkeypatch) -> None:
    repo = make_repo(tmp_path, "a")
    monkeypatch.chdir(repo)

    result = runner.invoke(app, ["gitnexus", "status", "--json"])

    data = json.loads(result.stdout)
    assert result.exit_code == 0
    assert data["generator"] == "devxkit gitnexus status"
    assert data["status"] == "CURRENT"
    assert "repos" not in data
