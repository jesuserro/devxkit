"""Optional `[devxkit.agent]` configuration from `.project.toml`."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..compat import product_config
from .backend_contract import (
    VALID_BACKEND_ROLES,
    VALID_PROMPT_MODES,
    BackendConfig,
    BackendRole,
    CostProfile,
    CostSettings,
    PromptMode,
    RunSettings,
)
from .backends import DEFAULT_BACKEND_DEFINITIONS

DEFAULT_BASE_BRANCH = "main"
DEFAULT_RUNS_DIR = ".agent-runs"
DEFAULT_BRANCH_PREFIX = "feature"
DEFAULT_MERGE_POLICY = "squash"
DEFAULT_ISSUE_LABELS = ("agent:slice", "agent:ready-for-prepare", "slice:vertical")


class AgentConfigError(RuntimeError):
    """Raised when `.project.toml` exists but cannot be parsed for agent settings."""


@dataclass(frozen=True, slots=True)
class GitHubMetadata:
    assignees: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    milestone: str | None = None
    labels_strict: bool = True


@dataclass(frozen=True, slots=True)
class GitHubLabelDefinition:
    name: str
    color: str
    description: str


@dataclass(frozen=True, slots=True)
class GitHubLabelsConfig:
    create_missing: bool = False
    catalog: tuple[GitHubLabelDefinition, ...] = ()


@dataclass(frozen=True, slots=True)
class GitHubProjectConfig:
    owner: str
    title: str | None = None
    number: int | None = None


def _default_issue_metadata() -> GitHubMetadata:
    return GitHubMetadata(labels=DEFAULT_ISSUE_LABELS, labels_strict=False)


@dataclass(frozen=True, slots=True)
class AgentConfig:
    base_branch: str = DEFAULT_BASE_BRANCH
    runs_dir: str = DEFAULT_RUNS_DIR
    branch_prefix: str = DEFAULT_BRANCH_PREFIX
    merge_policy: str = DEFAULT_MERGE_POLICY
    issue_labels: tuple[str, ...] = DEFAULT_ISSUE_LABELS
    github_issue: GitHubMetadata = field(default_factory=_default_issue_metadata)
    github_pr: GitHubMetadata = field(default_factory=GitHubMetadata)
    github_labels: GitHubLabelsConfig = field(default_factory=GitHubLabelsConfig)
    github_project: GitHubProjectConfig | None = None
    validation_commands: tuple[str, ...] = ()
    pr_body_template: str | None = None
    builder_prompt_template: str | None = None
    ops_prompt_template: str | None = None
    run: RunSettings = field(default_factory=RunSettings)
    cost: CostSettings = field(default_factory=CostSettings)
    backends: dict[str, BackendConfig] = field(default_factory=dict)


def load_agent_config(start: Path) -> AgentConfig:
    """Load agent settings from `.project.toml` or return embedded defaults."""
    config_path = _find_project_toml(start)
    if config_path is None:
        return AgentConfig()
    try:
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise AgentConfigError(f"unable to read valid TOML from {config_path}") from error
    return _parse_agent_config(payload)


def target_branch_name(config: AgentConfig, issue_number: int, title_slug: str) -> str:
    """Build the expected feature branch name for an issue."""
    prefix = config.branch_prefix.strip("/")
    return f"{prefix}/{issue_number}-{title_slug}"


def _find_project_toml(start: Path) -> Path | None:
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    while True:
        candidate = current / ".project.toml"
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None


def _parse_agent_config(payload: dict[str, Any]) -> AgentConfig:
    devxkit_payload = product_config(payload)
    if devxkit_payload is None:
        return AgentConfig()
    if not isinstance(devxkit_payload, dict):
        return AgentConfig()

    agent_payload = devxkit_payload.get("agent")
    if agent_payload is None:
        return AgentConfig()
    if not isinstance(agent_payload, dict):
        return AgentConfig()

    validation_payload = agent_payload.get("validation")
    if validation_payload is not None and not isinstance(validation_payload, dict):
        validation_payload = {}

    labels_payload = agent_payload.get("labels")
    if labels_payload is not None and not isinstance(labels_payload, dict):
        labels_payload = {}

    github_payload = agent_payload.get("github")
    if github_payload is not None and not isinstance(github_payload, dict):
        github_payload = {}
    issue_github_payload = github_payload.get("issue") if isinstance(github_payload, dict) else None
    if issue_github_payload is not None and not isinstance(issue_github_payload, dict):
        issue_github_payload = {}
    pr_github_payload = github_payload.get("pr") if isinstance(github_payload, dict) else None
    if pr_github_payload is not None and not isinstance(pr_github_payload, dict):
        pr_github_payload = {}
    labels_github_payload = (
        github_payload.get("labels") if isinstance(github_payload, dict) else None
    )
    if labels_github_payload is not None and not isinstance(labels_github_payload, dict):
        labels_github_payload = {}
    project_github_payload = (
        github_payload.get("project") if isinstance(github_payload, dict) else None
    )
    if project_github_payload is not None and not isinstance(project_github_payload, dict):
        project_github_payload = {}

    templates_payload = agent_payload.get("templates")
    if templates_payload is not None and not isinstance(templates_payload, dict):
        templates_payload = {}

    pr_body_template = _optional_template_path(
        templates_payload.get("pr_body") if isinstance(templates_payload, dict) else None
    )
    builder_prompt_template = _optional_template_path(
        templates_payload.get("builder_prompt") if isinstance(templates_payload, dict) else None
    )
    ops_prompt_template = _optional_template_path(
        templates_payload.get("ops_prompt") if isinstance(templates_payload, dict) else None
    )
    legacy_issue_labels = _string_list(
        labels_payload.get("issue") if isinstance(labels_payload, dict) else None,
        default=DEFAULT_ISSUE_LABELS,
    )
    github_issue = _github_metadata(
        issue_github_payload,
        default_labels=legacy_issue_labels,
        default_labels_strict=False,
    )
    github_pr = _github_metadata(
        pr_github_payload,
        default_labels=(),
        default_labels_strict=True,
    )
    github_labels = _github_labels_config(labels_github_payload)
    github_project = _github_project_config(project_github_payload)

    run_payload = agent_payload.get("run")
    if run_payload is not None and not isinstance(run_payload, dict):
        run_payload = {}

    cost_payload = agent_payload.get("cost")
    if cost_payload is not None and not isinstance(cost_payload, dict):
        cost_payload = {}

    backends_payload = agent_payload.get("backends")
    if backends_payload is not None and not isinstance(backends_payload, dict):
        backends_payload = {}

    return AgentConfig(
        base_branch=_non_empty_str(agent_payload.get("base_branch"), DEFAULT_BASE_BRANCH),
        runs_dir=_non_empty_str(agent_payload.get("runs_dir"), DEFAULT_RUNS_DIR).strip("/"),
        branch_prefix=_non_empty_str(
            agent_payload.get("branch_prefix"), DEFAULT_BRANCH_PREFIX
        ).strip("/"),
        merge_policy=_non_empty_str(agent_payload.get("merge_policy"), DEFAULT_MERGE_POLICY),
        issue_labels=github_issue.labels,
        github_issue=github_issue,
        github_pr=github_pr,
        github_labels=github_labels,
        github_project=github_project,
        validation_commands=_string_list(
            validation_payload.get("commands") if isinstance(validation_payload, dict) else None,
            default=(),
        ),
        pr_body_template=pr_body_template,
        builder_prompt_template=builder_prompt_template,
        ops_prompt_template=ops_prompt_template,
        run=_run_settings(run_payload if isinstance(run_payload, dict) else {}),
        cost=_cost_settings(cost_payload if isinstance(cost_payload, dict) else {}),
        backends=_backend_overrides(backends_payload if isinstance(backends_payload, dict) else {}),
    )


def _optional_template_path(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _github_metadata(
    payload: Any,
    *,
    default_labels: tuple[str, ...],
    default_labels_strict: bool,
) -> GitHubMetadata:
    if not isinstance(payload, dict):
        return GitHubMetadata(labels=default_labels, labels_strict=default_labels_strict)
    labels = _explicit_string_list(payload.get("labels")) if "labels" in payload else default_labels
    return GitHubMetadata(
        assignees=_explicit_string_list(payload.get("assignees")),
        labels=labels,
        milestone=_non_empty_optional_str(payload.get("milestone")),
        labels_strict=True if "labels" in payload else default_labels_strict,
    )


def _github_labels_config(payload: Any) -> GitHubLabelsConfig:
    if not isinstance(payload, dict):
        return GitHubLabelsConfig()
    catalog_payload = payload.get("catalog")
    catalog: list[GitHubLabelDefinition] = []
    if isinstance(catalog_payload, dict):
        for item in catalog_payload.values():
            definition = _github_label_definition(item)
            if definition is not None:
                catalog.append(definition)
    return GitHubLabelsConfig(
        create_missing=payload.get("create_missing") is True,
        catalog=tuple(catalog),
    )


def _github_label_definition(payload: Any) -> GitHubLabelDefinition | None:
    if not isinstance(payload, dict):
        return None
    name = _non_empty_optional_str(payload.get("name"))
    color = _non_empty_optional_str(payload.get("color"))
    description = _non_empty_optional_str(payload.get("description"))
    if name is None or color is None or description is None:
        return None
    return GitHubLabelDefinition(name=name, color=color, description=description)


def _github_project_config(payload: Any) -> GitHubProjectConfig | None:
    if not isinstance(payload, dict):
        return None
    owner = _non_empty_optional_str(payload.get("owner"))
    if owner is None:
        return None
    title = _non_empty_optional_str(payload.get("title"))
    number = _positive_int(payload.get("number"))
    if title is None and number is None:
        return None
    return GitHubProjectConfig(owner=owner, title=title, number=number)


def _positive_int(value: Any) -> int | None:
    if isinstance(value, int) and value > 0:
        return value
    return None


def _non_empty_optional_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _explicit_string_list(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def _non_empty_str(value: Any, default: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


def _run_settings(payload: dict[str, Any]) -> RunSettings:
    defaults = RunSettings()
    timeout = payload.get("timeout_seconds")
    timeout_seconds = defaults.timeout_seconds
    if isinstance(timeout, int) and timeout > 0:
        timeout_seconds = timeout
    return RunSettings(
        default_backend=_non_empty_str(payload.get("default_backend"), defaults.default_backend),
        fallback_backends=_string_list(
            payload.get("fallback_backends"), default=defaults.fallback_backends
        ),
        auto_switch=payload.get("auto_switch") is True,
        timeout_seconds=timeout_seconds,
    )


def _cost_settings(payload: dict[str, Any]) -> CostSettings:
    defaults = CostSettings()
    max_prompt_bytes = _positive_int(payload.get("max_prompt_bytes")) or defaults.max_prompt_bytes
    warn_prompt_bytes = (
        _positive_int(payload.get("warn_prompt_bytes")) or defaults.warn_prompt_bytes
    )
    return CostSettings(
        require_explicit_backend=_bool_setting(
            payload.get("require_explicit_backend"), defaults.require_explicit_backend
        ),
        require_confirm_for_real_run=_bool_setting(
            payload.get("require_confirm_for_real_run"), defaults.require_confirm_for_real_run
        ),
        require_confirmation_for_api_key_backends=_bool_setting(
            payload.get("require_confirmation_for_api_key_backends"),
            defaults.require_confirmation_for_api_key_backends,
        ),
        max_prompt_bytes=max_prompt_bytes,
        warn_prompt_bytes=warn_prompt_bytes,
        allow_auto_switch=_bool_setting(
            payload.get("allow_auto_switch"), defaults.allow_auto_switch
        ),
    )


def _backend_overrides(payload: dict[str, Any]) -> dict[str, BackendConfig]:
    overrides: dict[str, BackendConfig] = {}
    for name, item in payload.items():
        if not isinstance(name, str) or not name.strip():
            raise AgentConfigError("backend names must be non-empty strings")
        if not isinstance(item, dict):
            raise AgentConfigError(f"backend {name!r} must be a table")
        overrides[name.strip()] = _backend_config(name.strip(), item)
    return overrides


def _backend_config(name: str, payload: dict[str, Any]) -> BackendConfig:
    default = DEFAULT_BACKEND_DEFINITIONS.get(name)
    role = _backend_role(payload.get("role"), default=default.role if default else None, name=name)
    prompt_mode = _prompt_mode(
        payload.get("prompt_mode"),
        default=default.prompt_mode if default else None,
        name=name,
    )
    command = _non_empty_str(payload.get("command"), default.command if default else "")
    if not command:
        raise AgentConfigError(f"backend {name!r} requires a command")

    return BackendConfig(
        name=name,
        enabled=_bool_setting(
            payload.get("enabled") if "enabled" in payload else None,
            default.enabled if default else True,
        ),
        role=role,
        command=command,
        args=_string_list(payload.get("args"), default=default.args if default else ()),
        prompt_mode=prompt_mode,
        prompt_file=_non_empty_str(
            payload.get("prompt_file"),
            default.prompt_file if default else "builder-prompt.md",
        ),
        logs_dir=_non_empty_str(
            payload.get("logs_dir"),
            default.logs_dir if default else f"logs/{name}",
        ).strip("/"),
        allow_code_changes=_bool_setting(
            payload.get("allow_code_changes") if "allow_code_changes" in payload else None,
            default.allow_code_changes if default else True,
        ),
        allow_merge=_bool_setting(
            payload.get("allow_merge") if "allow_merge" in payload else None,
            default.allow_merge if default else False,
        ),
        api_key_env=_non_empty_optional_str(payload.get("api_key_env"))
        if "api_key_env" in payload
        else (default.api_key_env if default else None),
        cost_profile=_cost_profile(
            payload.get("cost_profile"),
            default=default.cost_profile if default else "normal",
            name=name,
        ),
        manual_only=_bool_setting(
            payload.get("manual_only") if "manual_only" in payload else None,
            default.manual_only if default else False,
        ),
        real_execution_enabled=_bool_setting(
            payload.get("real_execution_enabled"),
            default.real_execution_enabled if default else True,
        ),
    )


def _cost_profile(value: Any, *, default: CostProfile, name: str) -> CostProfile:
    if value is None:
        return default
    if not isinstance(value, str) or value.strip() not in {"normal", "high"}:
        raise AgentConfigError(
            f"backend {name!r} has invalid cost_profile {value!r}; expected normal or high"
        )
    return value.strip()  # type: ignore[return-value]


def _backend_role(value: Any, *, default: BackendRole | None, name: str) -> BackendRole:
    if value is None:
        if default is None:
            raise AgentConfigError(f"backend {name!r} requires role")
        return default
    if not isinstance(value, str) or value.strip() not in VALID_BACKEND_ROLES:
        raise AgentConfigError(
            f"backend {name!r} has invalid role {value!r}; expected build or ops"
        )
    return value.strip()  # type: ignore[return-value]


def _prompt_mode(value: Any, *, default: PromptMode | None, name: str) -> PromptMode:
    if value is None:
        if default is None:
            raise AgentConfigError(f"backend {name!r} requires prompt_mode")
        return default
    if not isinstance(value, str) or value.strip() not in VALID_PROMPT_MODES:
        raise AgentConfigError(
            f"backend {name!r} has invalid prompt_mode {value!r}; expected stdin, arg, or file"
        )
    return value.strip()  # type: ignore[return-value]


def _string_list(value: Any, *, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return default
    if not isinstance(value, list):
        return default
    entries = [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if not entries:
        return default if default else ()
    return tuple(entries)


def _bool_setting(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default
