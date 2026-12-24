"""Exercise the deployed workflow script with real Bash and jq, offline."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/hec-wake.yml"
REPO = "jesuserro/devxkit"
SHA = "a" * 40
MARKER = "<!-- dxk-hec-wake:v1 -->"
# Identity verified on the real PR #96 wake comment 8039388096.
BOT = {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}
HUMAN = {"login": "maintainer", "id": 1001, "type": "User"}


def workflow():
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)


def test_wake_permissions_and_trigger():
    config = workflow()
    assert config["on"] == {"workflow_run": {"workflows": ["test"], "types": ["completed"]}}
    assert config["permissions"] == {}
    assert list(config["jobs"]) == ["notify"]
    job = config["jobs"]["notify"]
    assert job["permissions"] == {"actions": "read", "pull-requests": "write"}
    assert job["timeout-minutes"] == "2"
    assert "cancel-in-progress" not in job["concurrency"]
    assert "head_repository.full_name == github.repository" in job["if"]
    assert "event == 'pull_request'" in job["if"]
    assert "event == 'push' && github.event.workflow_run.head_branch == 'main'" in job["if"]
    [step] = job["steps"]
    assert "uses" not in step
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert "${{" not in step["run"]
    assert "checkout" not in step["run"]


@pytest.fixture
def pilot(tmp_path):
    if not shutil.which("jq") or not shutil.which("bash"):
        pytest.skip("Bash and jq required")
    repo = {"full_name": REPO}
    run = {
        "id": 51617605423,
        "run_attempt": 2,
        "name": "test",
        "status": "completed",
        "conclusion": "failure",
        "event": "pull_request",
        "head_branch": "topic",
        "head_sha": SHA,
        "repository": repo,
        "head_repository": repo,
        "pull_requests": [],
    }
    pr = {
        "number": 95,
        "base": {"ref": "main", "repo": repo},
        "head": {"sha": SHA, "repo": repo},
        "state": "open",
        "merged": False,
        "merged_at": None,
        "merge_commit_sha": None,
        "body": "Details\n" + MARKER,
    }
    hook = {"action": "completed", "repository": repo, "workflow_run": run.copy()}
    gh = tmp_path / "gh"
    gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
assert args.pop(0) == "api"
if args[0] == "--method":
    with open("posts", "a") as log:
        print(json.dumps(args), file=log)
else:
    data = json.loads(Path("responses").read_text())[args[-1]]
    if data is None:
        sys.exit(1)
    if isinstance(data, list):
        assert args[:2] == ["--paginate", "--slurp"]
    print(json.dumps(data))
""")
    gh.chmod(0o700)

    def execute(*, pages=None, comments=None, fail=None):
        posts = tmp_path / "posts"
        posts.unlink(missing_ok=True)
        api = f"repos/{REPO}"
        responses = {
            f"{api}/actions/runs/{hook['workflow_run']['id']}": run,
            f"{api}/commits/{SHA}/pulls": [[pr]] if pages is None else pages,
            f"{api}/pulls/95": pr,
            f"{api}/issues/95/comments": [[]] if comments is None else comments,
        }
        if fail:
            responses[f"{api}/{fail}"] = None
        (tmp_path / "responses").write_text(json.dumps(responses))
        (tmp_path / "event").write_text(json.dumps(hook))
        result = subprocess.run(
            ["bash", "-c", workflow()["jobs"]["notify"]["steps"][0]["run"]],
            cwd=tmp_path,
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "GITHUB_REPOSITORY": REPO,
                "GITHUB_EVENT_PATH": "event",
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == (1 if fail else 0), result.stderr
        return (
            [json.loads(line) for line in posts.read_text().splitlines()] if posts.exists() else []
        )

    return run, hook["workflow_run"], pr, execute


@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_exact_comment_and_dedup(pilot, event):
    run, hook, pr, execute = pilot
    if event == "push":
        run.update(event="push", head_branch="main", conclusion="success")
        hook.update(run)
        pr.update(
            state="closed", merged=True, merged_at="2026-12-24T12:00:00Z", merge_commit_sha=SHA
        )
        pr["head"] = {**pr["head"], "sha": "b" * 40}
    body = (
        f"DXK-HEC-CI-COMPLETE v1 repo={REPO} pr=95 run=51617605423 attempt=2 "
        f"head={SHA} event={event} conclusion={run['conclusion']}"
    )
    post = [
        ["--method", "POST", f"repos/{REPO}/issues/95/comments", "-f", f"body={body}", "--silent"]
    ]
    other_attempt = body.replace("attempt=2", "attempt=1")
    comments = [[{"body": other_attempt, "user": BOT}]]
    assert execute(comments=comments) == post
    assert execute(comments=[*comments, [{"body": body, "user": BOT}]]) == []
    for user in [
        HUMAN,
        {**BOT, "id": 41898283},
        {**BOT, "login": "github-actions"},
        {**BOT, "type": "User"},
        {**BOT, "id": "41898282"},
        {k: v for k, v in BOT.items() if k != "id"},
        None,
    ]:
        copy = {"body": body} if user is None else {"body": body, "user": user}
        assert execute(comments=[*comments, [copy]]) == post


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "123"),
        ("id", -1),
        ("run_attempt", 0),
        ("run_attempt", "2"),
        ("head_sha", SHA[:39]),
        ("head_sha", SHA + "\n"),
        ("status", "in_progress"),
        ("conclusion", None),
        ("conclusion", "success; echo unsafe"),
        ("name", "other"),
        ("event", "workflow_dispatch"),
        ("head_repository", {"full_name": "fork/devxkit"}),
        ("repository", {"full_name": "other/devxkit"}),
    ],
)
def test_invalid_run(pilot, field, value):
    run, hook, _, execute = pilot
    run[field] = hook[field] = value
    assert execute() == []


@pytest.mark.parametrize("field", ["id", "run_attempt", "head_sha", "conclusion", "event"])
def test_webhook_mismatch(pilot, field):
    _, hook, _, execute = pilot
    hook[field] = 3
    assert execute() == []


def test_ambiguous_or_missing_association(pilot):
    _, _, pr, execute = pilot
    assert execute(pages=[[]]) == []
    assert execute(pages=[[pr], [{**pr, "number": 96, "body": None}]]) == []


@pytest.mark.parametrize(
    "change",
    [
        {"body": None},
        {"body": "<!-- dxk-hec-wake:v2 -->"},
        {"body": "$(touch unsafe)"},
        {"state": "closed"},
        {"number": 96},
        {"head": {"sha": "b" * 40, "repo": {"full_name": REPO}}},
        {"head": {"sha": SHA, "repo": {"full_name": "fork/devxkit"}}},
        {"base": {"ref": "other", "repo": {"full_name": REPO}}},
        {"base": {"ref": "main", "repo": {"full_name": "other/devxkit"}}},
    ],
)
def test_current_pr_rechecked(pilot, change):
    _, _, pr, execute = pilot
    pages = [[pr.copy()]]
    pr.update(change)
    assert execute(pages=pages) == []


def test_push_requires_main_and_exact_merge(pilot):
    run, hook, pr, execute = pilot
    run.update(event="push")
    hook.update(run)
    assert execute() == []
    run["head_branch"] = hook["head_branch"] = "main"
    assert execute() == []
    pr.update(
        state="closed", merged=True, merged_at="2026-12-24T12:00:00Z", merge_commit_sha="b" * 40
    )
    assert execute() == []
    pr.update(merge_commit_sha=SHA, merged=False)
    assert execute() == []


@pytest.mark.parametrize(
    "endpoint",
    ["actions/runs/51617605423", f"commits/{SHA}/pulls", "pulls/95", "issues/95/comments"],
)
def test_failed_read_never_posts(pilot, endpoint):
    *_, execute = pilot
    assert execute(fail=endpoint) == []
