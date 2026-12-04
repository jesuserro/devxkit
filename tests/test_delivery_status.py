"""Tests for delivery status read-only readiness report."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from devxkit.delivery.status import build_delivery_status_report
from devxkit.main import app
from devxkit.release.core import ReleaseError, ReleaseState

runner = CliRunner()


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def _setup_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / ".project.toml").write_text(
        '[project]\nname = "test"\n\n[devxkit.agent.validation]\ncommands = ["true"]\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "test"\nversion = "0.9.19"\n',
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "--quiet", "-m", "init")
    return tmp_path


def test_delivery_status_local_not_ready_on_feature_branch(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    _git(root, "checkout", "--quiet", "-b", "feature")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["schema_version"] == 1
    assert data["readiness"] == "not_ready"
    assert any("current branch must be main" in b for b in data["blockers"])
    assert data["ci"] is None
    assert data["validation"]["executed"] is False


def test_delivery_status_local_unknown_without_ci_or_origin_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Static validation + notes on main is unverified, not ready."""
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "unknown"
    assert data["release"]["notes_present"] is True
    assert data["release"]["main_synchronized"] is None
    assert data["ci"] is None
    assert data["validation"]["executed"] is False
    assert any("origin/main" in item for item in data["unverified"])
    assert any("CI/GitHub" in item for item in data["unverified"])
    assert any("static-only" in w for w in data["warnings"])


def test_delivery_status_local_unknown_when_origin_main_synced_without_ci(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)

    result = runner.invoke(app, ["delivery", "status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "unknown"
    assert data["release"]["main_synchronized"] is True
    assert any("CI/GitHub" in item for item in data["unverified"])


def test_delivery_status_no_validation_commands(tmp_path: Path, monkeypatch) -> None:
    root = _setup_repo(tmp_path)
    (tmp_path / ".project.toml").write_text('[project]\nname = "test"\n', encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "config")
    monkeypatch.chdir(root)

    report = build_delivery_status_report(root)

    assert report.readiness == "not_ready"
    assert "no validation commands configured" in report.blockers


def test_delivery_status_ci_error_is_unknown_not_proven_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)

    def _boom(_root: Path, _version: str):
        raise ReleaseError("simulated release plan failure")

    monkeypatch.setattr("devxkit.delivery.status.build_release_plan", _boom)

    result = runner.invoke(app, ["delivery", "status", "--ci", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["readiness"] == "unknown"
    assert data["ci"]["status"] == "error"
    assert "simulated release plan failure" in data["ci"]["error"]
    assert not any("simulated release plan failure" in b for b in data["blockers"])
    assert any("CI query error" in item for item in data["unverified"])


def test_delivery_status_ci_blockers_remain_not_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)

    class _Plan:
        version = type("V", (), {"value": "0.9.19", "tag": "v0.9.19"})()
        state = type("S", (), {"value": "fresh"})()
        github_release_status = "missing"
        can_create = False
        blockers = ("origin remote is missing",)
        warnings = ()

    monkeypatch.setattr(
        "devxkit.delivery.status.build_release_plan",
        lambda *_a, **_k: _Plan(),
    )

    result = runner.invoke(app, ["delivery", "status", "--ci", "--json"])

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["readiness"] == "not_ready"
    assert data["ci"]["status"] == "missing"
    assert "origin remote is missing" in data["blockers"]


@pytest.mark.parametrize(
    ("filename", "content", "version"),
    [
        ("pyproject.toml", '[project]\nname = "python-app"\nversion = "1.2.3"\n', "1.2.3"),
        ("package.json", '{"name":"node-app","version":"2.3.4"}\n', "2.3.4"),
        ("VERSION", "v3.4.5\n", "3.4.5"),
    ],
)
def test_delivery_status_reuses_release_plan_for_supported_manifests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    content: str,
    version: str,
) -> None:
    root = _setup_repo(tmp_path)
    (root / "pyproject.toml").unlink()
    (root / filename).write_text(content, encoding="utf-8")
    notes = root / "releases" / f"v{version}.md"
    notes.parent.mkdir()
    notes.write_text("# notes\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "manifest")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    seen: list[str] = []

    def plan(_root: Path, value: str):
        seen.append(value)
        return SimpleNamespace(
            version=SimpleNamespace(value=value, tag=f"v{value}"),
            state=ReleaseState.FRESH,
            github_release_status="missing",
            can_create=True,
            blockers=(),
            warnings=(),
        )

    monkeypatch.setattr("devxkit.delivery.status.build_release_plan", plan)

    report = build_delivery_status_report(root, query_ci=True)

    assert seen == [version]
    assert report.release.version_source == filename
    assert report.ci is not None
    assert report.ci["status"] == "missing"
    assert report.ci["can_create"] is True


def test_delivery_status_absent_and_malformed_manifests_are_not_remote_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup_repo(tmp_path)
    (root / "pyproject.toml").unlink()
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "no manifest")
    monkeypatch.setattr(
        "devxkit.delivery.status.build_release_plan",
        lambda *_a, **_k: pytest.fail("release plan must not run without a version"),
    )

    absent = build_delivery_status_report(root, query_ci=True)
    assert absent.ci is not None and absent.ci["status"] == "not_applicable"

    (root / "package.json").write_text("{not-json", encoding="utf-8")
    malformed = build_delivery_status_report(root, query_ci=True)
    assert malformed.ci is not None and malformed.ci["status"] == "unknown"
    assert "package.json" in malformed.ci["detail"]


def test_delivery_status_reports_already_published_separately_from_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _setup_repo(tmp_path)
    (root / "releases").mkdir()
    (root / "releases" / "v0.9.19.md").write_text("# notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "notes")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(
        "devxkit.delivery.status.build_release_plan",
        lambda *_a, **_k: SimpleNamespace(
            version=SimpleNamespace(value="0.9.19", tag="v0.9.19"),
            state=ReleaseState.ALREADY_RELEASED,
            github_release_status="exists",
            can_create=False,
            blockers=(),
            warnings=("v0.9.19 is already released",),
        ),
    )

    report = build_delivery_status_report(root, query_ci=True)

    assert report.ci is not None
    assert report.ci["status"] == "published"
    assert report.ci["already_published"] is True
    assert report.ci["can_create"] is False
    assert report.readiness == "ready"


@pytest.mark.parametrize("version", ["1.2.3-beta.1", "../../outside", ""])
def test_non_stable_declared_version_does_not_create_notes_path_or_remote_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    root = _setup_repo(tmp_path)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "fixture"\nversion = "{version}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        "devxkit.delivery.status.build_release_plan",
        lambda *_a, **_k: pytest.fail("unstable version must not invoke release plan"),
    )
    report = build_delivery_status_report(root, query_ci=True)
    assert report.release.notes_path is None
    assert report.ci is not None and report.ci["status"] == "unknown"
    assert report.ci["can_create"] is False


def test_hosted_main_evidence_holds_if_main_moves(tmp_path: Path, monkeypatch) -> None:
    from devxkit.agent.github import GitHubRead
    from devxkit.delivery.gate import RequiredCheck, RequiredEvidence, SentinelEvidence
    from devxkit.delivery.status import _build_hosted_section

    head = "a" * 40
    policy = RequiredEvidence(
        "main", "authoritative", "ok", "ok", (RequiredCheck("validate", 15368, "classic"),)
    )
    sentinel = SentinelEvidence(head, "main-sentinel", 15368, "ok", "pass", "success", ())
    monkeypatch.setattr("devxkit.delivery.status.read_required_evidence", lambda *_: policy)
    monkeypatch.setattr("devxkit.delivery.status.read_sentinel_evidence", lambda *_: sentinel)

    for final, verdict in ((head, "pass"), ("b" * 40, "hold")):
        reads = iter((head, final))
        monkeypatch.setattr(
            "devxkit.delivery.status.read_github_api",
            lambda *_, reads=reads: GitHubRead("ok", {"commit": {"sha": next(reads)}}),
        )
        report = _build_hosted_section(tmp_path, head)
        assert report["verdict"] == verdict
        assert report["sentinel"]["sha"] == head
