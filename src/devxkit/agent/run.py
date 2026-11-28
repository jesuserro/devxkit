"""Build and execute external agent backend runs."""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from . import github
from .backend_contract import (
    CURSOR_SMOKE_TEST_INPUT_TOKENS,
    REAL_BUILD_BACKEND,
    BackendConfig,
    BackendRole,
    RunPlan,
    RunResult,
)
from .backends import BackendRegistryError, command_preview, get_backend, resolve_backends
from .config import AgentConfig, load_agent_config
from .metadata import MetadataError, read_metadata
from .usage import BackendUsage, parse_backend_usage_from_stdout

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]

PROMPT_ARG_PLACEHOLDER = "<prompt>"
DEFAULT_ARG_MAX_BYTES = 131_072
CURSOR_HEADLESS_PREFLIGHT_PROMPT = "Return exactly: OK_HEADLESS_TEST"
CURSOR_HEADLESS_PREFLIGHT_TIMEOUT_SECONDS = 30
SIGN_IN_MARKER = "Press any key to sign in"


def requires_costly_backend_opt_in(backend: BackendConfig) -> bool:
    """Return True when real execution needs explicit costly-backend opt-in."""
    return backend.manual_only and not backend.real_execution_enabled


class RunError(RuntimeError):
    """Raised when a backend run plan cannot be built or executed."""


@dataclass(frozen=True, slots=True)
class BackendPreflightResult:
    status: Literal["passed", "failed", "skipped"]
    message: str
    command: tuple[str, ...]
    exit_code: int | None = None
    duration_seconds: float | None = None
    detected_interactive_signin: bool = False


def build_run_plan(
    cwd: Path,
    issue_number: int,
    backend_name: str | None,
    *,
    role: BackendRole,
    config: AgentConfig | None = None,
    current_branch: str | None = None,
) -> RunPlan:
    """Build a backend run plan with preflight checks; does not execute the backend."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    backends = resolve_backends(effective.backends)
    warnings: list[str] = []
    blockers: list[str] = []
    selected_backend = _select_backend_name(
        backend_name,
        issue_number=issue_number,
        role=role,
        config=effective,
    )

    try:
        backend = get_backend(backends, selected_backend)
    except BackendRegistryError as error:
        raise RunError(str(error)) from error

    run_dir = root / effective.runs_dir / str(issue_number)
    prompt_path = run_dir / backend.prompt_file
    log_dir = run_dir / backend.logs_dir
    prompt_bytes = _prompt_size(prompt_path)
    api_key_env_status = _api_key_env_status(backend)
    api_key_confirmation_required = (
        backend.api_key_env is not None and effective.cost.require_confirmation_for_api_key_backends
    )
    confirmation_required = (
        effective.cost.require_confirm_for_real_run or api_key_confirmation_required
    )

    branch = current_branch if current_branch is not None else github.current_branch(root)
    target_branch = ""

    if effective.run.auto_switch and not effective.cost.allow_auto_switch:
        blockers.append("--backend auto is not enabled. Select a backend explicitly.")

    if not backend.enabled:
        blockers.append(f"backend {backend.name} is disabled")

    if backend.role != role:
        blockers.append(f"backend {backend.name} has role {backend.role}; expected {role}")

    try:
        metadata = read_metadata(run_dir)
    except MetadataError as error:
        blockers.append(str(error))
    else:
        if metadata.issue_number != issue_number:
            blockers.append("metadata issue_number does not match requested issue")
        target_branch = metadata.target_branch
        if branch != metadata.target_branch:
            blockers.append(f"current branch is {branch}; expected {metadata.target_branch}")

    if not prompt_path.is_file():
        blockers.append(f"prompt file not found: {prompt_path.relative_to(root)}")
    elif prompt_bytes is not None:
        if prompt_bytes >= effective.cost.warn_prompt_bytes:
            warnings.append(
                f"prompt is {_format_prompt_size(prompt_bytes)}; this may increase token usage"
            )
        if prompt_bytes > effective.cost.max_prompt_bytes:
            blockers.append(
                "prompt is "
                f"{_format_prompt_size(prompt_bytes)}; exceeds "
                f"max_prompt_bytes={effective.cost.max_prompt_bytes}"
            )

    if working_tree_dirty(root):
        warnings.append("working tree is dirty before backend execution")

    preflight_ok = not blockers
    costly_backend_opt_in_required = requires_costly_backend_opt_in(backend)

    return RunPlan(
        issue_number=issue_number,
        backend=backend,
        role=role,
        root=root,
        run_dir=run_dir,
        prompt_path=prompt_path,
        log_dir=log_dir,
        command_preview=command_preview(backend),
        current_branch=branch,
        target_branch=target_branch,
        preflight_ok=preflight_ok,
        blockers=tuple(blockers),
        warnings=tuple(warnings),
        timeout_seconds=effective.run.timeout_seconds,
        auto_switch=effective.run.auto_switch,
        prompt_bytes=prompt_bytes,
        api_key_env=backend.api_key_env,
        api_key_env_status=api_key_env_status,
        confirmation_required=confirmation_required,
        api_key_confirmation_required=api_key_confirmation_required,
        costly_backend_opt_in_required=costly_backend_opt_in_required,
    )


def execute_run(
    cwd: Path,
    issue_number: int,
    backend_name: str,
    *,
    role: BackendRole,
    config: AgentConfig | None = None,
    subprocess_runner: SubprocessRunner | None = None,
    confirmed: bool = False,
    allow_costly_backend: bool = False,
) -> RunResult:
    """Execute a real backend run after preflight checks."""
    if role != "build":
        raise RunError("real OPS backend execution is not implemented yet")
    if backend_name != REAL_BUILD_BACKEND:
        raise RunError(f"real execution is only implemented for {REAL_BUILD_BACKEND}")

    plan = build_run_plan(cwd, issue_number, backend_name, role=role, config=config)
    if plan.confirmation_required and not confirmed:
        raise RunError(_confirmation_error(plan))
    if not plan.preflight_ok:
        raise RunError("preflight blocked:\n" + "\n".join(f"- {item}" for item in plan.blockers))

    root = plan.root
    plan.log_dir.mkdir(parents=True, exist_ok=True)
    stdout_log = plan.log_dir / "stdout.log"
    stderr_log = plan.log_dir / "stderr.log"
    agent_run_json = plan.log_dir / "agent-run.json"
    pre_run_dirty = working_tree_dirty(root)

    if plan.costly_backend_opt_in_required and not allow_costly_backend:
        _write_blocked_costly_backend_run(
            plan=plan,
            pre_run_dirty=pre_run_dirty,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            agent_run_json=agent_run_json,
            confirmed=confirmed,
            allow_costly_backend=allow_costly_backend,
        )
        raise RunError(_costly_backend_block_message(plan))

    prompt_text = plan.prompt_path.read_text(encoding="utf-8")
    argv = build_execution_argv(plan.backend, prompt_text)
    _validate_prompt_transport(plan.backend, argv)

    runner = subprocess_runner or subprocess.run
    env = _backend_env(plan.backend)

    preflight_result = _run_cursor_preflight_or_block(
        plan=plan,
        runner=runner,
        env=env,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=agent_run_json,
        pre_run_dirty=pre_run_dirty,
        confirmed=confirmed,
    )

    started_at = _utc_now()
    start = time.monotonic()

    try:
        completed = runner(
            argv,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=plan.timeout_seconds,
            shell=False,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as error:
        ended_at = _utc_now()
        duration = time.monotonic() - start
        timed_out_stdout = _subprocess_output_text(error.stdout)
        timed_out_stderr = _subprocess_output_text(error.stderr)
        stdout_log.write_text(timed_out_stdout, encoding="utf-8")
        stderr_log.write_text(
            timed_out_stderr + f"\nbackend timed out after {plan.timeout_seconds}s\n",
            encoding="utf-8",
        )
        _write_agent_run_json(
            plan=plan,
            command=display_command(plan.backend),
            started_at=started_at,
            ended_at=ended_at,
            duration_seconds=duration,
            exit_code=124,
            pre_run_dirty=pre_run_dirty,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            agent_run_json=agent_run_json,
            confirmed=confirmed,
            headless_preflight=preflight_result,
            usage=parse_backend_usage_from_stdout(timed_out_stdout),
        )
        raise RunError(f"backend timed out after {plan.timeout_seconds}s") from error

    ended_at = _utc_now()
    duration = time.monotonic() - start
    stdout_log.write_text(completed.stdout or "", encoding="utf-8")
    stderr_log.write_text(completed.stderr or "", encoding="utf-8")
    final_message_path = _maybe_write_final_message(plan.log_dir, completed.stdout or "")
    usage = parse_backend_usage_from_stdout(completed.stdout or "")

    result = RunResult(
        plan=plan,
        command=tuple(argv),
        started_at=started_at,
        ended_at=ended_at,
        duration_seconds=duration,
        exit_code=completed.returncode,
        pre_run_dirty=pre_run_dirty,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=_write_agent_run_json(
            plan=plan,
            command=display_command(plan.backend),
            started_at=started_at,
            ended_at=ended_at,
            duration_seconds=duration,
            exit_code=completed.returncode,
            pre_run_dirty=pre_run_dirty,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            agent_run_json=agent_run_json,
            final_message_path=final_message_path,
            confirmed=confirmed,
            headless_preflight=preflight_result,
            usage=usage,
        ),
        final_message_path=final_message_path,
    )

    if completed.returncode != 0:
        hint = _failure_hint(completed.stdout or "", completed.stderr or "")
        message = (
            f"backend {plan.backend.name} exited with code {completed.returncode}; "
            f"see {stderr_log.relative_to(root)}"
        )
        if hint:
            message = f"{message}\n{hint}"
        raise RunError(message)

    return result


def run_cursor_headless_preflight(
    backend: BackendConfig,
    *,
    timeout_seconds: int = CURSOR_HEADLESS_PREFLIGHT_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
    subprocess_runner: SubprocessRunner | None = None,
) -> BackendPreflightResult:
    """Run Cursor's non-interactive smoke check before the issue prompt."""
    command = (*command_preview(backend), CURSOR_HEADLESS_PREFLIGHT_PROMPT)
    runner = subprocess_runner or subprocess.run
    start = time.monotonic()
    try:
        completed = runner(
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            check=False,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as error:
        duration = time.monotonic() - start
        combined = f"{error.stdout or ''}\n{error.stderr or ''}"
        return BackendPreflightResult(
            status="failed",
            message="cursor-agent did not pass the headless smoke test.",
            command=command,
            exit_code=124,
            duration_seconds=duration,
            detected_interactive_signin=SIGN_IN_MARKER in combined,
        )

    duration = time.monotonic() - start
    combined = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    detected_interactive_signin = SIGN_IN_MARKER in combined
    if completed.returncode == 0:
        return BackendPreflightResult(
            status="passed",
            message="cursor-agent headless smoke test passed.",
            command=command,
            exit_code=completed.returncode,
            duration_seconds=duration,
            detected_interactive_signin=detected_interactive_signin,
        )
    return BackendPreflightResult(
        status="failed",
        message="cursor-agent did not pass the headless smoke test.",
        command=command,
        exit_code=completed.returncode,
        duration_seconds=duration,
        detected_interactive_signin=detected_interactive_signin,
    )


def _run_cursor_preflight_or_block(
    *,
    plan: RunPlan,
    runner: SubprocessRunner,
    env: dict[str, str],
    stdout_log: Path,
    stderr_log: Path,
    agent_run_json: Path,
    pre_run_dirty: bool,
    confirmed: bool,
) -> BackendPreflightResult:
    command = (*command_preview(plan.backend), CURSOR_HEADLESS_PREFLIGHT_PROMPT)
    if plan.api_key_env and not os.environ.get(plan.api_key_env):
        result = BackendPreflightResult(
            status="failed",
            message=f"{plan.api_key_env} is not configured.",
            command=command,
        )
        _write_blocked_preflight_run(
            plan=plan,
            preflight=result,
            pre_run_dirty=pre_run_dirty,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            agent_run_json=agent_run_json,
            confirmed=confirmed,
            stderr_text=_cursor_api_key_block_message(plan.api_key_env),
        )
        raise RunError(_cursor_api_key_block_message(plan.api_key_env))

    result = run_cursor_headless_preflight(
        plan.backend,
        env=env,
        subprocess_runner=runner,
    )
    if result.status == "passed":
        return result

    message = _cursor_preflight_failed_message(result.detected_interactive_signin)
    _write_blocked_preflight_run(
        plan=plan,
        preflight=result,
        pre_run_dirty=pre_run_dirty,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=agent_run_json,
        confirmed=confirmed,
        stderr_text=message,
    )
    raise RunError(message)


def _write_blocked_preflight_run(
    *,
    plan: RunPlan,
    preflight: BackendPreflightResult,
    pre_run_dirty: bool,
    stdout_log: Path,
    stderr_log: Path,
    agent_run_json: Path,
    confirmed: bool,
    stderr_text: str,
) -> None:
    now = _utc_now()
    stdout_log.write_text("", encoding="utf-8")
    stderr_log.write_text(stderr_text + "\n", encoding="utf-8")
    _write_agent_run_json(
        plan=plan,
        command=display_command(plan.backend),
        started_at=now,
        ended_at=now,
        duration_seconds=0.0,
        exit_code=preflight.exit_code if preflight.exit_code is not None else 1,
        pre_run_dirty=pre_run_dirty,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=agent_run_json,
        confirmed=confirmed,
        status="blocked",
        blocker="cursor_headless_preflight",
        backend_executed=False,
        headless_preflight=preflight,
    )


def _costly_backend_block_message(plan: RunPlan) -> str:
    command = (
        f"devxkit agent run {plan.issue_number} --backend {plan.backend.name} "
        "--confirm --allow-costly-backend"
    )
    return "\n".join(
        [
            "Cursor backend real execution is marked as costly/manual.",
            "",
            f"A previous local smoke test observed ~{CURSOR_SMOKE_TEST_INPUT_TOKENS // 1000}k "
            "input tokens in this environment.",
            "Real execution is disabled by default.",
            "",
            "Re-run only if you explicitly accept this cost risk:",
            f"  {command}",
        ]
    )


def _write_blocked_costly_backend_run(
    *,
    plan: RunPlan,
    pre_run_dirty: bool,
    stdout_log: Path,
    stderr_log: Path,
    agent_run_json: Path,
    confirmed: bool,
    allow_costly_backend: bool,
) -> None:
    message = _costly_backend_block_message(plan)
    now = _utc_now()
    stdout_log.write_text("", encoding="utf-8")
    stderr_log.write_text(message + "\n", encoding="utf-8")
    _write_agent_run_json(
        plan=plan,
        command=display_command(plan.backend),
        started_at=now,
        ended_at=now,
        duration_seconds=0.0,
        exit_code=1,
        pre_run_dirty=pre_run_dirty,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        agent_run_json=agent_run_json,
        confirmed=confirmed,
        status="blocked",
        blocker="costly_backend_opt_in_required",
        backend_executed=False,
        allow_costly_backend=allow_costly_backend,
    )


def _backend_env(backend: BackendConfig) -> dict[str, str]:
    env = os.environ.copy()
    if backend.command == "cursor-agent":
        env.setdefault("TERM", "xterm-256color")
        env.pop("NO_COLOR", None)
        env.pop("FORCE_COLOR", None)
    return env


def _failure_hint(stdout: str, stderr: str) -> str | None:
    combined = f"{stdout}\n{stderr}"
    if SIGN_IN_MARKER in combined:
        return (
            "cursor-agent appears to require interactive sign-in; "
            "run `cursor-agent login` or set CURSOR_API_KEY before retrying"
        )
    return None


def _cursor_api_key_block_message(api_key_env: str) -> str:
    return "\n".join(
        [
            "Cursor backend headless preflight failed.",
            "",
            f"{api_key_env} is not configured.",
            "cursor-agent headless execution requires an API key in this environment.",
            "",
            "No backend was executed.",
        ]
    )


def _cursor_preflight_failed_message(detected_interactive_signin: bool) -> str:
    lines = [
        "Cursor backend headless preflight failed.",
        "",
        "cursor-agent did not pass the headless smoke test.",
    ]
    if detected_interactive_signin:
        lines.append("It may require interactive sign-in.")
    lines.extend(["", "No issue prompt was executed."])
    return "\n".join(lines)


def build_execution_argv(backend: BackendConfig, prompt_text: str) -> list[str]:
    """Build the argv passed to the backend subprocess."""
    if backend.prompt_mode == "arg":
        return [backend.command, *backend.args, prompt_text]
    if backend.prompt_mode == "stdin":
        return [backend.command, *backend.args]
    if backend.prompt_mode == "file":
        return [backend.command, *backend.args, "--file", backend.prompt_file]
    raise RunError(f"unsupported prompt_mode for execution: {backend.prompt_mode}")


def display_command(backend: BackendConfig) -> tuple[str, ...]:
    """Return a redacted command preview for logs and JSON metadata."""
    if backend.prompt_mode == "arg":
        return (backend.command, *backend.args, PROMPT_ARG_PLACEHOLDER)
    return command_preview(backend)


def working_tree_dirty(root: Path) -> bool:
    completed = github._run(["git", "status", "--porcelain"], cwd=root)
    return bool(completed.stdout.strip())


def _select_backend_name(
    backend_name: str | None,
    *,
    issue_number: int,
    role: BackendRole,
    config: AgentConfig,
) -> str:
    selected = backend_name.strip() if isinstance(backend_name, str) else ""
    if not selected:
        if config.cost.require_explicit_backend:
            raise RunError(_explicit_backend_error(issue_number, role))
        selected = config.run.default_backend
    if selected == "auto":
        raise RunError("--backend auto is not enabled. Select a backend explicitly.")
    return selected


def _explicit_backend_error(issue_number: int, role: BackendRole) -> str:
    if role == "ops":
        example = f"  devxkit agent ops run {issue_number} --backend big_pickle --dry-run"
    else:
        example = (
            f"  devxkit agent run {issue_number} --backend codex --dry-run\n"
            f"  devxkit agent run {issue_number} --backend cursor --dry-run"
        )
    return f"Backend must be selected explicitly.\nUse:\n{example}"


def _prompt_size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def _format_prompt_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} bytes"
    size_kb = round(size_bytes / 1024)
    return f"{size_kb} KB"


def _api_key_env_status(backend: BackendConfig) -> str | None:
    if backend.api_key_env is None:
        return None
    suffix = "SET" if os.environ.get(backend.api_key_env) else "NOT_SET"
    return f"{backend.api_key_env}_{suffix}"


def _confirmation_error(plan: RunPlan) -> str:
    command = (
        f"devxkit agent ops run {plan.issue_number} --backend {plan.backend.name} --confirm"
        if plan.role == "ops"
        else f"devxkit agent run {plan.issue_number} --backend {plan.backend.name} --confirm"
    )
    lines = [
        "Real backend execution requires explicit confirmation.",
        "",
        "Re-run with:",
        f"  {command}",
    ]
    if plan.api_key_confirmation_required:
        lines.extend(
            [
                "",
                "This backend may use API-key-backed credits if configured.",
            ]
        )
    return "\n".join(lines)


def render_run_plan(plan: RunPlan, *, dry_run: bool) -> str:
    """Render a human-readable backend run plan."""
    root = plan.root
    real_execution = not dry_run
    prompt_size = (
        _format_prompt_size(plan.prompt_bytes) if plan.prompt_bytes is not None else "unknown"
    )
    lines = [
        "Backend execution plan",
        "",
        f"Issue: {plan.issue_number}",
        f"Backend: {plan.backend.name}",
        f"Role: {plan.role}",
        f"Cost profile: {plan.backend.cost_profile}",
        f"Manual/costly backend: {'yes' if plan.backend.manual_only else 'no'}",
        "Real execution enabled by default: "
        + ("yes" if plan.backend.real_execution_enabled else "no"),
        f"Real execution: {'yes' if real_execution else 'no'}",
        f"Dry-run: {'yes' if dry_run else 'no'}",
        f"Enabled: {'yes' if plan.backend.enabled else 'no'}",
        f"Command: {' '.join(plan.command_preview)}",
        f"Prompt: {plan.prompt_path.relative_to(root)}",
        f"Prompt size: {prompt_size}",
        f"Timeout: {plan.timeout_seconds}s",
        f"Auto-switch: {'enabled' if plan.auto_switch else 'disabled'}",
        f"Confirmation required: {'yes' if plan.confirmation_required else 'no'}",
        "Costly backend opt-in required: "
        + ("yes" if plan.costly_backend_opt_in_required else "no"),
        f"Logs: {plan.log_dir.relative_to(root)}",
        f"Current branch: {plan.current_branch}",
    ]
    if plan.api_key_env is None:
        lines.append("Uses API key: no")
    else:
        lines.append(f"Uses API key: yes, if {plan.api_key_env} is configured")
        if plan.api_key_env_status is not None:
            lines.append(f"API key env: {plan.api_key_env_status}")
    if plan.backend.name == REAL_BUILD_BACKEND:
        lines.append(
            "Headless preflight: "
            + ("skipped in dry-run" if dry_run else "required before issue prompt")
        )
    if plan.target_branch:
        lines.append(f"Target branch: {plan.target_branch}")
    lines.append("")
    if plan.preflight_ok:
        lines.append("Preflight: OK")
    else:
        lines.append("Preflight: BLOCKED")
        lines.append("Blockers:")
        for blocker in plan.blockers:
            lines.append(f"- {blocker}")
    if plan.warnings:
        lines.append("")
        lines.append("Warnings:")
        for warning in plan.warnings:
            lines.append(f"- {warning}")
    lines.append("")
    if dry_run:
        lines.append("No backend was executed.")
    return "\n".join(lines) + "\n"


def render_run_result(result: RunResult) -> str:
    """Render a human-readable backend run summary."""
    root = result.plan.root
    lines = [
        "Backend run complete",
        "",
        f"Issue: {result.plan.issue_number}",
        f"Backend: {result.plan.backend.name}",
        f"Exit code: {result.exit_code}",
        f"Duration: {result.duration_seconds:.1f}s",
        f"Logs: {result.plan.log_dir.relative_to(root)}",
    ]
    if result.pre_run_dirty:
        lines.append("Pre-run working tree: dirty")
    if result.final_message_path is not None:
        lines.append(f"Final message: {result.final_message_path.relative_to(root)}")
    lines.extend(
        [
            "",
            "Next command:",
            f"devxkit agent validate {result.plan.issue_number}",
        ]
    )
    return "\n".join(lines) + "\n"


def _validate_prompt_transport(
    backend: BackendConfig,
    argv: list[str],
) -> None:
    if backend.prompt_mode != "arg":
        return
    encoded_len = sum(len(part.encode("utf-8")) for part in argv)
    try:
        arg_max = os.sysconf("SC_ARG_MAX")
    except (AttributeError, ValueError, OSError):
        arg_max = DEFAULT_ARG_MAX_BYTES
    if encoded_len > arg_max:
        raise RunError(
            f"prompt is too large for {backend.command} argument transport "
            f"({encoded_len} bytes > {arg_max} byte limit)"
        )


def _write_agent_run_json(
    *,
    plan: RunPlan,
    command: tuple[str, ...],
    started_at: str,
    ended_at: str,
    duration_seconds: float,
    exit_code: int,
    pre_run_dirty: bool,
    stdout_log: Path,
    stderr_log: Path,
    agent_run_json: Path,
    final_message_path: Path | None = None,
    confirmed: bool = False,
    status: str | None = None,
    blocker: str | None = None,
    backend_executed: bool = True,
    headless_preflight: BackendPreflightResult | None = None,
    allow_costly_backend: bool | None = None,
    usage: BackendUsage | None = None,
) -> Path:
    root = plan.root
    payload = {
        "issue_number": plan.issue_number,
        "backend": plan.backend.name,
        "role": plan.role,
        "command": list(command),
        "prompt_path": str(plan.prompt_path.relative_to(root)),
        "prompt_bytes": plan.prompt_bytes,
        "timeout_seconds": plan.timeout_seconds,
        "confirmed": confirmed,
        "auto_switch": plan.auto_switch,
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_seconds": round(duration_seconds, 3),
        "exit_code": exit_code,
        "backend_executed": backend_executed,
        "pre_run_dirty": pre_run_dirty,
        "cost_profile": plan.backend.cost_profile,
        "manual_only": plan.backend.manual_only,
        "logs": {
            "stdout": str(stdout_log.relative_to(root)),
            "stderr": str(stderr_log.relative_to(root)),
        },
    }
    if status is not None:
        payload["status"] = status
    if blocker is not None:
        payload["blocker"] = blocker
    if allow_costly_backend is not None:
        payload["allow_costly_backend"] = allow_costly_backend
    if plan.api_key_env is not None:
        payload["api_key_env"] = plan.api_key_env_status
    if headless_preflight is not None:
        payload["headless_preflight"] = {
            "status": headless_preflight.status,
            "command": list(headless_preflight.command),
            "exit_code": headless_preflight.exit_code,
            "duration_seconds": (
                round(headless_preflight.duration_seconds, 3)
                if headless_preflight.duration_seconds is not None
                else None
            ),
            "detected_interactive_signin": headless_preflight.detected_interactive_signin,
        }
    if final_message_path is not None:
        payload["final_message"] = str(final_message_path.relative_to(root))
    if usage is not None:
        usage_payload = usage.to_json_dict()
        if usage_payload:
            payload["usage"] = usage_payload
    agent_run_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return agent_run_json


def _maybe_write_final_message(log_dir: Path, stdout: str) -> Path | None:
    stripped = stdout.strip()
    if not stripped:
        return None
    path = log_dir / "final-message.txt"
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        path.write_text(stripped + "\n", encoding="utf-8")
        return path
    if isinstance(payload, dict):
        for key in ("result", "message", "content", "text"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                path.write_text(value.strip() + "\n", encoding="utf-8")
                return path
    path.write_text(stripped + "\n", encoding="utf-8")
    return path


def _subprocess_output_text(value: str | bytes | None) -> str:
    """Normalize TimeoutExpired stdout/stderr to text (text=True still types as bytes|str)."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
