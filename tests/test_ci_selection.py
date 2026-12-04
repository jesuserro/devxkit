"""Focused tests for the committed opt-in selective-validation contract (#41).

Selection must be conservative and fail-closed: only a committed impact
contract can narrow a run, every ambiguity runs the full gate with recorded
reasons, and a selective PASS is always distinguishable from a full-gate PASS.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.ci import runner, selection
from devxkit.ci.observe import observe
from devxkit.ci.selection import (
    SelectiveContractError,
    load_selective_contract,
    match_path,
)
from devxkit.main import app

cli = CliRunner()
IDENT = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")

RULES = """
[[devxkit.agent.validation.selective.impact]]
name = "docs"
paths = ["docs/**", "*.md"]
run = [1]

[[devxkit.agent.validation.selective.impact]]
name = "tests"
paths = ["tests/**"]
run = [1, 2]
"""
CATCH_ALL_RULES = """
[[devxkit.agent.validation.selective.impact]]
name = "everything"
paths = ["**"]
run = [1, 2]
"""
INVALID_RULES = """
[[devxkit.agent.validation.selective.impact]]
name = "broken"
paths = ["docs/**"]
run = [7]
"""


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *IDENT, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _config(commands: list[str], rules: str, name: str = "fixture") -> str:
    body = ", ".join(json.dumps(command) for command in commands)
    return f'[project]\nname = "{name}"\n\n[devxkit.agent.validation]\ncommands = [{body}]\n{rules}'


def make_repo(tmp_path: Path, commands: list[str], rules: str = RULES) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".project.toml").write_text(_config(commands, rules), encoding="utf-8")
    (root / "seed.txt").write_text("one\n", encoding="utf-8")
    _git(root, "init", "--quiet", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "init")
    return root, _git(root, "rev-parse", "HEAD")


def commit_change(root: Path, relpath: str, content: str) -> str:
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", relpath)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def evidence(tmp_path: Path) -> Path:
    return tmp_path / "evidence"


# ------------------------------------------------------------- glob matcher


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("docs/a.md", "docs/**", True),
        ("docs/a/b.md", "docs/**", True),
        ("docs", "docs/**", False),  # a trailing ** requires at least one segment
        ("docsx/a.md", "docs/**", False),
        ("README.md", "*.md", True),
        ("docs/README.md", "*.md", False),  # * never crosses /
        ("docs/README.md", "**/*.md", True),  # an interior ** may match zero segments
        ("src/x/c.py", "src/**/c.py", True),
        ("src/c.py", "src/**/c.py", True),
        ("a/b/c.py", "src/**/c.py", False),
        ("uv.lock", "uv.lock", True),
        (".github/workflows/x.yml", ".github/**", True),
        ("tests/foo/test_x.py", "tests/**", True),
    ],
)
def test_match_path_segment_semantics(path: str, pattern: str, expected: bool) -> None:
    assert match_path(path, pattern) is expected


# ------------------------------------------------------- contract parsing


def test_missing_selective_contract_is_none(tmp_path: Path) -> None:
    root = tmp_path
    (root / ".project.toml").write_text(
        '[project]\nname = "x"\n[devxkit.agent.validation]\ncommands = ["true"]\n',
        encoding="utf-8",
    )
    assert load_selective_contract(root, 1) is None


def test_valid_contract_parses_bounded_rules(tmp_path: Path) -> None:
    root = tmp_path
    (root / ".project.toml").write_text(_config(["true", "false"], RULES), encoding="utf-8")
    contract = load_selective_contract(root, 2)
    assert contract is not None
    assert [rule.name for rule in contract.rules] == ["docs", "tests"]
    assert contract.rules[1].run == (1, 2)


@pytest.mark.parametrize(
    "rules",
    [
        INVALID_RULES,  # run index beyond the command count
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\nrun = [true]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\nrun = [1, 1]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = []\nrun = [1]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "X!"\npaths = ["a"]\nrun = [1]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["/abs"]\nrun = [1]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a\\"b"]\nrun = [1]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\nrun = []\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\nrun = "1"\n',
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\nrun = [1]\n'
        "extra = 1\n",
        "[devxkit.agent.validation.selective]\nimpact = []\n",
        "[devxkit.agent.validation.selective]\nunexpected = 1\n",
        "[devxkit.agent.validation.selective]\n",
        "[devxkit.agent.validation.selective]\nimpact = {}\n",
    ],
    ids=[
        "run-out-of-range",
        "run-bool",
        "run-duplicate",
        "paths-empty",
        "bad-name",
        "absolute-pattern",
        "quote-in-pattern",
        "missing-run",
        "empty-run",
        "string-run",
        "unknown-impact-key",
        "empty-impact",
        "unknown-selective-key",
        "selective-empty-table",
        "impact-not-list",
    ],
)
def test_malformed_contract_is_a_typed_error(tmp_path: Path, rules: str) -> None:
    (tmp_path / ".project.toml").write_text(_config(["true"], rules), encoding="utf-8")
    with pytest.raises(SelectiveContractError) as excinfo:
        load_selective_contract(tmp_path, 1)
    assert excinfo.value.reasons
    assert all(isinstance(reason, str) for reason in excinfo.value.reasons)


def test_duplicate_rule_names_and_rule_bound_are_refused(tmp_path: Path) -> None:
    duplicate = (
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["a"]\nrun = [1]\n\n'
        '[[devxkit.agent.validation.selective.impact]]\nname = "x"\npaths = ["b"]\nrun = [1]\n'
    )
    (tmp_path / ".project.toml").write_text(_config(["true"], duplicate), encoding="utf-8")
    with pytest.raises(SelectiveContractError):
        load_selective_contract(tmp_path, 1)

    many = "".join(
        f'[[devxkit.agent.validation.selective.impact]]\nname = "r{i}"\npaths = ["p{i}"]\n'
        "run = [1]\n\n"
        for i in range(selection.MAX_RULES + 1)
    )
    (tmp_path / ".project.toml").write_text(_config(["true"], many), encoding="utf-8")
    with pytest.raises(SelectiveContractError):
        load_selective_contract(tmp_path, 1)


# ------------------------------------------------------------- decisions


def test_docs_only_diff_selects_subset(tmp_path: Path) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    commit_change(root, "docs/intro.md", "hello\n")
    decision = runner.selective_decision(runner.inspect_workspace(root), base)
    assert decision.mode == "selective"
    assert decision.selected == (1,) and decision.skipped == (2,)
    assert decision.matched_rules == ("docs",)
    assert decision.changed_paths_count == 1
    assert decision.base == base


def test_unmatched_path_falls_back_to_full(tmp_path: Path) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    commit_change(root, "src/devxkit/core.py", "x = 1\n")
    decision = runner.selective_decision(runner.inspect_workspace(root), base)
    assert decision.mode == "full" and decision.decision == "full_fallback"
    assert decision.selected == () and decision.skipped == ()
    assert decision.reasons[0].startswith("unmatched_path: ")


@pytest.mark.parametrize(
    "relpath",
    [".project.toml", "pyproject.toml", "uv.lock", ".github/workflows/test.yml"],
)
def test_config_dependency_and_workflow_changes_force_full(tmp_path: Path, relpath: str) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    if relpath == ".project.toml":
        (root / ".project.toml").write_text(
            _config(["echo one", "echo two"], RULES) + "# changed\n", encoding="utf-8"
        )
    else:
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("changed\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", relpath)
    decision = runner.selective_decision(runner.inspect_workspace(root), base)
    assert decision.mode == "full"
    assert decision.reasons[0].startswith("forced_full_path: ")


def test_empty_diff_falls_back_to_full(tmp_path: Path) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    decision = runner.selective_decision(runner.inspect_workspace(root), base)
    assert decision.mode == "full"
    assert decision.reasons[0].startswith("no_changes: ")


def test_catch_all_rule_falls_back_to_full(tmp_path: Path) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"], rules=CATCH_ALL_RULES)
    commit_change(root, "docs/a.md", "x\n")
    decision = runner.selective_decision(runner.inspect_workspace(root), base)
    assert decision.mode == "full"
    assert decision.reasons[0].startswith("selection_equals_full: ")


def test_oversized_diff_falls_back_to_full(tmp_path: Path) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    docs = root / "docs"
    docs.mkdir()
    for index in range(selection.MAX_CHANGED_PATHS + 1):
        (docs / f"f{index}.md").write_text("x\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "--quiet", "-m", "bulk")
    decision = runner.selective_decision(runner.inspect_workspace(root), base)
    assert decision.mode == "full"
    assert decision.reasons[0].startswith("changed_paths_exceed_bound: ")
    assert decision.changed_paths_count == selection.MAX_CHANGED_PATHS + 1


# --------------------------------------------------------------- run paths


def test_selective_run_records_mode_selection_and_skipped_steps(
    tmp_path: Path, evidence: Path
) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    head = commit_change(root, "docs/intro.md", "hello\n")
    report = runner.run_ci(root, head, evidence_base=evidence, base=base, selective=True)
    assert report.result == "pass" and report.mode == "selective"
    payload = report.as_json()
    assert payload["mode"] == "selective"
    assert payload["selection"]["decision"] == "selective"
    assert payload["selection"]["matched_rules"] == ["docs"]
    assert payload["selection"]["selected_commands"] == [1]
    assert payload["selection"]["skipped_commands"] == [2]
    statuses = [(step.status, step.exit_code, step.reason) for step in report.steps]
    assert statuses[0] == ("pass", 0, None)
    assert statuses[1] == ("skipped", None, "not_selected_by_impact_rule")
    on_disk = json.loads((report.evidence_dir / "result.json").read_text())
    assert on_disk["mode"] == "selective" and on_disk["selection"]["base"] == base
    snapshot = observe(report.workspace, evidence, 1, None, None)
    current = snapshot["current"]
    assert current["mode"] == "selective"
    assert [s["state"] for s in current["steps"]] == ["pass", "skipped"]
    assert current["executed_step_seconds"] == report.steps[0].duration_seconds
    assert snapshot["performance"]["comparison"] == "ineligible"


def test_selective_failure_stops_selected_steps_only(tmp_path: Path, evidence: Path) -> None:
    root, base = make_repo(tmp_path, ["sh -c 'exit 3'", "echo two"])
    head = commit_change(root, "docs/intro.md", "hello\n")
    report = runner.run_ci(root, head, evidence_base=evidence, base=base, selective=True)
    assert report.result == "fail" and report.mode == "selective"
    assert report.steps[0].status == "fail" and report.steps[0].exit_code == 3
    assert report.steps[1].status == "skipped"


def test_full_fallback_run_executes_everything_with_reasons(tmp_path: Path, evidence: Path) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    head = commit_change(root, "src/devxkit/core.py", "x = 1\n")
    report = runner.run_ci(root, head, evidence_base=evidence, base=base, selective=True)
    assert report.result == "pass" and report.mode == "full"
    payload = report.as_json()
    assert payload["selection"]["decision"] == "full_fallback"
    assert payload["selection"]["reasons"][0].startswith("unmatched_path: ")
    assert all(step.status == "pass" for step in report.steps)
    assert "selection" not in runner.run_ci(root, head, evidence_base=evidence).as_json()


def test_malformed_contract_never_breaks_plain_full_runs(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"], rules=INVALID_RULES)
    plain = runner.run_ci(root, head, evidence_base=evidence)
    assert plain.result == "pass" and plain.mode == "full" and plain.selection is None
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence, base=head, selective=True)
    assert any(r.startswith("selective_contract_invalid") for r in excinfo.value.reasons)


def test_missing_contract_selective_request_is_refused(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"], rules="")
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence, base=head, selective=True)
    assert any(r.startswith("selective_contract_missing") for r in excinfo.value.reasons)
    assert not evidence.exists()


@pytest.mark.parametrize(
    "bad_base",
    ["abc", "0" * 12, "f" * 40, "HEAD"],
    ids=["short", "abbreviated", "unknown-revision", "ref-not-sha"],
)
def test_invalid_base_is_refused_before_execution(
    tmp_path: Path, evidence: Path, bad_base: str
) -> None:
    root, head = make_repo(tmp_path, ["true"])
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence, base=bad_base, selective=True)
    assert excinfo.value.reasons[0].startswith("invalid_base_head")
    assert not evidence.exists()


def test_non_ancestor_base_is_refused(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    _git(root, "checkout", "--quiet", "-b", "other")
    other = commit_change(root, "docs/other.md", "x\n")
    _git(root, "checkout", "--quiet", "main")
    with pytest.raises(runner.CiRefusal) as excinfo:
        runner.run_ci(root, head, evidence_base=evidence, base=other, selective=True)
    assert any("not an ancestor" in reason for reason in excinfo.value.reasons)


def test_selective_requires_explicit_base_and_vice_versa(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"])
    with pytest.raises(runner.CiRefusal) as no_base:
        runner.run_ci(root, head, evidence_base=evidence, selective=True)
    assert no_base.value.reasons[0].startswith("selective_requires_base")
    with pytest.raises(runner.CiRefusal) as no_flag:
        runner.run_ci(root, head, evidence_base=evidence, base=head)
    assert no_flag.value.reasons[0].startswith("base_requires_selective")
    assert not evidence.exists()


# ------------------------------------------------------------------- CLI


def test_cli_selective_run_plan_and_status(tmp_path: Path, evidence: Path, monkeypatch) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    head = commit_change(root, "docs/intro.md", "hello\n")
    monkeypatch.chdir(root)

    plan = cli.invoke(
        app, ["ci", "plan", "--expected-head", head, "--base", base, "--selective", "--json"]
    )
    assert plan.exit_code == 0, plan.output
    plan_data = json.loads(plan.output)
    assert plan_data["mode"] == "selective"
    assert plan_data["selection"]["selected_commands"] == [1]
    assert plan_data["steps"][0]["selected"] is True
    assert plan_data["steps"][1]["selected"] is False

    ran = cli.invoke(
        app,
        [
            "ci",
            "run",
            "--expected-head",
            head,
            "--base",
            base,
            "--selective",
            "--evidence-dir",
            str(evidence),
            "--json",
        ],
    )
    assert ran.exit_code == 0, ran.output
    run_data = json.loads(ran.output)
    assert run_data["mode"] == "selective"
    assert run_data["result"] == "pass"
    assert run_data["steps"][1]["status"] == "skipped"

    text = cli.invoke(
        app,
        [
            "ci",
            "run",
            "--expected-head",
            head,
            "--base",
            base,
            "--selective",
            "--evidence-dir",
            str(evidence),
        ],
    )
    assert text.exit_code == 0
    assert "selective; NOT a full-gate PASS" in text.output

    status = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence)])
    assert status.exit_code == 1  # selective evidence is never a full PASS
    assert "mode: selective evidence is NOT a full-gate PASS" in status.output
    status_json = cli.invoke(app, ["ci", "status", "--evidence-dir", str(evidence), "--json"])
    assert status_json.exit_code == 1
    status_data = json.loads(status_json.output)
    assert status_data["mode"] == "selective" and status_data["full_gate"] is False


def test_cli_plan_shows_full_fallback_decision(tmp_path: Path, monkeypatch) -> None:
    root, base = make_repo(tmp_path, ["echo one", "echo two"])
    commit_change(root, "src/devxkit/core.py", "x = 1\n")
    monkeypatch.chdir(root)
    plan = cli.invoke(app, ["ci", "plan", "--base", base, "--selective", "--json"])
    assert plan.exit_code == 0, plan.output
    data = json.loads(plan.output)
    assert data["mode"] == "full"
    assert data["selection"]["decision"] == "full_fallback"
    assert data["selection"]["reasons"][0].startswith("unmatched_path: ")
    assert all(step["selected"] for step in data["steps"])


def test_cli_refuses_selective_misuse(tmp_path: Path, monkeypatch) -> None:
    root, head = make_repo(tmp_path, ["true"], rules="")
    monkeypatch.chdir(root)
    no_base = cli.invoke(app, ["ci", "run", "--expected-head", head, "--selective", "--json"])
    assert no_base.exit_code == runner.EXIT_REFUSED
    assert "selective_requires_base" in no_base.output
    no_flag = cli.invoke(app, ["ci", "run", "--expected-head", head, "--base", head, "--json"])
    assert no_flag.exit_code == runner.EXIT_REFUSED
    assert "base_requires_selective" in no_flag.output
    missing = cli.invoke(
        app,
        [
            "ci",
            "run",
            "--expected-head",
            head,
            "--base",
            head,
            "--selective",
            "--evidence-dir",
            str(tmp_path / "evidence"),
            "--json",
        ],
    )
    assert missing.exit_code == runner.EXIT_REFUSED
    assert "selective_contract_missing" in missing.output


def test_legacy_full_run_json_shape_is_preserved(tmp_path: Path, evidence: Path) -> None:
    root, head = make_repo(tmp_path, ["true"], rules="")
    report = runner.run_ci(root, head, evidence_base=evidence)
    payload = report.as_json()
    assert payload["mode"] == "full"
    assert "selection" not in payload
