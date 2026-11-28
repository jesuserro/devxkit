"""Neutral execution-adapter contract, separate from model backend configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

DispatchState = Literal[
    "pending",
    "consuming",
    "pane_created",
    "agent_started",
    "prompt_submitted",
    "completed",
    "failed",
    "uncertain",
    "completed_by_durable_evidence",
]

LIFECYCLE_SCHEMA_VERSION = 1
TransportState = Literal[
    "request_accepted",
    "in_progress",
    "prompt_delivered",
    "settled",
    "uncertain",
    "failed",
]
WorkerState = Literal["running", "idle", "blocked", "stalled", "unknown"]
DeliveryState = Literal["not_delivered", "durable_delivery_present", "reconciled"]

# Reconciliation contract (additive; request schema_version stays 1).
# expected_head / expected_branch = pre-dispatch workspace identity at create time.
# delivered_head / delivered_branch = GitHub PR + Delivery Pack identity only.
RECONCILIATION_SCHEMA_VERSION = 1
RECONCILIATION_RESULT_RECONCILED = "reconciled"

# Continuation contract (additive; request schema_version stays 1).
# Parent request bytes are archived under requests/<parent_id>.json; the active
# request.json is replaced with a distinct continuation attempt linked by
# parent_request_id. Continuation is not retry and never replays the original HO.
CONTINUATION_SCHEMA_VERSION = 1

# Interruption evidence is additive to dispatch schema v1. Only exact structured
# Codex terminal error codes are eligible for automatic fallback.
INTERRUPTION_SCHEMA_VERSION = 1
InterruptionKind = Literal["quota_exhausted", "rate_limited", "unclassified"]


@dataclass(frozen=True, slots=True)
class InterruptionClassification:
    """Sanitized, versioned classification derived from backend lifecycle evidence."""

    schema_version: int
    classification: InterruptionKind
    evidence_source: str
    evidence_details: dict[str, Any]
    fallback_eligible: bool
    observed_at: str


@dataclass(frozen=True, slots=True)
class ExecutionAdapterConfig:
    """Execution surface capable of hosting one or more agent backends."""

    name: str
    command: str
    supported_backends: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DispatchPlan:
    issue_number: int
    adapter: ExecutionAdapterConfig
    backend_name: str
    workspace: Path
    run_dir: Path
    request_path: Path
    prompt_path: Path
    prompt_sha256: str
    expected_branch: str
    expected_head: str
    preflight_ok: bool
    blockers: tuple[str, ...]
    target_agent: str | None = None


@dataclass(frozen=True, slots=True)
class DispatchRecord:
    request_path: Path
    request_id: str
    issue_number: int
    adapter_name: str
    backend_name: str
    workspace: Path
    expected_branch: str
    expected_head: str
    prompt_path: Path
    prompt_sha256: str
    state: DispatchState
    created_at: str
    updated_at: str
    events: tuple[dict[str, Any], ...] = ()
    caller: dict[str, str] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    target_agent: str | None = None
    parent_request_id: str | None = None
    continuation: dict[str, Any] = field(default_factory=dict)
    interruption: dict[str, Any] = field(default_factory=dict)
    lifecycle: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ContinuationPlan:
    """Read-only / create plan for an explicit Director-selected backend continuation."""

    issue_number: int
    adapter_name: str
    parent_request_id: str
    parent_backend: str
    parent_state: DispatchState
    target_backend: str
    reason: str
    workspace: Path
    run_dir: Path
    request_path: Path
    archive_path: Path
    continuation_prompt_path: Path
    original_prompt_path: Path
    original_prompt_sha256: str
    expected_branch: str
    current_head: str
    pre_dispatch_head: str
    working_tree_dirty: bool
    working_tree_porcelain: str
    commits_since_baseline: str
    diff_stat_since_baseline: str
    would_mutate: bool
    eligible: bool
    blockers: tuple[str, ...]
    already_continued: bool = False
    replay_request_id: str | None = None
    pr_number: int | None = None
    pr_url: str = ""
    delivery_pack_comment_id: int | None = None
    checkpoint: dict[str, Any] = field(default_factory=dict)
    target_agent: str | None = None


@dataclass(frozen=True, slots=True)
class ReconciliationPlan:
    """Read-only plan for reconciling an uncertain dispatch from durable evidence."""

    issue_number: int
    adapter_name: str
    request_path: Path
    request_state: DispatchState
    pre_dispatch_branch: str
    pre_dispatch_head: str
    would_mutate: bool
    eligible: bool
    blockers: tuple[str, ...]
    pr_number: int | None = None
    pr_url: str = ""
    pr_is_draft: bool | None = None
    pr_state: str = ""
    delivered_branch: str = ""
    delivered_head: str = ""
    delivery_pack_comment_id: int | None = None
    delivery_pack_status: str = ""
    delivery_state: DeliveryState = "not_delivered"
    already_reconciled: bool = False
    evidence: dict[str, Any] = field(default_factory=dict)
