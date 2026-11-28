from pathlib import Path

import pytest

from devxkit.agent.config import (
    DEFAULT_BASE_BRANCH,
    DEFAULT_ISSUE_LABELS,
    AgentConfig,
    AgentConfigError,
    CostSettings,
    GitHubLabelDefinition,
    GitHubLabelsConfig,
    GitHubMetadata,
    GitHubProjectConfig,
    load_agent_config,
    target_branch_name,
)
from devxkit.agent.github import Issue
from devxkit.agent.prepare import BASE_BRANCH, prepare_slice
from tests.test_agent_handoff import HANDOFF

ROOT = Path(__file__).resolve().parents[1]


def test_default_base_branch_constant_is_main() -> None:
    assert DEFAULT_BASE_BRANCH == "main"
    assert AgentConfig().base_branch == "main"
    assert BASE_BRANCH == DEFAULT_BASE_BRANCH


def test_load_agent_config_defaults_without_project_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("devxkit.agent.config._find_project_toml", lambda _start: None)
    config = load_agent_config(tmp_path)
    assert config == AgentConfig()
    assert config.base_branch == "main"
    assert config.run.timeout_seconds == 900
    assert config.run.auto_switch is False
    assert config.cost == CostSettings()


def test_load_agent_config_defaults_without_devxkit_agent_section(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[project]\nname = "example"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config == AgentConfig()
    assert config.base_branch == "main"


def test_load_agent_config_partial_override_base_branch(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent]\nbase_branch = "dev"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.base_branch == "dev"
    assert config.runs_dir == ".agent-runs"
    assert config.branch_prefix == "feature"
    assert config.issue_labels == DEFAULT_ISSUE_LABELS


def test_load_agent_config_override_runs_dir_and_branch_prefix(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent]\nruns_dir = ".my-agent-runs"\nbranch_prefix = "feat"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.runs_dir == ".my-agent-runs"
    assert config.branch_prefix == "feat"


def test_load_agent_config_custom_issue_labels(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.labels]\nissue = ["custom:slice", "ready"]\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.issue_labels == ("custom:slice", "ready")
    assert config.github_issue == GitHubMetadata(
        labels=("custom:slice", "ready"),
        labels_strict=False,
    )


def test_load_agent_config_github_issue_metadata_is_explicit_and_strict(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.issue]\n"
        'assignees = [" jesuserro ", ""]\n'
        'labels = ["agent:slice", "slice:vertical"]\n'
        'milestone = "Agent loop lite"\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.issue_labels == ("agent:slice", "slice:vertical")
    assert config.github_issue == GitHubMetadata(
        assignees=("jesuserro",),
        labels=("agent:slice", "slice:vertical"),
        milestone="Agent loop lite",
        labels_strict=True,
    )


def test_load_agent_config_github_pr_metadata_defaults_empty(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent]\nbase_branch = "main"\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.github_pr == GitHubMetadata(labels=(), labels_strict=True)


def test_load_agent_config_github_pr_metadata_parsed(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.pr]\n"
        'assignees = ["jesuserro"]\n'
        'labels = ["enhancement"]\n'
        'milestone = "AI"\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.github_pr == GitHubMetadata(
        assignees=("jesuserro",),
        labels=("enhancement",),
        milestone="AI",
        labels_strict=True,
    )


def test_load_agent_config_github_labels_catalog_and_create_missing(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.labels]\n"
        "create_missing = true\n"
        "\n"
        "[devxkit.agent.github.labels.catalog.type_feature]\n"
        'name = "type:feature"\n'
        'color = "1D76DB"\n'
        'description = "New functionality"\n'
        "\n"
        "[devxkit.agent.github.labels.catalog.area_devxkit_agent]\n"
        'name = "area:devxkit-agent"\n'
        'color = "5319E7"\n'
        'description = "devxkit agent workflow"\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.github_labels == GitHubLabelsConfig(
        create_missing=True,
        catalog=(
            GitHubLabelDefinition(
                name="type:feature",
                color="1D76DB",
                description="New functionality",
            ),
            GitHubLabelDefinition(
                name="area:devxkit-agent",
                color="5319E7",
                description="devxkit agent workflow",
            ),
        ),
    )


def test_load_agent_config_github_project_owner_title_number(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.github.project]\nowner = "jesuserro"\ntitle = "Dotfiles"\nnumber = 9\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.github_project == GitHubProjectConfig(
        owner="jesuserro",
        title="Dotfiles",
        number=9,
    )


def test_load_agent_config_github_issue_and_pr_multiple_labels(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.issue]\n"
        'labels = ["type:feature", "area:devxkit-agent", "workflow:agent", "priority:normal"]\n'
        "\n"
        "[devxkit.agent.github.pr]\n"
        'labels = ["type:feature", "area:devxkit-agent", "workflow:agent"]\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.github_issue.labels == (
        "type:feature",
        "area:devxkit-agent",
        "workflow:agent",
        "priority:normal",
    )
    assert config.github_pr.labels == ("type:feature", "area:devxkit-agent", "workflow:agent")


def test_load_agent_config_github_issue_labels_override_legacy_labels(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.labels]\n"
        'issue = ["legacy"]\n'
        "\n"
        "[devxkit.agent.github.issue]\n"
        'labels = ["strict"]\n',
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.issue_labels == ("strict",)
    assert config.github_issue.labels == ("strict",)
    assert config.github_issue.labels_strict


def test_load_agent_config_github_issue_explicit_empty_labels_disable_labels(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.github.issue]\nlabels = []\n",
        encoding="utf-8",
    )

    config = load_agent_config(tmp_path)

    assert config.issue_labels == ()
    assert config.github_issue.labels == ()
    assert config.github_issue.labels_strict


def test_load_agent_config_validation_commands_parsed_but_unused_in_slice_a(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.validation]\ncommands = ["make test-ci"]\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.validation_commands == ("make test-ci",)


def test_load_agent_config_pr_body_template(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.templates]\npr_body = "templates/pr-body.md"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.pr_body_template == "templates/pr-body.md"


def test_load_agent_config_builder_and_ops_prompt_templates(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.templates]\n"
        'builder_prompt = "templates/builder-prompt.md"\n'
        'ops_prompt = "templates/ops-prompt.md"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.builder_prompt_template == "templates/builder-prompt.md"
    assert config.ops_prompt_template == "templates/ops-prompt.md"


def test_load_agent_config_invalid_toml_raises(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text("[project\nname = broken\n", encoding="utf-8")
    with pytest.raises(AgentConfigError, match="unable to read valid TOML"):
        load_agent_config(tmp_path)


def test_load_agent_config_discovers_project_toml_from_nested_path(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent]\nbase_branch = "main"\n',
        encoding="utf-8",
    )
    nested = tmp_path / "tools" / "pkg"
    nested.mkdir(parents=True)
    config = load_agent_config(nested)
    assert config.base_branch == "main"


def test_target_branch_name_uses_configured_prefix() -> None:
    config = AgentConfig(branch_prefix="feat")
    assert target_branch_name(config, 42, "my-slice") == "feat/42-my-slice"


def test_prepare_slice_uses_configured_base_branch_and_branch_prefix(tmp_path: Path) -> None:
    runs_dir = ".my-agent-runs"
    (tmp_path / ".gitignore").write_text(f"{runs_dir}/\n", encoding="utf-8")
    config = AgentConfig(base_branch="main", runs_dir=runs_dir, branch_prefix="feat")
    issue = Issue(
        number=123,
        title="Add OpenLibrary ingestion source",
        url="https://example.test/123",
        state="OPEN",
        body=HANDOFF,
    )

    prepared = prepare_slice(tmp_path, issue, config=config)

    assert prepared.run_dir == tmp_path / runs_dir / "123"
    assert prepared.metadata.base_branch == "main"
    assert prepared.metadata.target_branch == "feat/123-add-openlibrary-ingestion-source"


def test_prepare_slice_defaults_use_canonical_main_base(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    issue = Issue(
        number=123,
        title="Add OpenLibrary ingestion source",
        url="https://example.test/123",
        state="OPEN",
        body=HANDOFF,
    )

    prepared = prepare_slice(tmp_path, issue)

    assert prepared.run_dir == tmp_path / ".agent-runs" / "123"
    assert prepared.metadata.base_branch == "main"
    assert prepared.metadata.target_branch == "feature/123-add-openlibrary-ingestion-source"


def test_template_project_toml_recommends_main_base_branch() -> None:
    template = (ROOT / "templates" / "project" / ".project.toml").read_text(encoding="utf-8")

    assert 'base_branch = "main"' in template
    assert 'base_branch = "dev"' not in template
    assert "dotfiles-compatible defaults" not in template
    assert "embedded defaults" in template
    assert "main" in template
