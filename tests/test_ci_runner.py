"""Fixture tests for the exact-revision local CI runner."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.catalog.discovery import build_catalog
from devxkit.ci import runner
from devxkit.main import app

cli = CliRunner()
IDENT = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *IDENT, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _config(commands: list[str], name: str | None = "fixture") -> str:
    head = f'[project]\nname = "{name}"\n\n' if name else ""
    body = ", ".join(json.dumps(command) for command in commands)
    return f"{head}[devxkit.agent.validation]\ncommands = [{body}]\n"


def make_repo(tmp_path: Path, commands: list[str], **kwargs) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet", "-b", "main")
    (root / ".project.toml").write_text(_config(commands, **kwargs), encoding="utf-8")
    (root / "tracked.txt").write_text("one\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "init")
    return root, _git(root, "rev-parse", "HEAD")


@pytest.fixture
def evidence(tmp_path: Path) -> Path:
    return tmp_path / "evidence"


def test_plan_is_read_only_and_classifies_commands(tmp_path: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true", "echo 'a b' | cat"])
    monkeypatch.chdir(root)
    result = cli.invoke(app, ["ci", "plan", "--json", "--expected-head", head])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["ready"] is True
    assert data["hosted_checks"] == "not_evaluated"
    assert [s["mode"] for s in data["steps"]] == ["argv", "shell"]
    assert _git(root, "status", "--porcelain") == ""


def test_run_pass_records_private_evidence_without_raw_logs(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true", "echo visible-$((6*7)) && echo err >&2"])
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.result == "pass" and report.state == "complete"
    payload = report.as_json()
    assert "visible-42" not in json.dumps(payload)
    assert payload["hosted_checks"] == "not_evaluated"
    assert payload["final_head"] == head
    run_dir = report.evidence_dir
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(evidence.stat().st_mode) == 0o700
    for entry in run_dir.iterdir():
        assert entry.stat().st_uid == os.getuid()
        assert stat.S_IMODE(entry.stat().st_mode) == 0o600
    log = (run_dir / "step-02.log").read_text()
    assert "visible-42" in log and "err" in log
    on_disk = json.loads((run_dir / "result.json").read_text())
    assert on_disk == json.loads(json.dumps(payload))
    assert not list(run_dir.glob(".*.tmp"))
    assert all(isinstance(s["duration_seconds"], float) for s in payload["steps"])
    assert _git(root, "status", "--porcelain") == ""


def test_first_failure_stops_and_marks_not_run(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true", "sh -c 'exit 7'", "true"])
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.result == "fail"
    statuses = [(s.status, s.exit_code) for s in report.steps]
    assert statuses == [("pass", 0), ("fail", 7), ("not_run", None)]
    assert report.steps[2].reason and report.steps[2].log is None
    assert runner.exit_code_for(report) == runner.EXIT_FAIL


def test_timeout_kills_process_group(tmp_path: Path, evidence: Path) -> None:
    marker = tmp_path / "survivor"
    root, head = make_repo(tmp_path, [f"sh -c '(sleep 3; touch {marker}) & sleep 30'", "true"])
    started = time.monotonic()
    report = runner.run_ci(root, head, evidence_base=evidence, timeout_seconds=0.5)
    assert time.monotonic() - started < 20
    assert report.result == "timeout"
    assert report.steps[0].status == "timeout"
    assert report.steps[0].exit_code is not None and report.steps[0].exit_code < 0
    assert report.steps[1].status == "not_run"
    assert runner.exit_code_for(report) == runner.EXIT_TIMEOUT
    time.sleep(3.5)
    assert not marker.exists()


def test_unstartable_command_is_a_recorded_failure(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["definitely-not-a-real-binary-xyz"])
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.steps[0].status == "fail" and report.steps[0].exit_code == 127


@pytest.mark.parametrize("mutation", ["dirty", "untracked"])
def test_dirty_worktree_is_refused_before_execution(
    tmp_path: Path, evidence: Path, mutation: str
) -> None:
    root, head = make_repo(tmp_path, [f"touch {tmp_path}/ran"])
    if mutation == "dirty":
        (root / "tracked.txt").write_text("two\n", encoding="utf-8")
    else:
        (root / "new.txt").write_text("x", encoding="utf-8")
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence)
    assert any(r.startswith("dirty_worktree") for r in excinfo.value.reasons)
    assert not (tmp_path / "ran").exists() and not evidence.exists()


def test_moved_head_and_bad_expected_head_are_refused(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    _git(root, "commit", "--quiet", "--allow-empty", "-m", "moved")
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence)
    assert any(r.startswith("head_mismatch") for r in excinfo.value.reasons)
    for bad in (head[:12], head.upper(), "HEAD", ""):
        with pytest.raises(runner.CiRefusal) as bad_exc:
            runner.run_ci(root, bad, evidence_base=evidence)
        assert bad_exc.value.reasons[0].startswith("invalid_expected_head")
    assert not evidence.exists()


def test_head_moving_during_run_is_drift_not_pass(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(
        tmp_path,
        [
            "git -c user.name=F -c user.email=f@example.invalid commit -q --allow-empty -m x",
            "true",
        ],
    )
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.result == "drift"
    assert report.steps[0].status == "drift" and report.steps[1].status == "not_run"
    assert report.final_head != head


def test_tree_mutation_during_run_is_drift(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["sh -c 'echo changed > tracked.txt'"])
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.result == "drift" and runner.exit_code_for(report) == runner.EXIT_FAIL


@pytest.mark.parametrize(
    ("kind", "prefix"),
    [
        ("missing", "missing_config"),
        ("untracked", "untrusted_config"),
        ("no_commands", "no_commands"),
        ("no_name", "unknown_identity"),
        ("invalid", "invalid_config"),
    ],
)
def test_untrusted_or_incomplete_config_is_refused(
    tmp_path: Path, evidence: Path, kind: str, prefix: str
) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    config = root / ".project.toml"
    if kind == "missing":
        _git(root, "rm", "--quiet", ".project.toml")
    elif kind == "untracked":
        _git(root, "rm", "--quiet", "--cached", ".project.toml")
    elif kind == "no_commands":
        config.write_text(_config([]), encoding="utf-8")
    elif kind == "no_name":
        config.write_text(_config(["true"], name=None), encoding="utf-8")
    elif kind == "invalid":
        config.write_text("[project\n", encoding="utf-8")
    if kind != "missing" and kind != "untracked":
        _git(root, "add", ".")
    _git(root, "commit", "--quiet", "--allow-empty", "-m", "cfg")
    if kind == "untracked":
        config.write_text(_config(["true"]), encoding="utf-8")
        (root / ".git" / "info" / "exclude").write_text(".project.toml\n", encoding="utf-8")
    head = _git(root, "rev-parse", "HEAD")
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence)
    assert any(r.startswith(prefix) for r in excinfo.value.reasons), excinfo.value.reasons
    assert not evidence.exists()


def test_parent_project_config_is_never_inherited(tmp_path: Path, evidence: Path) -> None:
    outer, _ = make_repo(tmp_path, ["true"])
    inner = outer / "inner"
    inner.mkdir()
    _git(inner, "init", "--quiet", "-b", "main")
    (inner / "f").write_text("x", encoding="utf-8")
    _git(inner, "add", ".")
    _git(inner, "commit", "--quiet", "-m", "i")
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(inner, _git(inner, "rev-parse", "HEAD"), evidence_base=evidence)
    assert any(r.startswith("missing_config") for r in excinfo.value.reasons)


def test_child_environment_scrubs_credentials_and_json_never_contains_them(
    tmp_path: Path, evidence: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FIXTURE_API_TOKEN", "super-secret-value-123")
    root, head = make_repo(tmp_path, ["sh -c 'echo \"[${FIXTURE_API_TOKEN}]\"'"])
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.result == "pass" and report.scrubbed_env_count >= 1
    assert "super-secret-value-123" not in json.dumps(report.as_json())
    assert "super-secret-value-123" not in (report.evidence_dir / "step-01.log").read_text()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("DATABASE_URL", True),
        ("database_url", True),
        ("POSTGRES_DSN", True),
        ("SENTRY_DSN", True),
        ("SHARED_DB_URL", True),
        ("APP_DATABASE_URL", True),
        ("AZURE_STORAGE_CONNECTION_STRING", True),
        ("REDIS_URL", True),
        ("CELERY_BROKER_URL", True),
        ("MONGODB_URI", True),
        ("APP_API_TOKEN", True),
        ("HOMEPAGE_URL", False),
        ("DEVXKIT_TEST_DOCS_URL", False),
        ("PATH", False),
        ("LC_ALL", False),
        ("URL", False),
    ],
)
def test_credential_bearing_env_name_rule(name: str, expected: bool) -> None:
    assert runner.credential_bearing_env_name(name) is expected


def test_child_environment_scrubs_connection_string_names(
    tmp_path: Path, evidence: Path, monkeypatch
) -> None:
    """Issue #40: conventional credential-bearing connection strings never reach a child."""
    for name, value in (
        ("DATABASE_URL", "postgres://fixture-user:fixture-pass@example.invalid/db"),
        ("SENTRY_DSN", "https://fixture-key@sentry.invalid/1"),
        ("REDIS_URL", "redis://:fixture-pass@host.invalid:6379"),
        ("CELERY_BROKER_URL", "amqp://fixture:pass@host.invalid//"),
        ("AZURE_STORAGE_CONNECTION_STRING", "AccountKey=fixture"),
        ("MONGODB_URI", "mongodb://fixture:pass@host.invalid/db"),
        ("fixture_pg_dsn", "postgres://fixture:pass@host.invalid/db"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DEVXKIT_HOMEPAGE_URL", "https://example.invalid")
    root, head = make_repo(
        tmp_path, ["sh -c 'echo \"[$DATABASE_URL][$fixture_pg_dsn][$DEVXKIT_HOMEPAGE_URL]\"'"]
    )
    report = runner.run_ci(root, head, evidence_base=evidence)
    assert report.result == "pass" and report.scrubbed_env_count >= 7
    dumped = json.dumps(report.as_json())
    assert "fixture-pass" not in dumped and "AccountKey" not in dumped
    log = (report.evidence_dir / "step-01.log").read_text()
    assert "fixture-pass" not in log
    assert "[][https://example.invalid]" in log  # connection strings empty; benign URL kept


def test_evidence_directory_safety(tmp_path: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=loose)
    assert excinfo.value.reasons[0].startswith("evidence_dir_unsafe")
    with pytest.raises(runner.CiRefusal) as inside:
        runner.run_ci(root, head, evidence_base=root / ".ci-evidence")
    assert inside.value.reasons[0].startswith("evidence_dir_unsafe")
    link = tmp_path / "link"
    link.symlink_to(loose)
    with pytest.raises(runner.CiRefusal):
        runner.run_ci(root, head, evidence_base=link)


def test_invalid_timeout_is_refused(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    for value in (0, -1, runner.MAX_TIMEOUT_SECONDS + 1):
        with pytest.raises(runner.CiRefusal):
            runner.run_ci(root, head, evidence_base=evidence, timeout_seconds=value)


def test_cli_run_status_and_refusal(tmp_path: Path, evidence: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    refused = cli.invoke(
        app, ["ci", "run", "--expected-head", "0" * 40, "--evidence-dir", str(evidence)]
    )
    assert refused.exit_code == runner.EXIT_REFUSED and "REFUSED" in refused.output
    assert cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence)]).exit_code == 1

    ran = cli.invoke(
        app, ["ci", "run", "--expected-head", head, "--evidence-dir", str(evidence), "--json"]
    )
    assert ran.exit_code == 0, ran.output
    assert json.loads(ran.output)["result"] == "pass"
    text = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence)])
    assert text.exit_code == 0 and "not a hosted GitHub check" in text.output
    as_json = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence), "--json"])
    assert json.loads(as_json.output)["matches_current_head"] is True

    _git(root, "commit", "--quiet", "--allow-empty", "-m", "later")
    stale = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence)])
    assert stale.exit_code == 1 and "NO" in stale.output


def test_status_rejects_unprivate_evidence(tmp_path: Path, evidence: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    report = runner.run_ci(root, head, evidence_base=evidence)
    report.evidence_dir.chmod(0o755)
    monkeypatch.chdir(root)
    result = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence), "--json"])
    assert result.exit_code == 1 and json.loads(result.output)["found"] is False


def test_catalog_lists_ci_commands_with_effects() -> None:
    entries = {c.path: c for c in build_catalog(Path.cwd()).commands}
    assert entries["devxkit ci plan"].effects == ("READ_ONLY",)
    assert entries["devxkit ci status"].effects == ("READ_ONLY",)
    assert entries["devxkit ci observe"].effects == ("READ_ONLY",)
    assert "EXECUTES" in entries["devxkit ci run"].effects
    assert entries["devxkit ci recover"].effects == ("WRITES", "EXECUTES")
    assert "--tree-equivalent" in entries["devxkit ci recover"].help


def test_status_dirty_checkout_never_passes(tmp_path: Path, evidence: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    runner.run_ci(root, head, evidence_base=evidence)
    (root / "tracked.txt").write_text("dirty", encoding="utf-8")
    monkeypatch.chdir(root)
    result = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence), "--json"])
    assert result.exit_code == 1
    assert json.loads(result.output)["current_dirty"] is True


def test_committed_symlink_contract_is_refused(tmp_path: Path, evidence: Path) -> None:
    root, _ = make_repo(tmp_path, ["true"])
    external = tmp_path / "external.toml"
    external.write_text(_config(["true"]), encoding="utf-8")
    config = root / ".project.toml"
    config.unlink()
    config.symlink_to(external)
    _git(root, "add", ".project.toml")
    _git(root, "commit", "-m", "symlink")
    with pytest.raises(runner.CiRefusal, match="untrusted_config"):
        runner.run_ci(root, _git(root, "rev-parse", "HEAD"), evidence_base=evidence)


def test_hidden_contract_mutation_is_refused(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    _git(root, "update-index", "--assume-unchanged", ".project.toml")
    (root / ".project.toml").write_text(_config(["false"]), encoding="utf-8")
    assert _git(root, "status", "--porcelain") == ""
    with pytest.raises(runner.CiRefusal, match="untrusted_config"):
        runner.run_ci(root, head, evidence_base=evidence)


def test_named_pass_reuse_never_executes_steps_and_rejects_bad_evidence(
    tmp_path: Path, evidence: Path, monkeypatch
) -> None:
    counter = tmp_path / "counter"
    root, head = make_repo(tmp_path, [f"echo checked >> {counter}"])
    monkeypatch.chdir(root)
    run = cli.invoke(
        app, ["ci", "run", "--expected-head", head, "--evidence-dir", str(evidence), "--json"]
    )
    assert run.exit_code == 0, run.output
    receipt = json.loads(run.output)
    args = [
        "ci",
        "status",
        "--run-id",
        receipt["run_id"],
        "--evidence-dir",
        str(evidence),
        "--json",
    ]
    for _ in range(2):
        status = cli.invoke(app, args)
        assert status.exit_code == 0 and json.loads(status.output)["verified_local_pass"] is True
    assert counter.read_text() == "checked\n"
    path = Path(receipt["evidence_dir"]) / "result.json"
    for change in (
        {"expected_head": "a" * 40},
        {"worktree": str(tmp_path)},
        {"config_sha256": "bad"},
        {"final_tree": "bad"},
        {"steps": []},
        {"steps": [{**receipt["steps"][0], "exit_code": 1}]},
        {"result": "drift"},
        {"run_id": "other"},
    ):
        path.write_text(json.dumps({**receipt, **change}))
        assert cli.invoke(app, args).exit_code == 1
    path.write_text(json.dumps(receipt))
    _git(root, "commit", "--allow-empty", "-m", "stale")
    assert cli.invoke(app, args).exit_code == 1
    assert counter.read_text() == "checked\n"
