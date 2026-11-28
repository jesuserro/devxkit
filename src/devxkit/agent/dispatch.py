"""Create and consume auditable one-shot execution-adapter dispatch requests."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from . import github
from .backends import BackendRegistryError, get_backend, resolve_backends
from .codex_dil_policy import assert_no_dangerous_bypass, build_herdr_codex_start_argv
from .codex_lifecycle import (
    CodexLifecycleError,
    classify_codex_interruption,
    read_codex_lifecycle,
)
from .config import AgentConfig, load_agent_config
from .delivery_pack import select_canonical_delivery_packs
from .execution_contract import (
    CONTINUATION_SCHEMA_VERSION,
    LIFECYCLE_SCHEMA_VERSION,
    RECONCILIATION_RESULT_RECONCILED,
    RECONCILIATION_SCHEMA_VERSION,
    ContinuationPlan,
    DispatchPlan,
    DispatchRecord,
    DispatchState,
    ExecutionAdapterConfig,
    ReconciliationPlan,
)
from .metadata import MetadataError, read_metadata

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
CodexLifecycleReader = Callable[[str], Mapping[str, Any]]

HERDR_ADAPTER = ExecutionAdapterConfig(
    name="herdr",
    command="herdr",
    supported_backends=("codex", "cursor"),
)
DEFAULT_TIMEOUT_SECONDS = 900
_VALID_STATES = frozenset(
    {
        "pending",
        "consuming",
        "pane_created",
        "agent_started",
        "prompt_submitted",
        "completed",
        "failed",
        "uncertain",
        "completed_by_durable_evidence",
    }
)
_RECONCILE_ELIGIBLE_STATES = frozenset({"uncertain", "completed", "completed_by_durable_evidence"})
_RECONCILE_UNSAFE_STATES = frozenset(
    {
        "pending",
        "consuming",
        "pane_created",
        "agent_started",
        "prompt_submitted",
    }
)
_CONTINUE_ACTIVE_STATES = frozenset(
    {
        "pending",
        "consuming",
        "pane_created",
        "agent_started",
        "prompt_submitted",
    }
)
_CONTINUE_ELIGIBLE_STATES = frozenset({"uncertain", "completed"})
_CONTINUE_DELIVERED_STATES = frozenset({"completed_by_durable_evidence"})


class DispatchError(RuntimeError):
    """Raised when a dispatch request cannot be planned, created, or consumed safely."""


def get_execution_adapter(name: str) -> ExecutionAdapterConfig:
    """Resolve a neutral execution adapter without consulting backend configuration."""
    normalized = name.strip()
    if normalized != HERDR_ADAPTER.name:
        raise DispatchError(f"unknown execution adapter {name!r}; known adapters: herdr")
    return HERDR_ADAPTER


def build_dispatch_plan(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str,
    backend_name: str,
    target_agent: str | None = None,
    config: AgentConfig | None = None,
) -> DispatchPlan:
    """Validate exact dispatch identity without writing a request or invoking Herdr."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    adapter = get_execution_adapter(adapter_name)
    blockers: list[str] = []
    run_dir = root / effective.runs_dir / str(issue_number)
    request_path = run_dir / "dispatch" / adapter.name / "request.json"
    prompt_path = run_dir / "builder-prompt.md"
    prompt_sha256 = _sha256_file(prompt_path) if prompt_path.is_file() else ""
    branch = github.current_branch(root)
    head = _git_head(root)
    expected_branch = ""
    normalized_target = _normalize_target_agent(target_agent)

    if _working_tree_dirty(root):
        blockers.append("working tree is dirty; HEAD does not identify the exact workspace state")

    try:
        backend = get_backend(resolve_backends(effective.backends), backend_name)
    except BackendRegistryError as error:
        blockers.append(str(error))
    else:
        if not backend.enabled:
            blockers.append(f"backend {backend.name} is disabled")
        if backend.role != "build":
            blockers.append(f"backend {backend.name} has role {backend.role}; expected build")

    if backend_name not in adapter.supported_backends:
        supported = ", ".join(adapter.supported_backends)
        blockers.append(
            f"adapter {adapter.name} does not support backend {backend_name}; "
            f"supported: {supported}"
        )

    try:
        metadata = read_metadata(run_dir)
    except MetadataError as error:
        blockers.append(str(error))
    else:
        expected_branch = metadata.target_branch
        if metadata.issue_number != issue_number:
            blockers.append("metadata issue_number does not match requested issue")
        if branch != expected_branch:
            blockers.append(f"current branch is {branch}; expected {expected_branch}")

    if not prompt_path.is_file():
        blockers.append(f"prompt file not found: {prompt_path.relative_to(root)}")
    elif not prompt_path.read_text(encoding="utf-8").strip():
        blockers.append(f"prompt file is empty: {prompt_path.relative_to(root)}")

    return DispatchPlan(
        issue_number=issue_number,
        adapter=adapter,
        backend_name=backend_name,
        workspace=root.resolve(),
        run_dir=run_dir,
        request_path=request_path,
        prompt_path=prompt_path.resolve(),
        prompt_sha256=prompt_sha256,
        expected_branch=expected_branch,
        expected_head=head,
        preflight_ok=not blockers,
        blockers=tuple(blockers),
        target_agent=normalized_target,
    )


def create_dispatch_request(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str,
    backend_name: str,
    target_agent: str | None = None,
    config: AgentConfig | None = None,
) -> DispatchRecord:
    """Create or refresh a still-pending one-shot dispatch request."""
    plan = build_dispatch_plan(
        cwd,
        issue_number,
        adapter_name=adapter_name,
        backend_name=backend_name,
        target_agent=target_agent,
        config=config,
    )
    if not plan.preflight_ok:
        raise DispatchError("dispatch preflight blocked:\n" + _bullet_list(plan.blockers))

    now = _utc_now()
    request_id = str(uuid4())
    created_at = now
    events: list[dict[str, Any]] = []
    if plan.request_path.is_file():
        existing = _read_record(plan.request_path)
        if existing.state != "pending":
            raise DispatchError(
                f"dispatch request is {existing.state}; consumed requests cannot be replaced"
            )
        request_id = existing.request_id
        created_at = existing.created_at
        events.extend(existing.events)
        _ensure_same_identity(existing, plan)

    events.append(_event("pending", "dispatch request created or refreshed", at=now))
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "issue_number": issue_number,
        "adapter": plan.adapter.name,
        "backend": plan.backend_name,
        "workspace": str(plan.workspace),
        "expected_branch": plan.expected_branch,
        "expected_head": plan.expected_head,
        "prompt_path": str(plan.prompt_path),
        "prompt_sha256": plan.prompt_sha256,
        "target_agent": plan.target_agent,
        "state": "pending",
        "created_at": created_at,
        "updated_at": now,
        "events": events,
        "caller": {},
        "result": {},
    }
    payload["lifecycle"] = _lifecycle_from_payload(payload, legacy_derived=False)
    _write_payload(plan.request_path, payload)
    return _record_from_payload(plan.request_path, payload)


def read_dispatch_record(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    config: AgentConfig | None = None,
) -> DispatchRecord:
    """Read a persisted dispatch record without changing it."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    path = (
        root / effective.runs_dir / str(issue_number) / "dispatch" / adapter_name / "request.json"
    )
    return _read_record(path)


def consume_dispatch(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    env: Mapping[str, str] | None = None,
    command_runner: CommandRunner | None = None,
    codex_lifecycle_reader: CodexLifecycleReader | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> DispatchRecord:
    """Consume a pending request once from a verified Herdr caller context."""
    adapter = get_execution_adapter(adapter_name)
    caller = _herdr_caller(env if env is not None else os.environ)
    root = github.git_root(cwd)
    record = read_dispatch_record(root, issue_number, adapter_name=adapter.name)
    _validate_consumption_identity(root, record, adapter=adapter)
    if record.state != "pending":
        if record.state in {"completed", "completed_by_durable_evidence"}:
            raise DispatchError(
                "dispatch request already completed; refusing duplicate consumption"
            )
        raise DispatchError(
            f"dispatch request is {record.state}; inspect lifecycle metadata before retrying"
        )

    runner = command_runner or subprocess.run
    payload = _payload_from_record(record)
    payload["caller"] = caller
    _transition(record.request_path, payload, "consuming", "Herdr consumer claimed request")

    if record.target_agent:
        agent_name = record.target_agent
    elif record.parent_request_id:
        # Continuations must not collide with parent or sibling continuation workers.
        agent_name = _continuation_agent_name(issue_number, record.backend_name, record.request_id)
    else:
        agent_name = f"dil-{issue_number}"
    pane_id = ""
    try:
        if record.target_agent:
            _run_herdr(
                runner,
                [adapter.command, "agent", "get", agent_name],
                cwd=record.workspace,
            )
            payload["result"] = {
                "agent_name": agent_name,
                "target_mode": "explicit",
                "target_agent": agent_name,
            }
            _transition(
                record.request_path,
                payload,
                "agent_started",
                f"using explicit target agent {agent_name}; no focused-pane fallback",
            )
        else:
            split = _run_herdr(
                runner,
                [
                    adapter.command,
                    "pane",
                    "split",
                    "--current",
                    "--direction",
                    "right",
                    "--cwd",
                    str(record.workspace),
                    "--no-focus",
                ],
                cwd=record.workspace,
            )
            pane_id = _required_nested_string(split, "result", "pane", "pane_id")
            payload["result"] = {
                "pane_id": pane_id,
                "agent_name": agent_name,
                "target_mode": "created",
            }
            _transition(record.request_path, payload, "pane_created", "sibling pane created")

            start_argv = _herdr_agent_start_argv(
                adapter.command,
                agent_name=agent_name,
                backend_name=record.backend_name,
                pane_id=pane_id,
            )
            _run_herdr(runner, start_argv, cwd=record.workspace)
            _transition(record.request_path, payload, "agent_started", "backend agent started")

        prompt_text = record.prompt_path.read_text(encoding="utf-8")
        _transition(
            record.request_path,
            payload,
            "prompt_submitted",
            "prompt submission attempted; do not retry blindly",
        )
        prompt_result = _run_herdr(
            runner,
            [
                adapter.command,
                "agent",
                "prompt",
                agent_name,
                prompt_text,
                "--wait",
                "--timeout",
                str(timeout_seconds * 1000),
            ],
            cwd=record.workspace,
        )
    except _HerdrCommandError as error:
        error_kind = _herdr_error_kind(error.stderr, error.stdout)
        payload["result"] = {
            **cast(dict[str, Any], payload.get("result", {})),
            "error_kind": error_kind,
            "exit_code": error.returncode,
            "retry_allowed": False,
        }
        _transition(
            record.request_path,
            payload,
            "uncertain",
            "Herdr command outcome is uncertain; inspect before any retry",
        )
        fallback = _maybe_classify_codex_fallback(
            root,
            issue_number,
            record=record,
            payload=payload,
            adapter=adapter,
            agent_name=agent_name,
            runner=runner,
            evidence_payloads=_json_payloads(error.stdout, error.stderr),
            codex_lifecycle_reader=codex_lifecycle_reader,
            allow_agent_lookup=True,
        )
        if fallback is not None:
            return fallback
        raise DispatchError(
            f"Herdr dispatch outcome is uncertain ({error_kind}); inspect {record.request_path}"
        ) from None
    except (OSError, subprocess.SubprocessError) as error:
        payload["result"] = {
            **cast(dict[str, Any], payload.get("result", {})),
            "error_kind": "herdr_process_error",
            "retry_allowed": False,
        }
        _transition(
            record.request_path,
            payload,
            "uncertain",
            "Herdr process outcome is uncertain; inspect before any retry",
        )
        raise DispatchError(
            f"Herdr dispatch outcome is uncertain ({type(error).__name__}); "
            f"inspect {record.request_path}"
        ) from None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        payload["result"] = {
            **cast(dict[str, Any], payload.get("result", {})),
            "error_kind": "invalid_herdr_response",
            "retry_allowed": False,
        }
        _transition(
            record.request_path,
            payload,
            "uncertain",
            "Herdr response could not be verified; inspect before any retry",
        )
        raise DispatchError(
            f"Herdr dispatch outcome is uncertain (invalid response): {error}"
        ) from None

    settled_state = _find_state(prompt_result)
    if settled_state not in {"idle", "done", "blocked"}:
        payload["result"] = {
            **cast(dict[str, Any], payload.get("result", {})),
            "error_kind": "unverified_settled_state",
            "settled_state": settled_state or "unknown",
            "retry_allowed": False,
        }
        _transition(
            record.request_path,
            payload,
            "uncertain",
            "Herdr did not report a verified settled state; inspect before any retry",
        )
        fallback = _maybe_classify_codex_fallback(
            root,
            issue_number,
            record=record,
            payload=payload,
            adapter=adapter,
            agent_name=agent_name,
            runner=runner,
            evidence_payloads=[prompt_result],
            codex_lifecycle_reader=codex_lifecycle_reader,
            allow_agent_lookup=True,
        )
        if fallback is not None:
            return fallback
        raise DispatchError(
            "Herdr dispatch outcome is uncertain (unverified settled state); "
            f"inspect {record.request_path}"
        )
    payload["result"] = {
        **cast(dict[str, Any], payload.get("result", {})),
        "pane_id": pane_id or cast(dict[str, Any], payload.get("result", {})).get("pane_id", ""),
        "agent_name": agent_name,
        "settled_state": settled_state,
        "retry_allowed": False,
    }
    if record.backend_name == "codex":
        fallback = _maybe_classify_codex_fallback(
            root,
            issue_number,
            record=record,
            payload=payload,
            adapter=adapter,
            agent_name=agent_name,
            runner=runner,
            evidence_payloads=[prompt_result],
            codex_lifecycle_reader=codex_lifecycle_reader,
        )
        if fallback is not None:
            return fallback
    _transition(
        record.request_path,
        payload,
        "completed",
        "Herdr reported a settled lifecycle state",
    )
    return _record_from_payload(record.request_path, payload)


def list_dispatch_records(
    cwd: Path,
    *,
    adapter_name: str = "herdr",
    config: AgentConfig | None = None,
) -> tuple[DispatchRecord, ...]:
    """List persisted dispatch records for the adapter under the runs directory."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    runs_root = root / effective.runs_dir
    if not runs_root.is_dir():
        return ()
    records: list[DispatchRecord] = []
    for request_path in sorted(runs_root.glob(f"*/dispatch/{adapter_name}/request.json")):
        try:
            records.append(_read_record(request_path))
        except DispatchError:
            continue
    return tuple(records)


def render_dispatch_status(records: tuple[DispatchRecord, ...] | list[DispatchRecord]) -> str:
    """Render a read-only status table for dispatch/bridge audit."""
    if not records:
        return "No dispatch requests found.\n"
    lines = [
        "Dispatch status (read-only)",
        "",
        f"{'ISSUE':<8} {'TRANSPORT':<16} {'WORKER':<10} {'DELIVERY':<24} "
        f"{'BACKEND':<10} {'INTERRUPTION':<18} {'FALLBACK':<10} {'TARGET':<20} REQUEST",
    ]
    for record in records:
        target = record.target_agent or "(created dil-*)"
        transport = str(record.lifecycle["transport"]["state"])
        worker = str(record.lifecycle["worker"]["state"])
        delivery = str(record.lifecycle["delivery"]["state"])
        interruption = str(record.interruption.get("classification", "-"))
        fallback = "automatic" if record.continuation.get("automatic_fallback") is True else "-"
        lines.append(
            f"#{record.issue_number:<7} {transport:<16} {worker:<10} {delivery:<24} "
            f"{record.backend_name:<10} {interruption:<18} {fallback:<10} "
            f"{target:<20} {record.request_path}"
        )
    return "\n".join(lines) + "\n"


def build_continuation_plan(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    backend_name: str,
    reason: str,
    target_agent: str | None = None,
    config: AgentConfig | None = None,
) -> ContinuationPlan:
    """Plan an explicit Director-selected continuation without mutating state."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    adapter = get_execution_adapter(adapter_name)
    normalized_reason = _normalize_continuation_reason(reason)
    normalized_target = _normalize_target_agent(target_agent)
    run_dir = root / effective.runs_dir / str(issue_number)
    request_path = run_dir / "dispatch" / adapter.name / "request.json"
    blockers: list[str] = []

    try:
        parent = _read_record(request_path)
    except DispatchError as error:
        return ContinuationPlan(
            issue_number=issue_number,
            adapter_name=adapter.name,
            parent_request_id="",
            parent_backend="",
            parent_state="failed",
            target_backend=backend_name,
            reason=normalized_reason,
            workspace=root.resolve(),
            run_dir=run_dir,
            request_path=request_path,
            archive_path=request_path,
            continuation_prompt_path=run_dir / "dispatch" / adapter.name / "continuation-prompt.md",
            original_prompt_path=Path(),
            original_prompt_sha256="",
            expected_branch="",
            current_head=_safe_git_head(root),
            pre_dispatch_head="",
            working_tree_dirty=_safe_working_tree_dirty(root),
            working_tree_porcelain="",
            commits_since_baseline="",
            diff_stat_since_baseline="",
            would_mutate=False,
            eligible=False,
            blockers=(str(error),),
            target_agent=normalized_target,
        )

    archive_path = run_dir / "dispatch" / adapter.name / "requests" / f"{parent.request_id}.json"
    continuation_prompt_path = run_dir / "dispatch" / adapter.name / "continuation-prompt.md"

    # Idempotent replay: active pending continuation with same fingerprint.
    if (
        parent.state == "pending"
        and parent.parent_request_id
        and parent.continuation
        and parent.backend_name == backend_name
        and str(parent.continuation.get("reason", "")) == normalized_reason
        and parent.continuation.get("schema_version") == CONTINUATION_SCHEMA_VERSION
    ):
        return ContinuationPlan(
            issue_number=issue_number,
            adapter_name=adapter.name,
            parent_request_id=str(parent.parent_request_id),
            parent_backend=str(parent.continuation.get("parent_backend", "")),
            parent_state=cast(
                DispatchState, str(parent.continuation.get("parent_state", "uncertain"))
            ),
            target_backend=backend_name,
            reason=normalized_reason,
            workspace=parent.workspace,
            run_dir=run_dir,
            request_path=request_path,
            archive_path=archive_path
            if archive_path.is_file()
            else (
                run_dir
                / "dispatch"
                / adapter.name
                / "requests"
                / f"{parent.parent_request_id}.json"
            ),
            continuation_prompt_path=parent.prompt_path,
            original_prompt_path=Path(
                str(parent.continuation.get("original_prompt_path", parent.prompt_path))
            ),
            original_prompt_sha256=str(
                parent.continuation.get("original_prompt_sha256", parent.prompt_sha256)
            ),
            expected_branch=parent.expected_branch,
            current_head=parent.expected_head,
            pre_dispatch_head=str(
                parent.continuation.get("pre_dispatch_head", parent.expected_head)
            ),
            working_tree_dirty=bool(parent.continuation.get("working_tree_dirty", False)),
            working_tree_porcelain=str(parent.continuation.get("working_tree_porcelain", "")),
            commits_since_baseline=str(parent.continuation.get("commits_since_baseline", "")),
            diff_stat_since_baseline=str(parent.continuation.get("diff_stat_since_baseline", "")),
            would_mutate=False,
            eligible=True,
            blockers=(),
            already_continued=True,
            replay_request_id=parent.request_id,
            pr_number=_optional_int(parent.continuation.get("pr_number")),
            pr_url=str(parent.continuation.get("pr_url", "")),
            delivery_pack_comment_id=_optional_int(
                parent.continuation.get("delivery_pack_comment_id")
            ),
            checkpoint=dict(parent.continuation),
            target_agent=parent.target_agent,
        )

    delivery_state = str(parent.lifecycle["delivery"]["state"])
    if parent.state in _CONTINUE_ACTIVE_STATES:
        blockers.append(
            f"parent dispatch is {parent.state}; refuse continuation while transport may "
            "still be mutating the workspace"
        )
    elif parent.state in _CONTINUE_DELIVERED_STATES or delivery_state in {
        "durable_delivery_present",
        "reconciled",
    }:
        blockers.append(
            f"parent dispatch is {parent.state}; fully delivered/reconciled work does not "
            "require continuation unless a separate follow-up contract exists"
        )
    elif parent.state not in _CONTINUE_ELIGIBLE_STATES:
        blockers.append(
            f"parent dispatch state {parent.state!r} is not eligible for continuation "
            f"(v0 allows: {', '.join(sorted(_CONTINUE_ELIGIBLE_STATES))})"
        )
    elif parent.result.get("retry_allowed") is True:
        blockers.append(
            "parent still has retry_allowed=true; continuation does not clear or bypass "
            "retry policy — resolve retry semantics first"
        )

    try:
        backend = get_backend(resolve_backends(effective.backends), backend_name)
    except BackendRegistryError as error:
        blockers.append(str(error))
    else:
        if not backend.enabled:
            blockers.append(f"backend {backend.name} is disabled")
        if backend.role != "build":
            blockers.append(f"backend {backend.name} has role {backend.role}; expected build")
    if backend_name not in adapter.supported_backends:
        supported = ", ".join(adapter.supported_backends)
        blockers.append(
            f"adapter {adapter.name} does not support backend {backend_name}; "
            f"supported: {supported}"
        )

    if root.resolve() != parent.workspace:
        blockers.append(f"workspace is {root.resolve()}; expected {parent.workspace}")
    branch = github.current_branch(root)
    if branch != parent.expected_branch:
        blockers.append(f"current branch is {branch}; expected {parent.expected_branch}")

    # Never continue from a parent that was already reconciled as delivered.
    if parent.result.get("reconciliation", {}).get("result") == RECONCILIATION_RESULT_RECONCILED:
        blockers.append(
            "parent was reconciled from durable Delivery Pack evidence; continuation refused"
        )

    current_head = _safe_git_head(root)
    dirty = _safe_working_tree_dirty(root)
    porcelain = _git_status_porcelain(root) if dirty else ""
    commits = _git_log_oneline(root, parent.expected_head)
    diff_stat = _git_diff_stat(root, parent.expected_head)
    original_prompt_path = _original_prompt_path(parent)
    original_prompt_sha256 = _original_prompt_sha256(parent, original_prompt_path)

    pr_number: int | None = None
    pr_url = ""
    delivery_pack_comment_id: int | None = None
    try:
        discovered = github.find_pr_for_branch(root, parent.expected_branch)
        if discovered is not None:
            pr_number = discovered
            identity = github.view_pr_identity(root, discovered)
            pr_url = str(identity.get("url", ""))
            comments = github.list_pr_issue_comments(root, discovered)
            packs = select_canonical_delivery_packs(comments)
            if len(packs) == 1:
                delivery_pack_comment_id = packs[0].comment_id
    except (github.GitHubCliError, ValueError, OSError):
        # PR / Delivery Pack identity is optional checkpoint context.
        pass

    checkpoint = {
        "schema_version": CONTINUATION_SCHEMA_VERSION,
        "kind": "continuation",
        "reason": normalized_reason,
        "parent_request_id": parent.request_id,
        "parent_backend": parent.backend_name,
        "parent_state": parent.state,
        "parent_result": dict(parent.result),
        "parent_events": [dict(item) for item in parent.events],
        "target_backend": backend_name,
        "issue_number": issue_number,
        "workspace": str(parent.workspace),
        "expected_branch": parent.expected_branch,
        "current_head": current_head,
        "pre_dispatch_head": parent.expected_head,
        "working_tree_dirty": dirty,
        "working_tree_porcelain": porcelain,
        "commits_since_baseline": commits,
        "diff_stat_since_baseline": diff_stat,
        "original_prompt_path": str(original_prompt_path),
        "original_prompt_sha256": original_prompt_sha256,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "delivery_pack_comment_id": delivery_pack_comment_id,
        "authority": {
            "merge": False,
            "main_write": False,
            "release": False,
            "deploy": False,
        },
        "instructions": [
            "This is a CONTINUATION, not a fresh implementation and not a blind retry.",
            "Inspect current branch, worktree, commits/diff since pre-dispatch HEAD, "
            "and original acceptance criteria before editing.",
            "Preserve valid existing work; complete only remaining acceptance criteria.",
            "Do not replay the original builder prompt as if the slice were new.",
            "Validate and publish using the same Draft PR / canonical Delivery Pack contract.",
            "Never merge, write main, release, or deploy.",
        ],
    }

    return ContinuationPlan(
        issue_number=issue_number,
        adapter_name=adapter.name,
        parent_request_id=parent.request_id,
        parent_backend=parent.backend_name,
        parent_state=parent.state,
        target_backend=backend_name,
        reason=normalized_reason,
        workspace=parent.workspace,
        run_dir=run_dir,
        request_path=request_path,
        archive_path=archive_path,
        continuation_prompt_path=continuation_prompt_path,
        original_prompt_path=original_prompt_path,
        original_prompt_sha256=original_prompt_sha256,
        expected_branch=parent.expected_branch,
        current_head=current_head,
        pre_dispatch_head=parent.expected_head,
        working_tree_dirty=dirty,
        working_tree_porcelain=porcelain,
        commits_since_baseline=commits,
        diff_stat_since_baseline=diff_stat,
        would_mutate=not blockers,
        eligible=not blockers,
        blockers=tuple(blockers),
        already_continued=False,
        pr_number=pr_number,
        pr_url=pr_url,
        delivery_pack_comment_id=delivery_pack_comment_id,
        checkpoint=checkpoint,
        target_agent=normalized_target,
    )


def create_continuation_request(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    backend_name: str,
    reason: str,
    target_agent: str | None = None,
    config: AgentConfig | None = None,
    continuation_metadata: Mapping[str, Any] | None = None,
) -> tuple[ContinuationPlan, DispatchRecord]:
    """Archive the parent request and create a distinct continuation attempt.

    Parent ``request.json`` bytes are preserved under ``requests/<parent_id>.json``.
    Never clears ``retry_allowed=false`` on the parent archive.
    """
    plan = build_continuation_plan(
        cwd,
        issue_number,
        adapter_name=adapter_name,
        backend_name=backend_name,
        reason=reason,
        target_agent=target_agent,
        config=config,
    )
    if not plan.eligible:
        raise DispatchError("dispatch continuation blocked:\n" + _bullet_list(plan.blockers))
    if plan.already_continued and plan.replay_request_id:
        return plan, read_dispatch_record(
            cwd, issue_number, adapter_name=adapter_name, config=config
        )

    parent_bytes = plan.request_path.read_bytes()
    plan.archive_path.parent.mkdir(parents=True, exist_ok=True)
    if plan.archive_path.is_file():
        if plan.archive_path.read_bytes() != parent_bytes:
            raise DispatchError(
                f"parent archive already exists with different bytes: {plan.archive_path}"
            )
    else:
        plan.archive_path.write_bytes(parent_bytes)

    prompt_text = _render_continuation_prompt(plan)
    plan.continuation_prompt_path.write_text(prompt_text, encoding="utf-8")
    prompt_sha256 = _sha256_file(plan.continuation_prompt_path)
    now = _utc_now()
    request_id = str(uuid4())
    continuation_meta = {
        **plan.checkpoint,
        "continuation_prompt_path": str(plan.continuation_prompt_path),
        "continuation_prompt_sha256": prompt_sha256,
        "parent_archive_path": str(plan.archive_path),
        **dict(continuation_metadata or {}),
    }
    payload = {
        "schema_version": 1,
        "request_id": request_id,
        "parent_request_id": plan.parent_request_id,
        "issue_number": issue_number,
        "adapter": plan.adapter_name,
        "backend": plan.target_backend,
        "workspace": str(plan.workspace),
        "expected_branch": plan.expected_branch,
        "expected_head": plan.current_head,
        "prompt_path": str(plan.continuation_prompt_path),
        "prompt_sha256": prompt_sha256,
        "target_agent": plan.target_agent,
        "state": "pending",
        "created_at": now,
        "updated_at": now,
        "events": [
            _event(
                "pending",
                (
                    f"continuation of {plan.parent_request_id} "
                    f"({plan.parent_backend} → {plan.target_backend}): {plan.reason}"
                ),
                at=now,
            )
        ],
        "caller": {},
        "result": {},
        "continuation": continuation_meta,
    }
    payload["lifecycle"] = _lifecycle_from_payload(payload, legacy_derived=False)
    _write_payload(plan.request_path, payload)
    return plan, _record_from_payload(plan.request_path, payload)


def list_dispatch_chain(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    config: AgentConfig | None = None,
) -> tuple[DispatchRecord, ...]:
    """Read-only request-chain lineage: archived parents then active request."""
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    adapter = get_execution_adapter(adapter_name)
    dispatch_dir = root / effective.runs_dir / str(issue_number) / "dispatch" / adapter.name
    records: list[DispatchRecord] = []
    archive_dir = dispatch_dir / "requests"
    if archive_dir.is_dir():
        for path in sorted(archive_dir.glob("*.json")):
            try:
                records.append(_read_record(path))
            except DispatchError:
                continue
    active = dispatch_dir / "request.json"
    if active.is_file():
        with contextlib.suppress(DispatchError):
            records.append(_read_record(active))
    return tuple(records)


def render_continuation_plan(plan: ContinuationPlan, *, dry_run: bool) -> str:
    prefix = "Dry run: continuation plan" if dry_run else "Continuation plan"
    lines = [
        prefix,
        "",
        f"Issue: #{plan.issue_number}",
        f"Adapter: {plan.adapter_name}",
        f"Parent request: {plan.parent_request_id}",
        f"Parent backend: {plan.parent_backend}",
        f"Parent state: {plan.parent_state}",
        f"Target backend: {plan.target_backend}",
        f"Reason: {plan.reason}",
        f"Workspace: {plan.workspace}",
        f"Branch: {plan.expected_branch}",
        f"Current HEAD: {plan.current_head}",
        f"Pre-dispatch HEAD: {plan.pre_dispatch_head}",
        f"Working tree dirty: {'yes' if plan.working_tree_dirty else 'no'}",
        f"Original prompt: {plan.original_prompt_path}",
        f"Original prompt SHA-256: {plan.original_prompt_sha256 or '(unavailable)'}",
        f"Continuation prompt: {plan.continuation_prompt_path}",
        f"Parent archive: {plan.archive_path}",
        f"Active request: {plan.request_path}",
        f"Already continued (replay): {'yes' if plan.already_continued else 'no'}",
        f"Eligible: {'yes' if plan.eligible else 'no'}",
        f"Would mutate: {'yes' if plan.would_mutate and not dry_run else 'no'}",
        "Authority: merge=no main_write=no release=no deploy=no",
    ]
    if plan.pr_number is not None:
        lines.append(f"PR: #{plan.pr_number} {plan.pr_url}".rstrip())
    if plan.delivery_pack_comment_id is not None:
        lines.append(f"Delivery Pack comment id: {plan.delivery_pack_comment_id}")
    if plan.commits_since_baseline.strip():
        lines.extend(["", "Commits since pre-dispatch HEAD:", plan.commits_since_baseline])
    if plan.diff_stat_since_baseline.strip():
        lines.extend(["", "Diffstat since pre-dispatch HEAD:", plan.diff_stat_since_baseline])
    if plan.blockers:
        lines.extend(["", "Blockers:", *[f"- {item}" for item in plan.blockers]])
    return "\n".join(lines) + "\n"


def run_bridge_once(
    cwd: Path,
    *,
    adapter_name: str = "herdr",
    issue_number: int | None = None,
    env: Mapping[str, str] | None = None,
    command_runner: CommandRunner | None = None,
    codex_lifecycle_reader: CodexLifecycleReader | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[DispatchRecord, ...]:
    """Consume pending Herdr dispatch requests once from a real Herdr context.

    Never synthesizes ``HERDR_ENV``. Idempotent: non-pending requests are skipped.
    Per-request DispatchError is recorded and skipped so the resident bridge stays live.
    """
    _herdr_caller(env if env is not None else os.environ)
    root = github.git_root(cwd)
    records = list_dispatch_records(root, adapter_name=adapter_name)
    consumed: list[DispatchRecord] = []
    for record in records:
        if issue_number is not None and record.issue_number != issue_number:
            continue
        if record.workspace != root.resolve():
            continue
        try:
            if (
                record.state == "uncertain"
                and record.backend_name == "codex"
                and record.interruption.get("fallback_eligible") is True
            ):
                consumed.append(
                    supervise_automatic_fallback(
                        root,
                        record.issue_number,
                        adapter_name=adapter_name,
                    )
                )
                continue
            if record.state != "pending":
                continue
            consumed.append(
                consume_dispatch(
                    root,
                    record.issue_number,
                    adapter_name=adapter_name,
                    env=env,
                    command_runner=command_runner,
                    codex_lifecycle_reader=codex_lifecycle_reader,
                    timeout_seconds=timeout_seconds,
                )
            )
        except DispatchError:
            # Lifecycle metadata is already persisted; keep scanning / polling.
            continue
    return tuple(consumed)


def supervise_automatic_fallback(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    target_agent: str | None = None,
    config: AgentConfig | None = None,
) -> DispatchRecord:
    """Reconcile completed work or create one Cursor continuation for classified Codex quota."""
    parent = read_dispatch_record(cwd, issue_number, adapter_name=adapter_name, config=config)
    if parent.backend_name != "codex" or parent.state != "uncertain":
        raise DispatchError("automatic fallback requires an uncertain Codex parent")
    interruption = dict(parent.interruption)
    if interruption.get("fallback_eligible") is not True:
        raise DispatchError("automatic fallback requires positive structured classification")

    reconciliation = build_reconciliation_plan(
        cwd, issue_number, adapter_name=adapter_name, config=config
    )
    if reconciliation.eligible:
        _, reconciled = reconcile_dispatch(
            cwd, issue_number, adapter_name=adapter_name, config=config
        )
        if reconciled is None:
            raise DispatchError("eligible reconciliation produced no dispatch record")
        return reconciled

    reason = f"automatic Codex {interruption.get('classification', 'quota')} fallback to cursor"
    _, child = create_continuation_request(
        cwd,
        issue_number,
        adapter_name=adapter_name,
        backend_name="cursor",
        reason=reason,
        target_agent=target_agent,
        config=config,
        continuation_metadata={
            "automatic_fallback": True,
            "interruption": interruption,
            "fallback_created_at": _utc_now(),
        },
    )
    return child


def build_reconciliation_plan(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    config: AgentConfig | None = None,
) -> ReconciliationPlan:
    """Inspect durable GitHub evidence for a settled/uncertain dispatch without mutation.

    HEAD semantics:
    - ``expected_head`` / ``expected_branch`` on the request are pre-dispatch identity.
    - delivered HEAD/branch come only from the Draft/open/merged PR + Delivery Pack.
    - Reconciliation never requires PR HEAD == pre-dispatch ``expected_head``.
    """
    root = github.git_root(cwd)
    effective = config or load_agent_config(root)
    get_execution_adapter(adapter_name)
    record = read_dispatch_record(root, issue_number, adapter_name=adapter_name, config=effective)
    blockers: list[str] = []
    already = record.state == "completed_by_durable_evidence"

    if record.state in _RECONCILE_UNSAFE_STATES:
        blockers.append(
            f"dispatch is {record.state}; refuse reconciliation while transport is still active"
        )
    elif record.state == "failed":
        blockers.append("dispatch is failed; reconciliation only applies to uncertain outcomes")
    elif record.state not in _RECONCILE_ELIGIBLE_STATES:
        blockers.append(f"dispatch state {record.state!r} is not eligible for reconciliation")

    if already:
        existing = cast(dict[str, Any], record.result.get("reconciliation", {}))
        return ReconciliationPlan(
            issue_number=issue_number,
            adapter_name=adapter_name,
            request_path=record.request_path,
            request_state=record.state,
            pre_dispatch_branch=record.expected_branch,
            pre_dispatch_head=record.expected_head,
            would_mutate=False,
            eligible=True,
            blockers=(),
            pr_number=int(existing["pr_number"]) if existing.get("pr_number") is not None else None,
            pr_url=str(existing.get("pr_url", "")),
            pr_is_draft=cast(bool | None, existing.get("pr_is_draft")),
            pr_state=str(existing.get("pr_state", "")),
            delivered_branch=str(existing.get("delivered_branch", "")),
            delivered_head=str(existing.get("delivered_head", "")),
            delivery_pack_comment_id=(
                int(existing["delivery_pack_comment_id"])
                if existing.get("delivery_pack_comment_id") is not None
                else None
            ),
            delivery_pack_status=str(existing.get("delivery_pack_status", "")),
            delivery_state="reconciled",
            already_reconciled=True,
            evidence=dict(existing),
        )

    if blockers:
        return ReconciliationPlan(
            issue_number=issue_number,
            adapter_name=adapter_name,
            request_path=record.request_path,
            request_state=record.state,
            pre_dispatch_branch=record.expected_branch,
            pre_dispatch_head=record.expected_head,
            would_mutate=False,
            eligible=False,
            blockers=tuple(blockers),
        )

    try:
        evidence = _collect_durable_delivery_evidence(root, record)
    except DispatchError as error:
        blockers.append(str(error))
        return ReconciliationPlan(
            issue_number=issue_number,
            adapter_name=adapter_name,
            request_path=record.request_path,
            request_state=record.state,
            pre_dispatch_branch=record.expected_branch,
            pre_dispatch_head=record.expected_head,
            would_mutate=False,
            eligible=False,
            blockers=tuple(blockers),
        )

    return ReconciliationPlan(
        issue_number=issue_number,
        adapter_name=adapter_name,
        request_path=record.request_path,
        request_state=record.state,
        pre_dispatch_branch=record.expected_branch,
        pre_dispatch_head=record.expected_head,
        would_mutate=True,
        eligible=True,
        blockers=(),
        pr_number=int(evidence["pr_number"]),
        pr_url=str(evidence["pr_url"]),
        pr_is_draft=cast(bool | None, evidence.get("pr_is_draft")),
        pr_state=str(evidence["pr_state"]),
        delivered_branch=str(evidence["delivered_branch"]),
        delivered_head=str(evidence["delivered_head"]),
        delivery_pack_comment_id=int(evidence["delivery_pack_comment_id"]),
        delivery_pack_status=str(evidence["delivery_pack_status"]),
        delivery_state="durable_delivery_present",
        already_reconciled=False,
        evidence=evidence,
    )


def reconcile_dispatch(
    cwd: Path,
    issue_number: int,
    *,
    adapter_name: str = "herdr",
    dry_run: bool = False,
    config: AgentConfig | None = None,
) -> tuple[ReconciliationPlan, DispatchRecord | None]:
    """Reconcile a settled/uncertain dispatch from durable PR + Delivery Pack evidence.

    Never submits prompts, restarts agents, retries dispatches, or writes to GitHub.
    """
    plan = build_reconciliation_plan(
        cwd,
        issue_number,
        adapter_name=adapter_name,
        config=config,
    )
    if not plan.eligible:
        raise DispatchError("dispatch reconciliation blocked:\n" + _bullet_list(plan.blockers))
    if dry_run or plan.already_reconciled:
        record = read_dispatch_record(cwd, issue_number, adapter_name=adapter_name, config=config)
        return plan, record if plan.already_reconciled else None

    root = github.git_root(cwd)
    record = read_dispatch_record(root, issue_number, adapter_name=adapter_name, config=config)
    payload = _payload_from_record(record)
    result = cast(dict[str, Any], payload.setdefault("result", {}))
    # Preserve original Herdr error/result classification; never clear it.
    original_error_kind = result.get("error_kind")
    result["retry_allowed"] = False
    result["reconciliation"] = {
        "schema_version": RECONCILIATION_SCHEMA_VERSION,
        "result": RECONCILIATION_RESULT_RECONCILED,
        **plan.evidence,
        "pre_dispatch_head": record.expected_head,
        "pre_dispatch_branch": record.expected_branch,
        "original_error_kind": original_error_kind,
        "original_state": record.state,
    }
    _transition(
        record.request_path,
        payload,
        "completed_by_durable_evidence",
        "reconciled from durable Draft/PR Delivery Pack evidence; not a retry",
    )
    return plan, _record_from_payload(record.request_path, payload)


def render_reconciliation_plan(plan: ReconciliationPlan, *, dry_run: bool) -> str:
    prefix = "Dry run: reconciliation inspection" if dry_run else "Reconciliation plan"
    lines = [
        prefix,
        "",
        f"Issue: #{plan.issue_number}",
        f"Adapter: {plan.adapter_name}",
        f"Request state: {plan.request_state}",
        f"Request: {plan.request_path}",
        f"Pre-dispatch branch: {plan.pre_dispatch_branch}",
        f"Pre-dispatch HEAD: {plan.pre_dispatch_head}",
        (
            "Note: pre-dispatch HEAD is create-time identity; delivered HEAD comes "
            "from PR + Delivery Pack and is not required to equal it."
        ),
        f"Eligible: {'yes' if plan.eligible else 'no'}",
        f"Already reconciled: {'yes' if plan.already_reconciled else 'no'}",
        f"Would mutate local request: {'yes' if plan.would_mutate and not dry_run else 'no'}",
        f"Delivery state: {plan.delivery_state}",
    ]
    if plan.pr_number is not None:
        lines.extend(
            [
                f"PR: #{plan.pr_number} ({plan.pr_state}"
                + (", draft" if plan.pr_is_draft else "")
                + ")",
                f"PR URL: {plan.pr_url or '(none)'}",
                f"Delivered branch: {plan.delivered_branch or '(none)'}",
                f"Delivered HEAD: {plan.delivered_head or '(none)'}",
                f"Delivery Pack comment id: {plan.delivery_pack_comment_id}",
                f"Delivery Pack status: {plan.delivery_pack_status or '(none)'}",
            ]
        )
    if plan.blockers:
        lines.extend(["", "Blockers:", *[f"- {item}" for item in plan.blockers]])
    return "\n".join(lines) + "\n"


def _collect_durable_delivery_evidence(
    root: Path,
    record: DispatchRecord,
) -> dict[str, Any]:
    """Discover and verify durable GitHub PR + Delivery Pack evidence.

    Uses the existing governed ``github`` / ``gh`` boundary and the canonical
    Delivery Pack v1 parser. Does not invent a second parser or write to GitHub.
    """
    try:
        pr_number = github.find_pr_for_branch(root, record.expected_branch)
    except github.GitHubCliError as error:
        raise DispatchError(f"unable to discover PR for branch: {error}") from None
    if pr_number is None:
        raise DispatchError(f"no PR found for expected branch {record.expected_branch!r}")

    try:
        identity = github.view_pr_identity(root, pr_number)
        comments = github.list_pr_issue_comments(root, pr_number)
    except github.GitHubCliError as error:
        raise DispatchError(f"unable to read PR delivery evidence: {error}") from None

    pr_state = str(identity.get("state", "")).upper()
    if pr_state == "CLOSED":
        raise DispatchError(
            f"PR #{pr_number} is closed without merge; not durable delivery evidence"
        )
    if pr_state not in {"OPEN", "MERGED"}:
        raise DispatchError(f"PR #{pr_number} has unsupported state {pr_state!r}")

    head_ref = str(identity.get("headRefName", ""))
    head_oid = str(identity.get("headRefOid", ""))
    if head_ref != record.expected_branch:
        raise DispatchError(
            f"PR head branch is {head_ref!r}; expected request branch {record.expected_branch!r}"
        )
    if not re.fullmatch(r"[0-9a-f]{40}", head_oid):
        raise DispatchError(f"PR HEAD is not an exact 40-char SHA: {head_oid!r}")

    try:
        packs = select_canonical_delivery_packs(comments)
    except ValueError as error:
        raise DispatchError(str(error)) from None
    if not packs:
        raise DispatchError(f"PR #{pr_number} has no canonical Delivery Pack v1 comment")
    if len(packs) > 1:
        ids = ", ".join(str(pack.comment_id) for pack in packs)
        raise DispatchError(
            f"PR #{pr_number} has {len(packs)} canonical Delivery Pack comments "
            f"(ids: {ids}); expected exactly one"
        )
    pack = packs[0]
    if not pack.is_implementer_stop:
        raise DispatchError(f"Delivery Pack STATUS is {pack.status!r}; expected IMPLEMENTER_STOP")
    if pack.branch != record.expected_branch:
        raise DispatchError(
            f"Delivery Pack BRANCH is {pack.branch!r}; expected {record.expected_branch!r}"
        )
    if pack.head != head_oid:
        raise DispatchError(f"Delivery Pack HEAD {pack.head} does not match PR HEAD {head_oid}")

    return {
        "pr_number": pr_number,
        "pr_url": str(identity.get("url", "")),
        "pr_state": pr_state,
        "pr_is_draft": bool(identity.get("isDraft")),
        "delivered_branch": pack.branch,
        "delivered_head": pack.head,
        "delivery_pack_comment_id": pack.comment_id,
        "delivery_pack_status": pack.status,
        "evidence_source": "github_pr_delivery_pack_v1",
        # Explicit: pre-dispatch expected_head is NOT compared to delivered_head.
        "head_identity_contract": ("pre_dispatch_expected_head_distinct_from_delivered_head"),
    }


def render_dispatch_plan(plan: DispatchPlan, *, dry_run: bool) -> str:
    prefix = "Dry run: validated dispatch request" if dry_run else "Dispatch request plan"
    lines = [
        prefix,
        "",
        f"Issue: #{plan.issue_number}",
        f"Adapter: {plan.adapter.name}",
        f"Backend: {plan.backend_name}",
        f"Target agent: {plan.target_agent or '(create dil-<issue> in sibling pane)'}",
        f"Workspace: {plan.workspace}",
        f"Expected branch: {plan.expected_branch or '(unknown)'}",
        f"Expected HEAD: {plan.expected_head}",
        f"Prompt: {plan.prompt_path}",
        f"Prompt SHA-256: {plan.prompt_sha256 or '(unavailable)'}",
        f"Would write: {plan.request_path}",
        f"Preflight: {'OK' if plan.preflight_ok else 'BLOCKED'}",
    ]
    if plan.blockers:
        lines.extend(["", "Blockers:", *[f"- {item}" for item in plan.blockers]])
    return "\n".join(lines) + "\n"


def render_dispatch_record(record: DispatchRecord) -> str:
    target = record.target_agent or "(created)"
    return (
        f"Dispatch #{record.issue_number}: transport={record.lifecycle['transport']['state']} "
        f"worker={record.lifecycle['worker']['state']} "
        f"delivery={record.lifecycle['delivery']['state']}\n"
        f"Legacy state: {record.state}\n"
        f"Adapter: {record.adapter_name}\n"
        f"Backend: {record.backend_name}\n"
        f"Target agent: {target}\n"
        f"Request: {record.request_path}\n"
    )


class _HerdrCommandError(RuntimeError):
    def __init__(self, returncode: int, stdout: str, stderr: str) -> None:
        super().__init__(stderr or stdout or f"Herdr exited with code {returncode}")
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _run_herdr(
    runner: CommandRunner,
    argv: list[str],
    *,
    cwd: Path,
) -> dict[str, Any]:
    completed = runner(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    if completed.returncode != 0:
        raise _HerdrCommandError(completed.returncode, stdout, stderr)
    payload = json.loads(stdout)
    if not isinstance(payload, dict):
        raise TypeError("Herdr response must be a JSON object")
    return payload


def _herdr_caller(env: Mapping[str, str]) -> dict[str, str]:
    if env.get("HERDR_ENV") != "1":
        raise DispatchError("Herdr consumption requires HERDR_ENV=1")
    keys = ("HERDR_WORKSPACE_ID", "HERDR_TAB_ID", "HERDR_PANE_ID")
    if any(not env.get(key, "").strip() for key in keys):
        raise DispatchError("Herdr consumption requires usable caller context")
    return {
        "workspace_id": env["HERDR_WORKSPACE_ID"],
        "tab_id": env["HERDR_TAB_ID"],
        "pane_id": env["HERDR_PANE_ID"],
    }


def _validate_consumption_identity(
    root: Path,
    record: DispatchRecord,
    *,
    adapter: ExecutionAdapterConfig,
) -> None:
    problems: list[str] = []
    if root.resolve() != record.workspace:
        problems.append(f"workspace is {root.resolve()}; expected {record.workspace}")
    branch = github.current_branch(root)
    if branch != record.expected_branch:
        problems.append(f"current branch is {branch}; expected {record.expected_branch}")
    head = _git_head(root)
    if head != record.expected_head:
        problems.append(f"current HEAD is {head}; expected {record.expected_head}")
    if _working_tree_dirty(root):
        if record.parent_request_id:
            # Continuation checkpoints may intentionally capture a dirty worktree.
            pass
        else:
            problems.append(
                "working tree is dirty; HEAD does not identify the exact workspace state"
            )
    if not record.prompt_path.is_file():
        problems.append(f"prompt file not found: {record.prompt_path}")
    elif _sha256_file(record.prompt_path) != record.prompt_sha256:
        problems.append("prompt content no longer matches the dispatch request")
    if record.adapter_name != adapter.name:
        problems.append(f"request adapter is {record.adapter_name}; expected {adapter.name}")
    if record.backend_name not in adapter.supported_backends:
        supported = ", ".join(adapter.supported_backends)
        problems.append(
            f"request backend is {record.backend_name}; supported for {adapter.name}: {supported}"
        )
    if problems:
        raise DispatchError("dispatch identity validation failed:\n" + _bullet_list(problems))


def _ensure_same_identity(existing: DispatchRecord, plan: DispatchPlan) -> None:
    if (
        existing.issue_number != plan.issue_number
        or existing.adapter_name != plan.adapter.name
        or existing.backend_name != plan.backend_name
        or existing.workspace != plan.workspace
        or existing.expected_branch != plan.expected_branch
        or existing.expected_head != plan.expected_head
        or existing.prompt_path != plan.prompt_path
        or existing.prompt_sha256 != plan.prompt_sha256
        or existing.target_agent != plan.target_agent
    ):
        raise DispatchError("pending request identity differs; inspect or remove it explicitly")


def _normalize_target_agent(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        raise DispatchError("target agent must be an explicit non-empty agent name")
    if any(ch.isspace() for ch in normalized):
        raise DispatchError("target agent must not contain whitespace")
    return normalized


def _read_record(path: Path) -> DispatchRecord:
    if not path.is_file():
        raise DispatchError(f"dispatch request not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise DispatchError(f"dispatch request is invalid: {path}") from error
    if not isinstance(payload, dict):
        raise DispatchError(f"dispatch request is invalid: {path}")
    try:
        return _record_from_payload(path, payload)
    except DispatchError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise DispatchError(f"dispatch request is invalid: {path}") from error


def _record_from_payload(path: Path, payload: dict[str, Any]) -> DispatchRecord:
    state = str(payload["state"])
    if state not in _VALID_STATES:
        raise DispatchError(f"dispatch request has invalid state {state!r}: {path}")
    events = payload.get("events", [])
    caller = payload.get("caller", {})
    result = payload.get("result", {})
    if not isinstance(events, list) or not isinstance(caller, dict) or not isinstance(result, dict):
        raise DispatchError(f"dispatch request has invalid lifecycle metadata: {path}")
    raw_target = payload.get("target_agent")
    target_agent: str | None
    if raw_target is None or raw_target == "":
        target_agent = None
    else:
        target_agent = _normalize_target_agent(str(raw_target))
    raw_parent = payload.get("parent_request_id")
    parent_request_id: str | None = (
        None if raw_parent is None or raw_parent == "" else str(raw_parent)
    )
    raw_continuation = payload.get("continuation", {})
    if raw_continuation is None:
        continuation: dict[str, Any] = {}
    elif isinstance(raw_continuation, dict):
        continuation = cast(dict[str, Any], raw_continuation)
    else:
        raise DispatchError(f"dispatch request has invalid continuation metadata: {path}")
    raw_interruption = payload.get("interruption", {})
    if raw_interruption is None:
        interruption: dict[str, Any] = {}
    elif isinstance(raw_interruption, dict):
        interruption = cast(dict[str, Any], raw_interruption)
    else:
        raise DispatchError(f"dispatch request has invalid interruption metadata: {path}")
    lifecycle = _lifecycle_from_payload(
        payload,
        legacy_derived=not isinstance(payload.get("lifecycle"), dict),
    )
    return DispatchRecord(
        request_path=path,
        request_id=str(payload["request_id"]),
        issue_number=int(payload["issue_number"]),
        adapter_name=str(payload["adapter"]),
        backend_name=str(payload["backend"]),
        workspace=Path(str(payload["workspace"])).resolve(),
        expected_branch=str(payload["expected_branch"]),
        expected_head=str(payload["expected_head"]),
        prompt_path=Path(str(payload["prompt_path"])).resolve(),
        prompt_sha256=str(payload["prompt_sha256"]),
        state=cast(DispatchState, state),
        created_at=str(payload["created_at"]),
        updated_at=str(payload["updated_at"]),
        events=tuple(cast(list[dict[str, Any]], events)),
        caller={str(key): str(value) for key, value in caller.items()},
        result=cast(dict[str, Any], result),
        target_agent=target_agent,
        parent_request_id=parent_request_id,
        continuation=continuation,
        interruption=interruption,
        lifecycle=lifecycle,
    )


def _payload_from_record(record: DispatchRecord) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "request_id": record.request_id,
        "issue_number": record.issue_number,
        "adapter": record.adapter_name,
        "backend": record.backend_name,
        "workspace": str(record.workspace),
        "expected_branch": record.expected_branch,
        "expected_head": record.expected_head,
        "prompt_path": str(record.prompt_path),
        "prompt_sha256": record.prompt_sha256,
        "target_agent": record.target_agent,
        "state": record.state,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "events": [dict(item) for item in record.events],
        "caller": dict(record.caller),
        "result": dict(record.result),
        "lifecycle": dict(record.lifecycle),
    }
    if record.parent_request_id:
        payload["parent_request_id"] = record.parent_request_id
    if record.continuation:
        payload["continuation"] = dict(record.continuation)
    if record.interruption:
        payload["interruption"] = dict(record.interruption)
    return payload


def _transition(
    path: Path,
    payload: dict[str, Any],
    state: DispatchState,
    message: str,
) -> None:
    now = _utc_now()
    payload["state"] = state
    payload["updated_at"] = now
    events = cast(list[dict[str, Any]], payload.setdefault("events", []))
    events.append(_event(state, message, at=now))
    payload["lifecycle"] = _lifecycle_from_payload(payload, legacy_derived=False)
    _write_payload(path, payload)


def _lifecycle_from_payload(
    payload: Mapping[str, Any],
    *,
    legacy_derived: bool,
) -> dict[str, Any]:
    """Build the additive lifecycle view without treating transport as worker/delivery truth."""
    legacy_state = str(payload.get("state", "failed"))
    observed_at = str(payload.get("updated_at", ""))
    raw_result = payload.get("result")
    result: Mapping[str, Any] = raw_result if isinstance(raw_result, Mapping) else {}
    raw_interruption = payload.get("interruption")
    interruption: Mapping[str, Any] = (
        raw_interruption if isinstance(raw_interruption, Mapping) else {}
    )

    transport_states = {
        "pending": "request_accepted",
        "consuming": "in_progress",
        "pane_created": "in_progress",
        "agent_started": "in_progress",
        "prompt_submitted": "prompt_delivered",
        "completed": "settled",
        "completed_by_durable_evidence": "settled",
        "uncertain": "uncertain",
        "failed": "failed",
    }
    transport = {
        "state": transport_states.get(legacy_state, "failed"),
        "source": "legacy_v1.state" if legacy_derived else "dispatch_transport",
        "observed_at": observed_at,
        "legacy_state": legacy_state,
    }

    worker_state = "unknown"
    worker_source = "no_reliable_observation"
    worker_observed_at = observed_at
    settled_state = str(result.get("settled_state", ""))
    error_kind = str(result.get("error_kind", ""))
    if interruption.get("fallback_eligible") is True:
        worker_state = "blocked"
        worker_source = str(interruption.get("evidence_source", "codex_structured_interruption"))
        worker_observed_at = str(interruption.get("observed_at", observed_at))
    elif error_kind == "stalled":
        worker_state = "stalled"
        worker_source = "herdr_structured_error"
    elif settled_state == "blocked":
        worker_state = "blocked"
        worker_source = "herdr_structured_agent_state"
    elif legacy_state in {"completed", "completed_by_durable_evidence"}:
        # Herdr settlement (including idle/done) describes the prompt transport.
        # Dogfood proved that the underlying worker can still be active afterward.
        worker_source = "transport_not_worker_authority"

    raw_lifecycle = payload.get("lifecycle")
    if (
        worker_state == "unknown"
        and isinstance(raw_lifecycle, Mapping)
        and isinstance(raw_lifecycle.get("worker"), Mapping)
    ):
        raw_worker = raw_lifecycle["worker"]
        raw_state = str(raw_worker.get("state", "unknown"))
        raw_source = str(raw_worker.get("source", ""))
        if raw_state in {"running", "idle", "blocked", "stalled"} and raw_source not in {
            "transport_not_worker_authority",
        }:
            worker_state = raw_state
            worker_source = raw_source
            worker_observed_at = str(raw_worker.get("observed_at", observed_at))

    reconciliation = result.get("reconciliation")
    reconciled = (
        isinstance(reconciliation, Mapping)
        and reconciliation.get("result") == RECONCILIATION_RESULT_RECONCILED
    )
    if reconciled or legacy_state == "completed_by_durable_evidence":
        evidence = dict(reconciliation) if isinstance(reconciliation, Mapping) else {}
        delivery = {
            "state": "reconciled",
            "source": str(evidence.get("evidence_source", "legacy_durable_evidence")),
            "observed_at": observed_at,
            "implementer_stop_equivalent": True,
            "evidence": evidence,
        }
    else:
        delivery = {
            "state": "not_delivered",
            "source": "no_exact_pr_delivery_pack_evidence",
            "observed_at": observed_at,
            "implementer_stop_equivalent": False,
            "evidence": {},
        }

    return {
        "schema_version": LIFECYCLE_SCHEMA_VERSION,
        "legacy_derived": legacy_derived,
        "transport": transport,
        "worker": {
            "state": worker_state,
            "source": worker_source,
            "observed_at": worker_observed_at,
        },
        "delivery": delivery,
    }


def _write_payload(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _event(state: DispatchState, message: str, *, at: str) -> dict[str, str]:
    return {"at": at, "state": state, "message": message}


def _git_head(root: Path) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        raise DispatchError("unable to determine current HEAD")
    return completed.stdout.strip()


def _working_tree_dirty(root: Path) -> bool:
    completed = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        raise DispatchError("unable to inspect working tree state")
    return bool(completed.stdout.strip())


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _required_nested_string(payload: dict[str, Any], *keys: str) -> str:
    value: Any = payload
    for key in keys:
        if not isinstance(value, dict):
            raise TypeError(f"Herdr response field {'.'.join(keys)} is invalid")
        value = value[key]
    if not isinstance(value, str) or not value:
        raise ValueError(f"Herdr response field {'.'.join(keys)} is empty")
    return value


def _find_state(payload: dict[str, Any]) -> str | None:
    states = {"idle", "working", "blocked", "done", "unknown"}
    preferred = ("done", "idle", "blocked", "working", "unknown")
    found: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("state", "agent_status", "status"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate in states:
                    found.append(candidate)
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(payload)
    for candidate in preferred:
        if candidate in found:
            return candidate
    return None


def _herdr_agent_start_argv(
    herdr_command: str,
    *,
    agent_name: str,
    backend_name: str,
    pane_id: str,
) -> list[str]:
    """Build ``herdr agent start`` argv, including Codex DIL profile selection."""
    if backend_name == "codex":
        argv = build_herdr_codex_start_argv(herdr_command, agent_name, pane_id)
        assert_no_dangerous_bypass(argv)
        return argv
    return [
        herdr_command,
        "agent",
        "start",
        agent_name,
        "--kind",
        backend_name,
        "--pane",
        pane_id,
    ]


def _continuation_agent_name(issue_number: int, backend_name: str, request_id: str) -> str:
    """Build a Herdr agent name unique per continuation attempt."""
    suffix = request_id.replace("-", "")[:8] or "cont"
    return f"dil-{issue_number}-cont-{backend_name}-{suffix}"


def _maybe_classify_codex_fallback(
    root: Path,
    issue_number: int,
    *,
    record: DispatchRecord,
    payload: dict[str, Any],
    adapter: ExecutionAdapterConfig,
    agent_name: str,
    runner: CommandRunner,
    evidence_payloads: Sequence[Mapping[str, Any]],
    codex_lifecycle_reader: CodexLifecycleReader | None,
    allow_agent_lookup: bool = False,
) -> DispatchRecord | None:
    """Classify exact Codex quota evidence and create at most one Cursor child."""
    if record.backend_name != "codex":
        return None
    session_id = None
    for evidence in evidence_payloads:
        session_id = _find_agent_session_id(evidence)
        if session_id:
            break
    if not session_id and allow_agent_lookup:
        try:
            agent_payload = _run_herdr(
                runner,
                [adapter.command, "agent", "get", agent_name],
                cwd=record.workspace,
            )
            session_id = _find_agent_session_id(agent_payload)
        except (_HerdrCommandError, OSError, subprocess.SubprocessError, json.JSONDecodeError):
            session_id = None
    if not session_id:
        return None
    reader = codex_lifecycle_reader or (
        lambda wanted: read_codex_lifecycle(wanted, cwd=record.workspace)
    )
    try:
        interruption = classify_codex_interruption(reader(session_id))
    except (CodexLifecycleError, OSError, subprocess.SubprocessError):
        return None
    if interruption is None or not interruption.fallback_eligible:
        return None
    payload["interruption"] = {
        "schema_version": interruption.schema_version,
        "classification": interruption.classification,
        "evidence_source": interruption.evidence_source,
        "evidence_details": dict(interruption.evidence_details),
        "fallback_eligible": True,
        "observed_at": interruption.observed_at,
    }
    _transition(
        record.request_path,
        payload,
        "uncertain",
        f"Codex interruption classified as {interruption.classification}",
    )
    return supervise_automatic_fallback(
        root,
        issue_number,
        adapter_name=adapter.name,
        target_agent=None,
        config=None,
    )


def _json_payloads(*chunks: str) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for chunk in chunks:
        text = chunk.strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            payloads.append(parsed)
    return payloads


def _find_agent_session_id(payload: Mapping[str, Any]) -> str | None:
    """Return only the typed Codex session id reported by Herdr integration v8."""
    result = payload.get("result")
    agent = result.get("agent") if isinstance(result, Mapping) else None
    session = agent.get("agent_session") if isinstance(agent, Mapping) else None
    if not isinstance(session, Mapping):
        return None
    if session.get("agent") != "codex" or session.get("kind") != "id":
        return None
    value = session.get("value")
    return value if isinstance(value, str) and value.strip() else None


def _herdr_error_kind(stderr: str, stdout: str) -> str:
    combined = f"{stderr}\n{stdout}".lower()
    if "stalled" in combined:
        return "stalled"
    if "timeout" in combined or "timed out" in combined:
        return "timeout"
    if "blocked" in combined:
        return "blocked"
    return "herdr_command_failed"


def _bullet_list(items: list[str] | tuple[str, ...]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_continuation_reason(reason: str) -> str:
    normalized = reason.strip()
    if not normalized:
        raise DispatchError("continuation reason must be a non-empty string")
    if len(normalized) > 500:
        raise DispatchError("continuation reason must be at most 500 characters")
    return normalized


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _safe_git_head(root: Path) -> str:
    try:
        return _git_head(root)
    except DispatchError:
        return ""


def _safe_working_tree_dirty(root: Path) -> bool:
    try:
        return _working_tree_dirty(root)
    except DispatchError:
        return False


def _git_status_porcelain(root: Path) -> str:
    completed = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _git_log_oneline(root: Path, baseline: str) -> str:
    if not baseline or not re.fullmatch(r"[0-9a-f]{7,40}", baseline):
        return ""
    completed = subprocess.run(
        ["git", "log", "--oneline", f"{baseline}..HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _git_diff_stat(root: Path, baseline: str) -> str:
    if not baseline or not re.fullmatch(r"[0-9a-f]{7,40}", baseline):
        return ""
    completed = subprocess.run(
        ["git", "diff", "--stat", f"{baseline}..HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _original_prompt_path(record: DispatchRecord) -> Path:
    if record.continuation.get("original_prompt_path"):
        return Path(str(record.continuation["original_prompt_path"])).resolve()
    return record.prompt_path


def _original_prompt_sha256(record: DispatchRecord, original_prompt_path: Path) -> str:
    if record.continuation.get("original_prompt_sha256"):
        return str(record.continuation["original_prompt_sha256"])
    if original_prompt_path.is_file():
        return _sha256_file(original_prompt_path)
    return record.prompt_sha256


def _render_continuation_prompt(plan: ContinuationPlan) -> str:
    commits = plan.commits_since_baseline.strip() or "(none / unavailable)"
    diff_stat = plan.diff_stat_since_baseline.strip() or "(none / unavailable)"
    porcelain = plan.working_tree_porcelain.strip() or "(clean)"
    instructions = "\n".join(f"- {item}" for item in plan.checkpoint.get("instructions", []))
    return (
        "# CONTINUATION HANDOFF (not a fresh slice)\n"
        "\n"
        "This request is an **explicit backend continuation**. It is **not** a retry and "
        "**must not** replay the original builder prompt as if the slice were new.\n"
        "\n"
        "## Identity\n"
        f"- Issue: #{plan.issue_number}\n"
        f"- Workspace: `{plan.workspace}`\n"
        f"- Feature branch: `{plan.expected_branch}`\n"
        f"- Current HEAD (continuation baseline): `{plan.current_head}`\n"
        f"- Original pre-dispatch HEAD: `{plan.pre_dispatch_head}`\n"
        f"- Parent request id: `{plan.parent_request_id}`\n"
        f"- Parent backend: `{plan.parent_backend}` (state: `{plan.parent_state}`)\n"
        f"- Target backend: `{plan.target_backend}`\n"
        f"- Continuation reason: {plan.reason}\n"
        "\n"
        "## Original builder prompt (reference only — do not blindly reuse)\n"
        f"- Path: `{plan.original_prompt_path}`\n"
        f"- SHA-256: `{plan.original_prompt_sha256}`\n"
        "\n"
        "## Checkpoint\n"
        f"- Working tree dirty: {'yes' if plan.working_tree_dirty else 'no'}\n"
        f"- `git status --porcelain`:\n```\n{porcelain}\n```\n"
        f"- Commits since pre-dispatch HEAD:\n```\n{commits}\n```\n"
        f"- Diffstat since pre-dispatch HEAD:\n```\n{diff_stat}\n```\n"
        f"- PR: {plan.pr_number or '(none discovered)'}"
        + (f" {plan.pr_url}" if plan.pr_url else "")
        + "\n"
        f"- Delivery Pack comment id: {plan.delivery_pack_comment_id or '(none)'}\n"
        f"- Parent archive: `{plan.archive_path}`\n"
        "\n"
        "## Required worker behavior\n"
        f"{instructions}\n"
        "\n"
        "## Authority (unchanged)\n"
        "- No merge / Ready for Review\n"
        "- No main writes\n"
        "- No release / deploy\n"
        "- No secrets / sudo / auth mutation\n"
        "- No GitNexus refresh unless explicitly authorized\n"
        "\n"
        "Read the original acceptance criteria and stop conditions under "
        f"`.agent-runs/{plan.issue_number}/`, inspect durable evidence, then complete "
        "only remaining work.\n"
    )
