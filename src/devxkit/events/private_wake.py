"""One explicitly authorized, opaque wake for a processed local notice."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from devxkit.agent.github import GitHubCliError, current_head
from devxkit.tasks.models import REPO_RE

from . import runner, sources
from .ledger import LedgerError

_PAGE_SIZE = 100
_MAX_PAGES = 10


def _api(path: str, *, body: str | None = None) -> Any:
    method = "GET" if body is None else "POST"
    argv = ["gh", "api", "--hostname", "github.com", "--method", method, path]
    if body is not None:
        argv.extend(["--raw-field", f"body={body}"])
    done = subprocess.run(
        argv,
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=10,
        env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_DEBUG": "", "GH_NO_UPDATE_NOTIFIER": "1"},
    )
    return json.loads(done.stdout)


def _private(repo: Any, name: str) -> bool:
    return (
        isinstance(repo, dict)
        and isinstance(repo.get("full_name"), str)
        and repo["full_name"].lower() == name
        and repo.get("private") is True
        and repo.get("visibility", "private") == "private"
        and sources._is_positive_int(repo.get("id"))
    )


def _actor(user: Any, actor_id: int) -> bool:
    return (
        isinstance(user, dict)
        and sources._is_positive_int(user.get("id"))
        and user["id"] == actor_id
    )


def _comment(comment: Any, issue_url: str) -> bool:
    return (
        isinstance(comment, dict)
        and sources._is_positive_int(comment.get("id"))
        and isinstance(comment.get("issue_url"), str)
        and comment["issue_url"].lower() == issue_url.lower()
        and isinstance(comment.get("body"), str)
        and isinstance(comment.get("user"), dict)
        and sources._is_positive_int(comment["user"].get("id"))
    )


def _preflight(target: str, pr: int, actor_id: int, body: str) -> str:
    """Require a complete, consistent scan, even after an early match."""
    path = f"repos/{target}"
    repo = _api(path)
    if not _private(repo, target) or not _actor(_api("user"), actor_id):
        return "hold"
    issue_url = f"https://api.github.com/repos/{repo['full_name']}/issues/{pr}"
    pull = _api(f"{path}/pulls/{pr}")
    if not isinstance(pull, dict) or not isinstance(pull.get("base"), dict):
        return "hold"
    base_repo = pull["base"].get("repo")
    count = pull.get("comments")
    if (
        not _private(base_repo, target)
        or base_repo["id"] != repo["id"]
        or not sources._is_positive_int(pull.get("number"))
        or pull["number"] != pr
        or pull.get("state") != "closed"
        or pull.get("merged") is not True
        or type(count) is not int
        or not 0 <= count < _PAGE_SIZE * _MAX_PAGES
    ):
        return "hold"

    seen: set[int] = set()
    matched = False
    for page in range(1, _MAX_PAGES + 1):
        comments = _api(f"{path}/issues/{pr}/comments?per_page={_PAGE_SIZE}&page={page}")
        if not isinstance(comments, list) or len(comments) > _PAGE_SIZE:
            return "hold"
        for comment in comments:
            if not _comment(comment, issue_url) or comment["id"] in seen:
                return "hold"
            seen.add(comment["id"])
            if comment["body"] == body:
                if matched or not _actor(comment["user"], actor_id):
                    return "hold"
                matched = True
        if len(comments) < _PAGE_SIZE:
            if len(seen) != count:
                return "hold"
            return "already_sent" if matched else "dry_run"
    return "hold"


def wake(
    cwd: Path,
    ledger_dir: Path | None,
    *,
    repo: str,
    task: int,
    worker: str,
    base: str,
    head: str,
    run_id: str,
    signal_id: str,
    target_repo: str,
    target_pr: int,
    actor_id: int,
    apply: bool,
) -> str:
    if (
        not REPO_RE.fullmatch(repo)
        or not REPO_RE.fullmatch(target_repo)
        or target_repo == repo
        or target_repo.split("/")[1] in (".", "..")
        or not sources._WORKER_RE.fullmatch(worker)
        or not sources._FULL_SHA.fullmatch(base)
        or not sources._FULL_SHA.fullmatch(head)
        or not 1 <= len(run_id) <= 100
        or not re.fullmatch(r"[0-9a-f]{32}", signal_id)
    ):
        return "hold"
    body = f"DXK-HEC-PRIVATE-WAKE v1 event={signal_id}"
    posting = False
    try:
        if current_head(cwd) != head:
            return "hold"
        notice = runner.wait_receipt(
            cwd,
            ledger_dir,
            repo=repo,
            task=task,
            worker=worker,
            base=base,
            head=head,
            run_id=run_id,
            timeout=0,
        )
        if notice["result"] not in ("ready", "blocked"):
            return "hold"
        result = _preflight(target_repo, target_pr, actor_id, body)
        if result != "dry_run" or not apply:
            return result
        if current_head(cwd) != head:
            return "hold"
        path = f"repos/{target_repo}/issues/{target_pr}"
        posting = True
        comment = _api(f"{path}/comments", body=body)
        if (
            _comment(comment, f"https://api.github.com/{path}")
            and comment["body"] == body
            and _actor(comment["user"], actor_id)
        ):
            return "sent"
        return "unknown"
    except (
        GitHubCliError,
        LedgerError,
        OSError,
        subprocess.SubprocessError,
        ValueError,
        RecursionError,
    ):
        return "unknown" if posting else "hold"
