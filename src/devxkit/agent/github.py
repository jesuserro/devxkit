"""Small GitHub CLI adapter for agent commands."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypedDict

from .config import GitHubLabelDefinition, GitHubProjectConfig

DEFAULT_LABELS = ("agent:slice", "agent:ready-for-prepare", "slice:vertical")


class _RunOptions(TypedDict, total=False):
    timeout: float
    env: dict[str, str]
    stdin: int
    errors: str


class GitHubCliError(RuntimeError):
    """Raised when gh or git cannot complete a required operation."""


GitHubRunner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]
ReadState = Literal[
    "ok",
    "unauthorized",
    "forbidden",
    "not_found",
    "rate_limited",
    "unavailable",
    "malformed",
    "incomplete",
    "ambiguous",
]


@dataclass(frozen=True, slots=True)
class GitHubRead:
    state: ReadState
    payload: Any = None
    has_next: bool = False


def run_github_read(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return _run(
        argv,
        cwd=cwd,
        allow_failure=True,
        options={
            "timeout": 15,
            "env": {
                **os.environ,
                "GH_PROMPT_DISABLED": "1",
                "GH_NO_UPDATE_NOTIFIER": "1",
                "GH_DEBUG": "",
                "LC_ALL": "C",
            },
            "stdin": subprocess.DEVNULL,
            "errors": "replace",
        },
    )


def read_github_api(
    cwd: Path,
    endpoint: str,
    *,
    run: GitHubRunner = run_github_read,
) -> GitHubRead:
    """Read one REST response, keeping transport diagnostics private."""
    try:
        completed = run(["gh", "api", "--include", "--method", "GET", endpoint], cwd)
    except (OSError, subprocess.TimeoutExpired):
        return GitHubRead("unavailable")
    header, separator, body = completed.stdout.replace("\r\n", "\n").partition("\n\n")
    lines = header.splitlines()
    status = re.fullmatch(r"HTTP/\S+ (\d{3})(?: .*)?", lines[0]) if lines else None
    if not separator or status is None:
        return GitHubRead("unavailable" if completed.returncode else "malformed")
    code = int(status[1])
    headers = {
        key.lower(): value.strip()
        for line in lines[1:]
        for key, colon, value in [line.partition(":")]
        if colon
    }
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = None
    if code == 403:
        message = payload.get("message") if isinstance(payload, dict) else None
        if (
            headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in headers
            or (isinstance(message, str) and "rate limit" in message.lower())
        ):
            return GitHubRead("rate_limited")
        return GitHubRead("forbidden")
    if code == 429:
        return GitHubRead("rate_limited")
    if code == 404:
        return GitHubRead("not_found", payload)
    if code == 401:
        return GitHubRead("unauthorized")
    if code != 200 or completed.returncode:
        return GitHubRead("unavailable")
    if payload is None:
        return GitHubRead("malformed")
    links = headers.get("link", "")
    relations = re.findall(r';\s*rel="([^"]+)"', links)
    if links and not relations:
        return GitHubRead("malformed")
    return GitHubRead("ok", payload, any("next" in value.split() for value in relations))


def read_github_pages(
    cwd: Path,
    endpoint: str,
    *,
    run: GitHubRunner,
    items_key: str | None = None,
    expected_sha: str | None = None,
) -> GitHubRead:
    """Read at most ten 100-item pages without following server-supplied URLs."""
    rows: list[Any] = []
    total: int | None = None
    separator = "&" if "?" in endpoint else "?"
    for page in range(1, 11):
        result = read_github_api(cwd, f"{endpoint}{separator}per_page=100&page={page}", run=run)
        if result.state != "ok":
            return result
        payload = result.payload
        if items_key is not None:
            if not isinstance(payload, dict):
                return GitHubRead("malformed")
            if expected_sha is not None and payload.get("sha") != expected_sha:
                return GitHubRead("ambiguous")
            count = payload.get("total_count")
            if type(count) is not int or count < 0:
                return GitHubRead("malformed")
            if total is not None and count != total:
                return GitHubRead("incomplete")
            total = count
            payload = payload.get(items_key)
        if not isinstance(payload, list) or len(payload) > 100:
            return GitHubRead("malformed")
        if result.has_next and not payload:
            return GitHubRead("incomplete")
        rows.extend(payload)
        # List endpoints have no count. Probe an exact page boundary even
        # without Link so a full page cannot hide a truncated ruleset list.
        if not result.has_next and (total is not None or len(payload) < 100):
            if total is not None and len(rows) != total:
                return GitHubRead("incomplete")
            return GitHubRead("ok", rows)
    return GitHubRead("incomplete")


def read_github_object(cwd: Path, endpoint: str) -> tuple[dict | None, bool]:
    """Read one GitHub.com REST object. The boolean indicates explicit auth failure."""
    try:
        completed = run_github_read(
            ["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint], cwd
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, False
    if completed.returncode:
        auth_failed = "(HTTP 401)" in completed.stderr or (
            completed.returncode == 4 and "gh auth login" in completed.stderr
        )
        return None, auth_failed
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None, False
    return (payload if isinstance(payload, dict) else None), False


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    url: str
    state: str
    body: str


def ensure_gh_ready(cwd: Path) -> None:
    """Validate GitHub CLI auth and repository context."""
    _run(["gh", "auth", "status"], cwd=cwd)
    _run(["gh", "repo", "view"], cwd=cwd)


def current_repository(cwd: Path) -> str:
    """Return the authenticated repo identity as ``owner/name`` (read-only)."""
    ensure_gh_ready(cwd)
    completed = _run(["gh", "repo", "view", "--json", "nameWithOwner"], cwd=cwd)
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh repo view returned invalid JSON") from error
    name = payload.get("nameWithOwner") if isinstance(payload, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise GitHubCliError("gh repo view did not return nameWithOwner")
    return name.strip()


def create_issue(
    cwd: Path,
    *,
    title: str,
    body: str,
    labels: tuple[str, ...] = DEFAULT_LABELS,
    assignees: tuple[str, ...] = (),
    milestone: str | None = None,
    strict_labels: bool = False,
    label_catalog: tuple[GitHubLabelDefinition, ...] = (),
    create_missing_labels: bool = False,
    project: GitHubProjectConfig | None = None,
) -> int:
    """Create a GitHub issue and return its number."""
    ensure_gh_ready(cwd)
    usable_labels = labels
    if labels and strict_labels and (label_catalog or create_missing_labels):
        ensure_labels(
            cwd,
            labels=labels,
            catalog=label_catalog,
            create_missing=create_missing_labels,
        )
    elif labels and not strict_labels:
        existing_labels = _existing_labels(cwd)
        usable_labels = tuple(label for label in labels if label in existing_labels)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as handle:
        handle.write(body)
        body_path = Path(handle.name)
    try:
        argv = ["gh", "issue", "create", "--title", title, "--body-file", str(body_path)]
        _append_metadata_args(
            argv,
            assignees=assignees,
            labels=usable_labels,
            milestone=milestone,
        )
        completed = _run(argv, cwd=cwd)
        output = completed.stdout.strip()
    except GitHubCliError:
        if strict_labels or assignees or milestone or not usable_labels:
            raise
        retry_argv = ["gh", "issue", "create", "--title", title, "--body-file", str(body_path)]
        completed = _run(retry_argv, cwd=cwd)
        output = completed.stdout.strip()
    finally:
        body_path.unlink(missing_ok=True)

    number = _issue_number_from_text(output)
    if number is None:
        raise GitHubCliError("gh issue create did not return a recognizable issue URL or number")
    if project is not None:
        url = _url_from_text(output, "issues") or _issue_url(cwd, number)
        add_to_project(cwd, url=url, project=project)
    return number


def view_issue(cwd: Path, number: int) -> Issue:
    """Read a GitHub issue through gh."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "issue",
            "view",
            str(number),
            "--json",
            "number,title,url,state,body",
        ],
        cwd=cwd,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh issue view returned invalid JSON") from error
    return Issue(
        number=int(payload["number"]),
        title=str(payload["title"]),
        url=str(payload.get("url", "")),
        state=str(payload["state"]),
        body=str(payload.get("body", "")),
    )


def git_root(cwd: Path) -> Path:
    completed = _run(["git", "rev-parse", "--show-toplevel"], cwd=cwd)
    return Path(completed.stdout.strip()).resolve()


def current_branch(cwd: Path) -> str:
    completed = _run(["git", "branch", "--show-current"], cwd=cwd)
    branch = completed.stdout.strip()
    if not branch:
        raise GitHubCliError("unable to determine current branch")
    return branch


def current_head(cwd: Path) -> str:
    """Return the exact local HEAD commit."""
    completed = _run(["git", "rev-parse", "HEAD"], cwd=cwd)
    head = completed.stdout.strip()
    if re.fullmatch(r"[0-9a-f]{40}", head) is None:
        raise GitHubCliError("unable to determine exact current HEAD")
    return head


def branch_has_upstream(cwd: Path) -> bool:
    completed = _run(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        cwd=cwd,
        allow_failure=True,
    )
    return completed.returncode == 0


def has_changes_against(cwd: Path, base_branch: str) -> bool:
    completed = _run(["git", "rev-list", "--count", f"{base_branch}..HEAD"], cwd=cwd)
    commit_count = int(completed.stdout.strip() or "0")
    if commit_count > 0:
        return True
    diff = _run(["git", "diff", "--quiet", base_branch, "--"], cwd=cwd, allow_failure=True)
    if diff.returncode == 0:
        return False
    if diff.returncode == 1:
        return True
    detail = (diff.stderr or diff.stdout).strip()
    message = f"unable to compare current branch against {base_branch}"
    if detail:
        message = f"{message}: {detail}"
    raise GitHubCliError(message)


def create_pr(
    cwd: Path,
    *,
    base_branch: str,
    title: str,
    body_file: Path,
    assignees: tuple[str, ...] = (),
    labels: tuple[str, ...] = (),
    milestone: str | None = None,
    label_catalog: tuple[GitHubLabelDefinition, ...] = (),
    create_missing_labels: bool = False,
    project: GitHubProjectConfig | None = None,
) -> str:
    ensure_gh_ready(cwd)
    if labels and (label_catalog or create_missing_labels):
        ensure_labels(
            cwd,
            labels=labels,
            catalog=label_catalog,
            create_missing=create_missing_labels,
        )
    argv = [
        "gh",
        "pr",
        "create",
        "--draft",
        "--base",
        base_branch,
        "--title",
        title,
        "--body-file",
        str(body_file),
    ]
    _append_metadata_args(
        argv,
        assignees=assignees,
        labels=labels,
        milestone=milestone,
    )
    completed = _run(argv, cwd=cwd)
    url = completed.stdout.strip()
    if project is not None:
        add_to_project(cwd, url=url, project=project)
    return url


def find_open_pr_for_branch(cwd: Path, branch: str) -> int | None:
    """Return the open PR for a head branch, if one exists."""
    completed = run_github_read(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "number",
            "--limit",
            "2",
        ],
        cwd,
    )
    if completed.returncode:
        raise GitHubCliError("gh pr list failed")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh pr list returned invalid JSON") from error
    if not isinstance(payload, list):
        raise GitHubCliError("gh pr list returned a non-list payload")
    if not all(
        isinstance(item, dict) and type(item.get("number")) is int and item["number"] > 0
        for item in payload
    ):
        raise GitHubCliError("gh pr list returned invalid PR numbers")
    if len(payload) > 1:
        numbers = sorted(int(item["number"]) for item in payload)
        raise GitHubCliError(
            f"multiple open PRs found for branch {branch!r}: "
            + ", ".join(f"#{number}" for number in numbers)
        )
    return int(payload[0]["number"]) if payload else None


def view_pr_publication(cwd: Path, pr_number: int) -> dict:
    """Read the exact PR identity required by Implementer publication."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "pr",
            "view",
            str(pr_number),
            "--json",
            "number,url,state,isDraft,headRefName,headRefOid,baseRefName",
        ],
        cwd=cwd,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh pr view returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise GitHubCliError("gh pr view returned invalid JSON object")
    return payload


def update_pr(cwd: Path, *, pr_number: int, title: str, body_file: Path) -> str:
    """Update the title/body of a specific existing PR without changing Draft state."""
    ensure_gh_ready(cwd)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as handle:
        json.dump({"title": title, "body": body_file.read_text(encoding="utf-8")}, handle)
        payload_path = Path(handle.name)
    try:
        completed = _run(
            [
                "gh",
                "api",
                "--method",
                "PATCH",
                f"repos/{{owner}}/{{repo}}/pulls/{pr_number}",
                "--input",
                str(payload_path),
            ],
            cwd=cwd,
        )
    finally:
        payload_path.unlink(missing_ok=True)
    try:
        payload = json.loads(completed.stdout)
        url = str(payload["html_url"])
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise GitHubCliError("gh api PR update returned invalid JSON") from error
    return url


def create_pr_issue_comment(cwd: Path, *, pr_number: int, body: str) -> int:
    """Create one issue-style PR comment and return its immutable comment ID."""
    return _write_issue_comment(
        cwd,
        endpoint=f"repos/{{owner}}/{{repo}}/issues/{pr_number}/comments",
        method="POST",
        body=body,
    )


def update_issue_comment(cwd: Path, *, comment_id: int, body: str) -> int:
    """Update one issue-style comment by its exact comment ID."""
    return _write_issue_comment(
        cwd,
        endpoint=f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}",
        method="PATCH",
        body=body,
    )


def list_all_pr_issue_comments(cwd: Path, pr_number: int) -> list[dict]:
    """List every issue-style PR comment with explicit page aggregation."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "api",
            f"repos/{{owner}}/{{repo}}/issues/{pr_number}/comments?per_page=100",
            "--paginate",
        ],
        cwd=cwd,
    )
    pages: list[list[object]] = []
    decoder = json.JSONDecoder()
    offset = 0
    output = completed.stdout
    while offset < len(output):
        while offset < len(output) and output[offset].isspace():
            offset += 1
        if offset >= len(output):
            break
        try:
            page, offset = decoder.raw_decode(output, offset)
        except json.JSONDecodeError as error:
            raise GitHubCliError("gh api paginated PR comments returned invalid JSON") from error
        if not isinstance(page, list):
            raise GitHubCliError("gh api paginated PR comments returned invalid page data")
        pages.append(page)
    return [item for page in pages for item in page if isinstance(item, dict)]


def _write_issue_comment(cwd: Path, *, endpoint: str, method: str, body: str) -> int:
    ensure_gh_ready(cwd)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as handle:
        json.dump({"body": body}, handle)
        payload_path = Path(handle.name)
    try:
        completed = _run(
            ["gh", "api", "--method", method, endpoint, "--input", str(payload_path)],
            cwd=cwd,
        )
    finally:
        payload_path.unlink(missing_ok=True)
    try:
        payload = json.loads(completed.stdout)
        comment_id = int(payload["id"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise GitHubCliError("gh api comment mutation returned invalid JSON") from error
    return comment_id


def find_pr_for_branch(cwd: Path, branch: str) -> int | None:
    """Return an open or merged PR number for the given head branch, if any."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "all",
            "--json",
            "number",
            "--limit",
            "1",
        ],
        cwd=cwd,
        allow_failure=True,
    )
    if completed.returncode != 0:
        return None
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    if not payload:
        return None
    return int(payload[0]["number"])


def view_pr_summary(cwd: Path, pr_number: int) -> dict:
    """Read PR metadata and check rollup without mutating GitHub."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "pr",
            "view",
            str(pr_number),
            "--json",
            "number,url,state,isDraft,mergeStateStatus,mergedAt,statusCheckRollup",
        ],
        cwd=cwd,
    )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh pr view returned invalid JSON") from error


def view_pr_identity(cwd: Path, pr_number: int) -> dict:
    """Read PR branch/HEAD identity fields needed for Delivery Pack reconciliation."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "pr",
            "view",
            str(pr_number),
            "--json",
            "number,url,state,isDraft,headRefName,headRefOid",
        ],
        cwd=cwd,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh pr view returned invalid JSON") from error
    if not isinstance(payload, dict):
        raise GitHubCliError("gh pr view returned invalid JSON object")
    return payload


def list_pr_issue_comments(cwd: Path, pr_number: int) -> list[dict]:
    """List issue-style comments on a PR (Delivery Pack lives here), read-only."""
    ensure_gh_ready(cwd)
    completed = _run(
        [
            "gh",
            "api",
            f"repos/{{owner}}/{{repo}}/issues/{pr_number}/comments",
            "--paginate",
        ],
        cwd=cwd,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh api PR comments returned invalid JSON") from error
    if not isinstance(payload, list):
        raise GitHubCliError("gh api PR comments returned a non-list payload")
    return [item for item in payload if isinstance(item, dict)]


def _existing_labels(cwd: Path) -> set[str]:
    completed = _run(
        ["gh", "label", "list", "--json", "name", "--limit", "1000"],
        cwd=cwd,
        allow_failure=True,
    )
    if completed.returncode != 0:
        return set()
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return set()
    return {str(item.get("name", "")) for item in payload if isinstance(item, dict)}


def ensure_labels(
    cwd: Path,
    *,
    labels: tuple[str, ...],
    catalog: tuple[GitHubLabelDefinition, ...],
    create_missing: bool,
) -> None:
    """Ensure requested labels exist, creating only declared catalog labels when enabled."""
    if not labels:
        return
    existing_labels = _existing_labels(cwd)
    missing = tuple(label for label in labels if label not in existing_labels)
    if not missing:
        return
    catalog_by_name = {definition.name: definition for definition in catalog}
    undeclared = tuple(label for label in missing if label not in catalog_by_name)
    if undeclared:
        raise GitHubCliError(
            "GitHub label(s) are not declared in [devxkit.agent.github.labels.catalog]: "
            + ", ".join(undeclared)
        )
    if not create_missing:
        raise GitHubCliError(
            "GitHub label(s) are missing and create_missing is false: " + ", ".join(missing)
        )
    for label in missing:
        definition = catalog_by_name[label]
        _run(
            [
                "gh",
                "label",
                "create",
                definition.name,
                "--color",
                definition.color,
                "--description",
                definition.description,
            ],
            cwd=cwd,
        )


def add_to_project(cwd: Path, *, url: str, project: GitHubProjectConfig) -> None:
    """Add an issue or PR URL to a configured GitHub Project if not already present."""
    project_number = _resolve_project_number(cwd, project)
    if _project_contains_url(cwd, project=project, number=project_number, url=url):
        return
    _run(
        [
            "gh",
            "project",
            "item-add",
            str(project_number),
            "--owner",
            project.owner,
            "--url",
            url,
        ],
        cwd=cwd,
    )


def _resolve_project_number(cwd: Path, project: GitHubProjectConfig) -> int:
    if project.number is not None:
        return project.number
    completed = _run(
        [
            "gh",
            "project",
            "list",
            "--owner",
            project.owner,
            "--format",
            "json",
            "--limit",
            "100",
        ],
        cwd=cwd,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh project list returned invalid JSON") from error
    projects = payload.get("projects", [])
    if not isinstance(projects, list):
        projects = []
    for item in projects:
        if not isinstance(item, dict):
            continue
        if item.get("title") == project.title and isinstance(item.get("number"), int):
            return int(item["number"])
    raise GitHubCliError(
        f"GitHub Project not found for owner {project.owner!r} and title {project.title!r}"
    )


def _project_contains_url(
    cwd: Path,
    *,
    project: GitHubProjectConfig,
    number: int,
    url: str,
) -> bool:
    completed = _run(
        [
            "gh",
            "project",
            "item-list",
            str(number),
            "--owner",
            project.owner,
            "--limit",
            "1000",
            "--format",
            "json",
        ],
        cwd=cwd,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh project item-list returned invalid JSON") from error
    items = payload.get("items", [])
    if not isinstance(items, list):
        return False
    for item in items:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if isinstance(content, dict) and content.get("url") == url:
            return True
    return False


def _append_metadata_args(
    argv: list[str],
    *,
    assignees: tuple[str, ...],
    labels: tuple[str, ...],
    milestone: str | None,
) -> None:
    if assignees:
        argv.extend(["--assignee", ",".join(assignees)])
    if labels:
        argv.extend(["--label", ",".join(labels)])
    if milestone:
        argv.extend(["--milestone", milestone])


def _issue_number_from_text(output: str) -> int | None:
    match = re.search(r"/issues/(?P<number>\d+)\b", output)
    if match:
        return int(match.group("number"))
    match = re.search(r"#(?P<number>\d+)\b", output)
    if match:
        return int(match.group("number"))
    return None


def _url_from_text(output: str, kind: str) -> str | None:
    match = re.search(rf"https://\S+/{kind}/\d+\b", output)
    if match:
        return match.group(0)
    return None


def _issue_url(cwd: Path, number: int) -> str:
    completed = _run(["gh", "issue", "view", str(number), "--json", "url"], cwd=cwd)
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise GitHubCliError("gh issue view returned invalid JSON") from error
    url = payload.get("url")
    if not isinstance(url, str) or not url:
        raise GitHubCliError("gh issue view did not return an issue URL")
    return url


def _run(
    argv: list[str],
    *,
    cwd: Path,
    allow_failure: bool = False,
    options: _RunOptions | None = None,
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        argv,
        cwd=cwd,
        check=False,
        shell=False,
        text=True,
        capture_output=True,
        **(options or {}),
    )
    if completed.returncode != 0 and not allow_failure:
        detail = (completed.stderr or completed.stdout).strip()
        message = f"command failed: {' '.join(argv)}"
        if detail:
            message = f"{message}\n{detail}"
        raise GitHubCliError(message)
    return completed
