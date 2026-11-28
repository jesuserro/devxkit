"""Contract types for external agent backend orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

BackendRole = Literal["build", "ops"]
PromptMode = Literal["stdin", "arg", "file"]
CostProfile = Literal["normal", "high"]

VALID_BACKEND_ROLES = frozenset({"build", "ops"})
VALID_PROMPT_MODES = frozenset({"stdin", "arg", "file"})


@dataclass(frozen=True, slots=True)
class BackendConfig:
    name: str
    enabled: bool
    role: BackendRole
    command: str
    args: tuple[str, ...]
    prompt_mode: PromptMode
    prompt_file: str
    logs_dir: str
    allow_code_changes: bool = True
    allow_merge: bool = False
    api_key_env: str | None = None
    cost_profile: CostProfile = "normal"
    manual_only: bool = False
    real_execution_enabled: bool = True


DEFAULT_TIMEOUT_SECONDS = 900
CURSOR_SMOKE_TEST_INPUT_TOKENS = 66_321
DEFAULT_WARN_PROMPT_BYTES = 60_000
DEFAULT_MAX_PROMPT_BYTES = 120_000
REAL_BUILD_BACKEND = "cursor"


@dataclass(frozen=True, slots=True)
class RunSettings:
    default_backend: str = "codex"
    fallback_backends: tuple[str, ...] = ("cursor",)
    auto_switch: bool = False
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class CostSettings:
    require_explicit_backend: bool = True
    require_confirm_for_real_run: bool = True
    require_confirmation_for_api_key_backends: bool = True
    max_prompt_bytes: int = DEFAULT_MAX_PROMPT_BYTES
    warn_prompt_bytes: int = DEFAULT_WARN_PROMPT_BYTES
    allow_auto_switch: bool = False


@dataclass(frozen=True, slots=True)
class RunPlan:
    issue_number: int
    backend: BackendConfig
    role: BackendRole
    root: Path
    run_dir: Path
    prompt_path: Path
    log_dir: Path
    command_preview: tuple[str, ...]
    current_branch: str
    target_branch: str
    preflight_ok: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    auto_switch: bool = False
    prompt_bytes: int | None = None
    api_key_env: str | None = None
    api_key_env_status: str | None = None
    confirmation_required: bool = True
    api_key_confirmation_required: bool = False
    costly_backend_opt_in_required: bool = False


@dataclass(frozen=True, slots=True)
class RunResult:
    plan: RunPlan
    command: tuple[str, ...]
    started_at: str
    ended_at: str
    duration_seconds: float
    exit_code: int
    pre_run_dirty: bool
    stdout_log: Path
    stderr_log: Path
    agent_run_json: Path
    final_message_path: Path | None = None
