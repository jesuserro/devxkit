"""Native write-receipt producer tests (no network, no GitHub signal)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from devxkit.events import sources as event_sources
from devxkit.main import app
from tests.test_ci_runner import IDENT, make_repo

cli = CliRunner()
BASE = "a" * 40
SUMMARY = "Focused tests passed; see report.md"
NEXT = "Review exact HEAD and decide whether to publish"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *IDENT, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _attempt(tmp_path: Path) -> Path:
    directory = tmp_path / "attempt"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return directory


def _args(
    receipt: Path,
    head: str,
    *,
    result: str = "ready",
    task: str = "21",
    summary: str = SUMMARY,
    next_decision: str = NEXT,
    extra: list[str] | None = None,
) -> list[str]:
    args = [
        "event",
        "write-receipt",
        "--receipt",
        str(receipt),
        "--repo",
        "o/r",
        "--task",
        task,
        "--worker",
        "cursor",
        "--run-id",
        "attempt-1",
        "--base",
        BASE,
        "--head",
        head,
        "--result",
        result,
        "--summary",
        summary,
        "--next-decision",
        next_decision,
        "--json",
    ]
    if extra:
        args.extend(extra)
    return args


def test_malformed_task_and_summary_are_refused_without_final_file(
    tmp_path: Path, monkeypatch
) -> None:
    root, head = make_repo(tmp_path, ["true"])
    attempt = _attempt(tmp_path)
    receipt = attempt / "receipt.json"
    monkeypatch.chdir(root)
    for task, summary in (("task123112", SUMMARY), ("21", "x" * 301), ("021", SUMMARY)):
        result = cli.invoke(app, _args(receipt, head, task=task, summary=summary))
        assert result.exit_code == 2, result.output
        assert not receipt.exists()
        assert list(attempt.glob(".receipt.json.*.tmp")) == []


def test_valid_ready_and_blocked_receipts_are_owner_only_and_parse(
    tmp_path: Path, monkeypatch
) -> None:
    root, head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    for result_name in ("ready", "blocked"):
        attempt = tmp_path / result_name
        attempt.mkdir(mode=0o700)
        receipt = attempt / "receipt.json"
        written = cli.invoke(app, _args(receipt, head, result=result_name))
        assert written.exit_code == 0, written.output
        payload = json.loads(written.stdout)
        assert payload["kind"] == "write_receipt" and payload["ledger"] == "untouched"
        assert payload["network"] is False and payload["task"] == 21
        info = receipt.stat()
        assert stat.S_IMODE(info.st_mode) == 0o600
        assert info.st_uid == os.getuid()
        parsed = event_sources.worker_receipts_outcome([receipt])
        assert parsed.malformed == 0 and parsed.events[0].state == result_name
        body = json.loads(receipt.read_text(encoding="utf-8"))
        assert body["schema_version"] == 1 and body["task"] == 21
        assert body["head"] == head and body["result"] == result_name
        assert body["completed_at"].endswith("Z")
        assert len(body["summary"]) <= 300 and len(body["next_decision"]) <= 300


def test_existing_receipt_and_unsafe_paths_are_refused(tmp_path: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    attempt = _attempt(tmp_path)
    receipt = attempt / "receipt.json"
    monkeypatch.chdir(root)
    first = cli.invoke(app, _args(receipt, head))
    assert first.exit_code == 0, first.output
    original = receipt.read_bytes()
    again = cli.invoke(app, _args(receipt, head, summary="second write"))
    assert again.exit_code == 2
    assert receipt.read_bytes() == original
    link = attempt / "linked.json"
    link.symlink_to(receipt)
    linked = cli.invoke(app, _args(link, head))
    assert linked.exit_code == 2
    inside = root / "receipt.json"
    nested = cli.invoke(app, _args(inside, head))
    assert nested.exit_code == 2
    assert not inside.exists()
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)
    refused = cli.invoke(app, _args(loose / "receipt.json", head))
    assert refused.exit_code == 2
    assert not (loose / "receipt.json").exists()


def test_write_receipt_cli_entrypoint_then_run_once_and_wait(tmp_path: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"])
    attempt = _attempt(tmp_path)
    receipt = attempt / "receipt.json"
    ledger = tmp_path / "ledger"
    project = Path(__file__).resolve().parents[1]
    written = subprocess.run(
        ["uv", "run", "--project", str(project), "--locked", "devxkit", *_args(receipt, head)],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert written.returncode == 0, written.stderr + written.stdout
    monkeypatch.chdir(root)
    published = cli.invoke(
        app,
        [
            "event",
            "run-once",
            "--source",
            "worker-receipts",
            "--receipt",
            str(receipt),
            "--ledger-dir",
            str(ledger),
            "--json",
        ],
    )
    assert published.exit_code == 0, published.output
    waited = cli.invoke(
        app,
        [
            "event",
            "wait-receipt",
            "--repo",
            "o/r",
            "--task",
            "21",
            "--worker",
            "cursor",
            "--base",
            BASE,
            "--run-id",
            "attempt-1",
            "--head",
            head,
            "--timeout",
            "0",
            "--ledger-dir",
            str(ledger),
            "--json",
        ],
    )
    assert waited.exit_code == 0, waited.output
    notice = json.loads(waited.stdout)
    assert notice["result"] == "ready" and notice["receipt"]["head"] == head
    assert _git(root, "status", "--porcelain") == ""
    assert not (root / "receipt.json").exists()
