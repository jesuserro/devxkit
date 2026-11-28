from pathlib import Path

import pytest

from devxkit.agent.backend_contract import CostSettings
from devxkit.agent.backends import (
    DEFAULT_BACKEND_DEFINITIONS,
    BackendRegistryError,
    command_preview,
    default_backends,
    get_backend,
    resolve_backends,
)
from devxkit.agent.config import AgentConfigError, load_agent_config


def test_default_backends_include_expected_names() -> None:
    backends = default_backends()
    assert set(backends) == {"codex", "cursor", "opencode", "big_pickle"}


def test_build_backends_enabled_by_default() -> None:
    backends = default_backends()
    assert backends["codex"].enabled is True
    assert backends["cursor"].enabled is True
    assert backends["opencode"].enabled is True
    assert backends["big_pickle"].enabled is False


def test_build_backends_have_build_role() -> None:
    backends = default_backends()
    assert backends["codex"].role == "build"
    assert backends["cursor"].role == "build"
    assert backends["opencode"].role == "build"


def test_big_pickle_is_ops_and_disallows_code_changes() -> None:
    backend = default_backends()["big_pickle"]
    assert backend.role == "ops"
    assert backend.allow_code_changes is False
    assert backend.allow_merge is False
    assert backend.prompt_file == "ops-prompt.md"


def test_cursor_declares_api_key_env_without_value() -> None:
    backend = default_backends()["cursor"]
    assert backend.api_key_env == "CURSOR_API_KEY"


def test_command_preview_joins_command_and_args() -> None:
    backend = default_backends()["codex"]
    assert command_preview(backend) == (
        "codex",
        "exec",
        "-s",
        "workspace-write",
        "--json",
    )


def test_get_backend_unknown_raises() -> None:
    with pytest.raises(BackendRegistryError, match="unknown backend"):
        get_backend(default_backends(), "missing")


def test_resolve_backends_applies_config_override_enabled_false(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.backends.codex]\nenabled = false\n",
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    merged = resolve_backends(config.backends)
    assert merged["codex"].enabled is False
    assert merged["cursor"].enabled is True


def test_load_agent_config_backend_override_command_args_prompt_mode(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.backends.cursor]\n"
        'command = "my-cursor"\n'
        'args = ["--print"]\n'
        'prompt_mode = "stdin"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    backend = resolve_backends(config.backends)["cursor"]
    assert backend.command == "my-cursor"
    assert backend.args == ("--print",)
    assert backend.prompt_mode == "stdin"


def test_load_agent_config_backend_override_api_key_env(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.backends.custom]\n"
        'role = "build"\n'
        'command = "custom-agent"\n'
        'prompt_mode = "stdin"\n'
        'api_key_env = "CUSTOM_AGENT_API_KEY"\n',
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    backend = resolve_backends(config.backends)["custom"]
    assert backend.api_key_env == "CUSTOM_AGENT_API_KEY"


def test_load_agent_config_invalid_backend_role_raises(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.backends.codex]\nrole = "deploy"\n',
        encoding="utf-8",
    )
    with pytest.raises(AgentConfigError, match="invalid role"):
        load_agent_config(tmp_path)


def test_load_agent_config_invalid_prompt_mode_raises(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.backends.codex]\nprompt_mode = "socket"\n',
        encoding="utf-8",
    )
    with pytest.raises(AgentConfigError, match="invalid prompt_mode"):
        load_agent_config(tmp_path)


def test_load_agent_config_run_settings(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.run]\n"
        'default_backend = "cursor"\n'
        'fallback_backends = ["opencode"]\n'
        "auto_switch = true\n"
        "timeout_seconds = 900\n",
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.run.default_backend == "cursor"
    assert config.run.fallback_backends == ("opencode",)
    assert config.run.auto_switch is True
    assert config.run.timeout_seconds == 900


def test_load_agent_config_cost_settings(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.cost]\n"
        "require_explicit_backend = false\n"
        "require_confirm_for_real_run = false\n"
        "require_confirmation_for_api_key_backends = true\n"
        "max_prompt_bytes = 200000\n"
        "warn_prompt_bytes = 100000\n"
        "allow_auto_switch = true\n",
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.cost == CostSettings(
        require_explicit_backend=False,
        require_confirm_for_real_run=False,
        require_confirmation_for_api_key_backends=True,
        max_prompt_bytes=200_000,
        warn_prompt_bytes=100_000,
        allow_auto_switch=True,
    )


def test_load_agent_config_cost_settings_keep_safe_defaults_for_invalid_values(
    tmp_path: Path,
) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.cost]\n"
        'require_explicit_backend = "no"\n'
        "max_prompt_bytes = -1\n"
        "warn_prompt_bytes = 0\n",
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    assert config.cost == CostSettings()


def test_cursor_backend_is_costly_manual_by_default() -> None:
    from devxkit.agent.backends import default_backends

    backend = default_backends()["cursor"]
    assert backend.cost_profile == "high"
    assert backend.manual_only is True
    assert backend.real_execution_enabled is False


def test_codex_backend_is_not_costly_manual_by_default() -> None:
    from devxkit.agent.backends import default_backends

    backend = default_backends()["codex"]
    assert backend.cost_profile == "normal"
    assert backend.manual_only is False
    assert backend.real_execution_enabled is True


def test_load_agent_config_backend_cost_metadata_override(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[devxkit.agent.backends.custom]\n"
        'role = "build"\n'
        'command = "custom-agent"\n'
        'prompt_mode = "stdin"\n'
        'cost_profile = "high"\n'
        "manual_only = true\n"
        "real_execution_enabled = false\n",
        encoding="utf-8",
    )
    config = load_agent_config(tmp_path)
    backend = resolve_backends(config.backends)["custom"]
    assert backend.cost_profile == "high"
    assert backend.manual_only is True
    assert backend.real_execution_enabled is False


def test_default_backend_definitions_match_registry() -> None:
    for name, backend in default_backends().items():
        assert backend.name == name
        assert backend == DEFAULT_BACKEND_DEFINITIONS[name]
