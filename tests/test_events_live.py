"""Opt-in live test: poll a real repository's existing CI runs (read-only).

Set ``DEVXKIT_EVENT_LIVE_REPO=OWNER/REPO`` (for example ``jesuserro/devxkit``)
to run. Every GitHub access is a plain ``gh api --method GET`` of existing
workflow runs; no workflow is triggered and nothing is written outside the
disposable ledger directory.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.events.ledger import ledger_path
from devxkit.main import app

cli = CliRunner()

pytestmark = pytest.mark.integration


def test_live_existing_ci_run_becomes_a_durable_event(tmp_path: Path, monkeypatch) -> None:
    repo = os.environ.get("DEVXKIT_EVENT_LIVE_REPO", "")
    if not repo:
        pytest.skip("set DEVXKIT_EVENT_LIVE_REPO=OWNER/REPO for the live read-only event test")
    ledger = tmp_path / "ledger"
    monkeypatch.chdir(Path.cwd())
    args = [
        "event",
        "poll",
        "--source",
        "github-actions",
        "--repo",
        repo,
        "--ledger-dir",
        str(ledger),
    ]
    dry = cli.invoke(app, [*args, "--dry-run", "--json"])
    assert dry.exit_code == 0, dry.output
    assert not ledger_path(ledger, Path.cwd()).exists(), "dry run must not write"
    live = cli.invoke(app, [*args, "--json"])
    assert live.exit_code == 0, live.output
    payload = json.loads(live.stdout)
    assert payload["sources"][0]["observed"] > 0
    assert payload["events"]["new"] > 0, "expected at least one existing CI run"
    run = cli.invoke(
        app,
        [
            "event",
            "run-once",
            "--source",
            "github-actions",
            "--repo",
            repo,
            "--ledger-dir",
            str(ledger),
            "--json",
        ],
    )
    assert run.exit_code == 0, run.output
    run_data = json.loads(run.stdout)
    assert run_data["processing"]["processed"] > 0
    actions = {a["action"] for a in run_data["processing"]["actions"]}
    assert actions <= {"ci_green", "ci_failed", "ci_recorded", "ci_unknown"}
    # Replay: a second pass records and processes nothing new for the same runs.
    replay = cli.invoke(
        app,
        [
            "event",
            "run-once",
            "--source",
            "github-actions",
            "--repo",
            repo,
            "--ledger-dir",
            str(ledger),
            "--json",
        ],
    )
    replay_data = json.loads(replay.stdout)
    assert replay_data["events"]["new"] == 0
    assert replay_data["processing"]["processed"] == 0
