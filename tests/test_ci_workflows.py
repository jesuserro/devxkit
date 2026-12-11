"""Static contracts for standalone automatic CI workflows."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(name: str) -> tuple[dict[str, object], str]:
    path = WORKFLOWS / name
    text = path.read_text(encoding="utf-8")
    payload = yaml.load(text, Loader=yaml.BaseLoader)
    assert isinstance(payload, dict)
    return payload, text


def _step_run(job: dict[str, object]) -> str:
    steps = job.get("steps")
    assert isinstance(steps, list)
    return "\n".join(str(step.get("run", "")) for step in steps if isinstance(step, dict))


def _assert_action_refs(text: str, expected: int) -> None:
    # Assert stable workflow contracts, not specific upgradeable Action versions.
    for action in ("actions/checkout", "actions/setup-python", "astral-sh/setup-uv"):
        refs = re.findall(rf"uses: {re.escape(action)}@([^\s#]+)", text)
        assert len(refs) == expected
        assert len(set(refs)) == 1
        assert re.fullmatch(r"v\d+(?:\.\d+){0,2}|[0-9a-f]{40}", refs[0])
    assert text.count('version: "0.13.14"') == expected


def test_pr_validation_and_main_sentinel_are_standalone_and_least_privilege() -> None:
    payload, text = _load("test.yml")

    assert payload["permissions"] == {"contents": "read"}
    triggers = payload["on"]
    assert isinstance(triggers, dict)
    assert "pull_request" in triggers
    assert triggers["push"] == {"branches": ["main"]}

    jobs = payload["jobs"]
    assert isinstance(jobs, dict)
    validate = jobs["validate"]
    sentinel = jobs["main-sentinel"]
    assert isinstance(validate, dict)
    assert isinstance(sentinel, dict)
    assert validate["if"] == "github.event_name == 'pull_request'"
    assert sentinel["if"] == "github.event_name == 'push'"
    _assert_action_refs(text, 3)
    assert text.count("persist-credentials: false") == 3
    assert "secrets." not in text
    assert "pull_request_target" not in text

    validate_commands = _step_run(validate)
    for command in (
        "uv lock --check",
        "uv run --locked ruff format --check .",
        "uv run --locked ruff check .",
        "uv run --locked ty check",
        "uv run --locked pytest",
    ):
        assert command in validate_commands

    sentinel_commands = _step_run(sentinel)
    assert "uv lock --check" in sentinel_commands
    normalized_sentinel = " ".join(sentinel_commands.replace("\\", " ").split())
    assert (
        "tests/test_ci_workflows.py tests/test_catalog.py "
        "tests/test_tools_status.py tests/test_agent_capabilities.py"
    ) in normalized_sentinel
    assert "uv run --locked pytest" in sentinel_commands
    assert "uv run --locked pytest\n" not in sentinel_commands

    wheel = jobs["wheel-smoke"]
    assert isinstance(wheel, dict)
    assert wheel["if"] == "github.event_name == 'pull_request'"
    wheel_commands = _step_run(wheel)
    assert "uv build --wheel" in wheel_commands
    assert "uv pip install" in wheel_commands
    assert "uv export --locked --no-dev --no-emit-project" in wheel_commands
    assert "--constraint" in wheel_commands
    assert "mktemp -d" in wheel_commands
    assert 'env -i bash tests/standalone/clean_home_check.sh "$clean_home"' in wheel_commands
    assert "$clean_home/venv/bin/python" in wheel_commands

    for forbidden in ("tools/devxkit", "make test-ci", "mise", "apt-get", "ai-mcp-governance"):
        assert forbidden not in text


def test_historical_dil_wakeup_is_retired() -> None:
    assert not (WORKFLOWS / "dil-director-wakeup.yml").exists()
    for workflow in WORKFLOWS.glob("*.yml"):
        payload, _ = _load(workflow.name)
        assert "issue_comment" not in payload["on"]


def test_serena_standard_config_is_versionable_and_local_override_is_ignored() -> None:
    config = ROOT / ".serena" / "project.yml"
    ignore = ROOT / ".serena" / ".gitignore"

    payload = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert payload["project_name"] == "devxkit"
    assert payload["language_servers"] == ["python"]
    assert payload["ls_workspace_folders"] == ["."]
    assert payload["ignore_all_files_in_gitignore"] is True

    ignored = ignore.read_text(encoding="utf-8").splitlines()
    assert "/project.local.yml" in ignored
    assert "/cache" in ignored
    assert "/project.yml" not in ignored
