"""Exercise the CLI and real receipt ledger with a fake gh subprocess."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from devxkit.events.ledger import ledger_path
from tests.test_ci_runner import IDENT
from tests.test_events import H1, H2, R, app, cli, make_repo, receipt_file

SIGNAL = "a1" * 16
BODY = f"DXK-HEC-PRIVATE-WAKE v1 event={SIGNAL}"
TARGET = "repos/example/inbox"
ISSUE = f"{TARGET}/issues/7"
COMMENTS = f"{ISSUE}/comments"


def comment(number: int, body: str = BODY, actor: int = 42) -> dict:
    return {
        "id": number,
        "body": body,
        "user": {"id": actor},
        "issue_url": f"https://api.github.com/{ISSUE}",
    }


class FakeGh:
    def __init__(self) -> None:
        self.repo = {
            "id": 8,
            "full_name": "example/inbox",
            "private": True,
            "visibility": "private",
        }
        self.pull = {
            "number": 7,
            "state": "closed",
            "merged": True,
            "comments": 0,
            "base": {"repo": self.repo.copy()},
        }
        self.responses: dict[str, Any] = {
            TARGET: self.repo,
            "user": {"id": 42},
            f"{TARGET}/pulls/7": self.pull,
            f"{COMMENTS}?per_page=100&page=1": [],
            COMMENTS: comment(900),
        }
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(argv)
        assert argv[:5] == ["gh", "api", "--hostname", "github.com", "--method"]
        assert kwargs["timeout"] == 10
        response = self.responses[argv[6]]
        if isinstance(response, Exception):
            raise response
        return subprocess.CompletedProcess(argv, 0, json.dumps(response).encode(), b"")

    @property
    def posts(self) -> list[list[str]]:
        return [call[6:] for call in self.calls if call[5] == "POST"]


@pytest.fixture
def attempt(tmp_path: Path, monkeypatch):
    root, head = make_repo(tmp_path, ["true"])
    monkeypatch.chdir(root)
    ledger = tmp_path / "ledger"
    gh = FakeGh()
    real_run = subprocess.run

    def fake_run(argv, **kwargs):
        if argv[0] == "gh":
            return gh.run(argv, **kwargs)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)

    def publish(result="ready", *, conflict=False, **overrides):
        fields = {
            "head": head,
            "base": H1,
            "result": result,
            "summary": "private summary",
            "next_decision": "private decision",
        }
        path = receipt_file(tmp_path / f"{result}.json", **(fields | overrides))
        out = cli.invoke(
            app,
            [
                "event",
                "run-once",
                "--source",
                "worker-receipts",
                "--receipt",
                str(path),
                "--ledger-dir",
                str(ledger),
                "--json",
            ],
        )
        assert out.exit_code == int(conflict), out.output
        return path

    def wake(expected, *extra, **options):
        args = {
            "repo": R,
            "task": "21",
            "worker": "opencode",
            "base": H1,
            "head": head,
            "run-id": "run-9",
            "signal-id": SIGNAL,
            "target-repo": "example/inbox",
            "target-pr": "7",
            "actor-id": "42",
            "ledger-dir": str(ledger),
        }
        argv = ["event", "wake-private"]
        for key, value in (args | options).items():
            argv.extend([f"--{key}", value])
        out = cli.invoke(app, [*argv, *extra])
        assert out.exit_code == int(expected in ("hold", "unknown")), out.output
        assert json.loads(out.output) == {
            "schema_version": 1,
            "kind": "private_wake",
            "result": expected,
            "apply": "--apply" in extra,
        }

    return gh, publish, wake, ledger_path(ledger, root)


@pytest.mark.parametrize("result", ["ready", "blocked"])
def test_wake_and_replay(attempt, result):
    gh, publish, wake, ledger = attempt
    receipt = publish(result)
    before = receipt.read_bytes(), ledger.read_bytes()
    wake("dry_run")
    assert not gh.posts
    wake("sent", "--apply", "--json")
    gh.responses[f"{COMMENTS}?per_page=100&page=1"] = [comment(900)]
    gh.pull["comments"] = 1
    wake("already_sent", "--apply")
    assert gh.posts == [[COMMENTS, "--raw-field", f"body={BODY}"]]
    assert (receipt.read_bytes(), ledger.read_bytes()) == before


def test_local_holds_before_network(attempt):
    gh, publish, wake, ledger = attempt
    wake("hold", "--apply")
    assert not ledger.exists()
    publish("pass")
    wake("hold", "--apply")
    publish()
    for options in (
        {"head": H2},
        {"base": H2},
        {"run-id": "other"},
        {"task": "22"},
        {"worker": "other"},
        {"repo": "other/repo"},
        {"target-repo": R},
    ):
        wake("hold", "--apply", **options)
    for signal in (SIGNAL.upper(), SIGNAL[:-1], SIGNAL + "0", "z" * 32):
        wake("hold", "--apply", **{"signal-id": signal})
    subprocess.run(
        ["git", *IDENT, "commit", "--allow-empty", "-m", "move"], check=True, capture_output=True
    )
    wake("hold", "--apply")
    assert not gh.calls


def test_conflicting_attempt(attempt):
    gh, publish, wake, _ = attempt
    publish()
    publish("blocked", conflict=True)
    wake("hold", "--apply")
    assert not gh.calls


@pytest.mark.parametrize(
    "key, value",
    [
        ("private", False),
        ("visibility", "internal"),
        ("full_name", "other/inbox"),
        ("number", 9),
        ("state", "open"),
        ("merged", False),
        ("comments", 1000),
        ("base", {"repo": {"id": 9, "full_name": "example/inbox", "private": True}}),
    ],
)
def test_wrong_target(attempt, key, value):
    gh, publish, wake, _ = attempt
    publish()
    (gh.repo if key in gh.repo else gh.pull)[key] = value
    wake("hold", "--apply")
    assert not gh.posts


def test_inaccessible_and_wrong_actor(attempt):
    gh, publish, wake, _ = attempt
    publish()
    gh.responses["user"] = {"id": 43}
    wake("hold", "--apply")
    gh.responses["user"] = {"id": 42}
    gh.responses[TARGET] = subprocess.CalledProcessError(1, "gh", stderr="private error")
    wake("hold", "--apply")
    assert not gh.posts


@pytest.mark.parametrize(
    "last, expected",
    [
        ([comment(101)], "already_sent"),
        ([comment(101, actor=43)], "hold"),
        ([comment(101), comment(102)], "hold"),
        ([{}], "hold"),
        ([], "hold"),
        (subprocess.TimeoutExpired("gh", 10), "hold"),
    ],
)
def test_all_pages(attempt, last, expected):
    gh, publish, wake, _ = attempt
    publish()
    gh.pull["comments"] = 102 if isinstance(last, list) and len(last) == 2 else 101
    gh.responses[f"{COMMENTS}?per_page=100&page=1"] = [comment(i, "other") for i in range(1, 101)]
    gh.responses[f"{COMMENTS}?per_page=100&page=2"] = last
    wake(expected, "--apply")
    assert not gh.posts


@pytest.mark.parametrize(
    "response",
    [
        subprocess.CalledProcessError(1, "gh", stderr="private error"),
        subprocess.TimeoutExpired("gh", 10),
        {},
        comment(900, actor=43),
    ],
)
def test_unknown_without_retry(attempt, response):
    gh, publish, wake, _ = attempt
    publish()
    gh.responses[COMMENTS] = response
    wake("unknown", "--apply")
    gh.responses[f"{COMMENTS}?per_page=100&page=1"] = [comment(900)]
    gh.pull["comments"] = 1
    wake("already_sent")
    assert gh.posts == [[COMMENTS, "--raw-field", f"body={BODY}"]]


def test_early_match_requires_complete_scan(attempt):
    gh, publish, wake, _ = attempt
    publish()
    gh.pull["comments"] = 101
    gh.responses[f"{COMMENTS}?per_page=100&page=1"] = [
        comment(1),
        *(comment(i, "other") for i in range(2, 101)),
    ]
    gh.responses[f"{COMMENTS}?per_page=100&page=2"] = [comment(101)]
    wake("hold", "--apply")
    gh.responses[f"{COMMENTS}?per_page=100&page=2"] = subprocess.TimeoutExpired("gh", 10)
    wake("hold", "--apply")
    assert not gh.posts
