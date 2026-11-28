"""Default backend registry and config merge for external agent runners."""

from __future__ import annotations

from devxkit.agent.backend_contract import BackendConfig, BackendRole

DEFAULT_BACKEND_DEFINITIONS: dict[str, BackendConfig] = {
    "codex": BackendConfig(
        name="codex",
        enabled=True,
        role="build",
        command="codex",
        args=("exec", "-s", "workspace-write", "--json"),
        prompt_mode="stdin",
        prompt_file="builder-prompt.md",
        logs_dir="logs/codex",
    ),
    "cursor": BackendConfig(
        name="cursor",
        enabled=True,
        role="build",
        command="cursor-agent",
        args=("-p", "--output-format", "json"),
        prompt_mode="arg",
        prompt_file="builder-prompt.md",
        logs_dir="logs/cursor",
        api_key_env="CURSOR_API_KEY",
        cost_profile="high",
        manual_only=True,
        real_execution_enabled=False,
    ),
    "opencode": BackendConfig(
        name="opencode",
        enabled=True,
        role="build",
        command="opencode",
        args=("run", "--format", "json", "--print-logs", "--agent", "build"),
        prompt_mode="file",
        prompt_file="builder-prompt.md",
        logs_dir="logs/opencode",
    ),
    "big_pickle": BackendConfig(
        name="big_pickle",
        enabled=False,
        role="ops",
        command="opencode",
        args=(
            "run",
            "--format",
            "json",
            "--print-logs",
            "--agent",
            "ops",
            "--model",
            "opencode/big-pickle",
        ),
        prompt_mode="file",
        prompt_file="ops-prompt.md",
        logs_dir="logs/big-pickle",
        allow_code_changes=False,
        allow_merge=False,
    ),
}


class BackendRegistryError(RuntimeError):
    """Raised when a backend name cannot be resolved."""


def default_backends() -> dict[str, BackendConfig]:
    """Return a copy of the embedded default backend registry."""
    return dict(DEFAULT_BACKEND_DEFINITIONS)


def resolve_backends(
    overrides: dict[str, BackendConfig] | None = None,
) -> dict[str, BackendConfig]:
    """Merge config overrides onto embedded defaults."""
    merged = default_backends()
    if overrides:
        merged.update(overrides)
    return merged


def get_backend(backends: dict[str, BackendConfig], name: str) -> BackendConfig:
    """Look up a backend by name or raise."""
    normalized = name.strip()
    if normalized not in backends:
        known = ", ".join(sorted(backends))
        raise BackendRegistryError(f"unknown backend {name!r}; known backends: {known}")
    return backends[normalized]


def command_preview(backend: BackendConfig) -> tuple[str, ...]:
    """Build a human-readable command preview without invoking the backend."""
    return (backend.command, *backend.args)


def expected_prompt_file(role: BackendRole, backend: BackendConfig) -> str:
    """Return the prompt file name for a role/backend pair."""
    _ = role
    return backend.prompt_file
