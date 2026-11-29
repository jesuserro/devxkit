"""Dashboard: deterministic HTML, partial data, redaction, accessibility, safe output.

The dashboard consumes the #23 typed ecosystem snapshot only. These tests pin:
determinism, every source status labelled (including stale-as-historical),
injection-proof escaping, privacy (no paths/secrets/network references in the
page), structural accessibility, the local-vs-hosted CI and declared-vs-tag
distinctions, and the owner-only atomic output contract.
"""

from __future__ import annotations

import shlex
import stat
import subprocess
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.catalog.discovery import build_catalog
from devxkit.ci import runner as ci_runner
from devxkit.dashboard.render import render_dashboard
from devxkit.dashboard.writer import default_output_path, write_owner_only
from devxkit.ecosystem import host, repo, snapshot
from devxkit.ecosystem.models import source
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


def _payload(
    tmp_path: Path, repos: dict[str, Path], opts: repo.Options, **kwargs: Any
) -> dict[str, Any]:
    from devxkit.gitnexus.inventory import load_inventory

    inv = load_inventory(_inventory(tmp_path, repos))
    kwargs.setdefault("procfs", FakeFS())
    return snapshot.build_snapshot(inv, opts=opts, **kwargs)


@pytest.fixture(autouse=True)
def _no_real_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "discover", lambda _fs: [])


# ------------------------------------------------------------ crafted payloads


def _repo_sources(**overrides: Any) -> dict[str, Any]:
    base = {
        "identity": source("ok", {"name": "sample", "project": "sampleproj"}),
        "git": source(
            "ok",
            {
                "head": "a" * 40,
                "branch": "main",
                "detached": False,
                "dirty": False,
                "changed_entries": 0,
                "sync": {
                    "basis": "local remote-tracking ref; no fetch was performed",
                    "ref": "origin/main",
                    "state": "in_sync",
                    "ahead": 0,
                    "behind": 0,
                },
            },
        ),
        "version": source(
            "ok",
            {
                "declared": {"version": "1.0.0", "file": "pyproject.toml", "package": "sample"},
                "tag": {"state": "at_head", "name": "v1.0.0", "commit": "a" * 40},
                "installed": {"scope": "x", "version": "1.0.0", "state": "installed"},
                "declared_matches_head_tag": True,
                "head_tags": ["v1.0.0"],
                "nearest_reachable": {
                    "name": "v1.0.0",
                    "commits_behind_head": 0,
                    "basis": "nearest reachable local version tag",
                },
            },
        ),
        "project": source(
            "ok",
            {
                "result": "PASS",
                "project_toml": True,
                "counts": {"ok": 5, "info": 0, "warnings": 0, "errors": 0},
            },
        ),
        "delivery": source(
            "ok",
            {
                "readiness": "ready",
                "blockers": [],
                "unverified_count": 0,
                "validation": {"command_count": 5, "static_status": "declared", "executed": False},
                "release_notes_present": True,
                "release_plan": None,
            },
        ),
        "local_ci": source(
            "ok",
            {
                "scope": "local",
                "hosted_checks": "not_evaluated",
                "verified_by": "events.sources.local_ci_outcome",
                "current": True,
                "matches_current_head": True,
                "run_id": "run-1",
                "state": "complete",
                "result": "pass",
                "head": "a" * 40,
                "finished_at": "2026-11-29T00:00:00Z",
                "steps": [{"index": 0, "status": "pass", "exit_code": 0, "duration_seconds": 1}],
            },
        ),
        "hosted_checks": source("skipped", detail="network not enabled (pass --network)"),
        "tasks": source("skipped", detail="network not enabled (pass --network)"),
        "ownership": source(
            "ok", {"reservation": None}, detail="no reservation recorded; presence is separate"
        ),
        "events": source(
            "ok",
            {
                "counts": {"total": 6, "pending": 0, "processed": 6, "error": 0},
                "sources": 2,
                "error_events": 0,
            },
        ),
        "toolchain": source(
            "ok",
            {
                "tools": 4,
                "by_status": {"OK": 3, "MISSING": 1},
                "versions": [],
                "attention": [{"name": "ty", "status": "MISSING"}],
            },
        ),
        "knowledge": source(
            "ok", {"total": 9, "by_kind": {"markdown": 9}, "missing": 0, "oldest_age_seconds": 100}
        ),
    }
    base.update(overrides)
    return base


def _crafted(**repo_overrides: Any) -> dict[str, Any]:
    """A complete hand-built snapshot payload (renderer-level fixture)."""
    return {
        "schema_version": 1,
        "generator": "devxkit ecosystem status",
        "kind": "ecosystem_snapshot",
        "generated_at": "2026-11-29T12:00:00Z",
        "read_only": True,
        "claim": "Point-in-time observation; not a lock or availability promise.",
        "options": {"network": False, "quota": False, "include_paths": False},
        "inventory": {"source": None, "repos": 1},
        "repos": [{"name": "sample", "sources": _repo_sources(**repo_overrides)}],
        "host": {
            "processes": source(
                "ok",
                {
                    "scope": "current user processes only",
                    "count": 1,
                    "truncated": False,
                    "agents": [
                        {
                            "agent": "codex",
                            "state": "RUNNING",
                            "mode": None,
                            "inventory_repo": "sample",
                        }
                    ],
                },
            ),
            "quota": source("skipped", detail="quota probes not enabled (pass --quota)"),
            "capabilities": source(
                "ok",
                {
                    "cli_ready": ["gh", "uv"],
                    "cli_missing": ["gitnexus"],
                    "mcps_declared": ["gitnexus", "grafana"],
                    "skills": 9,
                    "skills_scope": "current working directory",
                },
            ),
        },
        "coverage": {
            "identity": {"ok": 1},
            "git": {"ok": 1},
            "version": {"ok": 1},
            "local_ci": {"ok": 1},
            "host.processes": {"ok": 1},
        },
        "complete": True,
        "error_sources": 0,
    }


# ------------------------------------------------------- structural HTML audit


class _PageAudit(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.counts: Counter[str] = Counter()
        self.lang: str | None = None
        self.has_charset = False
        self.has_viewport = False
        self.aria_labels: list[str] = []
        self.aria_live: list[str] = []
        self.src_or_href: list[str] = []
        self.badge_words: list[str] = []
        self._badge_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.counts[tag] += 1
        attr = dict(attrs)
        if tag == "html":
            self.lang = attr.get("lang")
        if tag == "meta":
            if attr.get("charset") == "utf-8":
                self.has_charset = True
            if attr.get("name") == "viewport":
                self.has_viewport = True
        if attr.get("src") is not None or attr.get("href") is not None:
            self.src_or_href.append(f"{tag}:{attr.get('src') or attr.get('href')}")
        if attr.get("aria-label"):
            self.aria_labels.append(str(attr["aria-label"]))
        if attr.get("aria-live"):
            self.aria_live.append(str(attr["aria-live"]))
        if tag == "span" and "badge" in (attr.get("class") or ""):
            self._badge_depth += 1

    def handle_data(self, data: str) -> None:
        if self._badge_depth and data.strip():
            self.badge_words.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._badge_depth:
            self._badge_depth -= 1


def _audit(html_text: str) -> _PageAudit:
    audit = _PageAudit()
    audit.feed(html_text)
    audit.close()
    return audit


# ------------------------------------------------------------------- renderer


def test_render_is_deterministic() -> None:
    payload = _crafted()
    first = render_dashboard(payload)
    assert render_dashboard(_crafted()) == first  # same input, same output
    assert first.endswith("</html>\n")


def test_page_structure_and_accessibility() -> None:
    audit = _audit(render_dashboard(_crafted()))
    assert audit.counts["h1"] == 1
    assert audit.counts["h2"] >= 3  # snapshot, repositories, host
    assert audit.counts["h3"] >= 4  # repo card + three host cards
    assert audit.lang == "en"
    assert audit.has_charset and audit.has_viewport
    assert audit.aria_labels and all(audit.aria_labels)
    assert "polite" in audit.aria_live  # filter results announced politely
    assert audit.badge_words  # statuses are text, never color alone


def test_page_has_no_external_references() -> None:
    html_text = render_dashboard(_crafted())
    audit = _audit(html_text)
    assert audit.src_or_href == []  # no src/href anywhere: no CDN, image, link, tracker
    assert audit.counts["img"] == 0
    assert audit.counts["script"] == 1  # exactly one inline script, no external JS
    assert "http://" not in html_text and "https://" not in html_text
    assert "@import" not in html_text and "url(" not in html_text


def test_failed_inventory_payload_renders_without_inventing_repos() -> None:
    payload = {
        "schema_version": 1,
        "generator": "devxkit ecosystem status",
        "kind": "ecosystem_snapshot",
        "generated_at": "2026-11-29T12:00:00Z",
        "read_only": True,
        "claim": "c",
        "inventory": {"source": None, "repos": 0, "error": "repository inventory not found"},
        "repos": [],
        "complete": False,
    }
    html_text = render_dashboard(payload)
    audit = _audit(html_text)
    assert audit.counts["h3"] == 3  # only the host cards
    assert "repository inventory not found" in html_text
    assert "No repository was collected" in html_text
    assert "devxkit dashboard build" in html_text


def test_every_source_status_is_labelled_explicitly() -> None:
    overrides = {
        "git": source("error", None, detail="HEAD is unreadable"),
        "local_ci": source(
            "stale",
            {
                "current": False,
                "matches_current_head": False,
                "historical": {
                    "run_id": "run-1",
                    "state": "complete",
                    "result": "pass",
                    "head": "b" * 40,
                    "finished_at": "2026-11-28T00:00:00Z",
                },
            },
            detail="evidence_head_mismatch",
        ),
        "events": source("unknown", None, detail="no event ledger for this worktree"),
        "toolchain": source("error", None, detail="boom"),
    }
    html_text = render_dashboard(_crafted(**overrides))
    for word in ("git error", "local_ci stale", "events unknown", "toolchain error"):
        assert word in html_text
    # a stale local PASS is labelled historical, never shown as current
    assert "historical run <code>pass</code>" in html_text
    assert "does not describe the current worktree" in html_text
    assert "never read as a current pass" in html_text


def test_declared_tag_mismatch_and_behind_state_are_prominent() -> None:
    version = source(
        "ok",
        {
            "declared": {"version": "0.0.1", "file": "package.json", "package": "widget"},
            "tag": {"state": "absent", "name": None, "commit": None},
            "installed": {"scope": "x", "version": None, "state": "unknown"},
            "declared_matches_head_tag": False,
            "head_tags": ["v0.144.1"],
            "nearest_reachable": {
                "name": "v0.143.0",
                "commits_behind_head": 12,
                "basis": "nearest reachable local version tag",
            },
        },
    )
    git = source(
        "ok",
        {
            "head": "c" * 40,
            "branch": "main",
            "detached": False,
            "dirty": True,
            "changed_entries": 2,
            "sync": {
                "basis": "local remote-tracking ref; no fetch was performed",
                "state": "behind",
                "ahead": 0,
                "behind": 3,
            },
        },
    )
    html_text = render_dashboard(_crafted(version=version, git=git))
    assert "declared != head tag" in html_text
    assert "0.0.1" in html_text and "v0.144.1" in html_text
    assert "last release point: <code>v0.143.0</code> (12 commits behind HEAD) - historical" in (
        html_text
    )
    assert "sync: behind" in html_text
    assert "no fetch" in html_text


def test_local_vs_hosted_ci_stay_distinct() -> None:
    html_text = render_dashboard(_crafted())
    assert "Local CI (exact local evidence)" in html_text
    assert "Hosted CI (GitHub, exact HEAD)" in html_text
    assert "not evaluated offline - pass --network" in html_text
    assert "hosted checks are a separate fact, never substituted here" in html_text


def test_delivery_renders_remote_state_separately_from_creation_readiness() -> None:
    delivery = source(
        "ok",
        {
            "readiness": "ready",
            "blockers": [],
            "release_plan": {
                "queried": True,
                "status": "published",
                "tag": "v1.0.0",
                "can_create": False,
                "already_published": True,
            },
        },
    )

    html_text = render_dashboard(_crafted(delivery=delivery))

    assert "remote release state: published" in html_text
    assert "release already published; creating another is not applicable" in html_text
    assert "remote verification, distinct from local tag observation" in html_text


def test_tasks_waves_render_and_incomplete_graph_never_reports_ready() -> None:
    ok = source(
        "ok",
        {
            "authority": "github",
            "open_count": 3,
            "graph_complete": True,
            "readiness": "evaluated",
            "counts": {"ready": 1, "blocked": 1, "unknown": 0, "closed": 1},
            "unverified_ready": 0,
            "waves": [
                {
                    "wave": 0,
                    "tasks": [{"ref": "acme/widget#7", "title": "first"}],
                    "truncated": False,
                },
                {
                    "wave": 1,
                    "tasks": [{"ref": "acme/widget#9", "title": "second"}],
                    "truncated": False,
                },
            ],
            "unschedulable": [],
            "unschedulable_total": 0,
            "cycles": 0,
        },
    )
    html_text = render_dashboard(_crafted(tasks=ok))
    assert "wave 0: acme/widget#7 first" in html_text
    assert "wave 1: acme/widget#9 second" in html_text

    incomplete = source(
        "unknown",
        {
            "authority": "github",
            "open_count": 3,
            "graph_complete": False,
            "readiness": "incomplete",
            "counts": {"ready": 0, "blocked": 1, "unknown": 0, "closed": 1},
            "unverified_ready": 1,
            "waves": [],
            "problems": {"dependencies_unavailable": 1},
        },
        detail="dependency graph is incomplete; no task is reported ready",
    )
    html_text = render_dashboard(_crafted(tasks=incomplete))
    assert "graph incomplete - no task is reported ready" in html_text
    assert "unverified ready: 1" in html_text
    assert "wave 0:" not in html_text


def test_quota_windows_unknown_and_skipped_are_explicit() -> None:
    payload = _crafted()
    payload["host"]["quota"] = source(
        "ok",
        {
            "providers": [
                {
                    "provider": "codex",
                    "status": "available",
                    "reason": None,
                    "windows": [
                        {
                            "name": "primary",
                            "percent_remaining": 80,
                            "window_minutes": None,
                            "resets_at": "2026-11-29T13:00:00Z",
                            "freshness": "fresh",
                        }
                    ],
                },
                {"provider": "claude", "status": "unknown", "reason": "no log", "windows": []},
            ]
        },
    )
    html_text = render_dashboard(payload)
    assert "primary: 80% remaining" in html_text
    assert "claude unknown" in html_text and "no log" in html_text
    assert "unknown/stale/error is never availability" in html_text
    assert "pass --quota to observe provider windows" in render_dashboard(_crafted())


def test_ownership_and_presence_are_distinct_facts() -> None:
    ownership = source(
        "ok",
        {
            "reservation": {
                "task": "24",
                "worker": "opencode",
                "provider": "opencode",
                "model": "glm-x",
                "claimed_head": "d" * 40,
            },
            "owner_process": {"verdict": "alive", "kind": "agent"},
            "head_drift": False,
        },
    )
    html_text = render_dashboard(_crafted(ownership=ownership))
    assert "reserved by <code>opencode</code>" in html_text
    assert "codex RUNNING" in html_text
    assert "process presence only; not busy/idle, not quota, not ownership" in html_text
    missing = render_dashboard(_crafted(ownership=source("ok", {"reservation": None})))
    assert "does not prove no writer exists" in missing


def test_refresh_command_reflects_collection_options() -> None:
    payload = _crafted()
    payload["options"] = {"network": True, "quota": True, "include_paths": False}
    assert "devxkit dashboard build --network --quota" in render_dashboard(payload)
    plain = render_dashboard(_crafted())
    assert "<code>devxkit dashboard build</code>" in plain
    assert "build --network" not in plain and "build --quota" not in plain


def test_untrusted_fields_are_escaped_and_cannot_inject() -> None:
    hostile = "<script>alert(1)</script>"
    payload = _crafted()
    payload["repos"][0]["sources"]["identity"] = source("ok", {"name": hostile, "project": hostile})
    payload["repos"][0]["sources"]["version"] = source(
        "ok",
        {
            "declared": {"version": '"><img src=x>', "file": hostile},
            "head_tags": ["v1.0.0"],
            "nearest_reachable": None,
            "installed": {"scope": "x", "version": None, "state": "unknown"},
        },
    )
    html_text = render_dashboard(payload)
    audit = _audit(html_text)
    assert audit.counts["script"] == 1  # only the page's own inline script
    assert html_text.count("<script>") == 1
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "&lt;img src=x&gt;" in html_text
    assert "alert(1)" not in html_text.replace("&lt;script&gt;alert(1)&lt;/script&gt;", "")


# ------------------------------------------------------------------- CLI/writer


def _run_build(tmp_path: Path, repos: dict[str, Path], out: Path, opts: repo.Options) -> Any:
    inv = _inventory(tmp_path, repos)
    args = [
        "dashboard",
        "build",
        "--inventory",
        str(inv),
        "--output",
        str(out),
        "--evidence-dir",
        str(opts.evidence_dir),
        "--ledger-dir",
        str(opts.ledger_dir),
        "--route-state-dir",
        str(opts.route_state_dir),
    ]
    return cli.invoke(app, args)


def test_cli_writes_owner_only_file_with_full_content(tmp_path: Path, opts: repo.Options) -> None:
    root, head = make_repo(tmp_path, ["true"])
    ci_runner.run_ci(root, head, evidence_base=opts.evidence_dir)
    out = tmp_path / "dash.html"
    result = _run_build(tmp_path, {"alpha": root}, out, opts)
    assert result.exit_code == 0, result.output
    refresh = next(
        line for line in result.output.splitlines() if line.startswith("Refresh by re-running: ")
    )
    argv = shlex.split(refresh.removeprefix("Refresh by re-running: "))
    assert argv[:3] == ["devxkit", "dashboard", "build"]
    assert argv[argv.index("--output") + 1] == str(out)
    assert "--inventory" in argv and "--evidence-dir" in argv
    text = out.read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    assert text.startswith("<!DOCTYPE html>")
    assert "alpha" in text and "static point-in-time snapshot" in text.lower()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    # rerunning replaces the file atomically without leaving temporaries
    result = _run_build(tmp_path, {"alpha": root}, out, opts)
    assert result.exit_code == 0
    assert not list(out.parent.glob(".dashboard.*.tmp"))
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_cli_partial_snapshot_exits_three_but_writes_labelled_page(
    tmp_path: Path, opts: repo.Options
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    out = tmp_path / "dash.html"
    result = _run_build(tmp_path, {"alpha": root, "ghost": tmp_path / "missing"}, out, opts)
    assert result.exit_code == 3
    text = out.read_text(encoding="utf-8")
    assert "identity error" in text
    assert "source errors: 1" in text


def test_cli_missing_inventory_is_usage_error_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEVXKIT_REPOS_FILE", str(tmp_path / "absent.toml"))
    out = tmp_path / "sub" / "dash.html"
    result = cli.invoke(app, ["dashboard", "build", "--output", str(out)])
    assert result.exit_code == 2
    assert "never discovered" in result.output
    assert not out.exists()


def test_output_symlink_is_rejected_without_touching_the_victim(
    tmp_path: Path, opts: repo.Options
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    victim = tmp_path / "victim.html"
    victim.write_text("do not touch\n", encoding="utf-8")
    out = tmp_path / "dash.html"
    out.symlink_to(victim)
    result = _run_build(tmp_path, {"alpha": root}, out, opts)
    assert result.exit_code == 2
    assert "symlink" in result.output
    assert victim.read_text(encoding="utf-8") == "do not touch\n"
    assert out.is_symlink()


def test_output_through_symlinked_directory_is_rejected(tmp_path: Path, opts: repo.Options) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link-dir"
    link_dir.symlink_to(real_dir, target_is_directory=True)
    result = _run_build(tmp_path, {"alpha": root}, link_dir / "dash.html", opts)
    assert result.exit_code == 2
    assert "unsafe output target" in result.output
    assert not (real_dir / "dash.html").exists()


def test_output_directory_and_special_targets_are_rejected(
    tmp_path: Path, opts: repo.Options
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    out = tmp_path / "a-directory"
    out.mkdir()
    result = _run_build(tmp_path, {"alpha": root}, out, opts)
    assert result.exit_code == 2
    assert "not a regular file" in result.output
    assert list(out.iterdir()) == []


def test_existing_regular_file_is_replaced_atomically(tmp_path: Path, opts: repo.Options) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    out = tmp_path / "dash.html"
    out.write_text("stale content\n", encoding="utf-8")
    out.chmod(0o644)
    result = _run_build(tmp_path, {"alpha": root}, out, opts)
    assert result.exit_code == 0, result.output
    assert "stale content" not in out.read_text(encoding="utf-8")
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_privacy_no_paths_secrets_or_env_in_the_page(
    tmp_path: Path, opts: repo.Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_API_TOKEN", "env-secret-value")
    ghp = "ghp_" + "A1b2C3d4E5" * 3
    root, _ = make_repo(tmp_path, ["true"])
    (root / ".project.toml").write_text(
        f'[project]\nname = "n {ghp} /home/someone/priv"\n'
        '[devxkit.agent.validation]\ncommands = ["true"]\n'
    )
    _git(root, "commit", "-q", "-am", "name")
    out = tmp_path / "dash.html"
    result = _run_build(tmp_path, {"alpha": root}, out, opts)
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    for leaked in (ghp, "env-secret-value", "EXAMPLE_API_TOKEN", str(root), str(tmp_path)):
        assert leaked not in text
    assert str(Path.home()) not in text


def test_default_output_path_is_private_state() -> None:
    assert default_output_path().name == "dashboard.html"
    assert default_output_path().parent.name == "devxkit"


def test_catalog_lists_dashboard_with_write_effects() -> None:
    entries = {c.path: c for c in build_catalog().commands}
    entry = entries["devxkit dashboard build"]
    assert entry.effects == ("WRITES", "EXECUTES", "NETWORK")
    assert "READ_ONLY" not in entry.effects


def test_writer_default_is_owner_only_mode(tmp_path: Path) -> None:
    out = tmp_path / "nested" / "dash.html"
    result = write_owner_only(out, "<html></html>\n")
    assert result["bytes"] == 14
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert not list(out.parent.glob(".dashboard.*.tmp"))


# ------------------------------------- version envelope against a real repository


def test_cli_shows_declared_vs_head_tag_mismatch_on_a_real_checkout(
    tmp_path: Path, opts: repo.Options
) -> None:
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
    _git(work, "reset", "-q", "--hard", "HEAD~1")  # local checkout is now behind
    payload = _payload(tmp_path, {"w": work}, opts)
    ver = payload["repos"][0]["sources"]["version"]["data"]
    assert ver["declared"]["version"] == "0.0.1"
    assert ver["head_tags"] == ["v0.144.1"]
    assert ver["declared_matches_head_tag"] is False
    assert ver["tag"]["state"] == "absent"
    sync = payload["repos"][0]["sources"]["git"]["data"]["sync"]
    assert (sync["state"], sync["behind"]) == ("behind", 1)

    out = tmp_path / "dash.html"
    result = _run_build(tmp_path, {"w": work}, out, opts)
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert "declared != head tag" in text
    assert "v0.144.1" in text and "0.0.1" in text
    assert "sync: behind" in text

    # moving past the tag makes the nearest tag historical
    _git(work, "commit", "-q", "--allow-empty", "-m", "past the tag")
    ver = _payload(tmp_path, {"w": work}, opts)["repos"][0]["sources"]["version"]["data"]
    assert ver["head_tags"] == []
    assert ver["nearest_reachable"]["name"] == "v0.144.1"
    assert ver["nearest_reachable"]["commits_behind_head"] == 1
    text = _run_build(tmp_path, {"w": work}, tmp_path / "dash2.html", opts)
    assert text.exit_code == 0, text.output
    page = (tmp_path / "dash2.html").read_text(encoding="utf-8")
    assert "v0.144.1</code> (1 commits behind HEAD) - historical" in page


def test_skipped_sources_are_not_reported_as_all_ok() -> None:
    from devxkit.dashboard.render import REPO_SOURCE_ORDER, _source_badges

    sources = {name: source("ok", {}) for name in REPO_SOURCE_ORDER}
    sources[REPO_SOURCE_ORDER[0]] = source("skipped")
    assert "observed sources ok; some skipped" in _source_badges(sources)
    assert "all sources ok" not in _source_badges(sources)
