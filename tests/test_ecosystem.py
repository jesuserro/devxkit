"""Ecosystem snapshot: inventory errors, partial failures, redaction, offline default."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.catalog.discovery import build_catalog
from devxkit.ci import runner as ci_runner
from devxkit.ecosystem import host, repo, snapshot
from devxkit.ecosystem.models import Scrubber
from devxkit.gitnexus.inventory import InventoryError, RepoEntry, load_inventory
from devxkit.main import app
from tests.test_ci_runner import IDENT, make_repo

cli = CliRunner()


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *IDENT, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _inventory(tmp_path: Path, repos: dict[str, Path], extra: str = "") -> Path:
    body = "schema_version = 1\n"
    for name, path in repos.items():
        body += f'\n[[repos]]\nname = "{name}"\npath = "{path}"\n{extra}'
    inv = tmp_path / "repos.toml"
    inv.write_text(body, encoding="utf-8")
    return inv


class FakeFS:
    def available(self) -> bool:
        return True


@pytest.fixture
def dirs(tmp_path: Path) -> dict[str, Path]:
    return {
        "evidence": tmp_path / "evidence",
        "ledger": tmp_path / "ledger",
        "route": tmp_path / "route",
    }


@pytest.fixture
def opts(dirs: dict[str, Path]) -> repo.Options:
    return repo.Options(
        evidence_dir=dirs["evidence"], ledger_dir=dirs["ledger"], route_state_dir=dirs["route"]
    )


def _build(tmp_path: Path, repos: dict[str, Path], opts: repo.Options, **kwargs: Any):
    inv = load_inventory(_inventory(tmp_path, repos))
    kwargs.setdefault("procfs", FakeFS())
    return snapshot.build_snapshot(inv, opts=opts, **kwargs)


def _src(payload: dict[str, Any], name: str, index: int = 0) -> dict[str, Any]:
    return payload["repos"][index]["sources"][name]


@pytest.fixture(autouse=True)
def _no_real_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "discover", lambda _fs: [])


# ------------------------------------------------------------- inventory errors


def test_missing_inventory_is_usage_error_and_discovers_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEVXKIT_REPOS_FILE", str(tmp_path / "absent.toml"))
    result = cli.invoke(app, ["ecosystem", "status"])
    assert result.exit_code == 2
    assert "never discovered" in result.output


def test_invalid_inventory_and_unknown_repo_name(tmp_path: Path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("schema_version = 2\n")
    result = cli.invoke(app, ["ecosystem", "status", "--inventory", str(bad), "--json"])
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["repos"] == [] and data["complete"] is False
    assert "schema_version" in data["inventory"]["error"]

    root, _ = make_repo(tmp_path, ["true"])
    inv = _inventory(tmp_path, {"one": root})
    result = cli.invoke(app, ["ecosystem", "status", "--inventory", str(inv), "--repo", "nope"])
    assert result.exit_code == 2
    with pytest.raises(InventoryError):
        load_inventory(inv).select(["nope"])


# ------------------------------------------------------------ multiple repos


def test_multiple_repos_with_one_missing_keeps_the_others(
    tmp_path: Path, opts: repo.Options
) -> None:
    root, head = make_repo(tmp_path, ["true"])
    payload = _build(tmp_path, {"alpha": root, "ghost": tmp_path / "missing"}, opts)
    assert [r["name"] for r in payload["repos"]] == ["alpha", "ghost"]
    assert _src(payload, "git")["data"]["head"] == head
    ghost = payload["repos"][1]["sources"]
    assert ghost["identity"]["status"] == "error"
    assert {ghost[n]["status"] for n in ghost if n != "identity"} == {"skipped"}
    assert payload["complete"] is False
    assert payload["coverage"]["identity"] == {"ok": 1, "error": 1}


def test_cli_exit_code_and_clean_json(tmp_path: Path, dirs: dict[str, Path]) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    inv = _inventory(tmp_path, {"alpha": root, "ghost": tmp_path / "missing"})
    args = ["ecosystem", "status", "--inventory", str(inv), "--json"]
    args += ["--evidence-dir", str(dirs["evidence"]), "--ledger-dir", str(dirs["ledger"])]
    args += ["--route-state-dir", str(dirs["route"])]
    result = cli.invoke(app, args)
    assert result.exit_code == 3
    data = json.loads(result.stdout)  # whole stdout is exactly one JSON document
    assert data["schema_version"] == 1 and data["read_only"] is True
    assert len(result.stdout.encode()) < 40_000
    assert not dirs["evidence"].exists() and not dirs["ledger"].exists()
    assert not dirs["route"].exists()


# ----------------------------------------------------- version and git facts


def test_missing_version_is_unknown_not_guessed(tmp_path: Path, opts: repo.Options) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    version = _src(_build(tmp_path, {"a": root}, opts), "version")
    assert version["status"] == "unknown"
    assert version["data"]["declared"] is None
    assert version["data"]["installed"]["state"] == "unknown"


def test_declared_vs_exact_tag_vs_installed(tmp_path: Path, opts: repo.Options) -> None:
    root, head = make_repo(tmp_path, ["true"])
    (root / "pyproject.toml").write_text('[project]\nname = "fixturepkg"\nversion = "1.2.3"\n')
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "version")
    tagged = _git(root, "rev-parse", "HEAD")
    _git(root, "tag", "v1.2.3")

    def fake(name: str | None) -> dict[str, Any]:
        assert name == "fixturepkg"
        return {"scope": "test", "version": "1.2.0", "state": "installed"}

    data = _src(_build(tmp_path, {"a": root}, opts, installed=fake), "version")["data"]
    assert data["declared"]["version"] == "1.2.3"
    assert data["tag"] == {
        "state": "at_head",
        "name": "v1.2.3",
        "commit": tagged,
        "basis": "local tag; remote tags are not queried offline",
    }
    assert data["installed"]["matches_declared"] is False

    (root / "tracked.txt").write_text("two\n")
    _git(root, "commit", "-q", "-am", "later")
    assert head != tagged
    data = _src(_build(tmp_path, {"a": root}, opts, installed=fake), "version")["data"]
    assert data["tag"]["state"] == "elsewhere"


def test_sync_is_judged_from_local_tracking_ref_without_fetch(
    tmp_path: Path, opts: repo.Options
) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
    (work / "f").write_text("1")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "one")
    _git(work, "push", "-q", "-u", "origin", "HEAD:main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True, capture_output=True)
    (other / "g").write_text("2")
    _git(other, "add", ".")
    _git(other, "commit", "-q", "-m", "remote-only")
    _git(other, "push", "-q", "origin", "HEAD:main")
    (work / "h").write_text("3")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "local-only")
    before = _git(work, "rev-parse", "origin/main")

    sync = _src(_build(tmp_path, {"w": work}, opts), "git")["data"]["sync"]
    assert (sync["state"], sync["ahead"], sync["behind"]) == (
        "ahead",
        1,
        0,
    )  # remote's extra not seen
    assert "no fetch" in sync["basis"]
    assert _git(work, "rev-parse", "origin/main") == before


def test_detached_and_dirty_are_reported(tmp_path: Path, opts: repo.Options) -> None:
    root, head = make_repo(tmp_path, ["true"])
    _git(root, "checkout", "-q", "--detach")
    (root / "untracked.txt").write_text("x")
    data = _src(_build(tmp_path, {"a": root}, opts), "git")["data"]
    assert data["detached"] is True and data["branch"] is None
    assert data["dirty"] is True and data["head"] == head


# ------------------------------------------------------- local CI vs hosted CI


def test_local_ci_exact_evidence_is_distinct_from_hosted_and_goes_stale(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path]
) -> None:
    root, head = make_repo(tmp_path, ["true"])
    report = ci_runner.run_ci(root, head, evidence_base=dirs["evidence"])
    assert report.result == "pass"
    payload = _build(tmp_path, {"a": root}, opts)
    ci = _src(payload, "local_ci")
    assert ci["status"] == "ok"
    assert ci["data"]["scope"] == "local"
    assert ci["data"]["hosted_checks"] == "not_evaluated"
    assert ci["data"]["matches_current_head"] is True
    assert set(ci["data"]["steps"][0]) == {"index", "status", "exit_code", "duration_seconds"}
    assert "command" not in json.dumps(ci) and "log" not in json.dumps(ci)
    assert _src(payload, "hosted_checks")["status"] == "skipped"

    (root / "tracked.txt").write_text("moved\n")
    _git(root, "commit", "-q", "-am", "move head")
    stale = _src(_build(tmp_path, {"a": root}, opts), "local_ci")
    assert stale["status"] == "stale"
    assert stale["data"]["matches_current_head"] is False


def test_no_local_ci_evidence_is_unknown_and_corrupt_is_error(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path]
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    assert _src(_build(tmp_path, {"a": root}, opts), "local_ci")["status"] == "unknown"
    run_dir = dirs["evidence"] / ci_runner.repo_key(root.resolve()) / "run1"
    run_dir.mkdir(parents=True, mode=0o700)
    dirs["evidence"].chmod(0o700)
    (run_dir.parent).chmod(0o700)
    (run_dir / "result.json").write_text("{not json")
    assert _src(_build(tmp_path, {"a": root}, opts), "local_ci")["status"] == "error"


# ------------------------------------------------------------ offline default


def test_default_is_offline_no_probe_no_quota(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent import usage_quota
    from devxkit.release import core
    from devxkit.tasks import github_source as gs

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("network/probe used without opt-in")

    monkeypatch.setattr(gs, "gh_fetcher", boom)
    monkeypatch.setattr(usage_quota, "build_inventory", boom)
    monkeypatch.setattr(core, "build_release_plan", boom)
    monkeypatch.setattr("devxkit.delivery.status.build_release_plan", boom)
    root, _ = make_repo(tmp_path, ["true"])
    payload = _build(tmp_path, {"a": root}, opts)
    assert payload["options"] == {"network": False, "quota": False, "include_paths": False}
    for name in ("hosted_checks", "tasks"):
        assert _src(payload, name)["status"] == "skipped"
    assert payload["host"]["quota"]["status"] == "skipped"
    assert _src(payload, "delivery")["data"]["release_plan"] is None


def test_network_opt_in_reads_exact_head_checks_and_survives_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.release.core import ReleaseError
    from devxkit.tasks import github_source as gs

    root, head = make_repo(tmp_path, ["true"])
    (root / "package.json").write_text(
        '{"name":"sample-app","version":"1.2.3"}\n', encoding="utf-8"
    )
    _git(root, "add", "package.json")
    _git(root, "commit", "-q", "-m", "manifest")
    head = _git(root, "rev-parse", "HEAD")
    _git(root, "remote", "add", "origin", "https://user:s3cr3t-pass@github.com/acme/widget.git")
    calls: list[str] = []

    def fetch(path: str, _params: dict[str, str]) -> Any:
        calls.append(path)
        if path.endswith("/check-runs"):
            return [{"check_runs": [{"status": "completed", "conclusion": "success"}]}]
        raise gs.TaskSourceError(f"GET {path} failed token=abc123secret")

    def fail_plan(*_a: Any, **_k: Any) -> Any:
        raise ReleaseError("gh failed https://tok:en@github.com/x")

    monkeypatch.setattr(gs, "gh_fetcher", lambda _t: fetch)
    monkeypatch.setattr("devxkit.delivery.status.build_release_plan", fail_plan)
    opts = repo.Options(
        network=True,
        evidence_dir=tmp_path / "e",
        ledger_dir=tmp_path / "l",
        route_state_dir=tmp_path / "r",
    )
    payload = _build(tmp_path, {"a": root}, opts)
    hosted = _src(payload, "hosted_checks")
    assert hosted["status"] == "ok"
    assert hosted["data"]["scope"] == "hosted" and hosted["data"]["head"] == head
    assert f"/repos/acme/widget/commits/{head}/check-runs" in calls
    assert _src(payload, "local_ci")["status"] == "unknown"  # hosted never fills local
    assert _src(payload, "tasks")["status"] == "error"  # one failing source...
    assert _src(payload, "delivery")["status"] == "error"
    assert _src(payload, "git")["status"] == "ok"  # ...does not erase the others
    text = json.dumps(payload)
    for secret in ("abc123secret", "s3cr3t-pass", "tok:en"):
        assert secret not in text


@pytest.mark.parametrize(
    ("manifest", "expected_status"),
    [(None, "not_applicable"), ("{not-json", "unknown")],
)
def test_delivery_collection_does_not_promote_version_absence_to_error(
    tmp_path: Path,
    manifest: str | None,
    expected_status: str,
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    (root / "pyproject.toml").unlink(missing_ok=True)
    if manifest is not None:
        (root / "package.json").write_text(manifest, encoding="utf-8")
        _git(root, "add", "package.json")
        _git(root, "commit", "-q", "-m", "manifest boundary")

    result = repo.collect_delivery(
        RepoEntry(name="sample", path=root, branch="main"),
        Scrubber(),
        repo.Options(network=True),
    )

    assert result["status"] != "error"
    assert result["data"]["release_plan"]["status"] == expected_status


# ------------------------------------------------- partial failure, redaction


def test_one_source_failure_is_isolated_and_scrubbed(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = make_repo(tmp_path, ["true"])

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(f"cannot read {root}/secret.toml api_key=hunter2 under {Path.home()}")

    monkeypatch.setattr("devxkit.tools.status.build_toolchain_status", broken)
    monkeypatch.setattr("devxkit.knowledge.discovery.discover_knowledge_sources", broken)
    payload = _build(tmp_path, {"a": root}, opts)
    tool = _src(payload, "toolchain")
    assert tool["status"] == "error" and _src(payload, "knowledge")["status"] == "error"
    assert "hunter2" not in tool["detail"] and str(root) not in tool["detail"]
    assert "<repo:a>" in tool["detail"]
    assert _src(payload, "git")["status"] == "ok" and _src(payload, "version")["status"]
    assert payload["complete"] is False and payload["error_sources"] == 2


def test_paths_and_environment_are_omitted_by_default(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_API_TOKEN", "env-secret-value")
    root, _ = make_repo(tmp_path, ["echo env-secret-value"])
    text = json.dumps(_build(tmp_path, {"a": root}, opts))
    assert str(root) not in text and str(tmp_path) not in text
    assert "env-secret-value" not in text and "EXAMPLE_API_TOKEN" not in text
    assert str(Path.home()) not in text

    with_paths = repo.Options(
        include_paths=True,
        evidence_dir=opts.evidence_dir,
        ledger_dir=opts.ledger_dir,
        route_state_dir=opts.route_state_dir,
    )
    payload = _build(tmp_path, {"a": root}, with_paths)
    assert payload["repos"][0]["path"] == str(root.resolve())
    assert payload["inventory"]["source"] is not None


# --------------------------------------------------- host vs repository ownership


def test_host_processes_are_separate_from_repo_ownership(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = make_repo(tmp_path, ["true"])

    class P:
        agent, pid, starttime, state, mode, started_at = "codex", 4242, 1, "RUNNING", None, None
        cwd = str(root.resolve())

    monkeypatch.setattr(host, "discover", lambda _fs: [P()])
    payload = _build(tmp_path, {"a": root}, opts)
    processes = payload["host"]["processes"]["data"]
    assert processes["agents"] == [
        {"agent": "codex", "state": "RUNNING", "mode": None, "inventory_repo": "a"}
    ]
    assert "not task ownership" in processes["claim"]
    ownership = _src(payload, "ownership")
    assert ownership["data"] == {"reservation": None}
    assert "does not prove" in ownership["detail"]
    assert "4242" not in json.dumps(payload)  # pid only with --include-paths


def test_unreadable_process_table_is_unknown_not_empty(tmp_path: Path, opts: repo.Options) -> None:
    class Dead:
        def available(self) -> bool:
            return False

    root, _ = make_repo(tmp_path, ["true"])
    payload = _build(tmp_path, {"a": root}, opts, procfs=Dead())
    assert payload["host"]["processes"]["status"] == "unknown"
    assert payload["host"]["processes"]["data"] is None


def test_quota_is_opt_in_allowlisted_and_never_availability(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.agent import usage_quota

    seen: dict[str, Any] = {}

    def fake(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {
            "generated_at": "2026-01-01T00:00:00Z",
            "stale_after_seconds": 1800,
            "providers": [
                {
                    "provider": "codex",
                    "quota": {
                        "status": "available",
                        "source": "/home/x/.codex/auth.json",
                        "windows": [{"name": "p", "percent_remaining": 80, "raw": "x"}],
                    },
                    "history": {"agent_runs": {"events": 3}},
                },
                {"provider": "claude", "quota": {"status": "unknown", "reason": "no log"}},
            ],
        }

    monkeypatch.setattr(usage_quota, "build_inventory", fake)
    root, _ = make_repo(tmp_path, ["true"])
    payload = _build(tmp_path, {"a": root}, opts, quota=True)
    quota = payload["host"]["quota"]
    assert quota["status"] == "ok" and seen["timeout"] == opts.timeout
    codex = quota["data"]["providers"][0]
    assert codex["windows"] == [
        {
            "name": "p",
            "percent_remaining": 80,
            "window_minutes": None,
            "resets_at": None,
            "freshness": None,
        }
    ]
    text = json.dumps(quota)
    assert "auth.json" not in text and "history" not in text
    assert quota["data"]["providers"][1]["status"] == "unknown"


# --------------------------------------------------------------------- catalog


def test_catalog_lists_the_command_with_its_effects() -> None:
    entries = {c.path: c for c in build_catalog().commands}
    entry = entries["devxkit ecosystem status"]
    assert "READ_ONLY" in entry.effects and "MUTATES_GIT" not in entry.effects


# ------------------------- review fixes: strict local CI, VERSION, tasks, scrubbing


def _ci_pass(tmp_path: Path, dirs: dict[str, Path]) -> tuple[Path, str, Path]:
    root, head = make_repo(tmp_path, ["true", "true"])
    report = ci_runner.run_ci(root, head, evidence_base=dirs["evidence"])
    assert report.result == "pass"
    return root, head, report.evidence_dir / "result.json"


def _rewrite(path: Path, edit: Any) -> None:
    payload = json.loads(path.read_text())
    edit(payload)
    path.write_text(json.dumps(payload))


def test_local_ci_dirty_checkout_is_not_a_current_pass(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path]
) -> None:
    root, _head, _ = _ci_pass(tmp_path, dirs)
    (root / "untracked.txt").write_text("x\n")
    ci = _src(_build(tmp_path, {"a": root}, opts), "local_ci")
    assert ci["status"] == "stale"
    assert ci["data"]["current"] is False and ci["data"]["matches_current_head"] is False
    assert "result" not in ci["data"] and "steps" not in ci["data"]
    assert ci["data"]["historical"]["result"] == "pass"
    assert "worktree_blocked" in ci["detail"]


def test_local_ci_tampered_step_subset_is_error_not_pass(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path]
) -> None:
    root, _head, result = _ci_pass(tmp_path, dirs)
    _rewrite(result, lambda p: p.update(steps=p["steps"][:1]))
    ci = _src(_build(tmp_path, {"a": root}, opts), "local_ci")
    assert ci["status"] == "error"
    assert "complete validation contract" in ci["detail"]
    assert "result" not in (ci["data"] or {})


def test_local_ci_wrong_tree_and_config_are_stale(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path]
) -> None:
    root, _head, result = _ci_pass(tmp_path, dirs)
    _rewrite(result, lambda p: p.update(tree="0" * 40, final_tree="0" * 40))
    ci = _src(_build(tmp_path, {"a": root}, opts), "local_ci")
    assert ci["status"] == "stale" and "evidence_tree_mismatch" in ci["detail"]
    assert ci["data"]["current"] is False


def test_local_ci_actual_pass_is_current_via_the_event_verifier(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path]
) -> None:
    root, head, _ = _ci_pass(tmp_path, dirs)
    ci = _src(_build(tmp_path, {"a": root}, opts), "local_ci")
    assert ci["status"] == "ok"
    data = ci["data"]
    assert data["current"] is True and data["result"] == "pass" and data["head"] == head
    assert data["verified_by"] == "events.sources.local_ci_outcome"
    assert [s["status"] for s in data["steps"]] == ["pass", "pass"]


def test_local_ci_detects_checkout_change_during_verification(
    tmp_path: Path, opts: repo.Options, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _head, _ = _ci_pass(tmp_path, dirs)
    from devxkit.events import sources as event_sources

    real = event_sources.local_ci_outcome

    def racing(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        (root / "tracked.txt").write_text("changed mid-read\n")
        _git(root, "commit", "-q", "-am", "race")
        return out

    monkeypatch.setattr(event_sources, "local_ci_outcome", racing)
    ci = _src(_build(tmp_path, {"a": root}, opts), "local_ci")
    assert ci["status"] == "error" and "retry" in ci["detail"]


def test_declared_version_file_precedence_and_malformed(tmp_path: Path, opts: repo.Options) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    (root / "VERSION").write_text("v3.4.5\n")
    data = _src(_build(tmp_path, {"a": root}, opts), "version")["data"]
    assert data["declared"] == {"version": "3.4.5", "file": "VERSION", "package": None}
    assert data["installed"]["state"] == "unknown"  # no system generation is inferred

    (root / "package.json").write_text('{"name": "pk", "version": "9.9.9"}')
    data = _src(_build(tmp_path, {"a": root}, opts), "version")["data"]
    assert data["declared"]["file"] == "package.json"  # manifest beats VERSION
    (root / "package.json").unlink()

    for bad in ("1.2.3\nextra\n", "latest\n", "x" * 400, "1.2.3 # token=abc\n", "\xff\xfe"):
        (root / "VERSION").write_bytes(bad.encode("latin-1"))
        ver = _src(_build(tmp_path, {"a": root}, opts), "version")
        assert ver["status"] == "unknown" and ver["data"]["declared"] is None
        assert "VERSION" in ver["detail"] and "abc" not in ver["detail"]


# ------------------------------------------------- version-shaped tag observation


def test_declared_head_tag_mismatch_and_behind_state_are_distinct_facts(
    tmp_path: Path, opts: repo.Options
) -> None:
    # package.json declares 0.0.1 while HEAD is tagged v0.144.1 and the
    # checkout is behind its local tracking ref (no fetch involved).
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
    (work / "package.json").write_text('{"name": "widget", "version": "0.0.1"}')
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "manifest")
    _git(work, "tag", "v0.144.1")
    (work / "f").write_text("1")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "future")
    _git(work, "push", "-q", "-u", "origin", "HEAD:main")
    _git(work, "reset", "-q", "--hard", "HEAD~1")  # behind without any fetch

    data = _src(_build(tmp_path, {"w": work}, opts), "version")["data"]
    assert data["declared"]["version"] == "0.0.1"
    assert data["head_tags"] == ["v0.144.1"]
    assert data["declared_matches_head_tag"] is False
    assert data["tag"] == {"state": "absent", "name": None, "commit": None}
    assert data["nearest_reachable"]["name"] == "v0.144.1"
    assert data["nearest_reachable"]["commits_behind_head"] == 0
    sync = _src(_build(tmp_path, {"w": work}, opts), "git")["data"]["sync"]
    assert (sync["state"], sync["ahead"], sync["behind"]) == ("behind", 0, 1)
    assert "no fetch" in sync["basis"]


def test_head_tags_are_observed_without_a_declared_version(
    tmp_path: Path, opts: repo.Options
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    _git(root, "tag", "v9.9.9")
    ver = _src(_build(tmp_path, {"a": root}, opts), "version")
    assert ver["status"] == "unknown" and ver["data"]["declared"] is None
    assert ver["data"]["head_tags"] == ["v9.9.9"]  # observed independently
    assert ver["data"]["nearest_reachable"]["commits_behind_head"] == 0
    assert ver["data"]["declared_matches_head_tag"] is None

    (root / "tracked.txt").write_text("moved\n")
    _git(root, "commit", "-q", "-am", "past the tag")
    data = _src(_build(tmp_path, {"a": root}, opts), "version")["data"]
    assert data["head_tags"] == []
    assert data["nearest_reachable"] == {
        "name": "v9.9.9",
        "commits_behind_head": 1,
        "basis": "nearest reachable local version tag; historical once HEAD moved past it",
    }


def test_only_version_shaped_tags_are_reported(tmp_path: Path, opts: repo.Options) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    for name in ("snapshot-1", "release", "vX", "2026"):
        _git(root, "tag", name)
    data = _src(_build(tmp_path, {"a": root}, opts), "version")["data"]
    assert data["head_tags"] == []
    assert data["nearest_reachable"] is None


def _issue(number: int, blocked_by: int = 0, state: str = "open", title: str = "t") -> dict:
    return {
        "number": number,
        "title": title,
        "state": state,
        "html_url": f"https://github.com/acme/widget/issues/{number}",
        "labels": [],
        "updated_at": "2026-01-01T00:00:00Z",
        "issue_dependencies_summary": {"total_blocked_by": blocked_by},
    }


def _task_fetch(issues: list[dict], edges: dict[int, list[int]]) -> Any:
    def fetch(path: str, _params: dict[str, str]) -> Any:
        if path.endswith("/issues"):
            return [issues]
        number = int(path.split("/issues/")[1].split("/")[0])
        return [
            [
                {
                    "number": n,
                    "state": next(i["state"] for i in issues if i["number"] == n),
                    "repository_url": "https://api.github.com/repos/acme/widget",
                }
                for n in edges[number]
            ]
        ]

    return fetch


def _tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fetch: Any, **opt: Any
) -> dict[str, Any]:
    from devxkit.tasks import github_source as gs

    root, _ = make_repo(tmp_path, ["true"])
    _git(root, "remote", "add", "origin", "https://github.com/acme/widget.git")
    monkeypatch.setattr(gs, "gh_fetcher", lambda _t: fetch)
    options = repo.Options(network=True, evidence_dir=tmp_path / "e", **opt)
    return _src(_build(tmp_path, {"a": root}, options), "tasks")


def test_tasks_use_native_classifier_waves_and_sanitized_titles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    issues = [
        _issue(1, title="first token=abc123 " + "z" * 200),
        _issue(2, blocked_by=1),
        _issue(3, blocked_by=1),
        _issue(4, state="closed"),
    ]
    out = _tasks(tmp_path, monkeypatch, _task_fetch(issues, {2: [1], 3: [2]}))
    data = out["data"]
    assert out["status"] == "ok" and data["graph_complete"] is True
    assert data["counts"] == {"ready": 1, "blocked": 2, "unknown": 0, "closed": 1}
    assert [[t["ref"] for t in w["tasks"]] for w in data["waves"]] == [
        ["acme/widget#1"],
        ["acme/widget#2"],
        ["acme/widget#3"],
    ]
    title = data["waves"][0]["tasks"][0]["title"]
    assert "abc123" not in title and len(title) <= 80


def test_tasks_incomplete_graph_never_reports_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.tasks import github_source as gs

    issues = [_issue(1), _issue(2, blocked_by=1)]

    def failing(path: str, params: dict[str, str]) -> Any:
        if "/dependencies/" in path:
            raise gs.TaskSourceError("boom")
        return _task_fetch(issues, {})(path, params)

    out = _tasks(tmp_path, monkeypatch, failing)
    data = out["data"]
    assert out["status"] == "unknown" and data["graph_complete"] is False
    assert data["counts"]["ready"] == 0 and data["unverified_ready"] == 1
    assert data["waves"] == [] and data["problems"] == {"dependencies_unavailable": 1}


def test_tasks_truncation_is_explicit_and_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo, "MAX_PLAN_ISSUES", 2)
    out = _tasks(tmp_path, monkeypatch, _task_fetch([_issue(i) for i in (1, 2, 3)], {}))
    assert out["data"]["truncated"] is True and out["data"]["graph_complete"] is False
    assert out["data"]["counts"]["ready"] == 0 and out["status"] == "unknown"


def test_untrusted_fields_are_scrubbed_including_bare_tokens(
    tmp_path: Path, opts: repo.Options
) -> None:
    ghp = "ghp_" + "A1b2C3d4E5" * 3
    pat = "github_pat_" + "x1Y2z3" * 6
    root, _ = make_repo(tmp_path, ["true"])
    (root / ".project.toml").write_text(
        f'[project]\nname = "n {ghp} /home/someone/priv"\n'
        '[devxkit.agent.validation]\ncommands = ["true"]\n'
    )
    _git(root, "commit", "-q", "-am", "name")
    _git(root, "checkout", "-q", "-b", f"feat-{pat}")
    (root / "VERSION").write_text("1.0.0\n")
    text = json.dumps(_build(tmp_path, {"a": root}, opts))
    for leaked in (ghp, pat, "/home/someone"):
        assert leaked not in text

    scrub = Scrubber(home="/home/jesus")
    for raw in (
        "sk-ant-" + "a" * 30,
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "xoxb-1234567890-abcdefghij",
        "eyJhbGciOiJI.eyJzdWIiOiIx.abcdefghijk",
        "see /Users/bob/code and /root/x",
    ):
        out = scrub.text(raw)
        assert out != raw and "bob" not in out and "/root/" not in out
    assert Scrubber(include_paths=True).text("/home/zed/x") == "/home/zed/x"


@pytest.mark.parametrize("body", ["a" * 36, "a" * 36 + ".synthetic-tail_" * 30 + "end_"])
def test_scrubber_redacts_entire_github_app_token(body: str) -> None:
    token = "ghs_" + body
    scrubber = Scrubber()
    assert scrubber.text(f"value {token} end") == "value *** end"
    assert scrubber.text(f"Bearer {token} end") == "*** end"
    assert scrubber.text(f'token="{token}" end') == "token=*** end"


def test_toolchain_versions_come_from_status_rows_without_new_tool_calls(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devxkit.tools import status as tools_status

    rows = (
        tools_status.ToolRow("ruff", "uv", ">=0.5", "0.5.1", "0.5.1", "OK"),
        tools_status.ToolRow("ty", "uv", None, "0.1", None, "MISSING"),
    )
    monkeypatch.setattr(
        "devxkit.tools.status.build_toolchain_status",
        lambda *_a, **_k: tools_status.ToolchainStatusReport(Path(), rows),
    )
    root, _ = make_repo(tmp_path, ["true"])
    data = _src(_build(tmp_path, {"a": root}, opts), "toolchain")["data"]
    assert data["versions"][0] == {
        "name": "ruff",
        "owner": "uv",
        "declared": ">=0.5",
        "locked": "0.5.1",
        "effective": "0.5.1",
        "status": "OK",
    }
    assert data["attention"] == [{"name": "ty", "status": "MISSING"}]


def test_linked_worktree_process_maps_to_inventory_family(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    linked = tmp_path / "linked"
    _git(root, "worktree", "add", "--detach", str(linked))

    class P:
        agent, pid, state, mode = "opencode", 4242, "RUNNING", None
        cwd = str(linked)

    monkeypatch.setattr(host, "discover", lambda _fs: [P()])
    payload = _build(tmp_path, {"canonical": root}, opts)
    assert payload["host"]["processes"]["data"]["agents"][0]["inventory_repo"] == "canonical"
